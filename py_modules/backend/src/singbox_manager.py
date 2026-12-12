"""
sing-box configuration generator (second core for Hysteria2 / TUIC).

Turns a parsed profile (config_parser, ``core == "sing-box"``) into a
sing-box JSON config. Kept parallel to xray_manager: the same localhost
SOCKS/HTTP inbound ports (10808/10809) and TUN interface (xray0) so the
existing system-proxy, kill-switch and routing paths are reused whichever
core is active.

Process lifecycle mirrors XrayManager so main.py can drive either core
through the same start/stop/is_running surface.
"""

import asyncio
import os
from typing import Any, Dict, List, Optional

from .core_process import (
    PipeDrainer,
    remove_config_file,
    write_private_config,
)
from .net_env import (
    PROXY_FWMARK,
    TUN_DNS_TARGET,
    TUN_INTERFACE,
    is_ip_literal,
    system_bootstrap_dns,
)

SOCKS_PORT = 10808
HTTP_PORT = 10809


def _tls_block(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Build the sing-box tls object from a profile's tlsConfig."""
    tls_config = profile.get("tlsConfig") or {}
    tls: Dict[str, Any] = {"enabled": True}
    server_name = tls_config.get("serverName") or profile.get("address")
    if server_name:
        tls["server_name"] = server_name
    if tls_config.get("alpn"):
        tls["alpn"] = tls_config["alpn"]
    if tls_config.get("allowInsecure"):
        tls["insecure"] = True
    return tls


def _proxy_outbound(profile: Dict[str, Any]) -> Dict[str, Any]:
    """Build the sing-box proxy outbound for a hysteria2/tuic profile."""
    protocol = profile.get("protocol")
    address = profile.get("address")
    port = profile.get("port")

    if protocol == "hysteria2":
        outbound: Dict[str, Any] = {
            "type": "hysteria2",
            "tag": "proxy",
            "server": address,
            "server_port": port,
            "password": profile.get("password", ""),
            "tls": _tls_block(profile),
        }
        if profile.get("obfs"):
            outbound["obfs"] = {
                "type": profile["obfs"],
                "password": profile.get("obfsPassword", ""),
            }
        return outbound

    if protocol == "tuic":
        outbound = {
            "type": "tuic",
            "tag": "proxy",
            "server": address,
            "server_port": port,
            "uuid": profile.get("uuid", ""),
            "password": profile.get("password", ""),
            "tls": _tls_block(profile),
        }
        if profile.get("congestionControl"):
            outbound["congestion_control"] = profile["congestionControl"]
        if profile.get("udpRelayMode"):
            outbound["udp_relay_mode"] = profile["udpRelayMode"]
        return outbound

    raise ValueError(f"Unsupported sing-box protocol: {protocol}")


def build_singbox_config(
    profile: Dict[str, Any],
    tun_mode: bool = False,
    outbound_interface: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Build a sing-box JSON configuration for a hysteria2/tuic profile.

    Args:
        profile: Parsed profile with ``core == "sing-box"``.
        tun_mode: Whether to add the TUN inbound (system-wide routing).
        outbound_interface: Physical interface to bind proxy & direct outbounds
            to in TUN mode, so traffic bypasses the tunnel (avoids loops).

    Returns:
        sing-box configuration dictionary.
    """
    proxy = _proxy_outbound(profile)
    proxy["routing_mark"] = PROXY_FWMARK
    if tun_mode and outbound_interface:
        proxy["bind_interface"] = outbound_interface

    direct: Dict[str, Any] = {"type": "direct", "tag": "direct"}
    if tun_mode and outbound_interface:
        direct["bind_interface"] = outbound_interface

    inbounds: List[Dict[str, Any]] = [
        {
            "type": "socks",
            "tag": "socks-in",
            "listen": "127.0.0.1",
            "listen_port": SOCKS_PORT,
        },
        {
            "type": "http",
            "tag": "http-in",
            "listen": "127.0.0.1",
            "listen_port": HTTP_PORT,
        },
    ]
    if tun_mode:
        inbounds.append(
            {
                "type": "tun",
                "tag": "tun-in",
                "interface_name": TUN_INTERFACE,
                # Unlike xray, sing-box has no implicit TUN address; without
                # one the interface can't come up and tun_manager's
                # `ip route add default dev xray0` fails.
                "address": ["172.19.0.1/30"],
                "stack": "system",
                # System routing is set up externally (tun_manager), matching
                # the xray path — don't let sing-box manage routes itself.
                "auto_route": False,
            }
        )

    route_rules: List[Dict[str, Any]] = []
    if tun_mode:
        route_rules.extend(
            [
                {
                    "inbound": ["tun-in"],
                    "port": 53,
                    "ip_is_private": True,
                    "action": "hijack-dns",
                },
                {
                    "inbound": ["tun-in"],
                    "port": 53,
                    "outbound": "proxy",
                },
            ]
        )
    route_rules.append({"ip_is_private": True, "outbound": "direct"})

    route: Dict[str, Any] = {
        "rules": route_rules,
        "final": "proxy",
    }

    config: Dict[str, Any] = {
        "log": {"level": "warn"},
        "inbounds": inbounds,
        "outbounds": [proxy, direct],
        "route": route,
    }

    address = profile.get("address")
    needs_dns = bool(tun_mode or not is_ip_literal(address))
    if needs_dns:
        bootstrap_ip = system_bootstrap_dns()[0]
        dns_direct: Dict[str, Any] = {
            "type": "udp",
            "tag": "dns-direct",
            "server": bootstrap_ip,
            "routing_mark": PROXY_FWMARK,
        }
        if tun_mode and outbound_interface:
            dns_direct["bind_interface"] = outbound_interface
        dns_servers: List[Dict[str, Any]] = [dns_direct]
        if tun_mode:
            dns_servers.append(
                {
                    "type": "udp",
                    "tag": "dns-remote",
                    "server": TUN_DNS_TARGET,
                    "detour": "proxy",
                }
            )
        config["dns"] = {
            "servers": dns_servers,
            "final": "dns-remote" if tun_mode else "dns-direct",
        }
        route["default_domain_resolver"] = "dns-direct"

    return config


class SingBoxManager:
    """
    Generates sing-box configs and manages the sing-box subprocess.

    Parallel to XrayManager: the same generate_config/start/stop/is_running
    surface, so the connect path in main.py can drive whichever core the
    active profile needs. The process is spawned with an argv vector via
    create_subprocess_exec — no shell is ever involved.
    """

    def __init__(self, binary_path: str = "backend/out/sing-box") -> None:
        self.binary_path = binary_path
        self.config_file: Optional[str] = None
        self.process: Optional[asyncio.subprocess.Process] = None
        self.process_id: Optional[int] = None
        self._stdout_drainer: Optional[PipeDrainer] = None
        self._stderr_drainer: Optional[PipeDrainer] = None

    def generate_config(
        self,
        profile: Dict[str, Any],
        tun_mode: bool = False,
        outbound_interface: Optional[str] = None,
    ) -> str:
        """Write a sing-box config to a private 0o600 file and return its path."""
        if self.config_file and not self.is_running():
            remove_config_file(self.config_file)
            self.config_file = None
        config = build_singbox_config(profile, tun_mode, outbound_interface)
        config_file = write_private_config("singbox", config)
        self.config_file = config_file
        return config_file

    async def _cleanup_drainers(self) -> None:
        drainers = [
            d for d in (self._stdout_drainer, self._stderr_drainer) if d is not None
        ]
        self._stdout_drainer = None
        self._stderr_drainer = None
        if drainers:
            await asyncio.gather(
                *(d.cancel() for d in drainers), return_exceptions=True
            )

    async def _cleanup_failed_start(self, config_file: Optional[str]) -> None:
        await self._cleanup_drainers()
        remove_config_file(config_file)
        if self.config_file and self.config_file != config_file:
            remove_config_file(self.config_file)
        self.process = None
        self.process_id = None
        self.config_file = None

    async def start(self, config_file: str) -> Dict[str, Any]:
        """
        Start the sing-box process with the given config file.

        Returns:
            {"success": bool, "processId": int} or {"success": False,
            "error": str, "errorCode": str} — same shape as XrayManager.start.
        """
        try:
            if not os.path.exists(self.binary_path):
                await self._cleanup_failed_start(config_file)
                return {
                    "success": False,
                    "error": f"sing-box binary not found at {self.binary_path}",
                    "errorCode": "BINARY_NOT_FOUND",
                }
            if not os.access(self.binary_path, os.X_OK):
                await self._cleanup_failed_start(config_file)
                return {
                    "success": False,
                    "error": f"sing-box binary is not executable: {self.binary_path}",
                    "errorCode": "BINARY_NOT_EXECUTABLE",
                }

            self.process = await asyncio.create_subprocess_exec(
                self.binary_path,
                "run",
                "-c",
                config_file,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            self.process_id = self.process.pid
            self.config_file = config_file
            self._stdout_drainer = PipeDrainer(self.process.stdout)
            self._stderr_drainer = PipeDrainer(self.process.stderr)

            # Fail fast on immediate crash while giving a healthy process 0.5 s.
            try:
                await asyncio.wait_for(self.process.wait(), timeout=0.5)
            except asyncio.TimeoutError:
                pass

            if self.process.returncode is not None:
                await asyncio.gather(
                    self._stdout_drainer.finish(timeout=1.0),
                    self._stderr_drainer.finish(timeout=1.0),
                    return_exceptions=True,
                )
                stderr_text = self._stderr_drainer.text()
                stdout_text = self._stdout_drainer.text()
                error_msg = stderr_text or stdout_text or "Unknown error"
                await self._cleanup_failed_start(config_file)
                return {
                    "success": False,
                    "error": f"sing-box process failed to start: {error_msg}",
                    "errorCode": "PROCESS_START_FAILED",
                }

            return {"success": True, "processId": self.process_id}
        except asyncio.CancelledError:
            proc = self.process
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception:
                    pass
            await self._cleanup_failed_start(config_file)
            raise
        except Exception as e:
            await self._cleanup_failed_start(config_file)
            return {
                "success": False,
                "error": f"Failed to start sing-box: {str(e)}",
                "errorCode": "PROCESS_START_ERROR",
            }

    async def stop(self) -> Dict[str, Any]:
        """Stop the sing-box process, cancel pipe drainers, and remove config."""
        try:
            if self.process is None:
                await self._cleanup_drainers()
                remove_config_file(self.config_file)
                self.config_file = None
                self.process_id = None
                return {"success": True, "message": "No process running"}

            # It may already have exited (e.g. crash handled by the
            # supervisor) — that's not an error.
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass

            try:
                await asyncio.wait_for(self.process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
                await self.process.wait()

            await self._cleanup_drainers()
            remove_config_file(self.config_file)

            self.process = None
            self.process_id = None
            self.config_file = None
            return {"success": True}
        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to stop sing-box: {str(e)}",
                "errorCode": "PROCESS_STOP_ERROR",
            }

    def is_running(self) -> bool:
        """True while the sing-box process is alive."""
        if self.process is None:
            return False
        return self.process.returncode is None

    def get_process_id(self) -> Optional[int]:
        """PID of the running sing-box process, or None."""
        return self.process_id
