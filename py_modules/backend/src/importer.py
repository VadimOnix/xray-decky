"""
Shared import flow for share links and subscriptions.

Used by both the plugin RPC (main.py) and the web import/admin endpoints,
so the behavior can't drift between entry points:

- http(s):// link  -> fetched as a subscription URL; all nodes stored,
                      subscription metadata recorded for later refresh
- vless://... etc. -> appended to the profile list and made active
- base64 payload   -> treated as pasted subscription content (all nodes)

Subscription fetches attach a pseudonymous, random per-install ``x-hwid``
header over HTTPS-only (never plaintext HTTP, never forwarded across
cross-origin redirects, never passed in subprocess argv, never logged, never
derived from hardware identifiers) so commercial panels that require an
``x-hwid`` header accept the plugin out of the box (Issue #93).
"""

import asyncio
import os
import pwd
import re
import secrets
import shutil
import stat
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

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
# Per-attempt cap so the fallback attempts together stay within one
# UI-tolerable wait (a subscription body is a few KB; 8s is generous).
_ATTEMPT_TIMEOUT = 8.0

_MAX_REDIRECTS = 5
_REDIRECT_STATUSES = (301, 302, 303, 307, 308)

HWID_SETTINGS_KEY = "subscriptionHwid"
_HWID_RE = re.compile(r"^[a-f0-9]{32}$")
_LEGACY_HWID_MAX_BYTES = 64

# Preserve existing symbol for tests and callers importing _read_capped here.
_read_capped = read_capped


class SubscriptionResponse(NamedTuple):
    """A fetched subscription: its body and optional quota/expiry userinfo."""

    body: Optional[str]
    userinfo: Optional[Dict[str, int]]


def _resolve_decky_user_home() -> Path:
    """
    Resolve the Deck user's home directory.

    Because the plugin runs with ``"flags": ["root"]``, ``Path.home()``
    resolves to ``/root`` on SteamOS while the Issue #93 workaround file lives
    under ``/home/deck/.config/xray-decky/hwid``. Prefer ``DECKY_USER_HOME``
    (env var / ``decky.DECKY_USER_HOME``), then ``pwd.getpwnam(DECKY_USER)``,
    falling back to ``Path.home()`` for non-root/tests.
    """
    env_home = os.environ.get("DECKY_USER_HOME", "").strip()
    if env_home:
        return Path(env_home)
    try:
        import decky  # type: ignore[import-not-found]

        decky_home = getattr(decky, "DECKY_USER_HOME", "")
        if isinstance(decky_home, str) and decky_home.strip():
            return Path(decky_home.strip())
    except Exception:
        pass
    decky_user = os.environ.get("DECKY_USER", "").strip()
    if decky_user:
        try:
            pw_dir = pwd.getpwnam(decky_user).pw_dir
            if pw_dir:
                return Path(pw_dir)
        except (KeyError, OSError):
            pass
    return Path.home()


def _read_legacy_workaround_hwid(
    candidates: Optional[Sequence[Path]] = None,
) -> Optional[str]:
    """
    One-time migration helper for Issue #93 workaround users.

    Reads ``<user_home>/.config/xray-decky/hwid`` only if it is a regular
    non-symlink file <= 64 bytes whose stripped UTF-8 contents match
    ``^[a-f0-9]{32}$``. Never reads real hardware/machine IDs.
    """
    paths = (
        list(candidates)
        if candidates is not None
        else [_resolve_decky_user_home() / ".config" / "xray-decky" / "hwid"]
    )
    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    for path in paths:
        try:
            st = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
            continue
        if st.st_size <= 0 or st.st_size > _LEGACY_HWID_MAX_BYTES:
            continue
        try:
            fd = os.open(path, open_flags)
            try:
                raw = os.read(fd, _LEGACY_HWID_MAX_BYTES + 1)
            finally:
                os.close(fd)
        except OSError:
            continue
        if len(raw) > _LEGACY_HWID_MAX_BYTES:
            continue
        try:
            candidate = raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if _HWID_RE.fullmatch(candidate):
            return candidate
    return None


def ensure_hwid_settings(settings) -> Dict[str, Any]:
    """
    Ensure a random pseudonymous 32-hex subscription HWID is persisted under
    ``settings["subscriptionHwid"]``.

    On true first initialization (key absent), migrates a valid Issue #93
    workaround ID once so existing users do not consume a second provider
    device slot; otherwise generates ``secrets.token_hex(16)``. Never logs the
    HWID value.
    """
    raw = settings.getSetting(HWID_SETTINGS_KEY, None)
    first_init = raw is None
    changed = False

    if isinstance(raw, dict):
        enabled = raw.get("enabled")
        if not isinstance(enabled, bool):
            enabled = True
            changed = True
        hwid = raw.get("hwid")
        if not isinstance(hwid, str) or not _HWID_RE.fullmatch(hwid):
            hwid = (
                _read_legacy_workaround_hwid() if first_init else None
            ) or secrets.token_hex(16)
            changed = True
    else:
        enabled = True
        hwid = (
            _read_legacy_workaround_hwid() if first_init else None
        ) or secrets.token_hex(16)
        changed = True

    cfg = {"enabled": enabled, "hwid": hwid}
    if changed:
        settings.setSetting(HWID_SETTINGS_KEY, cfg)
        settings.commit()
    return dict(cfg)


