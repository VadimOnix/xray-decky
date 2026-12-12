"""
Shared import flow for share links and subscriptions.

Used by both the plugin RPC (main.py) and the web import/admin endpoints,
so the behavior can't drift between entry points:

- http(s):// link  -> fetched as a subscription URL; all nodes stored,
                      subscription metadata recorded for later refresh
- vless://... etc. -> appended to the profile list and made active
- base64 payload   -> treated as pasted subscription content (all nodes)
"""

import asyncio
import shutil
import time
from typing import Any, Dict, List, NamedTuple, Optional, Tuple

import aiohttp

from .config_parser import (
    build_profile_config,
    core_rejection_reason,
    parse_share_link,
    parse_subscription,
    parse_subscription_content,
    validate_share_link,
)
from .net_env import (
    clean_subprocess_env,
    client_ssl_context,
    read_capped,
    system_ca_bundle,
)
from .profile_store import MAX_PROFILES, ProfileStore
from .singbox_import import looks_like_singbox_config, parse_singbox_config
from .tun_manager import TUNManager

FETCH_TIMEOUT = 15.0
_USER_AGENT = "xray-decky (Steam Deck; +https://github.com/VadimOnix/xray-decky)"
# Subscription bodies are tiny (a few KB of links); cap reads so a hostile
# or misconfigured server can't balloon memory.
_MAX_BODY_BYTES = 2 * 1024 * 1024
_MAX_HEADER_BYTES = 64 * 1024
# De facto standard header carrying the account's quota/expiry, emitted by
# most subscription panels (v2board, marzban, sspanel, …).
_USERINFO_HEADER = "Subscription-Userinfo"
_USERINFO_KEYS = ("upload", "download", "total", "expire")
# xray's local HTTP proxy inbound (see xray_manager's inbounds: 10809). When
# the tunnel is up, a fetch through it leaves the Deck fully encrypted — the
# way past DPI middleboxes that stall unknown TLS fingerprints.
_LOCAL_HTTP_PROXY = "http://127.0.0.1:10809"
# Per-attempt cap so the three fallback attempts together stay within one
# UI-tolerable wait (a subscription body is a few KB; 8s is generous).
_ATTEMPT_TIMEOUT = 8.0

# Preserve existing symbol for tests and callers importing _read_capped here.
_read_capped = read_capped


class SubscriptionResponse(NamedTuple):
    """A fetched subscription: its body and optional quota/expiry userinfo."""

    body: Optional[str]
    userinfo: Optional[Dict[str, int]]


def parse_subscription_userinfo(header: Optional[str]) -> Optional[Dict[str, int]]:
    """
    Parse a ``Subscription-Userinfo`` header into integer fields.

    The header looks like ``upload=1; download=2; total=3; expire=456`` (bytes
    and a unix timestamp). Unknown keys and non-integer values are skipped;
    returns None when nothing usable is present.
    """
    if not header or not isinstance(header, str):
        return None
    info: Dict[str, int] = {}
    for part in header.split(";"):
        key, sep, value = part.partition("=")
        if not sep:
            continue
        key = key.strip().lower()
        value = value.strip()
        if key in _USERINFO_KEYS and value:
            try:
                info[key] = int(value)
            except ValueError:
                continue
    return info or None


async def _tunnel_bypass_interface() -> Optional[str]:
    """
    The physical interface that escapes the tunnel, or None when TUN mode is
    not hijacking the default route. See TUNManager.get_tunnel_bypass_interface.
    """
    return await TUNManager().get_tunnel_bypass_interface()


async def _fetch_via_aiohttp(
    url: str, timeout: float, proxy: Optional[str] = None
) -> SubscriptionResponse:
    """One aiohttp GET (optionally through a proxy); raises on transport errors."""
    client_timeout = aiohttp.ClientTimeout(total=timeout)
    # Pin the trust store: the Decky sandbox can point SSL_CERT_FILE/SSL_CERT_DIR
    # at CA material that verifies nothing, which fails every HTTPS request
    # while leaving plain HTTP (and our own TLS *server*) working. See net_env.
    connector = aiohttp.TCPConnector(ssl=client_ssl_context())
    async with aiohttp.ClientSession(
        timeout=client_timeout, connector=connector
    ) as session:
        async with session.get(
            url, headers={"User-Agent": _USER_AGENT}, proxy=proxy
        ) as response:
            if response.status != 200:
                print(
                    "Xray Decky Plugin: subscription server answered "
                    f"HTTP {response.status}"
                )
                return SubscriptionResponse(None, None)
            body = await _read_capped(response.content, _MAX_BODY_BYTES)
            if len(body) > _MAX_BODY_BYTES:
                return SubscriptionResponse(None, None)
            charset = response.charset or "utf-8"
            text = body.decode(charset, errors="replace")
            userinfo = parse_subscription_userinfo(
                response.headers.get(_USERINFO_HEADER)
            )
            return SubscriptionResponse(text, userinfo)


