"""
TUN Manager - Manages TUN mode privileges and interface

Handles zero-subprocess privilege checking (Linux CAP_NET_ADMIN via
/proc/self/status) and TUN interface/route management for system-wide routing.
"""

import asyncio
import os
import time
from typing import Any, Dict, List, Optional, Tuple

_PRIVILEGE_CACHE_TTL = 3600.0
# CAP_NET_ADMIN is capability bit 12 in Linux /proc/self/status CapEff bitmask.
_CAP_NET_ADMIN_BIT = 12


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
    Manages TUN mode privileges and interface.

    Responsibilities:
    - Check if plugin has required privileges (CAP_NET_ADMIN) without spawning subprocesses
    - Manage TUN interface and default-route lifecycle safely
    """

    TUN_INTERFACE = "xray0"
    ROUTE_METRIC = 100

    def __init__(self):
        """Initialize TUNManager."""
        self.tun_interface: Optional[str] = None
        self.has_privileges: bool = False
        self.last_check: Optional[float] = None
        self._route_added: bool = False

    async def _run_ip(
        self, *args: str, timeout: float = 5.0
    ) -> Tuple[int, bytes, bytes]:
        """Run ``ip <args>`` with a bounded timeout and zombie-free reaping."""
        proc = await asyncio.create_subprocess_exec(
            "ip",
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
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

        ``setup_system_route`` installs ``default dev xray0 metric 100``, which
        outranks the physical default (DHCP gives it metric 600). While that
        route is in place *every* socket the plugin itself opens is pulled into
        the tunnel — xray's own outbound escapes only because it sets
        sockopt.interface. Callers that must reach the network independently of
        the tunnel's health (fetching a subscription, for one) bind to the
        device returned here; ``curl --interface`` and SO_BINDTODEVICE override
        the routing table's choice of device.

        Returns None when no TUN default route is installed, so callers can skip
        an attempt that would merely duplicate the plain one.
        """
        devices = await self._default_route_devices()
        if self.TUN_INTERFACE not in devices:
            return None
        return next((dev for dev in devices if dev != self.TUN_INTERFACE), None)

    async def setup_system_route(self) -> Dict[str, Any]:
        """
        Add default route via xray0. Xray's proxy outbound must use sockopt.interface
        to bind to the physical interface (wlan0) - that bypasses routing and avoids loop.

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
            if rc == 0:
                self._route_added = True
                return {"success": True}

            err = stderr.decode("utf-8", errors="ignore").strip()
            if "file exists" in err.lower():
                # Distinguish our own pre-existing xray0 route (idempotent OK)
                # from another interface's metric-100 route (e.g. docked eth0).
                rc_show, out_show, _ = await self._run_ip(
                    "route", "show", "default", "dev", dev
                )
                if rc_show == 0 and out_show.strip():
                    self._route_added = True
                    return {"success": True}
            return {"success": False, "error": err or "ip route add failed"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def ensure_system_route(self) -> Dict[str, Any]:
        """
        Re-add the default route via the TUN interface if it disappeared —
        suspend/resume cycles and Wi-Fi roaming can drop it while xray-core
        (and the interface it owns) keep running.

        Returns:
            {"success": bool, "restored": bool, "error": str | None}
        """
        try:
            rc, out, _ = await self._run_ip(
                "route", "show", "default", "dev", self.TUN_INTERFACE
            )
            if rc == 0 and out.strip():
                return {"success": True, "restored": False}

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
        Remove default route via xray0 unconditionally (even after plugin
        reload when ``_route_added`` is False) and clean up legacy fwmark rules.
        """
        try:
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
        Track TUN interface (xray-core creates it via config).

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
        Cleanup TUN interface (xray-core handles this, but we track state).

        Returns:
            Dictionary with cleanup result
        """
        try:
            # xray-core will cleanup TUN interface when stopped
            # We just clear our tracking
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
