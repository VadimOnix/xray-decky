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
    # Create a fake executable xray binary so start doesn't complain.
    fake_xray = tmp_path / "xray-core"
    fake_xray.write_text("#!/bin/sh\n")
    fake_xray.chmod(0o755)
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




