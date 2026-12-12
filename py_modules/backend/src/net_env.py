"""
Repairs the network environment the Decky plugin sandbox hands us and provides
shared firewall/routing primitives across TUN, Kill Switch, and core managers.

Decky Loader ships as a PyInstaller bundle. Its bootloader exports
``LD_LIBRARY_PATH``/``LD_PRELOAD`` pointing into the extracted ``/tmp/_MEI*``
directory, and PyInstaller-packaged launchers also export ``SSL_CERT_FILE`` /
``SSL_CERT_DIR`` at their bundled certifi copy. Plugin backends are spawned as
child processes, so they inherit all of it.

Both halves break TLS, in different ways:

* the bundled ``libssl.so.3`` is older than SteamOS's — running any system
  binary that links OpenSSL under that ``LD_LIBRARY_PATH`` dies with
  ``version 'OPENSSL_3.2.0' not found`` before it opens a socket;
* a CA path that does not resolve to real roots makes certificate
  verification fail for every client, while leaving *server* TLS (which needs
  no CA store) working — so the plugin's own HTTPS admin panel keeps serving
  while every outbound HTTPS request fails.

Either way the signature is the same and easy to misread: plain HTTP works,
every HTTPS request fails instantly, and the failure looks like a bad URL.

``xray_downloader`` and ``singbox_downloader`` already scrubbed the two ``LD_*``
variables before spawning curl; this module is the shared and complete version
of that fix, plus the client-side CA pinning that in-process aiohttp needs,
and the shared fwmark / LAN CIDR / bootstrap DNS / iptables helpers used by
``tun_manager``, ``kill_switch``, ``xray_manager``, and ``singbox_manager``.
"""

import asyncio
import ipaddress
import os
import ssl
from functools import lru_cache
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

# Variables the Decky/PyInstaller sandbox exports that redirect a child process
# (or this one) at the bundle's libraries and CA material instead of the
# system's. Dropping them is always safe: the system defaults are what every
# other program on the device already uses.
SANDBOX_ENV_VARS = (
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "CURL_CA_BUNDLE",
    "REQUESTS_CA_BUNDLE",
    "OPENSSL_CONF",
)

# Where distributions keep the concatenated trust store. SteamOS (Arch) uses the
# first entry; the rest keep this working if the plugin is ever run elsewhere.
CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
    "/etc/ssl/cert.pem",
)

# Shared SO_MARK / iptables fwmark value tagging proxy-core outbound sockets
# and bootstrap DNS so they escape XRAY_KILLSWITCH, XRAY_TUN_IPV6_BLOCK, and
# XRAY_TUN_DNS without relying on --uid-owner 0 (ASCII "XR" = 0x5852 = 22610).
PROXY_FWMARK = 0x5852
PROXY_FWMARK_HEX = f"{PROXY_FWMARK:#x}"

TUN_INTERFACE = "xray0"
TUN_DNS_TARGET = "1.1.1.1"
TUN_DNS_SECONDARY = "8.8.8.8"

# Non-DNS local LAN / link-local / mDNS / Steam Remote Play (:27036) CIDRs
# permitted under XRAY_KILLSWITCH so the phone Web Admin Panel (:8765), SSH,
# mDNS, and LAN game streaming stay reachable while armed or blocked.
# Intentionally excludes CGNAT 100.64.0.0/10 (ISP uplinks).
LAN_IPV4_CIDRS: Tuple[str, ...] = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "224.0.0.0/4",
    "255.255.255.255/32",
)

# Private + CGNAT destination CIDRs whose port-53 queries are DNATed into
# TUN_DNS_TARGET by XRAY_TUN_DNS (nat/OUTPUT) so same-subnet home-router DNS
# cannot bypass default dev xray0 via Linux Longest Prefix Match.
PRIVATE_DNS_IPV4_CIDRS: Tuple[str, ...] = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
)

# Link-local, ULA, and link-local multicast (NDP, DHCPv6 ff02::1:2, IPv6 mDNS).
LAN_IPV6_CIDRS: Tuple[str, ...] = (
    "fe80::/10",
    "fc00::/7",
    "ff02::/16",
)

_IPTABLES_LOCK_WAIT = "5"
_IPTABLES_UNAVAILABLE_PHRASES = (
    "table does not exist",
    "can't initialize",
    "protocol not supported",
    "address family not supported",
    "operation not supported",
    "no chain/target/match",
    "could not load",
    "extension",
)


