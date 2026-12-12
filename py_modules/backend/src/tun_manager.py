"""
TUN Manager - Manages TUN mode privileges, interface, routes, IPv6 leak
protection, and OS-level private-DNS redirection.

Handles zero-subprocess privilege checking (Linux CAP_NET_ADMIN via
/proc/self/status), Ethernet-safe default routing (metric 50), fail-closed
IPv6 rejection (XRAY_TUN_IPV6_BLOCK), and nat/OUTPUT private-DNS redirection
(XRAY_TUN_DNS) so same-subnet home-router DNS cannot bypass xray0 via Linux
Longest Prefix Match.
"""

import asyncio
import os
import time
from typing import Any, Dict, List, Optional, Tuple

from .net_env import (
    LAN_IPV6_CIDRS,
    PRIVATE_DNS_IPV4_CIDRS,
    PROXY_FWMARK_HEX,
    TUN_DNS_TARGET,
    TUN_INTERFACE,
    clean_subprocess_env,
    ipv6_available,
    is_iptables_unavailable,
    run_iptables,
)

_PRIVILEGE_CACHE_TTL = 3600.0
# CAP_NET_ADMIN is capability bit 12 in Linux /proc/self/status CapEff bitmask.
_CAP_NET_ADMIN_BIT = 12

TUN_IPV6_CHAIN = "XRAY_TUN_IPV6_BLOCK"
TUN_DNS_CHAIN = "XRAY_TUN_DNS"

_IPV4 = "iptables"
_IPV6 = "ip6tables"
_MAX_JUMP_DELETES = 10


