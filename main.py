"""
Xray Decky Plugin - Backend Entry Point

This module provides the Plugin class that serves as the backend entry point
for the Decky Loader plugin. All backend methods are defined here.
"""

import asyncio
import os
import sys
import ssl
import socket
import subprocess
import time
from pathlib import Path
from typing import Dict, Any, Optional


def _get_lan_ip() -> str:
    """
    Determine the host's LAN IP (not 127.0.0.1) so the import page URL is reachable
    from other devices on the same network. Tries: (1) outgoing socket to 8.8.8.8,
    (2) hostname -I, (3) ip route get 8.8.8.8. Falls back to 127.0.0.1 only if all fail.
    """
    # 1) Outgoing UDP socket: usually gives the interface IP used for default route
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip != "127.0.0.1":
                return ip
    except Exception:
        pass
    # 2) Linux: hostname -I returns space-separated IPs; first is typically primary
    try:
        out = subprocess.check_output(
            ["hostname", "-I"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        for part in out.strip().split():
            part = part.strip()
            if part and not part.startswith("127."):
                return part
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        FileNotFoundError,
    ):
        pass
    # 3) ip route get 8.8.8.8 → parse "src" address
    try:
        out = subprocess.check_output(
            ["ip", "-4", "route", "get", "8.8.8.8"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=2,
        )
        for line in out.splitlines():
            if "src" in line:
                parts = line.split()
                for i, p in enumerate(parts):
                    if p == "src" and i + 1 < len(parts):
                        ip = parts[i + 1].strip()
                        if ip and ip != "127.0.0.1":
                            return ip
                        break
    except (
        subprocess.CalledProcessError,
        subprocess.TimeoutExpired,
        FileNotFoundError,
    ):
        pass
    return "127.0.0.1"


# Backend modules live in py_modules/ (the only extra-code directory the
# official Decky CLI ships in store builds). Decky Loader adds py_modules
# to sys.path at runtime; insert it explicitly too so dev runs and tests
# resolve `backend.src.*` the same way. The loop below deliberately leaves
# py_modules ahead of the plugin root in sys.path (each insert(0, ...) pushes
# the previous entry back), so a stale old-layout backend/ package left over
# from a manual upgrade-over-old-install can never shadow the shipped code —
# do not reorder this.
PLUGIN_DIR = Path(__file__).resolve().parent
for _path in (PLUGIN_DIR, PLUGIN_DIR / "py_modules"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from settings import SettingsManager
from backend.src.config_parser import validate_share_link, core_for_protocol
from backend.src.importer import (
    ensure_hwid_settings,
    import_link,
    refresh_subscription as refresh_subscription_flow,
    regenerate_hwid as regenerate_subscription_hwid,
    set_hwid_enabled,
)
from backend.src.error_codes import (
    ErrorCode,
    create_error_response,
    create_success_response,
)
from backend.src.xray_manager import XrayManager
from backend.src.singbox_manager import SingBoxManager
from backend.src.connection_manager import get_connection_state, ConnectionStatus
from backend.src.tun_manager import TUNManager
from backend.src.kill_switch import KillSwitch
from backend.src.system_proxy import SystemProxyManager
from backend.src.import_server import create_import_app
from backend.src.admin_api import (
    RateLimiter,
    admin_bind_host,
    ensure_admin_token,
    ensure_import_token,
    lan_access_enabled,
    register_admin_routes,
    rotate_import_token,
    save_lan_access,
)
from backend.src.core_process import purge_stale_configs
from backend.src.supervisor import XraySupervisor
from backend.src.profile_store import ProfileStore
from backend.src.latency import test_profiles
from backend.src.stats import TrafficStats
from backend.src.cert_utils import ensure_cert_key
from backend.src import singbox_downloader, xray_downloader
from aiohttp import web

# Initialize SettingsManager
settings_dir = os.environ.get("DECKY_PLUGIN_SETTINGS_DIR", "")
if not settings_dir:
    raise RuntimeError("DECKY_PLUGIN_SETTINGS_DIR environment variable not set")

settings = SettingsManager(name="settings", settings_directory=settings_dir)
profile_store = ProfileStore(settings)
settings.read()


def _persistent_xray_dir(plugin_dir: Path) -> Path:
    """
    Writable directory that survives reboots / SteamOS system updates, used to
    (re)download xray-core when the plugin's bundled bin/ is wiped. Prefers
    DECKY_PLUGIN_RUNTIME_DIR (persistent data dir, where TLS certs also live);
    falls back to the plugin's own bin/ when not running under Decky.
    """
    runtime_dir = os.environ.get("DECKY_PLUGIN_RUNTIME_DIR", "")
    if runtime_dir:
        return Path(runtime_dir) / "bin"
    return plugin_dir / "bin"


# Resolve xray-core path: deployed uses bin/, and a persistent runtime dir is
# used as a self-healing download location because SteamOS may wipe the
# plugin's bin/ on reboot (immutable FS / atomic updates).
def _resolve_xray_path(plugin_dir: Path) -> str:
    candidates = [
        plugin_dir / "bin" / xray_downloader.BINARY_NAME,
        _persistent_xray_dir(plugin_dir) / xray_downloader.BINARY_NAME,
    ]
    pinned = xray_downloader.pinned_version()
    if pinned:
        for candidate in candidates:
            if (
                xray_downloader.binary_present(candidate)
                and xray_downloader.geo_files_present(candidate.parent)
                and xray_downloader.installed_version(candidate) == pinned
            ):
                return str(candidate)
    # Fallback: prefer an existing executable binary with geo files, else any
    # existing executable binary so offline users keep a valid path.
    for candidate in candidates:
        if xray_downloader.binary_present(
            candidate
        ) and xray_downloader.geo_files_present(candidate.parent):
            return str(candidate)
    for candidate in candidates:
        if xray_downloader.binary_present(candidate):
            return str(candidate)
    # Nothing present yet: point at the persistent location where xray-core will
    # be downloaded on startup (see Plugin._ensure_xray_binary).
    return str(_persistent_xray_dir(plugin_dir) / xray_downloader.BINARY_NAME)


def _resolve_singbox_path(plugin_dir: Path) -> str:
    """
    Like _resolve_xray_path, for the sing-box core (hysteria2/tuic). Not
    bundled: downloaded into the persistent runtime dir on first use.
    """
    candidates = [
        plugin_dir / "bin" / singbox_downloader.BINARY_NAME,
        _persistent_xray_dir(plugin_dir) / singbox_downloader.BINARY_NAME,
    ]
    pinned = singbox_downloader.pinned_version()
    if pinned:
        for candidate in candidates:
            if (
                singbox_downloader.binary_present(candidate)
                and singbox_downloader.installed_version(candidate) == pinned
            ):
                return str(candidate)
    for candidate in candidates:
        if singbox_downloader.is_compatible_singbox(candidate):
            return str(candidate)
    for candidate in candidates:
        if singbox_downloader.binary_present(candidate):
            return str(candidate)
    return str(_persistent_xray_dir(plugin_dir) / singbox_downloader.BINARY_NAME)


def _xray_is_up_to_date(binary_path: Path) -> bool:
    """True if xray-core + geo files exist at binary_path and match the pinned version."""
    pinned = xray_downloader.pinned_version()
    return (
        pinned is not None
        and xray_downloader.binary_present(binary_path)
        and xray_downloader.geo_files_present(binary_path.parent)
        and xray_downloader.installed_version(binary_path) == pinned
    )


def _xray_offline_fallback_available(binary_path: Path) -> bool:
    """True when an existing executable xray-core + geo files can be used offline."""
    return xray_downloader.binary_present(
        binary_path
    ) and xray_downloader.geo_files_present(binary_path.parent)


def _singbox_failure_message(
    ensure_result: Dict[str, Any], protocol: str, binary_path: Path
) -> Optional[str]:
    """
    Evaluate a failed sing-box ensure/upgrade attempt.

    Returns None when a compatible (>= 1.12) local binary can be used offline
    with a warning; otherwise returns an actionable error message refusing
    missing or pre-1.12 legacy binaries.
    """
    if singbox_downloader.is_compatible_singbox(binary_path):
        print(
            "Xray Decky Plugin: sing-box upgrade failed "
            f"({ensure_result.get('error', 'unknown error')}); "
            f"continuing with existing compatible binary at {binary_path}"
        )
        return None
    if singbox_downloader.binary_present(binary_path):
        return (
            "sing-box update required (connect to internet or unblock kill "
            "switch and try again)"
        )
    return (
        f"{protocol} needs the sing-box core, which could not be downloaded: "
        f"{ensure_result.get('error', 'unknown error')}. "
        "Check the network connection and try again."
    )


# Initialize XrayManager, TUNManager, KillSwitch, and SystemProxyManager
xray_manager = XrayManager(xray_binary_path=_resolve_xray_path(PLUGIN_DIR))
singbox_manager = SingBoxManager(binary_path=_resolve_singbox_path(PLUGIN_DIR))
# The core manager owning the current/last connection. Connect rebinds it to
# whichever core the active profile needs; every stop/status/resume path must
# drive this manager, never xray_manager directly.
active_core_manager = xray_manager
tun_manager = TUNManager()
kill_switch = KillSwitch()
system_proxy_manager = SystemProxyManager()
traffic_stats = TrafficStats()


def _core_name(manager) -> str:
    """Human-readable name of a core manager, for logs and error messages."""
    return "sing-box" if isinstance(manager, SingBoxManager) else "xray-core"


class Plugin:
    """
    Main plugin class for Xray Decky Plugin.

    All backend methods that can be called from the frontend are defined here.
    Methods are async and return dictionaries with success/error information.
    """

    def _get_lock(self, attr: str) -> asyncio.Lock:
        """Lazily allocate an asyncio.Lock bound to the current event loop."""
        loop = asyncio.get_running_loop()
        cached = getattr(self, attr, None)
        if cached is not None and cached[0] is loop:
            return cached[1]
        lock = asyncio.Lock()
        setattr(self, attr, (loop, lock))
        return lock

    def _get_connection_lock(self) -> asyncio.Lock:
        return self._get_lock("_connection_lock_entry")

    def _get_binary_lock(self) -> asyncio.Lock:
        return self._get_lock("_binary_lock_entry")

    def _get_lan_lock(self) -> asyncio.Lock:
        return self._get_lock("_lan_lock_entry")

    async def _cancel_task_attr(self, attr: str) -> None:
        task = getattr(self, attr, None)
        setattr(self, attr, None)
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
            except Exception:
                pass

    async def _main(self):
        """
        Long-running code that executes for the plugin's lifetime.
        Called when the plugin is loaded.
        """
        print("Xray Decky Plugin: Backend initialized")
        self._supervisor: Optional[XraySupervisor] = None
        self._connect_in_progress: bool = False
        self._pending_binary_task: Optional[asyncio.Task] = None
        self._xray_ensure_task: Optional[asyncio.Task] = None
        self._connect_generation: int = 0

        # Remove leftover generated core configs from any prior crash/SIGKILL.
        purge_stale_configs()

        # Unconditionally clean stale TUN routes / XRAY_TUN_DNS / XRAY_TUN_IPV6_BLOCK
        # left behind by a prior SIGKILL (safe at boot: no proxy core is running).
        try:
            await tun_manager.remove_system_route()
        except Exception as e:
            print(f"Xray Decky Plugin: startup TUN route cleanup warning: {e}")

        # Load and unconditionally reconcile persisted connection state against
        # the live kernel XRAY_KILLSWITCH chain (covers SIGKILL while proactively armed).
        from backend.src.connection_manager import load_connection_state_from_settings

        load_connection_state_from_settings(settings)
        connection_state = get_connection_state()
        kill_switch_pref = settings.getSetting("killSwitch", {})
        if await kill_switch.is_chain_hooked():
            connection_state.set_blocked()
            kill_switch.is_active = True
            changed = False
            if not kill_switch_pref.get("isActive", False):
                kill_switch_pref["isActive"] = True
                kill_switch_pref.setdefault("activatedAt", int(time.time()))
                settings.setSetting("killSwitch", kill_switch_pref)
                changed = True
            persisted = settings.getSetting("connectionState", {})
            if not isinstance(persisted, dict) or persisted.get("status") != "blocked":
                settings.setSetting("connectionState", {"status": "blocked"})
                changed = True
            if changed:
                settings.commit()
        else:
            kill_switch.is_active = False
            changed = False
            if connection_state.status == ConnectionStatus.BLOCKED:
                connection_state.set_disconnected()
                settings.setSetting("connectionState", {"status": "disconnected"})
                changed = True
            if kill_switch_pref.get("isActive", False):
                kill_switch_pref["isActive"] = False
                settings.setSetting("killSwitch", kill_switch_pref)
                changed = True
            if changed:
                settings.commit()

        # Start import HTTPS server immediately without waiting on any network
        # download of xray-core so Decky boot never stalls on offline/slow Wi-Fi.
        await self._start_import_server()

        # Self-heal xray-core in the background; toggle_connection(True) awaits
        # this task (outside _connection_lock) if it is still running.
        self._xray_ensure_task = asyncio.create_task(self._ensure_xray_binary())

        # Background subscription auto-refresh. Off unless the user set an
        # interval, so this is a no-op for everyone else. It only re-fetches
        # the stored subscription URL (preserving the active server) — it never
        # touches or reconnects the live xray process.
        self._refresh_task = asyncio.create_task(self._subscription_refresh_loop())

    async def _start_import_server(self) -> None:
        """
        Start the embedded HTTPS server (import page + admin panel).

        ImportServerConfig: port from settings, default 8765, range 1024–65535;
        if the preferred port is in use the next ports are tried. The bind host
        follows the "Allow LAN access" preference: 0.0.0.0 (QR pairing from a
        phone, the historical default) or 127.0.0.1 (Deck-only). Called from
        _main and again by set_lan_access to rebind.
        """
        import_server_config = settings.getSetting("importServer", {"port": 8765})
        port = int(import_server_config.get("port", 8765))
        port = max(1024, min(65535, port))
        bind_host = admin_bind_host(settings)
        # Installed builds (store CLI and our own zips) ship defaults/static
        # as <plugin>/static; the repo working tree keeps it in defaults/.
        plugin_root = Path(__file__).resolve().parent
        static_dir = plugin_root / "static"
        if not static_dir.is_dir():
            static_dir = plugin_root / "defaults" / "static"
        runtime_dir = os.environ.get("DECKY_PLUGIN_RUNTIME_DIR", "")
        ssl_context = None
        if static_dir.is_dir() and runtime_dir:
            try:
                rt_path = Path(runtime_dir)
                rt_path.mkdir(parents=True, exist_ok=True)
                cert_path, key_path = await asyncio.to_thread(
                    ensure_cert_key, rt_path
                )
                ssl_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                try:
                    ssl_context.load_cert_chain(str(cert_path), str(key_path))
                except ssl.SSLError:
                    # Recover once from a mismatched cert/key pair (e.g. crash
                    # between the two atomic renames during renewal).
                    cert_path.unlink(missing_ok=True)
                    key_path.unlink(missing_ok=True)
                    cert_path, key_path = await asyncio.to_thread(
                        ensure_cert_key, rt_path
                    )
                    ssl_context.load_cert_chain(str(cert_path), str(key_path))
                ssl_context.minimum_version = ssl.TLSVersion.TLSv1_2
            except Exception as e:
                print(
                    f"Xray Decky Plugin: Import server TLS cert failed: {e}. Import server not started."
                )
                self._import_runner = None
                ssl_context = None
        if static_dir.is_dir() and ssl_context is not None:

            async def _notify_vless_saved():
                """Notify frontend that VLESS config was saved (e.g. from import page)."""
                try:
                    from decky import emit

                    await emit("vless_config_updated")
                except Exception as e:
                    print(
                        f"Xray Decky Plugin: Failed to emit vless_config_updated: {e}"
                    )

            self._import_runner = None
            runner = None
            for attempt in range(11):  # try port, port+1, ... port+10
                try_port = port + attempt
                if try_port > 65535:
                    break
                try:
                    shared_limiter = RateLimiter()
                    import_app = create_import_app(
                        settings,
                        static_dir,
                        on_vless_saved=_notify_vless_saved,
                        get_import_token=lambda: ensure_import_token(settings),
                        rate_limiter=shared_limiter,
                        is_kill_switch_armed=lambda: kill_switch.is_active,
                    )
                    # Admin panel shares the same app (port + TLS cert + rate limiter).
                    register_admin_routes(
                        import_app,
                        settings=settings,
                        static_dir=static_dir,
                        handlers={
                            "get_connection_status": self.get_connection_status,
                            "toggle_connection": self.toggle_connection,
                            "get_vless_config": self.get_vless_config,
                            "import_config": self.import_vless_config,
                            "toggle_tun_mode": self.toggle_tun_mode,
                            "get_kill_switch_status": self.get_kill_switch_status,
                            "toggle_kill_switch": self.toggle_kill_switch,
                            "deactivate_kill_switch": self.deactivate_kill_switch,
                            "get_profiles": self.get_profiles,
                            "set_active_profile": self.set_active_profile,
                            "remove_profile": self.remove_profile,
                            "test_profiles_latency": self.test_profiles_latency,
                            "refresh_subscription": self.refresh_subscription,
                            "rename_subscription": self.rename_subscription,
                            "set_subscription_refresh_interval": (
                                self.set_subscription_refresh_interval
                            ),
                            "get_traffic_stats": self.get_traffic_stats,
                            "check_updates": self.check_updates,
                            "export_profiles": self.export_profiles,
                            "get_hwid_status": self.get_hwid_status,
                            "toggle_hwid": self.toggle_hwid,
                            "regenerate_hwid": self.regenerate_hwid,
                        },
                        token=ensure_admin_token(settings),
                        rate_limiter=shared_limiter,
                    )
                    runner = web.AppRunner(import_app)
                    await runner.setup()
                    site = web.TCPSite(
                        runner, bind_host, try_port, ssl_context=ssl_context
                    )
                    await site.start()
                    self._import_runner = runner
                    if try_port != port:
                        import_server_config["port"] = try_port
                        settings.setSetting("importServer", import_server_config)
                        settings.commit()
                        print(
                            f"Xray Decky Plugin: Port {port} in use, using {try_port}. Import server listening on {bind_host}:{try_port} (HTTPS)"
                        )
                    else:
                        print(
                            f"Xray Decky Plugin: Import server listening on {bind_host}:{try_port} (HTTPS)"
                        )
                    break
                except OSError as e:
                    if runner is not None:
                        await runner.cleanup()
                        runner = None
                    if attempt == 0:
                        print(
                            f"Xray Decky Plugin: Port {try_port} failed: {e}, trying next ports..."
                        )
                    if attempt == 10:
                        self._import_runner = None
                        print(
                            f"Xray Decky Plugin: Import server could not start on ports {port}-{port + 10}. Check firewall or free a port."
                        )
        elif not runtime_dir:
            self._import_runner = None
            print(
                "Xray Decky Plugin: DECKY_PLUGIN_RUNTIME_DIR not set, import server not started"
            )
        elif not static_dir.is_dir():
            self._import_runner = None
            print(
                "Xray Decky Plugin: static/ (or defaults/static/) not found, import server not started"
            )

    # Slow tick — the interval is measured in hours, so checking every few
    # minutes is plenty and keeps this effectively idle.
    _REFRESH_TICK_SECONDS = 300

    async def _subscription_refresh_loop(self) -> None:
        from backend.src.refresh_scheduler import is_refresh_due

        while True:
            try:
                await asyncio.sleep(self._REFRESH_TICK_SECONDS)
                if get_connection_state().status == ConnectionStatus.BLOCKED:
                    continue
                subscription = profile_store.get_subscription()
                if is_refresh_due(subscription, time.time()):
                    print(
                        "Xray Decky Plugin: subscription auto-refresh due, "
                        "re-fetching"
                    )
                    result = await refresh_subscription_flow(
                        profile_store,
                        allow_interface_bypass=not kill_switch.is_active,
                    )
                    if not result.get("success", False):
                        # Deliberately no error detail — the failure string can
                        # be derived from the subscription URL / share links,
                        # which may carry credentials (CodeQL clear-text logging).
                        print("Xray Decky Plugin: subscription auto-refresh failed")
            except asyncio.CancelledError:
                raise
            except Exception as e:
                # Never let a transient error kill the loop. Log only the
                # exception type — a message could echo the subscription URL
                # (which may carry credentials).
                print(
                    "Xray Decky Plugin: subscription refresh loop error: "
                    f"{type(e).__name__}"
                )

    async def _ensure_xray_binary(self) -> Dict[str, Any]:
        """
        Ensure the xray-core binary (and geo data files) exist and match the
        pinned version, downloading/upgrading if needed. Serialized under
        _binary_lock (never _connection_lock).
        """
        async with self._get_binary_lock():
            try:
                binary_path = Path(xray_manager.xray_binary_path)
                if (
                    get_connection_state().status == ConnectionStatus.BLOCKED
                    and not _xray_is_up_to_date(binary_path)
                ):
                    return {
                        "success": False,
                        "error": (
                            "Kill switch is blocking traffic. Unblock traffic "
                            "before downloading xray-core."
                        ),
                        "errorCode": ErrorCode.NETWORK_ERROR,
                    }

                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    None, xray_downloader.ensure_xray_binary, binary_path
                )

                if (
                    not result.get("success")
                    and result.get("errorCode") == "TARGET_DIR_ERROR"
                ):
                    fallback_path = (
                        _persistent_xray_dir(PLUGIN_DIR) / xray_downloader.BINARY_NAME
                    )
                    if binary_path.parent != fallback_path.parent:
                        result = await loop.run_in_executor(
                            None, xray_downloader.ensure_xray_binary, fallback_path
                        )

                if result.get("success"):
                    # Re-point the manager at the actual binary location, which may
                    # have moved to the persistent download dir.
                    new_path = result.get("path")
                    if new_path:
                        xray_manager.xray_binary_path = new_path
                    if result.get("alreadyPresent"):
                        print(
                            f"Xray Decky Plugin: xray-core present at {xray_manager.xray_binary_path}"
                        )
                    else:
                        print(
                            f"Xray Decky Plugin: Downloaded xray-core {result.get('version')} "
                            f"to {xray_manager.xray_binary_path}"
                        )
                else:
                    print(
                        f"Xray Decky Plugin: xray-core not available: {result.get('error')}"
                    )
                return result
            except Exception as e:
                print(f"Xray Decky Plugin: Failed to ensure xray-core binary: {e}")
                return {
                    "success": False,
                    "error": str(e),
                    "errorCode": "ENSURE_BINARY_ERROR",
                }

    async def redownload_xray_binary(self) -> Dict[str, Any]:
        """
        Force a (re)download of the xray-core binary into the persistent runtime
        directory, even if a copy already exists. Useful for manual recovery.
        """
        if get_connection_state().status == ConnectionStatus.BLOCKED:
            return create_error_response(
                ErrorCode.NETWORK_ERROR,
                "Kill switch is blocking traffic. Unblock traffic before downloading xray-core.",
            )
        async with self._get_binary_lock():
            try:
                target_dir = _persistent_xray_dir(PLUGIN_DIR)
                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    None, xray_downloader.download_xray, target_dir
                )
                if result.get("success") and result.get("path"):
                    xray_manager.xray_binary_path = result["path"]
                    print(
                        f"Xray Decky Plugin: Re-downloaded xray-core {result.get('version')} "
                        f"to {xray_manager.xray_binary_path}"
                    )
                return result
            except Exception as e:
                return {
                    "success": False,
                    "error": str(e),
                    "errorCode": "ENSURE_BINARY_ERROR",
                }

    async def _ensure_singbox_binary(self) -> Dict[str, Any]:
        """
        Ensure the sing-box binary exists and matches the pinned version,
        downloading/upgrading on first use or drift. Serialized under
        _binary_lock (never _connection_lock).
        """
        async with self._get_binary_lock():
            try:
                binary_path = Path(singbox_manager.binary_path)
                pinned_sb = singbox_downloader.pinned_version()
                sb_up_to_date = (
                    pinned_sb is not None
                    and singbox_downloader.binary_present(binary_path)
                    and singbox_downloader.installed_version(binary_path) == pinned_sb
                )
                if (
                    get_connection_state().status == ConnectionStatus.BLOCKED
                    and not sb_up_to_date
                ):
                    return {
                        "success": False,
                        "error": (
                            "Kill switch is blocking traffic. Unblock traffic "
                            "before downloading sing-box."
                        ),
                        "errorCode": ErrorCode.NETWORK_ERROR,
                    }

                loop = asyncio.get_running_loop()
                result = await loop.run_in_executor(
                    None, singbox_downloader.ensure_singbox_binary, binary_path
                )

                if (
                    not result.get("success")
                    and result.get("errorCode") == "TARGET_DIR_ERROR"
                ):
                    fallback_path = (
                        _persistent_xray_dir(PLUGIN_DIR)
                        / singbox_downloader.BINARY_NAME
                    )
                    if binary_path.parent != fallback_path.parent:
                        result = await loop.run_in_executor(
                            None,
                            singbox_downloader.ensure_singbox_binary,
                            fallback_path,
                        )

                if result.get("success"):
                    new_path = result.get("path")
                    if new_path:
                        singbox_manager.binary_path = new_path
                    if not result.get("alreadyPresent"):
                        print(
                            f"Xray Decky Plugin: Downloaded sing-box {result.get('version')} "
                            f"to {singbox_manager.binary_path}"
                        )
                else:
                    print(
                        f"Xray Decky Plugin: sing-box not available: {result.get('error')}"
                    )
                return result
            except Exception as e:
                print(f"Xray Decky Plugin: Failed to ensure sing-box binary: {e}")
                return {
                    "success": False,
                    "error": str(e),
                    "errorCode": "ENSURE_BINARY_ERROR",
                }

    async def _teardown_all(self) -> None:
        """
        Two-phase deadlock-free unconditional teardown for _unload and _uninstall.

        Phase 1 runs BEFORE acquiring _connection_lock so in-flight HTTP
        handlers and pending binary downloads cancel/finish cleanly instead of
        deadlocking AppRunner.cleanup(). Phase 2 acquires _connection_lock and
        unconditionally clears system proxy, TUN routes/interface, both cores,
        connection state, and the kill switch firewall chain.
        """
        # Phase 1 (before _connection_lock):
        self._connect_generation = getattr(self, "_connect_generation", 0) + 1
        await self._stop_supervisor()
        await self._cancel_task_attr("_refresh_task")
        await self._cancel_task_attr("_xray_ensure_task")
        await self._cancel_task_attr("_pending_binary_task")

        runner = getattr(self, "_import_runner", None)
        if runner is not None:
            self._import_runner = None
            try:
                await runner.cleanup()
            except Exception as e:
                print(f"Xray Decky Plugin: import server cleanup failed: {e}")

        # Phase 2 (under _connection_lock):
        async with self._get_connection_lock():
            try:
                await system_proxy_manager.clear_system_proxy()
            except Exception as e:
                print(f"Xray Decky Plugin: system proxy cleanup failed: {e}")
            system_proxy_pref = settings.getSetting("systemProxy", {})
            if system_proxy_pref.get("enabled", False):
                system_proxy_pref["enabled"] = False
                settings.setSetting("systemProxy", system_proxy_pref)
                settings.commit()

            try:
                await tun_manager.remove_system_route()
            except Exception as e:
                print(f"Xray Decky Plugin: route cleanup failed: {e}")
            try:
                await tun_manager.cleanup_tun_interface()
            except Exception as e:
                print(f"Xray Decky Plugin: TUN interface cleanup failed: {e}")

            for core in (xray_manager, singbox_manager):
                try:
                    await core.stop()
                except Exception as e:
                    print(f"Xray Decky Plugin: {_core_name(core)} stop failed: {e}")

            traffic_stats.reset()
            connection_state = get_connection_state()
            was_active = connection_state.status != ConnectionStatus.DISCONNECTED
            connection_state.set_disconnected()
            if was_active:
                settings.setSetting(
                    "connectionState",
                    {"status": "disconnected", "disconnectedAt": int(time.time())},
                )
                settings.commit()

            # Deactivate kill switch unconditionally so no DROP chain remains.
            await kill_switch.deactivate()
            kill_switch_pref = settings.getSetting("killSwitch", {})
            if kill_switch_pref.get("isActive", False):
                kill_switch_pref["isActive"] = False
                settings.setSetting("killSwitch", kill_switch_pref)
                settings.commit()

    async def _unload(self):
        """Cleanup code called when the plugin is unloaded."""
        print("Xray Decky Plugin: Backend unloading")
        await self._teardown_all()

    async def _uninstall(self):
        """
        Cleanup code called when the plugin is uninstalled. Restores the
        network unconditionally: a plugin being removed must never leave
        firewall rules, routes or a system proxy behind.
        """
        print("Xray Decky Plugin: Uninstalling, restoring network state")
        await self._teardown_all()

    # VLESS Configuration Management
    async def import_vless_config(self, url: str) -> Dict[str, Any]:
        """
        Import and validate a proxy share link.

        Args:
            url: Share link (vless://, vmess://, trojan://, ss://, socks://),
                a subscription URL (http:// or https://), or pasted
                base64 subscription content

        Returns:
            {
                'success': bool,
                'config': VLESSConfig | None,
                'error': str | None
            }
        """
        try:
            cleaned = (url or "").strip()
            if (
                cleaned.lower().startswith(("http://", "https://"))
                and get_connection_state().status == ConnectionStatus.BLOCKED
            ):
                return create_error_response(
                    ErrorCode.CONNECTION_ACTIVE,
                    "Kill switch is blocking traffic. Unblock traffic before importing a subscription URL.",
                )
            result = await import_link(
                profile_store,
                url,
                allow_interface_bypass=not kill_switch.is_active,
            )
            if not result.get("success", False):
                return create_error_response(
                    ErrorCode.INVALID_URL, result.get("error") or "Import failed"
                )
            # Rotate the QR import token after every successful user-initiated
            # import (QAM paste or /api/v1/import) so any previously shown setup
            # QR or token cannot be replayed later.
            rotate_import_token(settings)
            payload: Dict[str, Any] = {
                "config": result.get("config"),
                "profileCount": result.get("profileCount", 0),
            }
            if result.get("skippedCount"):
                payload["skippedCount"] = result["skippedCount"]
            return create_success_response(payload)

        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to import config: {str(e)}"
            )

    async def get_vless_config(self) -> Dict[str, Any]:
        """
        Get stored VLESS configuration.

        Returns:
            {
                'config': VLESSConfig | None,
                'exists': bool
            }
        """
        try:
            config = settings.getSetting("vlessConfig", None)
            exists = config is not None
            return {"config": config, "exists": exists}
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to get config: {str(e)}"
            )

    async def get_import_server_url(self) -> Dict[str, Any]:
        """
        Get URL for the import page (for QR code). Resolves LAN IP (not 127.0.0.1)
        and port from importServer.port so devices on the same network can open the page.
        Returns https baseUrl so the page is in a secure context and Paste works.

        Returns:
            { 'baseUrl': 'https://{lan_ip}:{port}', 'path': '/import', 'token': str, 'allowLan': bool }
        """
        try:
            import_server_config = settings.getSetting("importServer", {"port": 8765})
            port = int(import_server_config.get("port", 8765))
            port = max(1024, min(65535, port))
            allow_lan = lan_access_enabled(settings)
            # With LAN access off the server only listens on loopback, so a
            # LAN URL would be dead — be honest and point at localhost.
            host = await asyncio.to_thread(_get_lan_ip) if allow_lan else "127.0.0.1"
            base_url = f"https://{host}:{port}"
            return {
                "baseUrl": base_url,
                "path": "/import",
                "token": ensure_import_token(settings),
                "allowLan": allow_lan,
            }
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to get import URL: {str(e)}"
            )

    async def get_admin_panel_url(self) -> Dict[str, Any]:
        """
        Get URL for the LAN admin panel (for QR code), including the
        per-install access token (encoded as a #token= fragment by the QAM).

        Returns:
            { 'baseUrl': 'https://{lan_ip}:{port}', 'path': '/admin', 'token': str }
        """
        try:
            import_server_config = settings.getSetting("importServer", {"port": 8765})
            port = int(import_server_config.get("port", 8765))
            port = max(1024, min(65535, port))
            allow_lan = lan_access_enabled(settings)
            host = await asyncio.to_thread(_get_lan_ip) if allow_lan else "127.0.0.1"
            return {
                "baseUrl": f"https://{host}:{port}",
                "path": "/admin",
                "token": ensure_admin_token(settings),
                "allowLan": allow_lan,
            }
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to get admin panel URL: {str(e)}"
            )

    async def set_lan_access(self, enabled: bool) -> Dict[str, Any]:
        """
        Allow or restrict LAN access to the embedded server (panel + import).

        Persists the preference and rebinds the running server immediately:
        0.0.0.0 when allowed (QR pairing from a phone works — the historical
        default), 127.0.0.1 when restricted (Deck-only). The xray connection
        itself is unaffected.
        """
        async with self._get_lan_lock():
            try:
                save_lan_access(settings, bool(enabled))
                if getattr(self, "_import_runner", None) is not None:
                    await self._import_runner.cleanup()
                    self._import_runner = None
                await self._start_import_server()
                return create_success_response(
                    {
                        "allowLan": lan_access_enabled(settings),
                        "serverRunning": self._import_runner is not None,
                    }
                )
            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR, f"Failed to change LAN access: {str(e)}"
                )

    async def check_updates(self) -> Dict[str, Any]:
        """
        Check the plugin and the bundled cores against their latest releases.

        Telemetry-free: an anonymous GET to the public releases API, made only
        when requested. Returns per-component current/latest/updateAvailable.
        """
        try:
            if get_connection_state().status == ConnectionStatus.BLOCKED:
                return create_error_response(
                    ErrorCode.CONNECTION_ACTIVE,
                    "Kill switch is blocking traffic. Unblock traffic before checking for updates.",
                )
            from backend.src.update_checker import check_updates as _check

            components = await _check()
            return {"success": True, "components": components}
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to check for updates: {str(e)}"
            )

    # Server profiles (multi-server)
    async def get_profiles(self) -> Dict[str, Any]:
        """
        List stored server profiles and the active profile id.

        Returns:
            { 'success': bool, 'activeId': str | None, 'profiles': [...] }
        """
        try:
            return create_success_response(
                {
                    "activeId": profile_store.get_active_id(),
                    "profiles": profile_store.list_profiles(),
                    "subscription": profile_store.get_subscription(),
                }
            )
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to list profiles: {str(e)}"
            )

    async def export_profiles(self) -> Dict[str, Any]:
        """
        Export every stored profile as a share link plus a base64 subscription.

        Unlike get_profiles (which redacts credentials for display), this
        returns full share links — a link *is* the credential. It is only
        served on an explicit, token-guarded request, never in passive display.

        Returns:
            { 'success': bool, 'links': [...], 'subscription': str, 'count': int }
        """
        try:
            from backend.src.exporter import export_profiles as _export

            result = _export(profile_store.list_profiles())
            return create_success_response(result)
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to export profiles: {str(e)}"
            )

    async def set_active_profile(self, profile_id: str) -> Dict[str, Any]:
        """
        Switch the active profile. If currently connected, reconnects
        through the newly selected server while keeping proactive TUN kill
        switch armed across the switch (fail-closed if reconnect fails).

        Returns:
            { 'success': bool, 'activeId': str, 'reconnected': bool }
        """
        try:
            target = profile_store.get(profile_id)
            if target is None:
                return create_error_response(
                    ErrorCode.INVALID_CONFIG, "Profile not found"
                )

            # Pre-ensure target core outside _connection_lock if switching
            # while connected so downloads never hold the lock.
            if get_connection_state().status == ConnectionStatus.CONNECTED:
                required_core = target.get("core") or core_for_protocol(
                    target.get("protocol", "vless")
                )
                if required_core == "sing-box":
                    ensure_result = await self._ensure_singbox_binary()
                    if not ensure_result.get("success"):
                        err_msg = _singbox_failure_message(
                            ensure_result,
                            target.get("protocol", "this protocol"),
                            Path(singbox_manager.binary_path),
                        )
                        if err_msg is not None:
                            return create_error_response(
                                ErrorCode.PROCESS_FAILED, err_msg
                            )
                else:
                    xray_task = getattr(self, "_xray_ensure_task", None)
                    ensure_result: Any = {"success": True}
                    if xray_task is not None and not xray_task.done():
                        ensure_result = await asyncio.shield(xray_task)
                    elif not _xray_is_up_to_date(Path(xray_manager.xray_binary_path)):
                        ensure_result = await self._ensure_xray_binary()

                    if isinstance(ensure_result, dict) and not ensure_result.get(
                        "success"
                    ):
                        xray_path = Path(xray_manager.xray_binary_path)
                        if _xray_offline_fallback_available(xray_path):
                            print(
                                "Xray Decky Plugin: xray-core upgrade failed "
                                f"({ensure_result.get('error', 'unknown error')}); "
                                f"continuing with existing binary at {xray_path}"
                            )
                        else:
                            msg = (
                                "xray-core binary could not be downloaded: "
                                f"{ensure_result.get('error', 'unknown error')}. "
                                "Check the network connection and try again."
                            )
                            return create_error_response(ErrorCode.PROCESS_FAILED, msg)

            async with self._get_connection_lock():
                was_connected = (
                    get_connection_state().status == ConnectionStatus.CONNECTED
                )
                if not profile_store.set_active(profile_id):
                    return create_error_response(
                        ErrorCode.INVALID_CONFIG, "Profile not found"
                    )

                reconnected = False
                if was_connected:
                    tun_pref = settings.getSetting("tunMode", {})
                    ks_pref = settings.getSetting("killSwitch", {})
                    keep_armed = bool(
                        tun_pref.get("enabled", False)
                        and ks_pref.get("enabled", False)
                        and kill_switch.is_active
                    )
                    await self._disconnect_locked(keep_armed=keep_armed)
                    result = await self._connect_locked(keep_armed=keep_armed)
                    reconnected = bool(result.get("success", False))

                return create_success_response(
                    {"activeId": profile_id, "reconnected": reconnected}
                )
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to switch profile: {str(e)}"
            )

    async def remove_profile(self, profile_id: str) -> Dict[str, Any]:
        """
        Remove a profile from the list. The active profile of a live
        connection cannot be removed.

        Returns:
            { 'success': bool, 'activeId': str | None }
        """
        async with self._get_connection_lock():
            try:
                connection_state = get_connection_state()
                if (
                    connection_state.status
                    in (ConnectionStatus.CONNECTED, ConnectionStatus.CONNECTING)
                    and profile_store.get_active_id() == profile_id
                ):
                    return create_error_response(
                        ErrorCode.CONNECTION_ACTIVE,
                        "Disconnect before removing the active profile.",
                    )
                if not profile_store.remove(profile_id):
                    return create_error_response(
                        ErrorCode.INVALID_CONFIG, "Profile not found"
                    )
                return create_success_response(
                    {"activeId": profile_store.get_active_id()}
                )
            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR, f"Failed to remove profile: {str(e)}"
                )

    async def refresh_subscription(self) -> Dict[str, Any]:
        """
        Re-fetch the stored subscription URL and replace the profile list.
        The active server survives when it's still present in the refreshed
        list (matched by protocol/address/port).

        Returns:
            { 'success': bool, 'profileCount': int, 'error': str | None }
        """
        try:
            if get_connection_state().status == ConnectionStatus.BLOCKED:
                return create_error_response(
                    ErrorCode.CONNECTION_ACTIVE,
                    "Kill switch is blocking traffic. Unblock traffic before refreshing subscriptions.",
                )
            result = await refresh_subscription_flow(
                profile_store,
                allow_interface_bypass=not kill_switch.is_active,
            )
            if not result.get("success", False):
                return create_error_response(
                    ErrorCode.NETWORK_ERROR,
                    result.get("error") or "Subscription refresh failed",
                )
            return create_success_response(
                {"profileCount": result.get("profileCount", 0)}
            )
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Subscription refresh failed: {str(e)}"
            )

    async def rename_subscription(self, name: str) -> Dict[str, Any]:
        """Set the stored subscription's user-facing label."""
        try:
            if profile_store.rename_subscription(name):
                return create_success_response({})
            return create_error_response(
                ErrorCode.INVALID_CONFIG, "No subscription to rename"
            )
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Rename failed: {str(e)}"
            )

    async def set_subscription_refresh_interval(self, hours: int) -> Dict[str, Any]:
        """
        Set the subscription's auto-refresh interval in hours (0 disables).

        The background loop re-fetches the subscription URL once this much time
        has passed since the last update. Off by default.
        """
        try:
            hours = max(0, int(hours))
            if profile_store.set_refresh_interval(hours):
                return create_success_response({"refreshIntervalHours": hours})
            return create_error_response(
                ErrorCode.INVALID_CONFIG, "No subscription to schedule"
            )
        except (ValueError, TypeError):
            return create_error_response(
                ErrorCode.INVALID_CONFIG, "Interval must be a whole number of hours"
            )
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to set interval: {str(e)}"
            )

    async def test_profiles_latency(
        self, profile_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """
        TCPing one stored profile, or all profiles when no id is supplied.
        Persist results in a single commit without changing the active profile.

        Returns:
            { 'success': bool, 'results': { profileId: ms | None } }
        """
        try:
            if get_connection_state().status == ConnectionStatus.BLOCKED:
                return create_error_response(
                    ErrorCode.CONNECTION_ACTIVE,
                    "Kill switch is blocking traffic. Unblock traffic before testing server latency.",
                )
            if profile_id is None:
                profiles = profile_store.list_profiles()
            else:
                profile = profile_store.get(profile_id) if profile_id else None
                if profile is None:
                    return create_error_response(
                        ErrorCode.INVALID_CONFIG, "Profile not found"
                    )
                profiles = [profile]
            results = await test_profiles(profiles)
            profile_store.set_latencies(results)
            return create_success_response({"results": results})
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Latency test failed: {str(e)}"
            )

    async def validate_vless_config(self) -> Dict[str, Any]:
        """
        Re-validate stored VLESS configuration.

        Returns:
            {
                'isValid': bool,
                'error': str | None
            }
        """
        try:
            config = settings.getSetting("vlessConfig", None)
            if not config:
                return {
                    "isValid": False,
                    "error": "No VLESS configuration stored",
                }

            # Re-validate the source URL
            source_url = config.get("sourceUrl", "")
            if not source_url:
                config["isValid"] = False
                config["validationError"] = "Missing source URL"
                settings.setSetting("vlessConfig", config)
                settings.commit()
                return {
                    "isValid": False,
                    "error": "Missing source URL",
                }

            if source_url.lower().startswith(("http://", "https://")):
                # Subscription-URL profiles can't be re-validated by parsing
                # the source; validity was established at import time.
                is_valid, error_msg = True, None
            else:
                is_valid, error_msg = validate_share_link(source_url)
            config["isValid"] = is_valid
            config["lastValidatedAt"] = int(time.time())

            if not is_valid:
                config["validationError"] = error_msg or "Validation failed"
                settings.setSetting("vlessConfig", config)
                settings.commit()
                return {
                    "isValid": False,
                    "error": error_msg or "Validation failed",
                }

            # Clear validation error if valid
            if "validationError" in config:
                del config["validationError"]

            settings.setSetting("vlessConfig", config)
            settings.commit()

            return {
                "isValid": True,
            }

        except Exception as e:
            return {
                "isValid": False,
                "error": f"Validation error: {str(e)}",
            }

    async def reset_vless_config(self) -> Dict[str, Any]:
        """
        Clear stored VLESS configuration and return to setup state.
        Rejects if connection is active (connected/connecting/blocked).
        Clears system proxy so SOCKS is not left pointing at a stopped proxy.

        Returns:
            { 'success': bool, 'error': str | None }
        """
        async with self._get_connection_lock():
            connection_state = get_connection_state()
            status = connection_state.status
            if status in (
                ConnectionStatus.CONNECTED,
                ConnectionStatus.CONNECTING,
                ConnectionStatus.BLOCKED,
            ):
                return create_error_response(
                    ErrorCode.CONNECTION_ACTIVE,
                    "Disconnect before resetting configuration.",
                )
            try:
                # Clear system proxy unconditionally so SOCKS is not left on after reset
                await system_proxy_manager.clear_system_proxy()
                system_proxy_pref = settings.getSetting("systemProxy", {})
                if system_proxy_pref.get("enabled", False):
                    system_proxy_pref["enabled"] = False
                    settings.setSetting("systemProxy", system_proxy_pref)

                # Clears the whole profile list and the legacy vlessConfig mirror.
                profile_store.clear()
                # Rotate the QR import token immediately so any old setup QR cannot
                # be replayed to hijack traffic or harvest adminUrl after reset.
                rotate_import_token(settings)

                try:
                    from decky import emit

                    await emit("vless_config_updated")
                except Exception as e:
                    print(
                        f"Xray Decky Plugin: Failed to emit vless_config_updated: {e}"
                    )

                return create_success_response()
            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR,
                    f"Failed to reset configuration: {str(e)}",
                )

    # TUN Mode Management
    async def check_tun_privileges(self) -> Dict[str, Any]:
        """
        Check if plugin has required privileges for TUN mode.

        Returns:
            {
                'hasPrivileges': bool,
                'error': str | None
            }
        """
        try:
            result = await tun_manager.check_privileges(force=True)

            # Update TUN mode preference with privilege status
            tun_pref = settings.getSetting("tunMode", {})
            tun_pref["hasPrivileges"] = result.get("hasPrivileges", False)
            tun_pref["privilegeCheckAt"] = int(time.time())
            if "error" in result:
                tun_pref["privilegeError"] = result["error"]
            else:
                tun_pref.pop("privilegeError", None)
            settings.setSetting("tunMode", tun_pref)
            settings.commit()

            return result

        except Exception as e:
            return {
                "hasPrivileges": False,
                "error": f"Failed to check privileges: {str(e)}",
                "errorCode": "PRIVILEGE_CHECK_ERROR",
            }

    async def get_tun_mode_status(self) -> Dict[str, Any]:
        """
        Get TUN mode preference and status.

        Re-checks privileges at most once per process startup or once per hour
        and persists the timestamp so polling every 2 s never re-runs checks.

        Returns:
            {
                'enabled': bool,
                'hasPrivileges': bool,
                'tunInterface': str | None,
                'isActive': bool
            }
        """
        try:
            tun_pref = settings.getSetting("tunMode", {})
            enabled = tun_pref.get("enabled", False)
            has_privileges = tun_pref.get("hasPrivileges", False)

            if (
                tun_manager.last_check is None
                or tun_pref.get("privilegeCheckAt", 0) < time.time() - 3600
            ):
                privilege_result = await tun_manager.check_privileges()
                has_privileges = privilege_result.get("hasPrivileges", False)
                tun_pref["hasPrivileges"] = has_privileges
                tun_pref["privilegeCheckAt"] = int(time.time())
                if "error" in privilege_result:
                    tun_pref["privilegeError"] = privilege_result["error"]
                else:
                    tun_pref.pop("privilegeError", None)
                settings.setSetting("tunMode", tun_pref)
                settings.commit()

            tun_status = tun_manager.get_status()
            tun_interface = tun_status.get("tunInterface")

            # Check if TUN is active (interface exists and connection is active)
            connection_state = get_connection_state()
            is_active = (
                enabled
                and has_privileges
                and connection_state.status == ConnectionStatus.CONNECTED
                and tun_interface is not None
            )

            return {
                "enabled": enabled,
                "hasPrivileges": has_privileges,
                "tunInterface": tun_interface,
                "isActive": is_active,
            }

        except Exception as e:
            return {
                "enabled": False,
                "hasPrivileges": False,
                "tunInterface": None,
                "isActive": False,
                "error": str(e),
            }

    async def toggle_tun_mode(self, enabled: bool) -> Dict[str, Any]:
        """
        Toggle TUN mode preference.

        Args:
            enabled: True to enable, False to disable

        Returns:
            {
                'success': bool,
                'enabled': bool,
                'hasPrivileges': bool,
                'error': str | None
            }
        """
        async with self._get_connection_lock():
            try:
                # Re-check privileges live on explicit user toggle.
                privilege_result = await tun_manager.check_privileges(force=True)
                has_privileges = privilege_result.get("hasPrivileges", False)

                if enabled and not has_privileges:
                    return create_error_response(
                        ErrorCode.PRIVILEGES_INSUFFICIENT,
                        "TUN mode requires elevated privileges. Please complete installation steps.",
                    )

                # Update preference
                tun_pref = settings.getSetting("tunMode", {})
                tun_pref["enabled"] = enabled
                tun_pref["hasPrivileges"] = has_privileges
                tun_pref["privilegeCheckAt"] = int(time.time())
                if enabled:
                    tun_pref["lastEnabledAt"] = int(time.time())
                else:
                    tun_pref["lastDisabledAt"] = int(time.time())
                settings.setSetting("tunMode", tun_pref)
                settings.commit()

                return create_success_response(
                    {"enabled": enabled, "hasPrivileges": has_privileges}
                )

            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR, f"Failed to toggle TUN mode: {str(e)}"
                )

    # Process supervision
    async def _stop_supervisor(self) -> None:
        """Cancel crash supervision before an intentional stop."""
        supervisor = getattr(self, "_supervisor", None)
        self._supervisor = None
        if supervisor is not None:
            await supervisor.stop()

    def _start_supervisor(
        self, config: Dict[str, Any], tun_mode: bool, manager=None
    ) -> None:
        """Start watching the running proxy-core process for crashes."""
        if manager is None:
            manager = active_core_manager
        core_name = _core_name(manager)
        supervisor_ref: list[Optional[XraySupervisor]] = [None]

        async def wait_for_exit() -> Optional[int]:
            process = manager.process
            if process is None:
                # Nothing to watch; park until cancelled so a missing process
                # is not treated as an endless crash loop.
                await asyncio.Event().wait()
                return None
            return await process.wait()

        async def on_crash(returncode: Optional[int]) -> None:
            async with self._get_connection_lock():
                if getattr(self, "_supervisor", None) is not supervisor_ref[0]:
                    return
                print(
                    f"Xray Decky Plugin: {core_name} exited unexpectedly "
                    f"(code {returncode}); engaging fail-safe"
                )
                connection_state = get_connection_state()
                kill_switch_pref = settings.getSetting("killSwitch", {})
                if kill_switch_pref.get("enabled", False):
                    kill_result = await kill_switch.activate(
                        connection_state.xray_process_id or 0
                    )
                    if kill_result.get("success"):
                        kill_switch_pref["isActive"] = True
                        kill_switch_pref["activatedAt"] = int(time.time())
                        connection_state.set_blocked()
                        settings.setSetting("killSwitch", kill_switch_pref)
                        settings.commit()
                    else:
                        print(
                            "Warning: kill switch failed to activate after crash: "
                            f"{kill_result.get('error')}"
                        )
                        connection_state.set_error(
                            f"{core_name} crashed and the kill switch failed to engage",
                            ErrorCode.PROCESS_FAILED,
                        )
                else:
                    connection_state.set_error(
                        f"{core_name} process terminated unexpectedly",
                        ErrorCode.PROCESS_FAILED,
                    )

        async def restart() -> bool:
            async with self._get_connection_lock():
                if getattr(self, "_supervisor", None) is not supervisor_ref[0]:
                    return False
                config_file = manager.config_file
                if not config_file or not os.path.exists(config_file):
                    outbound_if = (
                        await tun_manager.get_physical_interface()
                        if tun_mode
                        else None
                    )
                    if tun_mode and not outbound_if:
                        return False
                    config_file = manager.generate_config(
                        config, tun_mode, outbound_if
                    )
                result = await manager.start(config_file)
                if not result.get("success", False):
                    return False

                if tun_mode:
                    route_result = await tun_manager.setup_system_route()
                    if not route_result.get("success"):
                        # Fail closed: stop the unrouted core and leave the
                        # kill switch engaged so traffic never leaks unproxied.
                        print(
                            "Xray Decky Plugin: TUN route re-setup failed after "
                            f"restart: {route_result.get('error', 'Unknown')}"
                        )
                        await manager.stop()
                        return False

                connection_state = get_connection_state()
                connection_state.set_connected(
                    result.get("processId"), config_file, config
                )

                # In TUN mode with kill switch enabled, keep XRAY_KILLSWITCH
                # proactively armed (just clear the blocking UI flag); otherwise
                # disarm the reactive crash kill switch now that traffic is safe.
                kill_switch_pref = settings.getSetting("killSwitch", {})
                proactive_ks = bool(tun_mode and kill_switch_pref.get("enabled", False))
                if proactive_ks:
                    kill_switch.xray_process_id = result.get("processId")
                    if kill_switch_pref.get("isActive", False):
                        kill_switch_pref["isActive"] = False
                        kill_switch_pref["deactivatedAt"] = int(time.time())
                        settings.setSetting("killSwitch", kill_switch_pref)
                elif kill_switch_pref.get("isActive", False) or kill_switch.is_active:
                    deactivate_result = await kill_switch.deactivate()
                    if deactivate_result.get("success"):
                        kill_switch_pref["isActive"] = False
                        kill_switch_pref["deactivatedAt"] = int(time.time())
                        settings.setSetting("killSwitch", kill_switch_pref)

                settings.setSetting(
                    "connectionState",
                    {"status": "connected", "connectedAt": int(time.time())},
                )
                settings.commit()
                return True

        async def on_recovered(attempt: int) -> None:
            print(
                f"Xray Decky Plugin: {core_name} auto-restarted (attempt {attempt})"
            )

        async def on_gave_up() -> None:
            async with self._get_connection_lock():
                if getattr(self, "_supervisor", None) is not supervisor_ref[0]:
                    return
                print(
                    f"Xray Decky Plugin: {core_name} keeps crashing; auto-restart gave up"
                )
                # Clear system proxy and TUN routing so dead proxy settings are
                # never left behind after the supervisor gives up.
                try:
                    await system_proxy_manager.clear_system_proxy()
                except Exception as e:
                    print(f"Xray Decky Plugin: system proxy cleanup failed: {e}")
                system_proxy_pref = settings.getSetting("systemProxy", {})
                if system_proxy_pref.get("enabled", False):
                    system_proxy_pref["enabled"] = False
                    settings.setSetting("systemProxy", system_proxy_pref)

                if tun_mode:
                    try:
                        await tun_manager.remove_system_route()
                    except Exception as e:
                        print(f"Xray Decky Plugin: TUN route cleanup failed: {e}")
                    try:
                        await tun_manager.cleanup_tun_interface()
                    except Exception as e:
                        print(f"Xray Decky Plugin: TUN interface cleanup failed: {e}")

                traffic_stats.reset()
                connection_state = get_connection_state()
                kill_switch_pref = settings.getSetting("killSwitch", {})
                if kill_switch_pref.get("isActive", False):
                    connection_state.set_blocked()
                    persisted_status = "blocked"
                else:
                    connection_state.set_error(
                        f"{core_name} keeps crashing; auto-restart gave up",
                        ErrorCode.PROCESS_FAILED,
                    )
                    persisted_status = "error"
                settings.setSetting("connectionState", {"status": persisted_status})
                settings.commit()
                # Release process/config-file references of the dead process.
                await manager.stop()

        supervisor = XraySupervisor(
            wait_for_exit=wait_for_exit,
            on_crash=on_crash,
            restart=restart,
            on_recovered=on_recovered,
            on_gave_up=on_gave_up,
        )
        supervisor_ref[0] = supervisor
        self._supervisor = supervisor
        supervisor.start()

    # Connection Management
    async def _connect_locked(self, keep_armed: bool = False) -> Dict[str, Any]:
        """Connect proxy core. Caller must hold ``_get_connection_lock()``."""
        global active_core_manager
        connection_state = get_connection_state()

        if connection_state.status == ConnectionStatus.CONNECTED:
            return create_success_response(
                {
                    "status": "connected",
                    "processId": connection_state.xray_process_id,
                }
            )

        if (
            connection_state.status == ConnectionStatus.CONNECTING
            and active_core_manager.is_running()
        ):
            return create_error_response(
                ErrorCode.CONNECTION_ACTIVE,
                "Connection attempt already in progress.",
            )

        # Cancel any pending crash-recovery so a supervisor mid-backoff
        # can't start a second proxy process underneath us.
        await self._stop_supervisor()

        kill_switch_pref = settings.getSetting("killSwitch", {})
        was_blocked = (
            connection_state.status == ConnectionStatus.BLOCKED
            or bool(kill_switch_pref.get("isActive", False))
        )
        fail_closed = was_blocked or keep_armed

        async def _fail_connect(
            error_msg: str, error_code: str, *, armed_for_attempt: bool = False
        ) -> Dict[str, Any]:
            if fail_closed:
                # Reconnecting from BLOCKED or switching while armed: never
                # drop XRAY_KILLSWITCH on failure — stay fail-closed in BLOCKED.
                connection_state.set_blocked()
                ks_pref = settings.getSetting("killSwitch", {})
                ks_pref["isActive"] = True
                ks_pref.setdefault("activatedAt", int(time.time()))
                settings.setSetting("killSwitch", ks_pref)
                settings.setSetting("connectionState", {"status": "blocked"})
                settings.commit()
                return create_error_response(error_code, error_msg)
            if armed_for_attempt:
                # Roll back proactive arming on an initial connect failure from
                # DISCONNECTED so the user is not stranded offline.
                await kill_switch.deactivate()
            connection_state.set_error(error_msg, error_code)
            return create_error_response(error_code, error_msg)

        # Load and validate config
        config = settings.getSetting("vlessConfig", None)
        if not config:
            return await _fail_connect("No VLESS config stored", ErrorCode.NO_CONFIG)

        if not config.get("isValid", False):
            return await _fail_connect(
                "VLESS config is invalid", ErrorCode.INVALID_CONFIG
            )

        required_core = config.get("core") or core_for_protocol(
            config.get("protocol", "vless")
        )
        manager = singbox_manager if required_core == "sing-box" else xray_manager
        active_core_manager = manager

        # Set connecting status
        connection_state.set_connecting()

        # Get TUN mode preference
        tun_pref = settings.getSetting("tunMode", {})
        tun_mode = tun_pref.get("enabled", False)

        # If TUN mode is enabled, check privileges
        if tun_mode:
            has_privileges = tun_pref.get("hasPrivileges", False)
            if not has_privileges:
                privilege_result = await tun_manager.check_privileges()
                has_privileges = privilege_result.get("hasPrivileges", False)

                if not has_privileges:
                    return await _fail_connect(
                        "TUN mode requires elevated privileges. Please complete installation steps.",
                        ErrorCode.PRIVILEGES_INSUFFICIENT,
                    )

            # Track the interface name; proxy core itself creates xray0.
            await tun_manager.create_tun_interface()

        # TUN: get physical interface for sockopt.interface (avoids routing loop)
        outbound_if = (
            await tun_manager.get_physical_interface() if tun_mode else None
        )
        if tun_mode and not outbound_if:
            return await _fail_connect(
                "TUN mode: could not get default route interface. Check network.",
                ErrorCode.UNKNOWN_ERROR,
            )

        # Proactive TUN Kill Switch arming: install XRAY_KILLSWITCH BEFORE
        # starting the proxy core and BEFORE installing TUN routes (so
        # XRAY_TUN_IPV6_BLOCK subsequently inserts at ip6tables OUTPUT 1 ahead
        # of XRAY_KILLSWITCH for instant IPv6 REJECT failover).
        proactive_ks = bool(tun_mode and kill_switch_pref.get("enabled", False))
        armed_for_attempt = False
        if proactive_ks:
            ks_result = await kill_switch.activate(0)
            if not ks_result.get("success"):
                return await _fail_connect(
                    ks_result.get("error", "Failed to arm kill switch"),
                    ErrorCode.IPTABLES_FAILED,
                )
            armed_for_attempt = True

        config_file = manager.generate_config(config, tun_mode, outbound_if)

        # Start the proxy core the profile needs
        result = await manager.start(config_file)

        if not result.get("success", False):
            error_msg = result.get(
                "error", f"Failed to start {_core_name(manager)}"
            )
            error_code = result.get("errorCode", ErrorCode.PROCESS_FAILED)
            return await _fail_connect(
                error_msg, error_code, armed_for_attempt=armed_for_attempt
            )

        # TUN: setup system routing + system proxy.
        if tun_mode:
            route_result = await tun_manager.setup_system_route()
            if not route_result.get("success"):
                # TUN was explicitly requested: fail loudly. Silently
                # degrading to SOCKS-only would leave Gaming Mode
                # traffic unproxied while the UI claims otherwise.
                await manager.stop()
                error_msg = (
                    "TUN route setup failed: "
                    f"{route_result.get('error', 'Unknown')}. "
                    "Disable TUN mode to use SOCKS/HTTP proxy only."
                )
                return await _fail_connect(
                    error_msg,
                    ErrorCode.IPTABLES_FAILED,
                    armed_for_attempt=armed_for_attempt,
                )

            # Auto-enable System Proxy (gsettings for GTK/Qt apps)
            proxy_result = await system_proxy_manager.set_system_proxy(
                socks_port=10808, http_port=10809
            )
            if proxy_result.get("success"):
                system_proxy_pref = settings.getSetting("systemProxy", {})
                system_proxy_pref["enabled"] = True
                system_proxy_pref["autoEnabled"] = True
                system_proxy_pref["lastEnabledAt"] = int(time.time())
                settings.setSetting("systemProxy", system_proxy_pref)
            # Note: Don't fail connection if system proxy fails

        # Update connection state
        process_id = result.get("processId")
        connection_state.set_connected(process_id, config_file, config)

        # Clear blocking UI flag on connect; keep XRAY_KILLSWITCH proactively
        # armed in TUN mode or disarm it in non-TUN mode.
        kill_switch_pref = settings.getSetting("killSwitch", {})
        if kill_switch_pref.get("isActive", False):
            kill_switch_pref["isActive"] = False
            kill_switch_pref["deactivatedAt"] = int(time.time())
            settings.setSetting("killSwitch", kill_switch_pref)
        if proactive_ks:
            kill_switch.xray_process_id = process_id
        elif was_blocked or kill_switch.is_active:
            await kill_switch.deactivate()

        # Persist connection state
        settings.setSetting(
            "connectionState",
            {"status": "connected", "connectedAt": int(time.time())},
        )
        settings.commit()

        # Fresh connection -> fresh speed baseline
        traffic_stats.reset()

        # Watch the process: crash -> kill switch + bounded auto-restart
        self._start_supervisor(config, tun_mode, manager)

        return create_success_response(
            {"status": "connected", "processId": process_id}
        )

    async def _disconnect_locked(self, keep_armed: bool = False) -> Dict[str, Any]:
        """Disconnect proxy core intentionally. Caller must hold ``_get_connection_lock()``."""
        connection_state = get_connection_state()

        if connection_state.status == ConnectionStatus.DISCONNECTED:
            return create_success_response({"status": "disconnected"})

        # Intentional stop: cancel crash supervision first so the
        # exit below is not treated as a crash.
        await self._stop_supervisor()
        traffic_stats.reset()

        # Always clear system proxy on disconnect so SOCKS is never left on
        await system_proxy_manager.clear_system_proxy()
        system_proxy_pref = settings.getSetting("systemProxy", {})
        if system_proxy_pref.get("enabled", False):
            system_proxy_pref["enabled"] = False
            settings.setSetting("systemProxy", system_proxy_pref)

        # TUN: remove route first, then stop the proxy core
        tun_pref = settings.getSetting("tunMode", {})
        if tun_pref.get("enabled", False) or tun_manager.tun_interface is not None:
            await tun_manager.remove_system_route()
            await tun_manager.cleanup_tun_interface()

        result = await active_core_manager.stop()
        if not result.get("success", False):
            print(
                f"Warning: Failed to stop {_core_name(active_core_manager)} "
                f"cleanly: {result.get('error')}"
            )

        kill_switch_pref = settings.getSetting("killSwitch", {})
        if (
            not keep_armed
            and not kill_switch_pref.get("isActive", False)
            and kill_switch.is_active
        ):
            # Disarm proactive TUN Kill Switch cleanly on intentional Disconnect.
            await kill_switch.deactivate()

        connection_state.set_disconnected()

        final_status = (
            "blocked" if kill_switch_pref.get("isActive", False) else "disconnected"
        )
        if final_status == "blocked":
            connection_state.set_blocked()

        settings.setSetting(
            "connectionState",
            {
                "status": final_status,
                "disconnectedAt": int(time.time()),
            },
        )
        settings.commit()

        return create_success_response({"status": final_status})

    async def toggle_connection(self, enable: bool) -> Dict[str, Any]:
        """
        Toggle proxy connection on/off.

        Args:
            enable: True to connect, False to disconnect

        Returns:
            {
                'success': bool,
                'status': str,  # 'connected', 'disconnected', 'error'
                'error': str | None,
                'processId': int | None
            }
        """
        connection_state = get_connection_state()

        try:
            if enable:
                # Fast-fail overlapping connect attempts instead of queueing.
                if (
                    getattr(self, "_connect_in_progress", False)
                    or self._get_connection_lock().locked()
                ):
                    return create_error_response(
                        ErrorCode.CONNECTION_ACTIVE,
                        "Connection attempt already in progress.",
                    )

                self._connect_in_progress = True
                connect_gen = getattr(self, "_connect_generation", 0)
                try:
                    # Ensure required binary OUTSIDE _connection_lock so
                    # Disconnect or _unload can cancel a slow download cleanly.
                    config = settings.getSetting("vlessConfig", None)
                    if config and config.get("isValid", False):
                        required_core = config.get("core") or core_for_protocol(
                            config.get("protocol", "vless")
                        )
                        if required_core == "sing-box":
                            task = asyncio.create_task(self._ensure_singbox_binary())
                            self._pending_binary_task = task
                            try:
                                ensure_result = await task
                            except asyncio.CancelledError:
                                current = asyncio.current_task()
                                if current is not None and current.cancelling():
                                    task.cancel()
                                    raise
                                if (
                                    connection_state.status
                                    == ConnectionStatus.CONNECTING
                                ):
                                    connection_state.set_disconnected()
                                return create_success_response(
                                    {"status": "disconnected"}
                                )
                            finally:
                                if getattr(self, "_pending_binary_task", None) is task:
                                    self._pending_binary_task = None

                            if not ensure_result.get("success"):
                                protocol = config.get("protocol", "this protocol")
                                err_msg = _singbox_failure_message(
                                    ensure_result,
                                    protocol,
                                    Path(singbox_manager.binary_path),
                                )
                                if err_msg is not None:
                                    async with self._get_connection_lock():
                                        connection_state.set_error(
                                            err_msg, ErrorCode.PROCESS_FAILED
                                        )
                                    return create_error_response(
                                        ErrorCode.PROCESS_FAILED, err_msg
                                    )
                        else:
                            xray_task = getattr(self, "_xray_ensure_task", None)
                            xray_running = xray_task is not None and not xray_task.done()
                            need_xray = xray_running or not _xray_is_up_to_date(
                                Path(xray_manager.xray_binary_path)
                            )
                            if need_xray:
                                async def _ensure_or_wait_xray() -> Any:
                                    if xray_running:
                                        return await asyncio.shield(xray_task)
                                    return await self._ensure_xray_binary()

                                task = asyncio.create_task(_ensure_or_wait_xray())
                                self._pending_binary_task = task
                                try:
                                    ensure_result = await task
                                except asyncio.CancelledError:
                                    current = asyncio.current_task()
                                    if current is not None and current.cancelling():
                                        task.cancel()
                                        raise
                                    if (
                                        connection_state.status
                                        == ConnectionStatus.CONNECTING
                                    ):
                                        connection_state.set_disconnected()
                                    return create_success_response(
                                        {"status": "disconnected"}
                                    )
                                finally:
                                    if (
                                        getattr(self, "_pending_binary_task", None)
                                        is task
                                    ):
                                        self._pending_binary_task = None

                                if isinstance(
                                    ensure_result, dict
                                ) and not ensure_result.get("success"):
                                    xray_path = Path(xray_manager.xray_binary_path)
                                    if _xray_offline_fallback_available(xray_path):
                                        print(
                                            "Xray Decky Plugin: xray-core upgrade failed "
                                            f"({ensure_result.get('error', 'unknown error')}); "
                                            f"continuing with existing binary at {xray_path}"
                                        )
                                    else:
                                        msg = (
                                            "xray-core binary could not be downloaded: "
                                            f"{ensure_result.get('error', 'unknown error')}. "
                                            "Check the network connection and try again."
                                        )
                                        async with self._get_connection_lock():
                                            connection_state.set_error(
                                                msg, ErrorCode.PROCESS_FAILED
                                            )
                                        return create_error_response(
                                            ErrorCode.PROCESS_FAILED, msg
                                        )

                    async with self._get_connection_lock():
                        # If Disconnect or teardown ran while the download was
                        # finishing, honor it instead of starting the core.
                        if getattr(self, "_connect_generation", 0) != connect_gen:
                            return create_success_response({"status": "disconnected"})
                        return await self._connect_locked()
                finally:
                    self._connect_in_progress = False
            else:
                # Disconnect: cancel any in-flight binary download first so we
                # never wait on a 300s download before disconnecting.
                self._connect_generation = getattr(self, "_connect_generation", 0) + 1
                await self._cancel_task_attr("_pending_binary_task")
                async with self._get_connection_lock():
                    return await self._disconnect_locked()

        except Exception as e:
            connection_state.set_error(
                f"Connection error: {str(e)}", ErrorCode.UNKNOWN_ERROR
            )
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Connection error: {str(e)}"
            )

    async def get_traffic_stats(self) -> Dict[str, Any]:
        """
        Current traffic totals and speeds from the xray StatsService.

        Returns:
            {
                'success': bool,
                'available': bool,   # stats API reachable
                'uplink': int, 'downlink': int,          # cumulative bytes
                'uplinkSpeed': int, 'downlinkSpeed': int  # bytes/second
            }
        """
        zeros = {
            "available": False,
            "uplink": 0,
            "downlink": 0,
            "uplinkSpeed": 0,
            "downlinkSpeed": 0,
        }
        try:
            connection_state = get_connection_state()
            # Stats come from xray's StatsService only; a sing-box connection
            # (hysteria2/tuic) reports stats as unavailable for now.
            if (
                connection_state.status != ConnectionStatus.CONNECTED
                or not xray_manager.is_running()
            ):
                return create_success_response(zeros)
            sample = await traffic_stats.sample(xray_manager.xray_binary_path)
            if sample is None:
                return create_success_response(zeros)
            return create_success_response({"available": True, **sample})
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Stats query failed: {str(e)}"
            )

    async def handle_resume(self) -> Dict[str, Any]:
        """
        Called by the frontend when the Deck resumes from suspend.

        Suspend/resume (and Wi-Fi roaming) is a top real-world failure source:
        the TUN default route can vanish while xray-core keeps running, and a
        core that died during suspend needs to be brought back. The supervisor
        already handles the dead-process case the moment it happens; this hook
        repairs the routing side.

        Returns:
            {'success': bool, 'checked': bool, 'routeRestored': bool}
        """
        async with self._get_connection_lock():
            try:
                connection_state = get_connection_state()
                if connection_state.status not in (
                    ConnectionStatus.CONNECTED,
                    ConnectionStatus.CONNECTING,
                ):
                    return create_success_response({"checked": False})

                route_restored = False
                tun_pref = settings.getSetting("tunMode", {})
                if tun_pref.get("enabled", False) and active_core_manager.is_running():
                    route_result = await tun_manager.ensure_system_route()
                    route_restored = bool(route_result.get("restored", False))
                    if not route_result.get("success", False):
                        print(
                            "Xray Decky Plugin: TUN route repair after resume "
                            f"failed: {route_result.get('error', 'Unknown')}"
                        )
                    elif route_restored:
                        print(
                            "Xray Decky Plugin: TUN default route restored after resume"
                        )

                return create_success_response(
                    {"checked": True, "routeRestored": route_restored}
                )
            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR, f"Resume handling failed: {str(e)}"
                )

    async def get_connection_status(self) -> Dict[str, Any]:
        """
        Get current connection status (pure read-only; crash detection and
        recovery belong exclusively to ``XraySupervisor``).

        Returns:
            {
                'status': str,  # 'disconnected', 'connecting', 'connected', 'error', 'blocked'
                'connectedAt': int | None,  # Unix timestamp
                'errorMessage': str | None,
                'processId': int | None,
                'uptime': int | None  # Seconds
            }
        """
        return get_connection_state().to_dict()

    # Kill Switch Management
    async def toggle_kill_switch(self, enabled: bool) -> Dict[str, Any]:
        """
        Toggle kill switch preference.

        When toggled ON during a live TUN connection, immediately arms
        XRAY_KILLSWITCH and re-asserts XRAY_TUN_IPV6_BLOCK at ip6tables OUTPUT 1.
        When toggled OFF during a live connection, disarms without stopping the
        running proxy core.
        """
        async with self._get_connection_lock():
            try:
                connection_state = get_connection_state()
                tun_pref = settings.getSetting("tunMode", {})
                kill_switch_pref = settings.getSetting("killSwitch", {})

                if enabled:
                    if (
                        connection_state.status == ConnectionStatus.CONNECTED
                        and tun_pref.get("enabled", False)
                    ):
                        ks_res = await kill_switch.activate(
                            connection_state.xray_process_id or 0
                        )
                        if not ks_res.get("success"):
                            return create_error_response(
                                ErrorCode.IPTABLES_FAILED,
                                ks_res.get("error", "Failed to arm kill switch"),
                            )
                        await tun_manager.ensure_ipv6_block_first()
                    kill_switch_pref["enabled"] = True
                    kill_switch_pref["lastEnabledAt"] = int(time.time())
                else:
                    kill_switch_pref["enabled"] = False
                    kill_switch_pref["lastDisabledAt"] = int(time.time())
                    if (
                        kill_switch_pref.get("isActive", False)
                        or kill_switch.is_active
                    ):
                        if connection_state.status != ConnectionStatus.CONNECTED:
                            await self._stop_supervisor()
                            await active_core_manager.stop()
                        deact_res = await kill_switch.deactivate()
                        if not deact_res.get("success"):
                            return create_error_response(
                                ErrorCode.IPTABLES_FAILED,
                                deact_res.get(
                                    "error", "Failed to deactivate kill switch"
                                ),
                            )
                        kill_switch_pref["isActive"] = False
                        kill_switch_pref["deactivatedAt"] = int(time.time())

                        if connection_state.status == ConnectionStatus.BLOCKED:
                            connection_state.set_disconnected()
                            settings.setSetting(
                                "connectionState",
                                {
                                    "status": "disconnected",
                                    "disconnectedAt": int(time.time()),
                                },
                            )

                settings.setSetting("killSwitch", kill_switch_pref)
                settings.commit()

                return create_success_response({"enabled": enabled})

            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR, f"Failed to toggle kill switch: {str(e)}"
                )

    async def get_kill_switch_status(self) -> Dict[str, Any]:
        """
        Get kill switch preference, active-blocking state, and proactive-armed state.

        Returns:
            {
                'enabled': bool,
                'isActive': bool,   # True ONLY when blocking user traffic (BLOCKED)
                'armed': bool,      # True while proactively armed during CONNECTED TUN
                'activatedAt': int | None
            }
        """
        try:
            kill_switch_pref = settings.getSetting("killSwitch", {})
            enabled = bool(kill_switch_pref.get("enabled", False))
            activated_at = kill_switch_pref.get("activatedAt")

            connection_state = get_connection_state()
            is_connected = connection_state.status == ConnectionStatus.CONNECTED
            is_blocking = not is_connected and (
                connection_state.status == ConnectionStatus.BLOCKED
                or bool(kill_switch_pref.get("isActive", False))
            )
            is_armed = bool(kill_switch.is_active and is_connected)

            return {
                "enabled": enabled,
                "isActive": is_blocking,
                "armed": is_armed,
                "activatedAt": activated_at if is_blocking else None,
            }

        except Exception as e:
            return {
                "enabled": False,
                "isActive": False,
                "armed": False,
                "error": str(e),
            }

    async def deactivate_kill_switch(self) -> Dict[str, Any]:
        """
        Manually deactivate kill switch (when user reconnects or disables).

        Serialized under ``_get_connection_lock()`` so an in-flight supervisor
        ``restart()`` either finishes cleanly to CONNECTED (in which case
        supervision stays active) or, if still BLOCKED, supervision is stopped
        and any leftover core handle/config is released before deactivating.

        Returns:
            {
                'success': bool,
                'error': str | None
            }
        """
        async with self._get_connection_lock():
            try:
                connection_state = get_connection_state()
                if connection_state.status == ConnectionStatus.CONNECTED:
                    # Supervisor already recovered to a live connection; keep
                    # supervision intact and clear any stale blocking flag
                    # (preserving proactive TUN arming when enabled).
                    kill_switch_pref = settings.getSetting("killSwitch", {})
                    tun_pref = settings.getSetting("tunMode", {})
                    keep_proactive = bool(
                        tun_pref.get("enabled", False)
                        and kill_switch_pref.get("enabled", False)
                    )
                    if kill_switch_pref.get("isActive", False):
                        if not keep_proactive:
                            result = await kill_switch.deactivate()
                            if not result.get("success"):
                                return create_error_response(
                                    ErrorCode.IPTABLES_FAILED,
                                    result.get(
                                        "error", "Failed to deactivate kill switch"
                                    ),
                                )
                        kill_switch_pref["isActive"] = False
                        kill_switch_pref["deactivatedAt"] = int(time.time())
                        settings.setSetting("killSwitch", kill_switch_pref)
                        settings.commit()
                    return create_success_response()

                await self._stop_supervisor()
                await active_core_manager.stop()
                result = await kill_switch.deactivate()

                if result.get("success"):
                    kill_switch_pref = settings.getSetting("killSwitch", {})
                    kill_switch_pref["isActive"] = False
                    kill_switch_pref["deactivatedAt"] = int(time.time())
                    settings.setSetting("killSwitch", kill_switch_pref)

                    # Update connection state if blocked
                    if connection_state.status == ConnectionStatus.BLOCKED:
                        connection_state.set_disconnected()
                        settings.setSetting(
                            "connectionState",
                            {
                                "status": "disconnected",
                                "disconnectedAt": int(time.time()),
                            },
                        )

                    settings.commit()
                    return create_success_response()
                else:
                    return create_error_response(
                        ErrorCode.IPTABLES_FAILED,
                        result.get("error", "Failed to deactivate kill switch"),
                    )

            except Exception as e:
                return create_error_response(
                    ErrorCode.UNKNOWN_ERROR,
                    f"Failed to deactivate kill switch: {str(e)}",
                )

    # System Proxy Management
    async def toggle_system_proxy(self, enabled: bool) -> Dict[str, Any]:
        """
        Toggle system proxy preference. When enabled, configures system to use
        local SOCKS/HTTP proxy (gsettings for GNOME, kwriteconfig5 for KDE).

        Args:
            enabled: True to enable, False to disable

        Returns:
            {
                'success': bool,
                'enabled': bool,
                'error': str | None
            }
        """
        try:
            system_proxy_pref = settings.getSetting("systemProxy", {})

            if enabled:
                # Check if connected - system proxy only works when xray is running
                connection_state = get_connection_state()
                if connection_state.status != ConnectionStatus.CONNECTED:
                    return create_error_response(
                        ErrorCode.NOT_CONNECTED,
                        "System proxy requires active connection. Please connect first.",
                    )

                # Set system proxy (SOCKS 10808, HTTP 10809)
                result = await system_proxy_manager.set_system_proxy(
                    socks_port=10808, http_port=10809
                )

                if not result.get("success"):
                    return create_error_response(
                        ErrorCode.UNKNOWN_ERROR,
                        result.get("error", "Failed to set system proxy"),
                    )

                system_proxy_pref["enabled"] = True
                system_proxy_pref["lastEnabledAt"] = int(time.time())
                system_proxy_pref["socksPort"] = 10808
                system_proxy_pref["httpPort"] = 10809
            else:
                # Clear system proxy
                await system_proxy_manager.clear_system_proxy()
                system_proxy_pref["enabled"] = False
                system_proxy_pref["lastDisabledAt"] = int(time.time())

            settings.setSetting("systemProxy", system_proxy_pref)
            settings.commit()

            return create_success_response(
                {
                    "enabled": enabled,
                    "socksPort": 10808 if enabled else None,
                    "httpPort": 10809 if enabled else None,
                }
            )

        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to toggle system proxy: {str(e)}"
            )

    async def get_system_proxy_status(self) -> Dict[str, Any]:
        """
        Get system proxy preference and status.

        Returns:
            {
                'enabled': bool,
                'isActive': bool,
                'socksPort': int | None,
                'httpPort': int | None
            }
        """
        try:
            system_proxy_pref = settings.getSetting("systemProxy", {})
            enabled = system_proxy_pref.get("enabled", False)

            # Get actual status from manager
            manager_status = system_proxy_manager.get_status()
            is_active = manager_status.get("isActive", False)

            return {
                "enabled": enabled,
                "isActive": is_active,
                "socksPort": manager_status.get("socksPort"),
                "httpPort": manager_status.get("httpPort"),
                "address": manager_status.get("address"),
            }

        except Exception as e:
            return {"enabled": False, "isActive": False, "error": str(e)}

    # Subscription HWID Management (Issue #93)
    async def get_hwid_status(self) -> Dict[str, Any]:
        """Return whether pseudonymous HTTPS x-hwid is enabled and its value."""
        try:
            return create_success_response(ensure_hwid_settings(settings))
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to read HWID status: {str(e)}"
            )

    async def toggle_hwid(self, enabled: bool) -> Dict[str, Any]:
        """Enable or disable attaching x-hwid to HTTPS subscription fetches."""
        try:
            if not isinstance(enabled, bool):
                return create_error_response(
                    ErrorCode.INVALID_CONFIG, "Expected boolean enabled flag"
                )
            return create_success_response(set_hwid_enabled(settings, enabled))
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to toggle HWID: {str(e)}"
            )

    async def regenerate_hwid(self) -> Dict[str, Any]:
        """Generate and persist a fresh random 32-hex pseudonymous HWID."""
        try:
            return create_success_response(regenerate_subscription_hwid(settings))
        except Exception as e:
            return create_error_response(
                ErrorCode.UNKNOWN_ERROR, f"Failed to regenerate HWID: {str(e)}"
            )