def _split_curl_output(
    raw: bytes,
) -> Tuple[Optional[int], Dict[str, str], bytes]:
    """
    Split ``curl -D -`` output into (final status, final headers, body).

    With ``-L`` (and on 1xx interim responses) curl emits one header block
    per hop before the body; the last block is the response that counts.
    Header names are lower-cased.
    """
    status: Optional[int] = None
    headers: Dict[str, str] = {}
    while raw.startswith(b"HTTP/"):
        head, sep, rest = raw.partition(b"\r\n\r\n")
        if not sep:
            break
        lines = head.split(b"\r\n")
        try:
            status = int(lines[0].split()[1])
        except (IndexError, ValueError):
            status = None
        headers = {}
        for line in lines[1:]:
            name, colon, value = line.partition(b":")
            if colon:
                headers[name.decode("latin-1").strip().lower()] = value.decode(
                    "latin-1"
                ).strip()
        raw = rest
    return status, headers, raw


async def _reap_process(proc: Any) -> None:
    """Kill and await a subprocess if it is still running (no zombies)."""
    if getattr(proc, "returncode", None) is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        await proc.wait()


async def _fetch_via_curl(
    url: str, timeout: float, interface: Optional[str] = None
) -> SubscriptionResponse:
    """
    Fetch with the system curl binary (no shell — argv vector via
    create_subprocess_exec, URL passed via ``--config -`` stdin so
    subscription credentials never appear in ``/proc/<pid>/cmdline``).

    Python's TLS ClientHello gets stalled by DPI middleboxes on some
    networks where curl's passes, so this is the last-resort path for the
    exact environments this plugin exists for. SteamOS always ships curl.

    ``interface`` binds the socket to a device (SO_BINDTODEVICE on Linux),
    which overrides the routing table's choice and is how a fetch escapes the
    TUN default route — curl is used for this rather than aiohttp because
    aiohttp's connector exposes no per-socket option hook.
    """
    # Reject control characters before building curl's stdin config (prevents
    # config-directive injection or NUL truncation).
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        return SubscriptionResponse(None, None)

    curl = shutil.which("curl")
    if not curl:
        return SubscriptionResponse(None, None)
    args = [
        "-sS",
        "-L",
        "--globoff",
        "--proto",
        "=http,https",
        "--proto-redir",
        "=http,https",
        "--max-redirs",
        "5",
        "--max-time",
        str(max(1, int(timeout))),
        "--max-filesize",
        str(_MAX_BODY_BYTES),
        "-A",
        _USER_AGENT,
        "-D",
        "-",
        "--config",
        "-",
    ]
    if interface:
        args += ["--interface", interface]
    # Same trust-store pinning as the aiohttp path, plus a scrubbed environment:
    # under the sandbox's LD_LIBRARY_PATH curl loads the bundle's older
    # libssl.so.3 and dies before it opens a socket. See net_env.
    bundle = system_ca_bundle()
    if bundle:
        args += ["--cacert", bundle]

    escaped = url.replace("\\", "\\\\").replace('"', '\\"')
    config_payload = f'url = "{escaped}"\n'.encode("utf-8")
    max_total = _MAX_BODY_BYTES + _MAX_HEADER_BYTES

    proc = await asyncio.create_subprocess_exec(
        curl,
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env=clean_subprocess_env(),
    )

    async def _communicate_capped() -> bytes:
        if proc.stdin is not None:
            proc.stdin.write(config_payload)
            await proc.stdin.drain()
            proc.stdin.close()
        raw_out = (
            await read_capped(proc.stdout, max_total)
            if proc.stdout is not None
            else b""
        )
        if len(raw_out) > max_total:
            return raw_out
        await proc.wait()
        return raw_out

    try:
        raw = await asyncio.wait_for(_communicate_capped(), timeout + 5)
    except (asyncio.TimeoutError, Exception):
        await _reap_process(proc)
        return SubscriptionResponse(None, None)

    if len(raw) > max_total:
        await _reap_process(proc)
        return SubscriptionResponse(None, None)

    if proc.returncode != 0:
        return SubscriptionResponse(None, None)
    status, headers, body = _split_curl_output(raw)
    if status != 200:
        print(f"Xray Decky Plugin: subscription server answered HTTP {status}")
        return SubscriptionResponse(None, None)
    if not body or len(body) > _MAX_BODY_BYTES:
        return SubscriptionResponse(None, None)
    text = body.decode("utf-8", errors="replace")
    userinfo = parse_subscription_userinfo(headers.get(_USERINFO_HEADER.lower()))
    return SubscriptionResponse(text, userinfo)