def _read_effective_cap_net_admin() -> Optional[bool]:
    """
    Inspect ``/proc/self/status`` for ``CapEff`` bit 12 (``CAP_NET_ADMIN``).

    Returns True/False on Linux when ``CapEff`` is readable, or None if
    ``/proc/self/status`` is unavailable (e.g. non-Linux test hosts).
    """
    try:
        with open("/proc/self/status", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("CapEff:"):
                    raw_hex = line.split(":", 1)[1].strip()
                    if raw_hex:
                        return bool(int(raw_hex, 16) & (1 << _CAP_NET_ADMIN_BIT))
    except (OSError, ValueError):
        return None
    return None


class TUNManager:
    """
    Manages TUN mode privileges, interface, IPv4 routing, IPv6 leak block,
    and OS-level private-DNS redirection.
    """

    TUN_INTERFACE = TUN_INTERFACE
    # Outranks both docked wired Ethernet (NetworkManager metric 100) and Wi-Fi (metric 600).
    ROUTE_METRIC = 50

    def __init__(self):
        """Initialize TUNManager."""
        self.tun_interface: Optional[str] = None
        self.has_privileges: bool = False
        self.last_check: Optional[float] = None
        self._route_added: bool = False

    async def _run_ip(
        self, *args: str, timeout: float = 5.0
    ) -> Tuple[int, bytes, bytes]:
        """Run ``ip <args>`` with a scrubbed env, bounded timeout, and zombie-free reaping."""
        proc = await asyncio.create_subprocess_exec(
            "ip",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=clean_subprocess_env(),
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
            return proc.returncode if proc.returncode is not None else -1, stdout, stderr
        except asyncio.TimeoutError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
            return -1, b"", b"ip command timed out"
        except asyncio.CancelledError:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            raise

    async def check_privileges(
        self, force: bool = False, monotonic=time.monotonic
    ) -> Dict[str, Any]:
        """
        Check if plugin has required privileges for TUN mode.

        Uses zero subprocesses: verifies ``/dev/net/tun`` exists and checks
        ``CAP_NET_ADMIN`` (bit 12) in ``/proc/self/status`` ``CapEff`` (falling
        back to ``os.geteuid() == 0`` only if ``/proc/self/status`` is
        unreadable). Results are cached for ``_PRIVILEGE_CACHE_TTL`` seconds
        unless ``force=True``.
        """
        try:
            now = monotonic()
            if (
                not force
                and self.last_check is not None
                and (now - self.last_check) < _PRIVILEGE_CACHE_TTL
            ):
                if self.has_privileges:
                    return {"hasPrivileges": True, "method": "cached"}
                return {
                    "hasPrivileges": False,
                    "method": "cached",
                    "error": "Insufficient privileges. TUN mode requires CAP_NET_ADMIN or root privileges.",
                    "errorCode": "PRIVILEGES_INSUFFICIENT",
                }

            if not os.path.exists("/dev/net/tun"):
                self.has_privileges = False
                self.last_check = now
                return {
                    "hasPrivileges": False,
                    "error": "TUN device /dev/net/tun not found.",
                    "errorCode": "PRIVILEGES_INSUFFICIENT",
                }

            has_cap = _read_effective_cap_net_admin()
            if has_cap is not None:
                self.has_privileges = has_cap
                self.last_check = now
                if has_cap:
                    return {"hasPrivileges": True, "method": "cap_net_admin"}
                return {
                    "hasPrivileges": False,
                    "error": "Insufficient privileges. TUN mode requires CAP_NET_ADMIN or root privileges.",
                    "errorCode": "PRIVILEGES_INSUFFICIENT",
                }

            # Fallback only when /proc/self/status is unavailable.
            is_root = os.geteuid() == 0
            self.has_privileges = is_root
            self.last_check = now
            if is_root:
                return {"hasPrivileges": True, "method": "root"}
            return {
                "hasPrivileges": False,
                "error": "Insufficient privileges. TUN mode requires CAP_NET_ADMIN or root privileges.",
                "errorCode": "PRIVILEGES_INSUFFICIENT",
            }
        except Exception as e:
            return {
                "hasPrivileges": False,
                "error": f"Failed to check privileges: {str(e)}",
                "errorCode": "PRIVILEGE_CHECK_ERROR",
            }

    async def _default_route_devices(self) -> List[str]:
        """
        The device of every IPv4 default route, in the order ``ip`` prints them
        (which is by ascending metric, i.e. most-preferred first).
        """
        devices: List[str] = []
        try:
            rc, out, _ = await self._run_ip("-4", "route", "show", "default")
            if rc != 0:
                return []
            for line in out.decode("utf-8", errors="ignore").strip().split("\n"):
                parts = line.split()
                for i, p in enumerate(parts):
                    if p == "dev" and i + 1 < len(parts):
                        dev = parts[i + 1]
                        if dev:
                            devices.append(dev)
                        break
        except Exception:
            return []
        return devices

    async def get_physical_interface(self) -> Optional[str]:
        """Get the default route's interface (e.g. wlan0) for sockopt.interface binding."""
        for dev in await self._default_route_devices():
            if dev != self.TUN_INTERFACE:
                return dev
        return None

    async def get_tunnel_bypass_interface(self) -> Optional[str]:
        """
        The physical interface to bind to in order to leave the tunnel, or None
        when there is nothing to bypass.

        ``setup_system_route`` installs ``default dev xray0 metric 50``, which
        outranks both wired Ethernet (metric 100) and Wi-Fi (metric 600). While
        that route is in place *every* socket the plugin itself opens is pulled
        into the tunnel — the core's own outbound escapes only because it binds
        to the physical interface and sets PROXY_FWMARK. Callers that must reach
        the network independently of the tunnel's health (when Kill Switch is
        not armed) bind to the device returned here.

        Returns None when no TUN default route is installed, so callers can skip
        an attempt that would merely duplicate the plain one.
        """
        devices = await self._default_route_devices()
        if self.TUN_INTERFACE not in devices:
            return None
        return next((dev for dev in devices if dev != self.TUN_INTERFACE), None)

    async def _remove_ipv6_block(self) -> None:
        """Remove XRAY_TUN_IPV6_BLOCK jumps and chain from ip6tables (idempotent)."""
        if not ipv6_available():
            return
        for _ in range(_MAX_JUMP_DELETES):
            rc, _ = await run_iptables(_IPV6, ["-D", "OUTPUT", "-j", TUN_IPV6_CHAIN])
            if rc != 0:
                break
        await run_iptables(_IPV6, ["-F", TUN_IPV6_CHAIN])
        await run_iptables(_IPV6, ["-X", TUN_IPV6_CHAIN])

    async def _setup_ipv6_block(self) -> Optional[str]:
        """
        Install fail-closed IPv6 rejection chain (XRAY_TUN_IPV6_BLOCK) in
        ip6tables filter/OUTPUT so global IPv6 traffic and IPv6 DNS fail over
        immediately to IPv4 over xray0 without leaking packets on the wire.

        Returns None on success or graceful skip (IPv6 disabled / ip6tables
        unavailable on legacy or nft backend), or an error string on failure.
        """
        if not ipv6_available():
            return None

        rc, err = await run_iptables(_IPV6, ["-S", "OUTPUT"])
        if rc != 0:
            if is_iptables_unavailable(rc, err):
                print(
                    "Xray Decky Plugin: ip6tables unavailable; skipping TUN IPv6 block"
                )
                return None
            return err or "ip6tables -S OUTPUT failed"

        await self._remove_ipv6_block()
        rc, err = await run_iptables(_IPV6, ["-N", TUN_IPV6_CHAIN])
        if rc != 0 and "already exists" not in err.lower():
            if is_iptables_unavailable(rc, err):
                return None
            return err or f"ip6tables -N {TUN_IPV6_CHAIN} failed"
        rc, err = await run_iptables(_IPV6, ["-F", TUN_IPV6_CHAIN])
        if rc != 0:
            if is_iptables_unavailable(rc, err):
                return None
            return err or "ip6tables -F failed"

        # Rules in exact order. Allowed rules use -j RETURN (never -j ACCEPT)
        # so packets still traverse XRAY_KILLSWITCH and any user OUTPUT rules.
        rule_specs: List[Tuple[List[str], bool]] = [
            (["-A", TUN_IPV6_CHAIN, "-o", "lo", "-j", "RETURN"], False),
            (
                ["-A", TUN_IPV6_CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"],
                False,
            ),
            (["-A", TUN_IPV6_CHAIN, "-p", "udp", "--dport", "53"], True),
            (["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "53"], True),
            (["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "853"], True),
            *[
                (["-A", TUN_IPV6_CHAIN, "-d", cidr, "-j", "RETURN"], False)
                for cidr in LAN_IPV6_CIDRS
            ],
            (["-A", TUN_IPV6_CHAIN], True),
        ]

        use_drop = False
        for base_rule, is_reject in rule_specs:
            if not is_reject:
                rc, err = await run_iptables(_IPV6, base_rule)
                if rc != 0:
                    await self._remove_ipv6_block()
                    if is_iptables_unavailable(rc, err):
                        return None
                    return err or "ip6tables rule failed"
                continue

            if not use_drop:
                rc, err = await run_iptables(
                    _IPV6,
                    [*base_rule, "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"],
                )
                if rc == 0:
                    continue
                # Minimal kernel without ip6t_REJECT: fall back to fail-closed DROP.
                use_drop = True

            rc, err = await run_iptables(_IPV6, [*base_rule, "-j", "DROP"])
            if rc != 0:
                await self._remove_ipv6_block()
                if is_iptables_unavailable(rc, err):
                    return None
                return err or "ip6tables DROP rule failed"

        rc, err = await run_iptables(
            _IPV6, ["-I", "OUTPUT", "1", "-j", TUN_IPV6_CHAIN]
        )
        if rc != 0:
            await self._remove_ipv6_block()
            if is_iptables_unavailable(rc, err):
                return None
            return err or "ip6tables OUTPUT hook failed"

        return None

    async def ensure_ipv6_block_first(self) -> None:
        """
        Keep XRAY_TUN_IPV6_BLOCK at ip6tables OUTPUT position 1 ahead of
        XRAY_KILLSWITCH so dual-stack apps still receive instant REJECT
        failover when Kill Switch is toggled ON live while connected.
        """
        if not ipv6_available():
            return
        rc, _ = await run_iptables(_IPV6, ["-L", TUN_IPV6_CHAIN, "-n"])
        if rc != 0:
            return
        for _ in range(_MAX_JUMP_DELETES):
            rc, _ = await run_iptables(_IPV6, ["-D", "OUTPUT", "-j", TUN_IPV6_CHAIN])
            if rc != 0:
                break
        await run_iptables(_IPV6, ["-I", "OUTPUT", "1", "-j", TUN_IPV6_CHAIN])

    async def _remove_dns_redirect(self) -> None:
        """Remove XRAY_TUN_DNS jumps and chain from iptables nat/OUTPUT (idempotent)."""
        for _ in range(_MAX_JUMP_DELETES):
            rc, _ = await run_iptables(
                _IPV4, ["-t", "nat", "-D", "OUTPUT", "-j", TUN_DNS_CHAIN]
            )
            if rc != 0:
                break
        await run_iptables(_IPV4, ["-t", "nat", "-F", TUN_DNS_CHAIN])
        await run_iptables(_IPV4, ["-t", "nat", "-X", TUN_DNS_CHAIN])

    async def _setup_dns_redirect(self) -> None:
        """
        Install XRAY_TUN_DNS in iptables nat/OUTPUT to DNAT private/CGNAT
        port-53 DNS queries to TUN_DNS_TARGET:53, preventing same-subnet
        home-router DNS from bypassing default dev xray0 via /24 LPM.

        Gracefully skips if iptable_nat is unavailable (in-core DNS hijack and
        XRAY_KILLSWITCH port-53 DROP provide defense-in-depth).
        """
        rc, err = await run_iptables(_IPV4, ["-t", "nat", "-S", "OUTPUT"])
        if rc != 0:
            if is_iptables_unavailable(rc, err):
                print(
                    "Xray Decky Plugin: iptables nat table unavailable; "
                    "skipping OS-level TUN DNS redirect"
                )
            else:
                print(
                    f"Xray Decky Plugin: TUN DNS redirect probe warning: {err.strip()}"
                )
            return

        await self._remove_dns_redirect()
        rc, err = await run_iptables(_IPV4, ["-t", "nat", "-N", TUN_DNS_CHAIN])
        if rc != 0 and "already exists" not in err.lower():
            if not is_iptables_unavailable(rc, err):
                print(f"Xray Decky Plugin: TUN DNS redirect setup warning: {err.strip()}")
            return
        rc, err = await run_iptables(_IPV4, ["-t", "nat", "-F", TUN_DNS_CHAIN])
        if rc != 0:
            await self._remove_dns_redirect()
            if not is_iptables_unavailable(rc, err):
                print(f"Xray Decky Plugin: TUN DNS redirect setup warning: {err.strip()}")
            return

        rules: List[List[str]] = [
            ["-t", "nat", "-A", TUN_DNS_CHAIN, "-o", "lo", "-j", "RETURN"],
            [
                "-t",
                "nat",
                "-A",
                TUN_DNS_CHAIN,
                "-m",
                "mark",
                "--mark",
                PROXY_FWMARK_HEX,
                "-j",
                "RETURN",
            ],
        ]
        dest = f"{TUN_DNS_TARGET}:53"
        for cidr in PRIVATE_DNS_IPV4_CIDRS:
            rules.append(
                [
                    "-t",
                    "nat",
                    "-A",
                    TUN_DNS_CHAIN,
                    "-d",
                    cidr,
                    "-p",
                    "udp",
                    "--dport",
                    "53",
                    "-j",
                    "DNAT",
                    "--to-destination",
                    dest,
                ]
            )
            rules.append(
                [
                    "-t",
                    "nat",
                    "-A",
                    TUN_DNS_CHAIN,
                    "-d",
                    cidr,
                    "-p",
                    "tcp",
                    "--dport",
                    "53",
                    "-j",
                    "DNAT",
                    "--to-destination",
                    dest,
                ]
            )

        for rule in rules:
            rc, err = await run_iptables(_IPV4, rule)
            if rc != 0:
                await self._remove_dns_redirect()
                if not is_iptables_unavailable(rc, err):
                    print(
                        f"Xray Decky Plugin: TUN DNS redirect rule warning: {err.strip()}"
                    )
                return

        rc, err = await run_iptables(
            _IPV4, ["-t", "nat", "-I", "OUTPUT", "1", "-j", TUN_DNS_CHAIN]
        )
        if rc != 0:
            await self._remove_dns_redirect()
            if not is_iptables_unavailable(rc, err):
                print(f"Xray Decky Plugin: TUN DNS hook warning: {err.strip()}")

    async def setup_system_route(self) -> Dict[str, Any]:
        """
        Add default route via xray0 (metric 50), install fail-closed IPv6
        rejection (XRAY_TUN_IPV6_BLOCK), and install OS private-DNS DNAT
        (XRAY_TUN_DNS).

        Uses ``ip route add`` (never ``replace``) so a docked Steam Deck's
        wired Ethernet default route at metric 100 is never overwritten.
        """
        try:
            dev = self.TUN_INTERFACE
            sysfs_path = f"/sys/class/net/{dev}"
            for _ in range(20):
                if os.path.exists(sysfs_path):
                    break
                await asyncio.sleep(0.25)
            else:
                return {"success": False, "error": f"Interface {dev} did not appear"}

            rc, _, stderr = await self._run_ip(
                "route",
                "add",
                "default",
                "dev",
                dev,
                "metric",
                str(self.ROUTE_METRIC),
            )
            if rc != 0:
                err = stderr.decode("utf-8", errors="ignore").strip()
                if "file exists" in err.lower():
                    rc_show, out_show, _ = await self._run_ip(
                        "route", "show", "default", "dev", dev
                    )
                    if rc_show != 0 or not out_show.strip():
                        return {"success": False, "error": err or "ip route add failed"}
                else:
                    return {"success": False, "error": err or "ip route add failed"}

            v6_err = await self._setup_ipv6_block()
            if v6_err is not None:
                await self.remove_system_route()
                return {
                    "success": False,
                    "error": f"TUN IPv6 block setup failed: {v6_err}",
                }

            await self._setup_dns_redirect()
            self._route_added = True
            return {"success": True}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def ensure_system_route(self) -> Dict[str, Any]:
        """
        Verify and repair the TUN default route plus XRAY_TUN_IPV6_BLOCK /
        XRAY_TUN_DNS after suspend/resume cycles or Wi-Fi roaming.

        Returns:
            {"success": bool, "restored": bool, "error": str | None}
        """
        try:
            rc, out, _ = await self._run_ip(
                "route", "show", "default", "dev", self.TUN_INTERFACE
            )
            if rc == 0 and out.strip():
                restored = False
                if ipv6_available():
                    rc_v6, err_v6 = await run_iptables(
                        _IPV6, ["-C", "OUTPUT", "-j", TUN_IPV6_CHAIN]
                    )
                    if rc_v6 != 0 and not is_iptables_unavailable(rc_v6, err_v6):
                        v6_err = await self._setup_ipv6_block()
                        if v6_err is not None:
                            return {
                                "success": False,
                                "restored": False,
                                "error": f"TUN IPv6 block repair failed: {v6_err}",
                            }
                        restored = True
                rc_dns, err_dns = await run_iptables(
                    _IPV4, ["-t", "nat", "-C", "OUTPUT", "-j", TUN_DNS_CHAIN]
                )
                if rc_dns != 0 and not is_iptables_unavailable(rc_dns, err_dns):
                    await self._setup_dns_redirect()
                    restored = True
                return {"success": True, "restored": restored}

            result = await self.setup_system_route()
            return {
                "success": result.get("success", False),
                "restored": result.get("success", False),
                "error": result.get("error"),
            }
        except Exception as e:
            return {"success": False, "restored": False, "error": str(e)}

    async def remove_system_route(self) -> Dict[str, Any]:
        """
        Unconditionally remove XRAY_TUN_IPV6_BLOCK, XRAY_TUN_DNS, default route
        via xray0, and legacy fwmark rules (even after plugin reload or crash).
        """
        try:
            await self._remove_ipv6_block()
            await self._remove_dns_redirect()
            for args in (
                ("rule", "del", "fwmark", "0x206", "table", "100"),
                ("route", "del", "default", "table", "100"),
                ("route", "del", "default", "dev", self.TUN_INTERFACE),
            ):
                await self._run_ip(*args)
            self._route_added = False
            return {"success": True}
        except Exception as e:
            self._route_added = False
            return {"success": False, "error": str(e)}

    async def create_tun_interface(
        self, interface_name: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        Track TUN interface (proxy core creates it via config).

        Args:
            interface_name: Name for TUN interface (default: xray0)

        Returns:
            Dictionary with creation result
        """
        try:
            name = interface_name or self.TUN_INTERFACE
            self.tun_interface = name
            return {"success": True, "interface": name}
        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to create TUN interface: {str(e)}",
            }

    async def cleanup_tun_interface(self) -> Dict[str, Any]:
        """
        Cleanup TUN interface (proxy core handles this, but we track state).

        Returns:
            Dictionary with cleanup result
        """
        try:
            self.tun_interface = None
            return {"success": True}
        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to cleanup TUN interface: {str(e)}",
            }

    def get_status(self) -> Dict[str, Any]:
        """
        Get current TUN manager status.

        Returns:
            Dictionary with status information
        """
        return {
            "hasPrivileges": self.has_privileges,
            "tunInterface": self.tun_interface,
        }
