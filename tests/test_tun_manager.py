"""Tests for TUNManager (zero-subprocess CAP_NET_ADMIN check, safe routes, bypass)."""

import asyncio
import builtins
import io
from unittest.mock import patch

from backend.src.tun_manager import TUNManager


class _FakeProcess:
    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False
        self.waited = False

    async def communicate(self):
        return self._stdout, self._stderr

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.waited = True
        return self.returncode


class _Recorder:
    """Scripted asyncio.create_subprocess_exec replacement."""

    def __init__(self, script):
        # script: list of (args_predicate, process) applied in order of match.
        self.script = script
        self.calls = []

    async def __call__(self, *args, **kwargs):
        self.calls.append(list(args))
        for predicate, process in self.script:
            if predicate(list(args)):
                return process
        raise AssertionError(f"Unexpected command: {args}")


# --- check_privileges (zero-subprocess /proc/self/status CapEff) ---


def _patch_proc_status(content: str | None, tun_exists: bool = True, euid: int = 1000):
    real_open = builtins.open

    def fake_open(path, *args, **kwargs):
        if str(path) == "/proc/self/status":
            if content is None:
                raise OSError("unreadable")
            return io.StringIO(content)
        return real_open(path, *args, **kwargs)

    def fake_exists(path):
        if str(path) == "/dev/net/tun":
            return tun_exists
        return False

    return (
        patch("builtins.open", fake_open),
        patch("os.path.exists", fake_exists),
        patch("os.geteuid", lambda: euid),
    )


def test_check_privileges_reads_cap_net_admin_without_spawning_subprocesses():
    # Bit 12 (0x1000) = CAP_NET_ADMIN
    p_open, p_exists, p_euid = _patch_proc_status(
        "Name:\tpython3\nCapEff:\t0000000000001000\n", tun_exists=True, euid=1000
    )
    with p_open, p_exists, p_euid, patch("asyncio.create_subprocess_exec") as sp:
        res = asyncio.run(TUNManager().check_privileges())
    assert res == {"hasPrivileges": True, "method": "cap_net_admin"}
    sp.assert_not_called()


def test_check_privileges_rejects_unprivileged_process_without_false_positive():
    # CapEff=0 must return False (never falsely succeed via `ip link show` or /dev/net/tun).
    p_open, p_exists, p_euid = _patch_proc_status(
        "Name:\tpython3\nCapEff:\t0000000000000000\n", tun_exists=True, euid=1000
    )
    with p_open, p_exists, p_euid, patch("asyncio.create_subprocess_exec") as sp:
        res = asyncio.run(TUNManager().check_privileges())
    assert res["hasPrivileges"] is False
    assert res["errorCode"] == "PRIVILEGES_INSUFFICIENT"
    sp.assert_not_called()


def test_check_privileges_requires_dev_net_tun():
    p_open, p_exists, p_euid = _patch_proc_status(
        "CapEff:\t0000000000001000\n", tun_exists=False, euid=0
    )
    with p_open, p_exists, p_euid:
        res = asyncio.run(TUNManager().check_privileges())
    assert res["hasPrivileges"] is False
    assert res["errorCode"] == "PRIVILEGES_INSUFFICIENT"


def test_check_privileges_falls_back_to_root_euid_when_proc_unreadable():
    p_open, p_exists, p_euid = _patch_proc_status(None, tun_exists=True, euid=0)
    with p_open, p_exists, p_euid:
        res_root = asyncio.run(TUNManager().check_privileges())
    assert res_root == {"hasPrivileges": True, "method": "root"}

    p_open2, p_exists2, p_euid2 = _patch_proc_status(None, tun_exists=True, euid=1000)
    with p_open2, p_exists2, p_euid2:
        res_user = asyncio.run(TUNManager().check_privileges())
    assert res_user["hasPrivileges"] is False


def test_check_privileges_caches_within_ttl_and_honors_force():
    clock = {"t": 100.0}
    tm = TUNManager()

    p_open, p_exists, p_euid = _patch_proc_status(
        "CapEff:\t0000000000000000\n", tun_exists=True, euid=1000
    )
    with p_open, p_exists, p_euid:
        first = asyncio.run(tm.check_privileges(monotonic=lambda: clock["t"]))
    assert first["hasPrivileges"] is False

    # Within 1h TTL, cached result is returned without re-reading /proc/self/status.
    clock["t"] += 10.0
    p_open2, p_exists2, p_euid2 = _patch_proc_status(
        "CapEff:\t0000000000001000\n", tun_exists=True, euid=1000
    )
    with p_open2, p_exists2, p_euid2:
        cached = asyncio.run(tm.check_privileges(monotonic=lambda: clock["t"]))
        assert cached["hasPrivileges"] is False
        assert cached["method"] == "cached"

        # force=True bypasses the cache.
        forced = asyncio.run(
            tm.check_privileges(force=True, monotonic=lambda: clock["t"])
        )
        assert forced == {"hasPrivileges": True, "method": "cap_net_admin"}


# --- setup_system_route / ensure_system_route / remove_system_route ---


