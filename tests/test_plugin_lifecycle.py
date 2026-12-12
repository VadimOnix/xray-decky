"""Tests for Plugin connection locking, boot reconciliation, supervisor safety, and teardown."""

import asyncio
from copy import deepcopy
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from unittest.mock import AsyncMock, MagicMock

import pytest

from backend.src.connection_manager import (
    ConnectionStatus,
    get_connection_state,
    load_connection_state_from_settings,
)
from backend.src.error_codes import ErrorCode


class _FakeSettings:
    def __init__(self, **kwargs):
        self.data = {}
        self.commits = 0

    def read(self):
        pass

    def getSetting(self, key, default=None):
        return deepcopy(self.data.get(key, default))

    def setSetting(self, key, value):
        self.data[key] = deepcopy(value)

    def commit(self):
        self.commits += 1


@pytest.fixture
def plugin_module(monkeypatch, tmp_path):
    # Reset global connection state singleton cleanly before every test.
    state = get_connection_state()
    state.set_disconnected()
    state.error_message = None
    state.error_code = None

    settings_module = ModuleType("settings")
    settings_module.SettingsManager = _FakeSettings
    monkeypatch.setitem(sys.modules, "settings", settings_module)
    monkeypatch.setenv("DECKY_PLUGIN_SETTINGS_DIR", str(tmp_path))
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(tmp_path / "runtime"))

    spec = importlib.util.spec_from_file_location(
        "_xray_decky_lifecycle_tests", Path(__file__).resolve().parents[1] / "main.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # Seed a valid xray profile and a valid sing-box profile.
    module.profile_store.add(
        {
            "protocol": "vless",
            "core": "xray",
            "uuid": "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75",
            "address": "vless.example.com",
            "port": 443,
            "network": "tcp",
            "security": "tls",
            "isValid": True,
            "configType": "single",
        },
        make_active=True,
    )
    # Create a fake executable xray binary + geo files + matching version stamp
    # so unrelated lifecycle tests treat the core as up to date offline.
    from backend.src import xray_downloader

    fake_xray = tmp_path / "xray-core"
    fake_xray.write_text("#!/bin/sh\n")
    fake_xray.chmod(0o755)
    (tmp_path / "geoip.dat").write_text("geoip")
    (tmp_path / "geosite.dat").write_text("geosite")
    (tmp_path / xray_downloader.VERSION_STAMP_NAME).write_text(
        f"{xray_downloader.pinned_version()}\n"
    )
    module.xray_manager.xray_binary_path = str(fake_xray)
    return module


def test_overlapping_toggle_connection_fails_fast_with_connection_active(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_start(config_file):
        entered.set()
        await release.wait()
        return {"success": True, "processId": 1234}

    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(module.xray_manager, "start", slow_start)
    monkeypatch.setattr(module.xray_manager, "stop", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    async def scenario():
        t1 = asyncio.create_task(plugin.toggle_connection(True))
        await entered.wait()
        # Overlapping connect must fail fast instead of queueing or re-entering start.
        try:
            res2 = await asyncio.wait_for(plugin.toggle_connection(True), timeout=0.5)
        finally:
            release.set()
            res1 = await t1
        assert res2["success"] is False
        assert res2["errorCode"] == ErrorCode.CONNECTION_ACTIVE
        assert res1["success"] is True

    asyncio.run(scenario())


def test_disconnect_cancels_pending_binary_download_without_blocking(
    plugin_module, monkeypatch
):
    module = plugin_module
    # Switch active profile to sing-box (hysteria2).
    module.profile_store.add(
        {
            "protocol": "hysteria2",
            "core": "sing-box",
            "password": "pw",
            "address": "h2.example.com",
            "port": 443,
            "isValid": True,
            "configType": "single",
        },
        make_active=True,
    )
    plugin = module.Plugin()
    dl_started = asyncio.Event()
    dl_cancelled = False

    async def hanging_download():
        nonlocal dl_cancelled
        dl_started.set()
        try:
            await asyncio.sleep(60)
            return {"success": True}
        except asyncio.CancelledError:
            dl_cancelled = True
            raise

    start_mock = AsyncMock(return_value={"success": True, "processId": 99})
    monkeypatch.setattr(plugin, "_ensure_singbox_binary", hanging_download)
    monkeypatch.setattr(module.singbox_manager, "start", start_mock)
    monkeypatch.setattr(
        module.system_proxy_manager, "clear_system_proxy", AsyncMock(return_value={"success": True})
    )

    async def scenario():
        connect_task = asyncio.create_task(plugin.toggle_connection(True))
        await dl_started.wait()
        # Clicking Disconnect during a long download cancels immediately.
        disc_res = await asyncio.wait_for(plugin.toggle_connection(False), timeout=1.0)
        assert disc_res["success"] is True
        await asyncio.wait_for(connect_task, timeout=1.0)
        assert dl_cancelled is True
        start_mock.assert_not_awaited()
        assert get_connection_state().status == ConnectionStatus.DISCONNECTED

    asyncio.run(scenario())


def test_stale_connecting_inside_lock_recovers_cleanly(plugin_module, monkeypatch):
    module = plugin_module
    plugin = module.Plugin()
    # Simulate stale CONNECTING left behind with no running process.
    get_connection_state().set_connecting()

    monkeypatch.setattr(module.xray_manager, "is_running", lambda: False)
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager, "start", AsyncMock(return_value={"success": True, "processId": 555})
    )
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    res = asyncio.run(plugin.toggle_connection(True))
    assert res["success"] is True
    assert res["status"] == "connected"
    assert get_connection_state().status == ConnectionStatus.CONNECTED


def test_set_active_profile_reconnects_without_lock_reentry_deadlock(
    plugin_module, monkeypatch
):
    module = plugin_module
    p2_id = module.profile_store.add(
        {
            "protocol": "trojan",
            "core": "xray",
            "password": "pw",
            "address": "second.example.com",
            "port": 443,
            "network": "tcp",
            "security": "tls",
            "isValid": True,
            "configType": "single",
        },
        make_active=False,
    )
    plugin = module.Plugin()
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager, "start", AsyncMock(return_value={"success": True, "processId": 100})
    )
    monkeypatch.setattr(
        module.xray_manager, "stop", AsyncMock(return_value={"success": True})
    )
    monkeypatch.setattr(
        module.system_proxy_manager, "clear_system_proxy", AsyncMock(return_value={"success": True})
    )
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    async def scenario():
        res_conn = await plugin.toggle_connection(True)
        assert res_conn["success"] is True
        res_switch = await asyncio.wait_for(plugin.set_active_profile(p2_id), timeout=2.0)
        assert res_switch["success"] is True
        assert res_switch["reconnected"] is True
        assert module.profile_store.get_active_id() == p2_id

    asyncio.run(scenario())


def test_get_connection_status_is_pure_read_only(plugin_module, monkeypatch):
    module = plugin_module
    plugin = module.Plugin()
    state = get_connection_state()
    state.set_connected(9999, "/tmp/c.json", {"address": "a"})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": False})
    module.settings.setSetting("tunMode", {"enabled": True})

    ks_activate = AsyncMock(return_value={"success": True})
    tun_remove = AsyncMock(return_value={"success": True})
    core_stop = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(module.xray_manager, "is_running", lambda: False)
    monkeypatch.setattr(module.xray_manager, "stop", core_stop)
    monkeypatch.setattr(module.kill_switch, "activate", ks_activate)
    monkeypatch.setattr(module.tun_manager, "remove_system_route", tun_remove)

    status = asyncio.run(plugin.get_connection_status())
    assert status["status"] == "connected"
    ks_activate.assert_not_awaited()
    tun_remove.assert_not_awaited()
    core_stop.assert_not_awaited()


def test_boot_reconciliation_resets_live_and_unhooked_blocked_preserves_hooked_blocked(
    plugin_module, monkeypatch
):
    module = plugin_module

    # 1) load_connection_state_from_settings resets "connected" and "connecting".
    for stale in ("connected", "connecting"):
        s = _FakeSettings()
        s.setSetting("connectionState", {"status": stale})
        load_connection_state_from_settings(s)
        assert get_connection_state().status == ConnectionStatus.DISCONNECTED
        assert s.getSetting("connectionState")["status"] == "disconnected"

    # 2) _main() clears BLOCKED when firewall chain is NOT hooked (e.g. post-reboot)
    #    and calls purge_stale_configs().
    purge_mock = MagicMock(return_value=0)
    monkeypatch.setattr(module, "purge_stale_configs", purge_mock)

    plugin = module.Plugin()
    monkeypatch.setattr(plugin, "_ensure_xray_binary", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(plugin, "_start_import_server", AsyncMock())
    monkeypatch.setattr(plugin, "_subscription_refresh_loop", AsyncMock())

    module.settings.setSetting("connectionState", {"status": "blocked"})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
    monkeypatch.setattr(module.kill_switch, "is_chain_hooked", AsyncMock(return_value=False))

    asyncio.run(plugin._main())
    purge_mock.assert_called_once()
    assert get_connection_state().status == ConnectionStatus.DISCONNECTED
    assert module.settings.getSetting("killSwitch")["isActive"] is False

    # 3) _main() preserves BLOCKED when firewall chain IS still hooked (post-crash/SIGKILL).
    module.settings.setSetting("connectionState", {"status": "blocked"})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
    monkeypatch.setattr(module.kill_switch, "is_chain_hooked", AsyncMock(return_value=True))

    asyncio.run(plugin._main())
    assert get_connection_state().status == ConnectionStatus.BLOCKED


@pytest.mark.parametrize("method_name", ["_unload", "_uninstall"])
def test_unload_and_uninstall_stop_both_cores_unconditionally_and_avoid_deadlock(
    plugin_module, monkeypatch, method_name
):
    module = plugin_module
    plugin = module.Plugin()
    # Put connection state in ERROR (not CONNECTED!) to verify unconditional stop.
    get_connection_state().set_error("boom")

    xray_stop = AsyncMock(return_value={"success": True})
    singbox_stop = AsyncMock(return_value={"success": True})
    ks_deactivate = AsyncMock(return_value={"success": True})
    clear_proxy = AsyncMock(return_value={"success": True})
    rm_route = AsyncMock(return_value={"success": True})
    clean_tun = AsyncMock(return_value={"success": True})

    monkeypatch.setattr(module.xray_manager, "stop", xray_stop)
    monkeypatch.setattr(module.singbox_manager, "stop", singbox_stop)
    monkeypatch.setattr(module.kill_switch, "deactivate", ks_deactivate)
    monkeypatch.setattr(module.system_proxy_manager, "clear_system_proxy", clear_proxy)
    monkeypatch.setattr(module.tun_manager, "remove_system_route", rm_route)
    monkeypatch.setattr(module.tun_manager, "cleanup_tun_interface", clean_tun)

    order = []

    class _FakeRunner:
        async def cleanup(self):
            # Simulate an in-flight HTTP request finishing under _connection_lock
            # before AppRunner.cleanup() returns. If teardown ever acquired
            # _connection_lock before runner.cleanup(), this would deadlock.
            async with plugin._get_connection_lock():
                order.append("in_flight_handler_finished")
            order.append("runner_cleanup")

    async def scenario():
        plugin._import_runner = _FakeRunner()
        plugin._pending_binary_task = asyncio.create_task(asyncio.sleep(60))
        plugin._refresh_task = asyncio.create_task(asyncio.sleep(60))
        await asyncio.wait_for(getattr(plugin, method_name)(), timeout=2.0)

        assert order == ["in_flight_handler_finished", "runner_cleanup"]
        assert plugin._import_runner is None
        assert plugin._pending_binary_task is None
        assert plugin._refresh_task is None
        xray_stop.assert_awaited_once()
        singbox_stop.assert_awaited_once()
        ks_deactivate.assert_awaited_once()
        clear_proxy.assert_awaited_once()
        rm_route.assert_awaited_once()
        clean_tun.assert_awaited_once()
        assert get_connection_state().status == ConnectionStatus.DISCONNECTED

    asyncio.run(scenario())


def test_supervisor_restart_fails_closed_on_tun_route_failure_and_on_gave_up_clears_proxy(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
    module.settings.setSetting("systemProxy", {"enabled": True})

    stop_mock = AsyncMock(return_value={"success": True})
    ks_deactivate = AsyncMock(return_value={"success": True})
    clear_proxy = AsyncMock(return_value={"success": True})
    rm_route = AsyncMock(return_value={"success": True})
    clean_tun = AsyncMock(return_value={"success": True})

    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager, "start", AsyncMock(return_value={"success": True, "processId": 77})
    )
    monkeypatch.setattr(module.xray_manager, "stop", stop_mock)
    monkeypatch.setattr(
        module.tun_manager, "get_physical_interface", AsyncMock(return_value="wlan0")
    )
    monkeypatch.setattr(
        module.tun_manager,
        "setup_system_route",
        AsyncMock(return_value={"success": False, "error": "route failed"}),
    )
    monkeypatch.setattr(module.tun_manager, "remove_system_route", rm_route)
    monkeypatch.setattr(module.tun_manager, "cleanup_tun_interface", clean_tun)
    monkeypatch.setattr(module.kill_switch, "deactivate", ks_deactivate)
    monkeypatch.setattr(module.system_proxy_manager, "clear_system_proxy", clear_proxy)

    captured = {}

    class _CaptureSupervisor:
        def __init__(self, **kwargs):
            captured.update(kwargs)

        def start(self):
            pass

        async def stop(self):
            pass

    monkeypatch.setattr(module, "XraySupervisor", _CaptureSupervisor)

    async def scenario():
        plugin._start_supervisor({"address": "a"}, tun_mode=True, manager=module.xray_manager)

        # restart() must fail closed when setup_system_route fails.
        ok = await captured["restart"]()
        assert ok is False
        stop_mock.assert_awaited()
        ks_deactivate.assert_not_awaited()
        assert get_connection_state().status != ConnectionStatus.CONNECTED

        # on_gave_up() must clear system proxy & TUN route and keep BLOCKED.
        await captured["on_gave_up"]()
        clear_proxy.assert_awaited_once()
        rm_route.assert_awaited_once()
        clean_tun.assert_awaited_once()
        assert module.settings.getSetting("systemProxy")["enabled"] is False
        assert get_connection_state().status == ConnectionStatus.BLOCKED

    asyncio.run(scenario())


def test_deactivate_kill_switch_stops_supervisor_and_never_orphans_core(
    plugin_module, monkeypatch, tmp_path
):
    """
    Regression test for Unblock/restart race:
    When the supervisor's restart() is mid-start (inside manager.start()'s 0.5s
    wait) and the user clicks Unblock (deactivate_kill_switch()), the core must
    NEVER be orphaned while state becomes DISCONNECTED, and a recovered
    CONNECTED session must never lose its supervisor.
    """
    module = plugin_module
    plugin = module.Plugin()

    # Real sleeping fake core so we verify an actual OS process is never orphaned.
    fake_core = tmp_path / "sleep-core"
    fake_core.write_text("#!/bin/sh\nexec sleep 30\n")
    fake_core.chmod(0o755)
    module.xray_manager.xray_binary_path = str(fake_core)

    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
    get_connection_state().set_blocked()

    monkeypatch.setattr(
        module.kill_switch, "deactivate", AsyncMock(return_value={"success": True})
    )

    # Case 1: Supervisor's restart() runs while Unblock arrives 0.15s later.
    # Because deactivate_kill_switch() waits on _connection_lock instead of
    # cancelling restart() mid-start, restart() either finishes cleanly to
    # CONNECTED (keeping supervisor alive) OR if BLOCKED, Unblock stops both
    # supervisor and core. In NEITHER outcome can a core be running while
    # connection_state is DISCONNECTED.
    captured = {}

    class _RaceSupervisor:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self._task = None
            self.stopped = False

        def start(self):
            self._task = asyncio.create_task(captured["restart"]())

        async def stop(self):
            self.stopped = True
            if self._task and not self._task.done():
                self._task.cancel()
                try:
                    await self._task
                except (asyncio.CancelledError, Exception):
                    pass

    monkeypatch.setattr(module, "XraySupervisor", _RaceSupervisor)

    async def scenario_race():
        profile = module.profile_store.get_active()
        plugin._start_supervisor(profile, tun_mode=False, manager=module.xray_manager)
        # Land Unblock right during xray_manager.start()'s 0.5 s startup wait.
        await asyncio.sleep(0.15)
        res = await plugin.deactivate_kill_switch()
        assert res["success"] is True

        state = get_connection_state().status
        running = module.xray_manager.is_running()
        # Invariant 1: Never DISCONNECTED with an orphaned running core.
        assert not (running and state == ConnectionStatus.DISCONNECTED)
        # Invariant 2: If restart() won and reached CONNECTED, supervisor stayed alive.
        if state == ConnectionStatus.CONNECTED:
            assert running is True
            assert plugin._supervisor is not None
            assert not plugin._supervisor.stopped
        await plugin._unload()

    asyncio.run(scenario_race())

    # Case 2: While still BLOCKED (supervisor in backoff sleep), Unblock stops
    # supervisor, cleans any dead handle/config, and deactivates kill switch.
    async def scenario_blocked():
        get_connection_state().set_blocked()
        module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
        sup_stopped = False

        class _SleepingSupervisor:
            async def stop(self):
                nonlocal sup_stopped
                sup_stopped = True

        plugin._supervisor = _SleepingSupervisor()
        stop_core = AsyncMock(return_value={"success": True})
        monkeypatch.setattr(module.xray_manager, "stop", stop_core)
        module.active_core_manager = module.xray_manager

        res = await plugin.deactivate_kill_switch()
        assert res["success"] is True
        assert sup_stopped is True
        stop_core.assert_awaited_once()
        assert get_connection_state().status == ConnectionStatus.DISCONNECTED

    asyncio.run(scenario_blocked())


def test_import_vless_config_rotates_import_token(plugin_module, monkeypatch):
    """QAM paste and /api/v1/import (both via import_vless_config) must rotate importToken."""
    module = plugin_module
    plugin = module.Plugin()
    monkeypatch.setattr(module, "_get_lan_ip", lambda: "192.168.1.50")

    url_before = asyncio.run(plugin.get_import_server_url())
    tok_before = url_before["token"]

    res = asyncio.run(
        plugin.import_vless_config("trojan://pw@rotated.example.com:443?security=tls")
    )
    assert res["success"] is True

    url_after = asyncio.run(plugin.get_import_server_url())
    assert url_after["token"] != tok_before

    # Failed import must NOT rotate the token.
    tok_mid = url_after["token"]
    bad_res = asyncio.run(plugin.import_vless_config("not-a-valid-link"))
    assert bad_res["success"] is False
    assert asyncio.run(plugin.get_import_server_url())["token"] == tok_mid


def test_reset_vless_config_rotates_import_token_and_get_import_url_returns_token(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    monkeypatch.setattr(
        module.system_proxy_manager, "clear_system_proxy", AsyncMock(return_value={"success": True})
    )

    url1 = asyncio.run(plugin.get_import_server_url())
    assert url1["path"] == "/import"
    assert isinstance(url1.get("token"), str) and len(url1["token"]) >= 16

    res = asyncio.run(plugin.reset_vless_config())
    assert res["success"] is True

    url2 = asyncio.run(plugin.get_import_server_url())
    assert url2["token"] != url1["token"]


def test_unused_settings_rpcs_removed(plugin_module):
    plugin_cls = plugin_module.Plugin
    for name in (
        "settings_read",
        "settings_commit",
        "settings_getSetting",
        "settings_setSetting",
    ):
        assert not hasattr(plugin_cls, name), f"{name} should be removed"


def test_get_tun_mode_status_caches_unprivileged_check_across_polls(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    calls = 0

    async def fake_check(force=False):
        nonlocal calls
        calls += 1
        module.tun_manager.last_check = 123.0
        module.tun_manager.has_privileges = False
        return {"hasPrivileges": False, "error": "no cap"}

    monkeypatch.setattr(module.tun_manager, "check_privileges", fake_check)
    module.tun_manager.last_check = None

    async def scenario():
        for _ in range(5):
            st = await plugin.get_tun_mode_status()
            assert st["hasPrivileges"] is False

    asyncio.run(scenario())
    # Must NOT re-check every poll even when hasPrivileges is False.
    assert calls == 1
    assert module.settings.getSetting("tunMode")["privilegeCheckAt"] > 0


def test_main_does_not_block_on_slow_xray_download(plugin_module, monkeypatch):
    """
    _main() must return immediately and start the HTTPS server while xray-core
    downloads in a background task; toggle_connection(True) awaits it outside
    _connection_lock, and _unload() cancels it cleanly.
    """
    module = plugin_module
    plugin = module.Plugin()
    dl_started = asyncio.Event()
    dl_release = asyncio.Event()
    server_started = False

    async def slow_ensure():
        dl_started.set()
        await dl_release.wait()
        return {"success": True, "alreadyPresent": True}

    async def fake_start_server():
        nonlocal server_started
        server_started = True

    monkeypatch.setattr(plugin, "_ensure_xray_binary", slow_ensure)
    monkeypatch.setattr(plugin, "_start_import_server", fake_start_server)
    monkeypatch.setattr(plugin, "_subscription_refresh_loop", AsyncMock())
    monkeypatch.setattr(
        module.kill_switch, "deactivate", AsyncMock(return_value={"success": True})
    )
    monkeypatch.setattr(
        module.system_proxy_manager,
        "clear_system_proxy",
        AsyncMock(return_value={"success": True}),
    )
    monkeypatch.setattr(
        module.tun_manager, "remove_system_route", AsyncMock(return_value={"success": True})
    )
    monkeypatch.setattr(
        module.tun_manager, "cleanup_tun_interface", AsyncMock(return_value={"success": True})
    )

    async def scenario():
        # _main() must NOT block on slow_ensure().
        await asyncio.wait_for(plugin._main(), timeout=0.5)
        assert server_started is True
        await asyncio.wait_for(dl_started.wait(), timeout=0.5)
        assert plugin._xray_ensure_task is not None
        assert not plugin._xray_ensure_task.done()

        # Calling toggle_connection(True) while _xray_ensure_task is running
        # awaits it outside _connection_lock; Disconnect cancels the wait without
        # cancelling the shielded background ensure task.
        conn_task = asyncio.create_task(plugin.toggle_connection(True))
        await asyncio.sleep(0.05)
        assert not plugin._get_connection_lock().locked()
        disc = await asyncio.wait_for(plugin.toggle_connection(False), timeout=1.0)
        assert disc["success"] is True
        await asyncio.wait_for(conn_task, timeout=1.0)
        assert not plugin._xray_ensure_task.done()

        # _unload() must cancel the background ensure task cleanly without hanging.
        await asyncio.wait_for(plugin._unload(), timeout=1.0)
        assert plugin._xray_ensure_task is None

    asyncio.run(scenario())


def test_connect_retries_xray_download_after_offline_boot_failure(
    plugin_module, monkeypatch, tmp_path
):
    """
    After an offline boot where _xray_ensure_task already finished with failure
    and xray-core is still missing, toggle_connection(True) must retry
    _ensure_xray_binary() outside _connection_lock and connect once recovered.
    """
    module = plugin_module
    plugin = module.Plugin()

    missing_path = tmp_path / "missing-xray-core"
    module.xray_manager.xray_binary_path = str(missing_path)

    attempts = 0

    async def ensure_side_effect():
        nonlocal attempts
        attempts += 1
        assert not plugin._get_connection_lock().locked()
        if attempts == 1:
            return {"success": False, "error": "offline at boot"}
        # Second attempt succeeds once Wi-Fi is online and writes the binary.
        missing_path.write_text("#!/bin/sh\n")
        missing_path.chmod(0o755)
        return {"success": True, "path": str(missing_path)}

    monkeypatch.setattr(plugin, "_ensure_xray_binary", ensure_side_effect)
    monkeypatch.setattr(plugin, "_start_import_server", AsyncMock())
    monkeypatch.setattr(plugin, "_subscription_refresh_loop", AsyncMock())
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager,
        "start",
        AsyncMock(return_value={"success": True, "processId": 4242}),
    )
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    async def scenario():
        await plugin._main()
        # Let the initial offline boot task complete and fail.
        await plugin._xray_ensure_task
        assert attempts == 1
        assert not missing_path.exists()

        # User hits Connect after Wi-Fi connects -> retries download & connects!
        res = await plugin.toggle_connection(True)
        assert res["success"] is True
        assert res["status"] == "connected"
        assert attempts == 2
        assert missing_path.exists()

        # Clean up background refresh task.
        await plugin._cancel_task_attr("_refresh_task")

    asyncio.run(scenario())


def test_resolve_paths_prefer_pinned_version_over_stale_bundled(
    plugin_module, tmp_path, monkeypatch
):
    module = plugin_module
    from backend.src import singbox_downloader, xray_downloader

    plugin_dir = tmp_path / "plugin"
    runtime_dir = tmp_path / "rt"
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(runtime_dir))

    # 1) Stale bundled xray-core vs up-to-date persistent xray-core -> pick persistent
    bundled_bin = plugin_dir / "bin"
    bundled_bin.mkdir(parents=True)
    (bundled_bin / "xray-core").write_text("#!/bin/sh\n")
    (bundled_bin / "xray-core").chmod(0o755)
    (bundled_bin / "geoip.dat").write_text("a")
    (bundled_bin / "geosite.dat").write_text("b")
    (bundled_bin / xray_downloader.VERSION_STAMP_NAME).write_text("v26.3.27\n")

    persist_bin = runtime_dir / "bin"
    persist_bin.mkdir(parents=True)
    (persist_bin / "xray-core").write_text("#!/bin/sh\n")
    (persist_bin / "xray-core").chmod(0o755)
    (persist_bin / "geoip.dat").write_text("a")
    (persist_bin / "geosite.dat").write_text("b")
    (persist_bin / xray_downloader.VERSION_STAMP_NAME).write_text(
        f"{xray_downloader.pinned_version()}\n"
    )

    assert module._resolve_xray_path(plugin_dir) == str(persist_bin / "xray-core")

    # 2) Neither matches pin, only bundled executable exists -> pick bundled (not missing path)
    (persist_bin / "xray-core").unlink()
    assert module._resolve_xray_path(plugin_dir) == str(bundled_bin / "xray-core")

    # 3) Same for sing-box: stale bundled vs pinned persistent -> pick persistent
    (bundled_bin / "sing-box").write_text("#!/bin/sh\n")
    (bundled_bin / "sing-box").chmod(0o755)
    (bundled_bin / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.11.15\n")

    (persist_bin / "sing-box").write_text("#!/bin/sh\n")
    (persist_bin / "sing-box").chmod(0o755)
    (persist_bin / singbox_downloader.VERSION_STAMP_NAME).write_text(
        f"{singbox_downloader.pinned_version()}\n"
    )
    assert module._resolve_singbox_path(plugin_dir) == str(persist_bin / "sing-box")


def test_ensure_binary_retries_persistent_dir_on_target_dir_error(
    plugin_module, tmp_path, monkeypatch
):
    module = plugin_module
    from backend.src import singbox_downloader, xray_downloader

    plugin = module.Plugin()
    ro_bin = tmp_path / "readonly-plugin" / "bin"
    ro_bin.mkdir(parents=True)
    persist_dir = module._persistent_xray_dir(module.PLUGIN_DIR)

    # Xray retry on TARGET_DIR_ERROR
    module.xray_manager.xray_binary_path = str(ro_bin / "xray-core")
    xray_calls = []

    def fake_ensure_xray(path: Path):
        xray_calls.append(Path(path))
        if Path(path).parent == ro_bin:
            return {
                "success": False,
                "error": "read-only",
                "errorCode": "TARGET_DIR_ERROR",
            }
        return {"success": True, "version": "v26.11.9", "path": str(path)}

    monkeypatch.setattr(xray_downloader, "ensure_xray_binary", fake_ensure_xray)
    res_xr = asyncio.run(plugin._ensure_xray_binary())
    assert res_xr["success"] is True
    assert xray_calls == [ro_bin / "xray-core", persist_dir / "xray-core"]
    assert module.xray_manager.xray_binary_path == str(persist_dir / "xray-core")

    # sing-box retry on TARGET_DIR_ERROR
    module.singbox_manager.binary_path = str(ro_bin / "sing-box")
    sb_calls = []

    def fake_ensure_sb(path: Path):
        sb_calls.append(Path(path))
        if Path(path).parent == ro_bin:
            return {
                "success": False,
                "error": "read-only",
                "errorCode": "TARGET_DIR_ERROR",
            }
        return {"success": True, "version": "v1.14.9", "path": str(path)}

    monkeypatch.setattr(singbox_downloader, "ensure_singbox_binary", fake_ensure_sb)
    res_sb = asyncio.run(plugin._ensure_singbox_binary())
    assert res_sb["success"] is True
    assert sb_calls == [ro_bin / "sing-box", persist_dir / "sing-box"]
    assert module.singbox_manager.binary_path == str(persist_dir / "sing-box")


def test_connect_allows_offline_fallback_on_older_xray_binary(
    plugin_module, tmp_path, monkeypatch
):
    module = plugin_module
    from backend.src import xray_downloader

    plugin = module.Plugin()
    old_dir = tmp_path / "old-xray"
    old_dir.mkdir()
    old_bin = old_dir / "xray-core"
    old_bin.write_text("#!/bin/sh\n")
    old_bin.chmod(0o755)
    (old_dir / "geoip.dat").write_text("g")
    (old_dir / "geosite.dat").write_text("s")
    (old_dir / xray_downloader.VERSION_STAMP_NAME).write_text("v26.3.27\n")
    module.xray_manager.xray_binary_path = str(old_bin)

    ensure_mock = AsyncMock(
        return_value={"success": False, "error": "offline", "errorCode": "DOWNLOAD_FAILED"}
    )
    start_mock = AsyncMock(return_value={"success": True, "processId": 31337})
    monkeypatch.setattr(plugin, "_ensure_xray_binary", ensure_mock)
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(module.xray_manager, "start", start_mock)
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    res = asyncio.run(plugin.toggle_connection(True))
    assert res["success"] is True, res
    assert res["status"] == "connected"
    ensure_mock.assert_awaited_once()
    start_mock.assert_awaited_once()


def test_connect_refuses_pre_1_12_singbox_when_upgrade_fails_and_allows_compatible_offline(
    plugin_module, tmp_path, monkeypatch
):
    module = plugin_module
    from backend.src import singbox_downloader

    module.profile_store.add(
        {
            "protocol": "hysteria2",
            "core": "sing-box",
            "password": "pw",
            "address": "h2.example.com",
            "port": 443,
            "isValid": True,
            "configType": "single",
        },
        make_active=True,
    )
    plugin = module.Plugin()
    sb_dir = tmp_path / "sb"
    sb_dir.mkdir()
    sb_bin = sb_dir / "sing-box"
    sb_bin.write_text("#!/bin/sh\n")
    sb_bin.chmod(0o755)
    module.singbox_manager.binary_path = str(sb_bin)

    monkeypatch.setattr(
        plugin,
        "_ensure_singbox_binary",
        AsyncMock(
            return_value={
                "success": False,
                "error": "offline",
                "errorCode": "DOWNLOAD_FAILED",
            }
        ),
    )
    start_mock = AsyncMock(return_value={"success": True, "processId": 888})
    monkeypatch.setattr(module.singbox_manager, "generate_config", lambda *a: "/tmp/s.json")
    monkeypatch.setattr(module.singbox_manager, "start", start_mock)
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    # 1) Legacy cached v1.11.15 -> MUST refuse to start with actionable update message.
    (sb_dir / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.11.15\n")
    res_legacy = asyncio.run(plugin.toggle_connection(True))
    assert res_legacy["success"] is False
    assert res_legacy["errorCode"] == ErrorCode.PROCESS_FAILED
    assert "sing-box update required" in res_legacy["error"].lower()
    start_mock.assert_not_awaited()

    # 2) Compatible cached v1.12.0 -> warns and allows offline connect.
    (sb_dir / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.12.0\n")
    res_compat = asyncio.run(plugin.toggle_connection(True))
    assert res_compat["success"] is True, res_compat
    assert res_compat["status"] == "connected"
    start_mock.assert_awaited_once()


def test_set_active_profile_refuses_pre_1_12_singbox_when_upgrade_fails(
    plugin_module, tmp_path, monkeypatch
):
    module = plugin_module
    from backend.src import singbox_downloader

    sb_id = module.profile_store.add(
        {
            "protocol": "tuic",
            "core": "sing-box",
            "uuid": "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75",
            "password": "pw",
            "address": "tuic.example.com",
            "port": 443,
            "isValid": True,
            "configType": "single",
        },
        make_active=False,
    )
    plugin = module.Plugin()
    sb_dir = tmp_path / "sb-switch"
    sb_dir.mkdir()
    sb_bin = sb_dir / "sing-box"
    sb_bin.write_text("#!/bin/sh\n")
    sb_bin.chmod(0o755)
    (sb_dir / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.11.15\n")
    module.singbox_manager.binary_path = str(sb_bin)

    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager,
        "start",
        AsyncMock(return_value={"success": True, "processId": 100}),
    )
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)
    monkeypatch.setattr(
        plugin,
        "_ensure_singbox_binary",
        AsyncMock(
            return_value={
                "success": False,
                "error": "offline",
                "errorCode": "DOWNLOAD_FAILED",
            }
        ),
    )
    sb_start = AsyncMock(return_value={"success": True, "processId": 200})
    monkeypatch.setattr(module.singbox_manager, "start", sb_start)

    async def scenario():
        res_conn = await plugin.toggle_connection(True)
        assert res_conn["success"] is True
        active_before = module.profile_store.get_active_id()

        res_switch = await plugin.set_active_profile(sb_id)
        assert res_switch["success"] is False
        assert res_switch["errorCode"] == ErrorCode.PROCESS_FAILED
        assert "sing-box update required" in res_switch["error"].lower()
        assert module.profile_store.get_active_id() == active_before
        sb_start.assert_not_awaited()

    asyncio.run(scenario())


def test_proactive_tun_kill_switch_arming_status_split_and_disconnect_disarm(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    module.settings.setSetting("tunMode", {"enabled": True, "hasPrivileges": True})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": False})

    order = []

    async def fake_ks_activate(pid):
        order.append(("ks_activate", pid))
        module.kill_switch.is_active = True
        module.kill_switch.xray_process_id = pid
        return {"success": True, "activatedAt": 123}

    async def fake_ks_deactivate():
        order.append(("ks_deactivate",))
        module.kill_switch.is_active = False
        module.kill_switch.xray_process_id = None
        return {"success": True}

    async def fake_start(_cfg):
        order.append(("core_start",))
        return {"success": True, "processId": 777}

    async def fake_setup_route():
        order.append(("tun_route",))
        return {"success": True}

    monkeypatch.setattr(module.kill_switch, "activate", fake_ks_activate)
    monkeypatch.setattr(module.kill_switch, "deactivate", fake_ks_deactivate)
    monkeypatch.setattr(module.tun_manager, "get_physical_interface", AsyncMock(return_value="wlan0"))
    monkeypatch.setattr(module.tun_manager, "setup_system_route", fake_setup_route)
    monkeypatch.setattr(module.tun_manager, "remove_system_route", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.tun_manager, "cleanup_tun_interface", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.system_proxy_manager, "set_system_proxy", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.system_proxy_manager, "clear_system_proxy", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(module.xray_manager, "start", fake_start)
    monkeypatch.setattr(module.xray_manager, "stop", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    async def scenario():
        res = await plugin.toggle_connection(True)
        assert res["success"] is True
        # Kill switch armed BEFORE core start and BEFORE TUN route (so IPv6 block lands at OUTPUT 1).
        assert order == [("ks_activate", 0), ("core_start",), ("tun_route",)]
        assert module.kill_switch.is_active is True
        assert module.kill_switch.xray_process_id == 777

        # UI/API status separates armed (True) from blocking isActive (False)!
        ks_status = await plugin.get_kill_switch_status()
        assert ks_status["enabled"] is True
        assert ks_status["isActive"] is False
        assert ks_status["armed"] is True

        # Intentional Disconnect cleanly disarms proactive kill switch.
        disc = await plugin.toggle_connection(False)
        assert disc["success"] is True
        assert disc["status"] == "disconnected"
        assert ("ks_deactivate",) in order
        assert module.kill_switch.is_active is False

    asyncio.run(scenario())


def test_initial_connect_failure_rolls_back_proactive_arm_while_blocked_stays_fail_closed(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    module.settings.setSetting("tunMode", {"enabled": True, "hasPrivileges": True})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": False})

    ks_activate = AsyncMock(side_effect=lambda pid: (setattr(module.kill_switch, "is_active", True), {"success": True})[1])
    ks_deactivate = AsyncMock(side_effect=lambda: (setattr(module.kill_switch, "is_active", False), {"success": True})[1])
    monkeypatch.setattr(module.kill_switch, "activate", ks_activate)
    monkeypatch.setattr(module.kill_switch, "deactivate", ks_deactivate)
    monkeypatch.setattr(module.tun_manager, "get_physical_interface", AsyncMock(return_value="wlan0"))
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(
        module.xray_manager,
        "start",
        AsyncMock(return_value={"success": False, "error": "boom"}),
    )

    # 1) Initial connect failure from DISCONNECTED -> rolls back proactive arming!
    res1 = asyncio.run(plugin.toggle_connection(True))
    assert res1["success"] is False
    ks_deactivate.assert_awaited_once()
    assert get_connection_state().status == ConnectionStatus.ERROR

    # 2) Reconnect failure from BLOCKED -> stays fail-closed in BLOCKED, NEVER deactivates!
    ks_deactivate.reset_mock()
    module.kill_switch.is_active = True
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})
    get_connection_state().set_blocked()

    res2 = asyncio.run(plugin.toggle_connection(True))
    assert res2["success"] is False
    ks_deactivate.assert_not_awaited()
    assert get_connection_state().status == ConnectionStatus.BLOCKED
    assert module.settings.getSetting("killSwitch")["isActive"] is True
    assert module.settings.getSetting("connectionState")["status"] == "blocked"


def test_set_active_profile_keeps_armed_and_fails_closed_on_reconnect_failure(
    plugin_module, monkeypatch
):
    module = plugin_module
    p2_id = module.profile_store.add(
        {
            "protocol": "trojan",
            "core": "xray",
            "password": "pw",
            "address": "bad.example.com",
            "port": 443,
            "network": "tcp",
            "security": "tls",
            "isValid": True,
            "configType": "single",
        },
        make_active=False,
    )
    plugin = module.Plugin()
    module.settings.setSetting("tunMode", {"enabled": True, "hasPrivileges": True})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": False})

    start_calls = {"n": 0}

    async def start_once_then_fail(_cfg):
        start_calls["n"] += 1
        if start_calls["n"] == 1:
            return {"success": True, "processId": 500}
        return {"success": False, "error": "server unreachable"}

    ks_deactivate = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(
        module.kill_switch,
        "activate",
        AsyncMock(side_effect=lambda pid: (setattr(module.kill_switch, "is_active", True), {"success": True})[1]),
    )
    monkeypatch.setattr(module.kill_switch, "deactivate", ks_deactivate)
    monkeypatch.setattr(module.tun_manager, "get_physical_interface", AsyncMock(return_value="wlan0"))
    monkeypatch.setattr(module.tun_manager, "setup_system_route", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.tun_manager, "remove_system_route", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.tun_manager, "cleanup_tun_interface", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.system_proxy_manager, "set_system_proxy", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.system_proxy_manager, "clear_system_proxy", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(module.xray_manager, "generate_config", lambda *a: "/tmp/c.json")
    monkeypatch.setattr(module.xray_manager, "start", start_once_then_fail)
    monkeypatch.setattr(module.xray_manager, "stop", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(plugin, "_start_supervisor", lambda *a: None)

    async def scenario():
        conn = await plugin.toggle_connection(True)
        assert conn["success"] is True
        assert module.kill_switch.is_active is True

        # Switch while armed -> reconnect fails -> MUST stay fail-closed in BLOCKED!
        sw = await plugin.set_active_profile(p2_id)
        assert sw["success"] is True
        assert sw["reconnected"] is False
        ks_deactivate.assert_not_awaited()
        assert module.kill_switch.is_active is True
        assert get_connection_state().status == ConnectionStatus.BLOCKED
        assert module.settings.getSetting("killSwitch")["isActive"] is True
        assert module.settings.getSetting("connectionState")["status"] == "blocked"

    asyncio.run(scenario())


def test_live_toggle_kill_switch_while_connected_in_tun_arms_and_reorders_ipv6_block(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    module.settings.setSetting("tunMode", {"enabled": True, "hasPrivileges": True})
    module.settings.setSetting("killSwitch", {"enabled": False, "isActive": False})
    get_connection_state().set_connected(4321, "/tmp/c.json", {"address": "a"})

    events = []

    async def fake_activate(pid):
        events.append(("activate", pid))
        module.kill_switch.is_active = True
        return {"success": True}

    async def fake_ipv6_first():
        events.append(("ipv6_first",))

    async def fake_deactivate():
        events.append(("deactivate",))
        module.kill_switch.is_active = False
        return {"success": True}

    core_stop = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(module.kill_switch, "activate", fake_activate)
    monkeypatch.setattr(module.kill_switch, "deactivate", fake_deactivate)
    monkeypatch.setattr(module.tun_manager, "ensure_ipv6_block_first", fake_ipv6_first)
    monkeypatch.setattr(module.xray_manager, "stop", core_stop)

    async def scenario():
        on_res = await plugin.toggle_kill_switch(True)
        assert on_res["success"] is True
        assert events == [("activate", 4321), ("ipv6_first",)]
        st = await plugin.get_kill_switch_status()
        assert st["enabled"] is True and st["isActive"] is False and st["armed"] is True

        # Disabling while CONNECTED disarms without dropping the live proxy core.
        off_res = await plugin.toggle_kill_switch(False)
        assert off_res["success"] is True
        assert events[-1] == ("deactivate",)
        core_stop.assert_not_awaited()
        assert get_connection_state().status == ConnectionStatus.CONNECTED

    asyncio.run(scenario())


def test_blocked_state_guards_management_ops_and_short_circuits_downloads(
    plugin_module, monkeypatch, tmp_path
):
    module = plugin_module
    plugin = module.Plugin()
    get_connection_state().set_blocked()
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": True})

    # None of the underlying network helpers should be called while BLOCKED.
    latency_mock = AsyncMock()
    refresh_mock = AsyncMock()
    monkeypatch.setattr(module, "test_profiles", latency_mock)
    monkeypatch.setattr(module, "refresh_subscription_flow", refresh_mock)
    monkeypatch.setattr(
        module.xray_downloader,
        "ensure_xray_binary",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not download while blocked")),
    )
    # Point at missing binary so _ensure_xray_binary would otherwise try to download.
    module.xray_manager.xray_binary_path = str(tmp_path / "missing-xray")

    async def scenario():
        r_ping = await plugin.test_profiles_latency()
        assert r_ping["success"] is False and "unblock" in r_ping["error"].lower()

        r_ref = await plugin.refresh_subscription()
        assert r_ref["success"] is False and "unblock" in r_ref["error"].lower()

        r_upd = await plugin.check_updates()
        assert r_upd["success"] is False and "unblock" in r_upd["error"].lower()

        r_imp = await plugin.import_vless_config("https://sub.example.com/list")
        assert r_imp["success"] is False and "unblock" in r_imp["error"].lower()

        r_dl = await plugin._ensure_xray_binary()
        assert r_dl["success"] is False and "unblock" in r_dl["error"].lower()

        latency_mock.assert_not_awaited()
        refresh_mock.assert_not_awaited()

    asyncio.run(scenario())


def test_main_unconditionally_cleans_tun_routes_and_recovers_hooked_chain_after_sigkill(
    plugin_module, monkeypatch
):
    module = plugin_module
    plugin = module.Plugin()
    rm_route = AsyncMock(return_value={"success": True})
    monkeypatch.setattr(module.tun_manager, "remove_system_route", rm_route)
    monkeypatch.setattr(plugin, "_ensure_xray_binary", AsyncMock(return_value={"success": True}))
    monkeypatch.setattr(plugin, "_start_import_server", AsyncMock())
    monkeypatch.setattr(plugin, "_subscription_refresh_loop", AsyncMock())

    # Simulate SIGKILL while proactively armed & CONNECTED: persisted state was
    # "connected" (killSwitch.isActive=False), yet XRAY_KILLSWITCH is still hooked!
    module.settings.setSetting("connectionState", {"status": "connected"})
    module.settings.setSetting("killSwitch", {"enabled": True, "isActive": False})
    monkeypatch.setattr(module.kill_switch, "is_chain_hooked", AsyncMock(return_value=True))

    async def scenario():
        await plugin._main()
        rm_route.assert_awaited_once()
        assert get_connection_state().status == ConnectionStatus.BLOCKED
        assert module.kill_switch.is_active is True
        assert module.settings.getSetting("killSwitch")["isActive"] is True
        assert module.settings.getSetting("connectionState")["status"] == "blocked"
        await plugin._cancel_task_attr("_refresh_task")
        await plugin._cancel_task_attr("_xray_ensure_task")

    asyncio.run(scenario())