def get_active_hwid(settings) -> Optional[str]:
    """Return the active 32-hex HWID if enabled, or None when opted out."""
    cfg = ensure_hwid_settings(settings)
    return cfg["hwid"] if cfg["enabled"] else None


def set_hwid_enabled(settings, enabled: bool) -> Dict[str, Any]:
    """Persist whether ``x-hwid`` is attached to HTTPS subscription fetches."""
    cfg = ensure_hwid_settings(settings)
    cfg["enabled"] = bool(enabled)
    settings.setSetting(HWID_SETTINGS_KEY, cfg)
    settings.commit()
    return dict(cfg)


def regenerate_hwid(settings) -> Dict[str, Any]:
    """Replace the stored pseudonymous HWID with a fresh distinct 32-hex value."""
    cfg = ensure_hwid_settings(settings)
    previous = cfg["hwid"]
    fresh = secrets.token_hex(16)
    while fresh == previous:
        fresh = secrets.token_hex(16)
    cfg["hwid"] = fresh
    settings.setSetting(HWID_SETTINGS_KEY, cfg)
    settings.commit()
    return dict(cfg)


def _url_origin(url: str) -> Optional[Tuple[str, str, int]]:
    """Return ``(scheme, host, port)`` for an http(s) URL, or None if invalid."""
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    default_port = 443 if scheme == "https" else 80
    return (scheme, parsed.hostname.lower(), port or default_port)


def _should_send_hwid(
    current_url: str,
    initial_origin: Optional[Tuple[str, str, int]],
    hwid: Optional[str],
) -> bool:
    """
    True only when ``hwid`` is a valid 32-hex token, the initial URL was HTTPS,
    and ``current_url`` still matches the exact initial HTTPS origin (never
    leaked over plaintext HTTP or across cross-origin redirects).
    """
    if not isinstance(hwid, str) or not _HWID_RE.fullmatch(hwid):
        return False
    if initial_origin is None or initial_origin[0] != "https":
        return False
    return _url_origin(current_url) == initial_origin


def _resolve_redirect_url(
    current_url: str, location: Optional[str]
) -> Optional[str]:
    """Resolve and validate a redirect Location header (http/https, no control chars)."""
    if not location or not isinstance(location, str):
        return None
    loc = location.strip()
    if not loc or any(ch in loc for ch in ("\r", "\n", "\x00")):
        return None
    next_url = urllib.parse.urljoin(current_url, loc)
    if any(ch in next_url for ch in ("\r", "\n", "\x00")):
        return None
    if _url_origin(next_url) is None:
        return None
    return next_url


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
    url: str,
    timeout: float,
    proxy: Optional[str] = None,
    hwid: Optional[str] = None,
) -> SubscriptionResponse:
    """
    One aiohttp GET with manual redirect handling so ``x-hwid`` is strictly
    HTTPS-only and stripped on any cross-origin redirect or HTTPS->HTTP
    downgrade. Raises on transport errors.
    """
    initial_origin = _url_origin(url)
    if initial_origin is None:
        return SubscriptionResponse(None, None)

    client_timeout = aiohttp.ClientTimeout(total=timeout)
    # Pin the trust store: the Decky sandbox can point SSL_CERT_FILE/SSL_CERT_DIR
    # at CA material that verifies nothing, which fails every HTTPS request
    # while leaving plain HTTP (and our own TLS *server*) working. See net_env.
    connector = aiohttp.TCPConnector(ssl=client_ssl_context())
    async with aiohttp.ClientSession(
        timeout=client_timeout, connector=connector
    ) as session:
        current_url = url
        for _ in range(_MAX_REDIRECTS + 1):
            headers = {"User-Agent": _USER_AGENT}
            if _should_send_hwid(current_url, initial_origin, hwid):
                headers["x-hwid"] = hwid  # type: ignore[assignment]
            async with session.get(
                current_url,
                headers=headers,
                proxy=proxy,
                allow_redirects=False,
            ) as response:
                if response.status in _REDIRECT_STATUSES:
                    location = response.headers.get("Location") or response.headers.get(
                        "location"
                    )
                    next_url = _resolve_redirect_url(current_url, location)
                    if next_url is None:
                        return SubscriptionResponse(None, None)
                    current_url = next_url
                    continue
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
    return SubscriptionResponse(None, None)