async def fetch_subscription(
    url: str, timeout: float = FETCH_TIMEOUT
) -> SubscriptionResponse:
    """
    Fetch a subscription URL's body and userinfo; body is None on any failure.

    Fetching a user-provided URL is this feature's purpose (CodeQL flags it
    as SSRF): the URL is chosen by the device owner in the QAM or by a
    token-authenticated admin — the same trust model as every proxy client
    with subscription support. The response is never echoed back; it is
    only parsed for share links, size-capped, and restricted to http(s).
    """
    if not url.lower().startswith(("http://", "https://")) or any(
        ch in url for ch in ("\r", "\n", "\x00")
    ):
        return SubscriptionResponse(None, None)
    attempt_timeout = min(timeout, _ATTEMPT_TIMEOUT)
    try:
        bypass_interface = await _tunnel_bypass_interface()
    except Exception as e:
        # Route inspection is an optimization; never let it fail the import.
        print(
            "Xray Decky Plugin: tunnel bypass detection failed: "
            f"{type(e).__name__}"
        )
        bypass_interface = None
    attempts = [("direct", lambda: _fetch_via_aiohttp(url, attempt_timeout))]
    if bypass_interface:
        attempts.append(
            (
                f"interface bypass ({bypass_interface})",
                lambda: _fetch_via_curl(
                    url, attempt_timeout, interface=bypass_interface
                ),
            )
        )
    attempts += [
        (
            "local proxy",
            lambda: _fetch_via_aiohttp(
                url, attempt_timeout, proxy=_LOCAL_HTTP_PROXY
            ),
        ),
        ("curl", lambda: _fetch_via_curl(url, attempt_timeout)),
    ]
    for label, attempt in attempts:
        try:
            response = await attempt()
        except Exception as e:
            print(
                "Xray Decky Plugin: subscription fetch "
                f"({label}) failed: {type(e).__name__}"
            )
            continue
        if response.body is not None:
            return response
        print(
            "Xray Decky Plugin: subscription fetch "
            f"({label}) returned no usable body"
        )
    return SubscriptionResponse(None, None)


def _filter_compatible_nodes(
    nodes: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], int, Optional[str]]:
    """Keep nodes accepted by the core; return (compatible, skipped_count, first_reason)."""
    compatible: List[Dict[str, Any]] = []
    skipped = 0
    first_reason: Optional[str] = None
    for node in nodes:
        reason = core_rejection_reason(node)
        if reason is None:
            compatible.append(node)
        else:
            skipped += 1
            if first_reason is None:
                first_reason = reason
    return compatible, skipped, first_reason