def clean_subprocess_env(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """
    A copy of ``env`` (default: this process's environment) with the sandbox
    overrides removed, for handing to system binaries such as curl or openssl.
    """
    source = os.environ if env is None else env
    return {k: v for k, v in source.items() if k not in SANDBOX_ENV_VARS}


@lru_cache(maxsize=1)
def system_ca_bundle() -> Optional[str]:
    """Path to the system trust store, or None if no known location exists."""
    for candidate in CA_BUNDLE_CANDIDATES:
        if os.path.isfile(candidate):
            return candidate
    return None


@lru_cache(maxsize=1)
def client_ssl_context() -> ssl.SSLContext:
    """
    A verifying SSL context pinned to the system trust store.

    Pinned explicitly rather than left to the default, because the default
    reads ``SSL_CERT_FILE``/``SSL_CERT_DIR`` — the very variables the sandbox
    may have pointed somewhere useless. Always returns a verifying context:
    falling back to an unverified one would turn a connection error into a
    silent downgrade.
    """
    context = ssl.create_default_context()
    bundle = system_ca_bundle()
    if bundle:
        try:
            context.load_verify_locations(cafile=bundle)
        except OSError as e:
            # Keep the default trust material rather than failing the request.
            print(f"Xray Decky Plugin: could not load {bundle}: {type(e).__name__}")
    return context


async def read_capped(stream: Any, max_bytes: int) -> bytes:
    """
    Read up to ``max_bytes + 1`` bytes from an async stream (aiohttp or subprocess).

    ``StreamReader.read(n)`` returns whatever is buffered at the time — not n
    bytes — so a single call truncates any body that arrives in more than one
    chunk. Read until EOF, stopping one byte past the cap so the caller can
    still tell an oversized body from an exact fit.
    """
    chunks = []
    total = 0
    while total <= max_bytes:
        chunk = await stream.read(max_bytes + 1 - total)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


def is_ip_literal(host: Optional[str]) -> bool:
    """True when ``host`` is a valid IPv4 or (optionally bracketed) IPv6 literal."""
    if not host or not isinstance(host, str):
        return False
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if not cleaned or "%" in cleaned:
        return False
    try:
        ipaddress.ip_address(cleaned)
        return True
    except ValueError:
        return False


def system_bootstrap_dns(
    paths: Sequence[str] = (
        "/run/systemd/resolve/resolv.conf",
        "/etc/resolv.conf",
    ),
) -> List[str]:
    """
    Discover physical/upstream nameserver IPs for resolving the proxy server's
    own domain before the tunnel is up.

    Prefers ``/run/systemd/resolve/resolv.conf`` (real DHCP upstream servers on
    SteamOS when ``/etc/resolv.conf`` points at ``127.0.0.53``), skips loopback,
    unspecified, multicast, and scoped link-local addresses, deduplicates with
    IPv4 first, and falls back to ``["1.1.1.1", "8.8.8.8"]``.
    """
    for path in paths:
        v4: List[str] = []
        v6: List[str] = []
        seen = set()
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                lines = f.readlines()
        except OSError:
            continue
        for raw in lines:
            line = raw.split("#", 1)[0].split(";", 1)[0].strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2 or parts[0].lower() != "nameserver":
                continue
            candidate = parts[1].strip()
            if "%" in candidate:
                continue
            try:
                addr = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_unspecified or addr.is_multicast:
                continue
            normalized = str(addr)
            if normalized in seen:
                continue
            seen.add(normalized)
            if addr.version == 4:
                v4.append(normalized)
            else:
                v6.append(normalized)
        ordered = v4 + v6
        if ordered:
            return ordered
    return [TUN_DNS_TARGET, TUN_DNS_SECONDARY]


def ipv6_available() -> bool:
    """True if the Linux kernel has IPv6 enabled."""
    return os.path.exists("/proc/sys/net/ipv6")


def is_iptables_unavailable(rc: int, err: str) -> bool:
    """
    True when an iptables/ip6tables failure indicates a missing binary, kernel
    module, address family, or table — covering both legacy (rc=3) and
    iptables-nft (rc=1 + stderr message) backends.
    """
    if rc in (127, 3):
        return True
    if rc == 1 and isinstance(err, str):
        lower = err.lower()
        return any(phrase in lower for phrase in _IPTABLES_UNAVAILABLE_PHRASES)
    return False


async def run_iptables(
    cmd: str, args: Sequence[str], timeout: float = 10.0
) -> Tuple[int, str]:
    """
    Run an ``iptables`` / ``ip6tables`` command with ``-w 5``, a scrubbed
    subprocess environment, and bounded timeout with zombie-free reaping.
    """
    try:
        proc = await asyncio.create_subprocess_exec(
            cmd,
            "-w",
            _IPTABLES_LOCK_WAIT,
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=clean_subprocess_env(),
        )
    except FileNotFoundError:
        return 127, f"{cmd} command not found"
    except Exception as e:  # pragma: no cover - defensive
        return 1, str(e)

    try:
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return (
            proc.returncode if proc.returncode is not None else 1,
            stderr.decode("utf-8", errors="ignore"),
        )
    except asyncio.TimeoutError:
        if getattr(proc, "returncode", None) is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        return -1, f"{cmd} command timed out"
    except asyncio.CancelledError:
        if getattr(proc, "returncode", None) is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:
                pass
        raise