def _split_curl_output(
    raw: bytes,
) -> Tuple[Optional[int], Dict[str, str], bytes]:
    """
    Split ``curl -D -`` output into (final status, final headers, body).

    Handles 1xx interim responses (and any stacked header blocks); the last
    block is the response that counts. Header names are lower-cased.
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
    url: str,
    timeout: float,
    interface: Optional[str] = None,
    hwid: Optional[str] = None,
) -> SubscriptionResponse:
    """
    Fetch with the system curl binary (no shell — argv vector via
    create_subprocess_exec; URL and optional ``x-hwid`` header passed strictly
    via ``--config -`` stdin so neither credentials nor HWID appear in
    ``/proc/<pid>/cmdline``).

    Redirects are followed hop-by-hop in Python (never ``curl -L``) so
    ``x-hwid`` is strictly HTTPS-only and stripped on cross-origin redirects or
    HTTPS->HTTP downgrades.
    """
    if not url or any(ch in url for ch in ("\r", "\n", "\x00")):
        return SubscriptionResponse(None, None)
    initial_origin = _url_origin(url)
    if initial_origin is None:
        return SubscriptionResponse(None, None)

    curl = shutil.which("curl")
    if not curl:
        return SubscriptionResponse(None, None)

    bundle = system_ca_bundle()
    max_total = _MAX_BODY_BYTES + _MAX_HEADER_BYTES
    deadline = time.monotonic() + timeout
    current_url = url

    for hop in range(_MAX_REDIRECTS + 1):
        remaining = deadline - time.monotonic()
        wait_budget = remaining + 5.0
        if (hop > 0 and remaining <= 0) or wait_budget <= 0:
            return SubscriptionResponse(None, None)

        args = [
            "-sS",
            "--globoff",
            "--proto",
            "=http,https",
            "--proto-redir",
            "=http,https",
            "--max-time",
            str(max(1, int(max(remaining, 1)))),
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
        if bundle:
            args += ["--cacert", bundle]

        escaped = current_url.replace("\\", "\\\\").replace('"', '\\"')
        cfg_lines = [f'url = "{escaped}"\n']
        if _should_send_hwid(current_url, initial_origin, hwid):
            cfg_lines.append(f'header = "x-hwid: {hwid}"\n')
        config_payload = "".join(cfg_lines).encode("utf-8")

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
            raw = await asyncio.wait_for(_communicate_capped(), wait_budget)
        except (asyncio.TimeoutError, Exception):
            await _reap_process(proc)
            return SubscriptionResponse(None, None)

        if len(raw) > max_total:
            await _reap_process(proc)
            return SubscriptionResponse(None, None)

        if proc.returncode != 0:
            return SubscriptionResponse(None, None)

        status, headers, body = _split_curl_output(raw)
        if status in _REDIRECT_STATUSES:
            next_url = _resolve_redirect_url(current_url, headers.get("location"))
            if next_url is None:
                return SubscriptionResponse(None, None)
            current_url = next_url
            continue
        if status != 200:
            print(f"Xray Decky Plugin: subscription server answered HTTP {status}")
            return SubscriptionResponse(None, None)
        if not body or len(body) > _MAX_BODY_BYTES:
            return SubscriptionResponse(None, None)
        text = body.decode("utf-8", errors="replace")
        userinfo = parse_subscription_userinfo(headers.get(_USERINFO_HEADER.lower()))
        return SubscriptionResponse(text, userinfo)

    return SubscriptionResponse(None, None)


async def fetch_subscription(
    url: str,
    timeout: float = FETCH_TIMEOUT,
    hwid: Optional[str] = None,
    allow_interface_bypass: bool = True,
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
    bypass_interface: Optional[str] = None
    if allow_interface_bypass:
        try:
            bypass_interface = await _tunnel_bypass_interface()
        except Exception as e:
            # Route inspection is an optimization; never let it fail the import.
            print(
                "Xray Decky Plugin: tunnel bypass detection failed: "
                f"{type(e).__name__}"
            )
            bypass_interface = None
    attempts = [
        ("direct", lambda: _fetch_via_aiohttp(url, attempt_timeout, hwid=hwid))
    ]
    if bypass_interface:
        attempts.append(
            (
                f"interface bypass ({bypass_interface})",
                lambda: _fetch_via_curl(
                    url, attempt_timeout, interface=bypass_interface, hwid=hwid
                ),
            )
        )
    attempts += [
        (
            "local proxy",
            lambda: _fetch_via_aiohttp(
                url, attempt_timeout, proxy=_LOCAL_HTTP_PROXY, hwid=hwid
            ),
        ),
        ("curl", lambda: _fetch_via_curl(url, attempt_timeout, hwid=hwid)),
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


async def import_link(
    store: ProfileStore,
    link: str,
    *,
    allow_interface_bypass: bool = True,
) -> Dict[str, Any]:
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
        hwid = get_active_hwid(store.settings)
        response = await fetch_subscription(
            link, hwid=hwid, allow_interface_bypass=allow_interface_bypass
        )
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


async def refresh_subscription(
    store: ProfileStore,
    *,
    allow_interface_bypass: bool = True,
) -> Dict[str, Any]:
    """
    Re-fetch the stored subscription URL and replace the profile list.
    The active server survives the refresh when it's still in the list
    (matched by protocol/address/port).
    """
    subscription = store.get_subscription()
    if not subscription or not subscription.get("url"):
        return {"success": False, "error": "No subscription to refresh"}
    return await import_link(
        store,
        subscription["url"],
        allow_interface_bypass=allow_interface_bypass,
    )