def _enforce_bulk_capacity(
    store: ProfileStore, configs: List[Dict[str, Any]]
) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Cap incoming subscription profiles so total stored profiles stay <= MAX_PROFILES."""
    kept_manual = [
        p for p in store.list_profiles() if p.get("configType") != "subscription"
    ]
    available = MAX_PROFILES - len(kept_manual)
    if available <= 0:
        return None, f"Profile limit reached ({MAX_PROFILES})"
    if len(configs) > available:
        print(
            "Xray Decky Plugin: truncating bulk import from "
            f"{len(configs)} to {available} profile(s) (limit {MAX_PROFILES})"
        )
        return configs[:available], None
    return configs, None


async def import_link(store: ProfileStore, link: str) -> Dict[str, Any]:
    """
    Import a link into the profile store.

    Returns:
        {"success": bool, "error": str | None,
         "config": dict | None, "profileCount": int}
    """
    link = (link or "").strip()
    if not link:
        return {"success": False, "error": "Empty link"}

    now = int(time.time())

    if link.lower().startswith(("http://", "https://")):
        response = await fetch_subscription(link)
        if response.body is None:
            return {
                "success": False,
                "error": "Failed to fetch subscription URL (tried directly, "
                "outside the tunnel, through the proxy tunnel and via curl). "
                "Check the address and that the Deck has network access.",
            }
        nodes = parse_subscription_content(response.body)
        if not nodes:
            return {
                "success": False,
                "error": "Subscription contains no supported share links",
            }
        compatible, skipped, first_reason = _filter_compatible_nodes(nodes)
        if not compatible:
            return {"success": False, "error": first_reason}
        if skipped > 0:
            print(
                "Xray Decky Plugin: skipped "
                f"{skipped} incompatible node(s) during subscription import"
            )
        configs = []
        for node in compatible:
            config = build_profile_config(node, link, "subscription")
            config["lastValidatedAt"] = now
            configs.append(config)
        capped, cap_err = _enforce_bulk_capacity(store, configs)
        if cap_err is not None or capped is None:
            return {"success": False, "error": cap_err}
        store.replace_subscription_profiles(capped)
        store.set_subscription(link, len(capped), userinfo=response.userinfo)
        res: Dict[str, Any] = {
            "success": True,
            "error": None,
            "config": capped[0],
            "profileCount": len(capped),
        }
        if skipped > 0:
            res["skippedCount"] = skipped
        return res

    if looks_like_singbox_config(link):
        # A pasted sing-box JSON config: import every server outbound. Like a
        # pasted subscription, there's no URL to refresh from.
        nodes = parse_singbox_config(link)
        if not nodes:
            return {
                "success": False,
                "error": "sing-box config has no supported server outbounds",
            }
        compatible, skipped, first_reason = _filter_compatible_nodes(nodes)
        if not compatible:
            return {"success": False, "error": first_reason}
        if skipped > 0:
            print(
                "Xray Decky Plugin: skipped "
                f"{skipped} incompatible node(s) during sing-box import"
            )
        configs = []
        for node in compatible:
            config = build_profile_config(node, "sing-box-json", "subscription")
            config["lastValidatedAt"] = now
            configs.append(config)
        capped, cap_err = _enforce_bulk_capacity(store, configs)
        if cap_err is not None or capped is None:
            return {"success": False, "error": cap_err}
        store.replace_subscription_profiles(capped)
        store.clear_subscription()
        res = {
            "success": True,
            "error": None,
            "config": capped[0],
            "profileCount": len(capped),
        }
        if skipped > 0:
            res["skippedCount"] = skipped
        return res

    is_valid, error_msg = validate_share_link(link)
    if not is_valid:
        return {"success": False, "error": error_msg or "Invalid share link"}

    parsed = parse_share_link(link)
    if parsed:
        # Single link: append to the profile list and make it active.
        config = build_profile_config(parsed, link, "single")
        config["lastValidatedAt"] = now
        try:
            store.add(config)
        except ValueError as e:
            return {"success": False, "error": str(e)}
        return {
            "success": True,
            "error": None,
            "config": config,
            "profileCount": len(store.list_profiles()),
        }

    # Pasted base64 subscription content: store every node. There's no URL to
    # refresh, so forget any prior subscription metadata.
    nodes = parse_subscription(link)
    if not nodes:
        return {"success": False, "error": "Failed to parse share link"}
    compatible, skipped, first_reason = _filter_compatible_nodes(nodes)
    if not compatible:
        return {"success": False, "error": first_reason}
    if skipped > 0:
        print(
            "Xray Decky Plugin: skipped "
            f"{skipped} incompatible node(s) during base64 import"
        )
    configs = []
    for node in compatible:
        config = build_profile_config(node, link, "subscription")
        config["lastValidatedAt"] = now
        configs.append(config)
    capped, cap_err = _enforce_bulk_capacity(store, configs)
    if cap_err is not None or capped is None:
        return {"success": False, "error": cap_err}
    store.replace_subscription_profiles(capped)
    store.clear_subscription()
    res = {
        "success": True,
        "error": None,
        "config": capped[0],
        "profileCount": len(capped),
    }
    if skipped > 0:
        res["skippedCount"] = skipped
    return res


async def refresh_subscription(store: ProfileStore) -> Dict[str, Any]:
    """
    Re-fetch the stored subscription URL and replace the profile list.
    The active server survives the refresh when it's still in the list
    (matched by protocol/address/port).
    """
    subscription = store.get_subscription()
    if not subscription or not subscription.get("url"):
        return {"success": False, "error": "No subscription to refresh"}
    return await import_link(store, subscription["url"])