def test_route_present_is_noop():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "show"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 1\n"),
            )
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        result = asyncio.run(TUNManager().ensure_system_route())
    assert result == {"success": True, "restored": False}
    # Only the check ran; no route was added.
    assert all(a[:3] != ["ip", "route", "add"] for a in recorder.calls)


def test_missing_route_is_restored_using_sysfs_poll():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "show"],
                _FakeProcess(0, stdout=b""),
            ),
            (
                lambda a: a[:3] == ["ip", "route", "add"],
                _FakeProcess(0),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            result = asyncio.run(TUNManager().ensure_system_route())
    assert result["success"] is True
    assert result["restored"] is True
    assert any(a[:3] == ["ip", "route", "add"] for a in recorder.calls)
    # No `ip link show` subprocess spawned; sysfs wait was used.
    assert all(a[:3] != ["ip", "link", "show"] for a in recorder.calls)
    # Never uses `ip route replace` (which would clobber docked Ethernet metric 100).
    assert all(a[:3] != ["ip", "route", "replace"] for a in recorder.calls)


def test_setup_route_file_exists_succeeds_when_xray0_route_present():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "add"],
                _FakeProcess(2, stderr=b"RTNETLINK answers: File exists\n"),
            ),
            (
                lambda a: a[:5] == ["ip", "route", "show", "default", "dev"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 100\n"),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True


def test_setup_route_file_exists_fails_on_ethernet_metric_collision():
    """
    Docked Steam Deck wired Ethernet defaults to metric 100 in NetworkManager.
    `ip route add ... metric 100` returns EEXIST, and `ip route show default dev xray0`
    is empty -> must fail loudly instead of silently succeeding or clobbering Ethernet.
    """
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "add"],
                _FakeProcess(2, stderr=b"RTNETLINK answers: File exists\n"),
            ),
            (
                lambda a: a[:5] == ["ip", "route", "show", "default", "dev"],
                _FakeProcess(0, stdout=b""),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is False
    assert "exists" in result["error"].lower()


def test_remove_system_route_runs_even_after_reload_without_in_memory_flag():
    recorder = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "rule", "del"], _FakeProcess(2)),
            (lambda a: a[:3] == ["ip", "route", "del"], _FakeProcess(0)),
        ]
    )
    tm = TUNManager()
    assert tm._route_added is False  # fresh instance simulating plugin reload
    with patch("asyncio.create_subprocess_exec", recorder):
        result = asyncio.run(tm.remove_system_route())
    assert result["success"] is True
    assert ["ip", "route", "del", "default", "dev", "xray0"] in recorder.calls


def test_restore_failure_reported():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "show"],
                _FakeProcess(0, stdout=b""),
            ),
        ]
    )

    async def instant_sleep(_delay):
        return None

    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda _p: False):
            with patch("asyncio.sleep", instant_sleep):
                result = asyncio.run(TUNManager().ensure_system_route())
    assert result["success"] is False
    assert result["restored"] is False
    assert result["error"]


def test_run_ip_kills_and_reaps_hung_command():
    class _HungProc:
        def __init__(self):
            self.returncode = None
            self.killed = False
            self.waited = False

        async def communicate(self):
            await asyncio.sleep(10)
            return b"", b""

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            return self.returncode

    proc = _HungProc()

    async def fake_exec(*_a, **_kw):
        return proc

    with patch("asyncio.create_subprocess_exec", fake_exec):
        rc, _, err = asyncio.run(TUNManager()._run_ip("route", "show", timeout=0.05))
    assert rc != 0
    assert proc.killed is True
    assert proc.waited is True
    assert b"timed out" in err.lower()


# --- get_tunnel_bypass_interface ---

# Both defaults present: setup_system_route's metric-100 route outranks the
# physical default, so every socket the plugin opens enters the tunnel.
_TUN_HIJACKED = (
    b"default dev xray0 scope link metric 100 \n"
    b"default via 192.168.30.1 dev wlan0 proto dhcp src 192.168.30.209 metric 600 \n"
)
_NO_TUN = b"default via 192.168.30.1 dev wlan0 proto dhcp metric 600 \n"


def _route_recorder(stdout: bytes, returncode: int = 0):
    return _Recorder(
        [
            (
                lambda a: a[:4] == ["ip", "-4", "route", "show"],
                _FakeProcess(returncode, stdout=stdout),
            )
        ]
    )


def test_bypass_interface_is_physical_nic_while_tun_hijacks_default():
    recorder = _route_recorder(_TUN_HIJACKED)
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) == "wlan0"


def test_no_bypass_interface_when_tun_route_absent():
    # Nothing to bypass: the physical default is already the winning route.
    recorder = _route_recorder(_NO_TUN)
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_no_bypass_interface_when_only_tun_route_exists():
    recorder = _route_recorder(b"default dev xray0 scope link metric 100 \n")
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_bypass_interface_none_when_ip_command_fails():
    recorder = _route_recorder(b"", returncode=1)
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_physical_interface_still_skips_tun_device():
    recorder = _route_recorder(_TUN_HIJACKED)
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_physical_interface()) == "wlan0"
