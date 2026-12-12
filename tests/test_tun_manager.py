"""Tests for TUNManager (CAP_NET_ADMIN check, metric 50 routes, IPv6 block, OS DNS DNAT)."""

import asyncio
import builtins
import io
from unittest.mock import patch

from backend.src.net_env import PROXY_FWMARK_HEX, TUN_DNS_TARGET
from backend.src.tun_manager import TUN_DNS_CHAIN, TUN_IPV6_CHAIN, TUNManager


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
        self.script = script
        self.calls = []

    async def __call__(self, *args, **kwargs):
        self.calls.append(list(args))
        for predicate, result in self.script:
            if predicate(list(args)):
                return result(list(args)) if callable(result) else result
        raise AssertionError(f"Unexpected command: {args}")


def _strip_lock(cmd_args: list[str]) -> list[str]:
    if len(cmd_args) >= 3 and cmd_args[1] == "-w":
        return [cmd_args[0]] + cmd_args[3:]
    return list(cmd_args)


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
    p_open, p_exists, p_euid = _patch_proc_status(
        "Name:\tpython3\nCapEff:\t0000000000001000\n", tun_exists=True, euid=1000
    )
    with p_open, p_exists, p_euid, patch("asyncio.create_subprocess_exec") as sp:
        res = asyncio.run(TUNManager().check_privileges())
    assert res == {"hasPrivileges": True, "method": "cap_net_admin"}
    sp.assert_not_called()


def test_check_privileges_rejects_unprivileged_process_without_false_positive():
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

    clock["t"] += 10.0
    p_open2, p_exists2, p_euid2 = _patch_proc_status(
        "CapEff:\t0000000000001000\n", tun_exists=True, euid=1000
    )
    with p_open2, p_exists2, p_euid2:
        cached = asyncio.run(tm.check_privileges(monotonic=lambda: clock["t"]))
        assert cached["hasPrivileges"] is False
        assert cached["method"] == "cached"

        forced = asyncio.run(
            tm.check_privileges(force=True, monotonic=lambda: clock["t"])
        )
        assert forced == {"hasPrivileges": True, "method": "cap_net_admin"}


# --- setup_system_route / ensure_system_route / remove_system_route ---


def test_route_metric_is_50_to_outrank_docked_ethernet():
    assert TUNManager.ROUTE_METRIC == 50


def test_route_present_and_chains_hooked_is_noop():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "show"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 50\n"),
            ),
            (
                lambda a: a[0] in ("iptables", "ip6tables") and "-C" in a,
                _FakeProcess(0),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("backend.src.tun_manager.ipv6_available", lambda: True):
            result = asyncio.run(TUNManager().ensure_system_route())
    assert result == {"success": True, "restored": False}
    assert all(a[:3] != ["ip", "route", "add"] for a in recorder.calls)


def test_missing_route_is_restored_using_sysfs_poll_with_metric_50_and_chains():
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
            (
                lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a,
                _FakeProcess(1),
            ),
            (
                lambda a: a[0] in ("iptables", "ip6tables"),
                _FakeProcess(0),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().ensure_system_route())
    assert result["success"] is True
    assert result["restored"] is True
    assert ["ip", "route", "add", "default", "dev", "xray0", "metric", "50"] in recorder.calls
    assert all(a[:3] != ["ip", "link", "show"] for a in recorder.calls)
    assert all(a[:3] != ["ip", "route", "replace"] for a in recorder.calls)


def test_setup_system_route_installs_ipv6_reject_chain_and_nat_dns_chain_in_exact_order():
    recorder = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (
                lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a,
                _FakeProcess(1),
            ),
            (lambda a: a[0] in ("iptables", "ip6tables"), _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result == {"success": True}

    norm = [_strip_lock(c) for c in recorder.calls]
    v6_adds = [c[1:] for c in norm if c[0] == "ip6tables" and c[1] == "-A"]
    assert v6_adds == [
        ["-A", TUN_IPV6_CHAIN, "-o", "lo", "-j", "RETURN"],
        ["-A", TUN_IPV6_CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"],
        ["-A", TUN_IPV6_CHAIN, "-p", "udp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"],
        ["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"],
        ["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "853", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"],
        ["-A", TUN_IPV6_CHAIN, "-d", "fe80::/10", "-j", "RETURN"],
        ["-A", TUN_IPV6_CHAIN, "-d", "fc00::/7", "-j", "RETURN"],
        ["-A", TUN_IPV6_CHAIN, "-d", "ff02::/16", "-j", "RETURN"],
        ["-A", TUN_IPV6_CHAIN, "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"],
    ]
    assert ["ip6tables", "-I", "OUTPUT", "1", "-j", TUN_IPV6_CHAIN] in norm

    nat_adds = [
        c[1:] for c in norm if c[0] == "iptables" and c[1:3] == ["-t", "nat"] and "-A" in c
    ]
    assert nat_adds == [
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-o", "lo", "-j", "RETURN"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "10.0.0.0/8", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "10.0.0.0/8", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "172.16.0.0/12", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "172.16.0.0/12", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "192.168.0.0/16", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "192.168.0.0/16", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "100.64.0.0/10", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
        ["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", "100.64.0.0/10", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"],
    ]
    assert ["iptables", "-t", "nat", "-I", "OUTPUT", "1", "-j", TUN_DNS_CHAIN] in norm


def test_setup_ipv6_block_falls_back_to_drop_when_ip6t_reject_missing():
    recorder = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (
                lambda a: a[0] == "ip6tables" and "REJECT" in a,
                _FakeProcess(1, stderr=b"ip6tables: No chain/target/match by that name."),
            ),
            (
                lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a,
                _FakeProcess(1),
            ),
            (lambda a: a[0] in ("iptables", "ip6tables"), _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True
    norm = [_strip_lock(c) for c in recorder.calls]
    assert ["ip6tables", "-A", TUN_IPV6_CHAIN, "-p", "udp", "--dport", "53", "-j", "DROP"] in norm
    assert ["ip6tables", "-A", TUN_IPV6_CHAIN, "-j", "DROP"] in norm


def test_setup_skips_ipv6_cleanly_when_disabled_or_unavailable_legacy_and_nft():
    # 1) /proc/sys/net/ipv6 absent -> zero ip6tables subprocesses
    rec1 = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (lambda a: a[0] == "iptables" and "-D" in a, _FakeProcess(1)),
            (lambda a: a[0] == "iptables", _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", rec1):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: False):
                res1 = asyncio.run(TUNManager().setup_system_route())
    assert res1["success"] is True
    assert all(c[0] != "ip6tables" for c in rec1.calls)

    # 2) iptables-nft rc=1 "Table does not exist" -> graceful skip without failing IPv4
    for rc, stderr in (
        (127, b"ip6tables not found"),
        (3, b"modprobe ip6_tables failed"),
        (1, b"ip6tables v1.8.10 (nf_tables): Table does not exist"),
    ):
        rec = _Recorder(
            [
                (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
                (lambda a: a[0] == "ip6tables", _FakeProcess(rc, stderr=stderr)),
                (lambda a: a[0] == "iptables" and "-D" in a, _FakeProcess(1)),
                (lambda a: a[0] == "iptables", _FakeProcess(0)),
            ]
        )
        with patch("asyncio.create_subprocess_exec", rec):
            with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
                with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                    res = asyncio.run(TUNManager().setup_system_route())
        assert res["success"] is True


def test_setup_rolls_back_ipv4_route_on_unexpected_ipv6_error():
    recorder = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (
                lambda a: a[0] == "ip6tables" and "-I" in a,
                _FakeProcess(1, stderr=b"Permission denied"),
            ),
            (lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a, _FakeProcess(1)),
            (lambda a: a[0] in ("iptables", "ip6tables"), _FakeProcess(0)),
            (lambda a: a[:3] == ["ip", "rule", "del"], _FakeProcess(2)),
            (lambda a: a[:3] == ["ip", "route", "del"], _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is False
    assert ["ip", "route", "del", "default", "dev", "xray0"] in recorder.calls


def test_setup_skips_nat_dns_cleanly_when_iptable_nat_unavailable():
    recorder = _Recorder(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (
                lambda a: a[0] == "iptables" and "-t" in a and "nat" in a,
                _FakeProcess(1, stderr=b"iptables: can't initialize iptables table `nat'"),
            ),
            (lambda a: a[0] == "ip6tables" and "-D" in a, _FakeProcess(1)),
            (lambda a: a[0] == "ip6tables", _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True


def test_ensure_ipv6_block_first_reorders_jump_to_output_1():
    deletes = {"left": 1}

    def handle_delete(_args):
        if deletes["left"] > 0:
            deletes["left"] -= 1
            return _FakeProcess(0)
        return _FakeProcess(1)

    recorder = _Recorder(
        [
            (lambda a: a[0] == "ip6tables" and "-L" in a, _FakeProcess(0)),
            (lambda a: a[0] == "ip6tables" and "-D" in a, handle_delete),
            (lambda a: a[0] == "ip6tables" and "-I" in a, _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("backend.src.tun_manager.ipv6_available", lambda: True):
            asyncio.run(TUNManager().ensure_ipv6_block_first())

    norm = [_strip_lock(c) for c in recorder.calls]
    del_idx = norm.index(["ip6tables", "-D", "OUTPUT", "-j", TUN_IPV6_CHAIN])
    ins_idx = norm.index(["ip6tables", "-I", "OUTPUT", "1", "-j", TUN_IPV6_CHAIN])
    assert del_idx < ins_idx


def test_setup_route_file_exists_succeeds_when_xray0_route_present():
    recorder = _Recorder(
        [
            (
                lambda a: a[:3] == ["ip", "route", "add"],
                _FakeProcess(2, stderr=b"RTNETLINK answers: File exists\n"),
            ),
            (
                lambda a: a[:5] == ["ip", "route", "show", "default", "dev"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 50\n"),
            ),
            (lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a, _FakeProcess(1)),
            (lambda a: a[0] in ("iptables", "ip6tables"), _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True


def test_setup_route_file_exists_fails_on_metric_collision():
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


def test_remove_system_route_unconditionally_cleans_ipv6_nat_dns_and_routes():
    recorder = _Recorder(
        [
            (lambda a: a[0] in ("iptables", "ip6tables") and "-D" in a, _FakeProcess(1)),
            (lambda a: a[0] in ("iptables", "ip6tables"), _FakeProcess(0)),
            (lambda a: a[:3] == ["ip", "rule", "del"], _FakeProcess(2)),
            (lambda a: a[:3] == ["ip", "route", "del"], _FakeProcess(0)),
        ]
    )
    tm = TUNManager()
    assert tm._route_added is False
    with patch("asyncio.create_subprocess_exec", recorder):
        with patch("backend.src.tun_manager.ipv6_available", lambda: True):
            result = asyncio.run(tm.remove_system_route())
    assert result["success"] is True
    norm = [_strip_lock(c) for c in recorder.calls]
    assert ["ip6tables", "-D", "OUTPUT", "-j", TUN_IPV6_CHAIN] in norm
    assert ["ip6tables", "-F", TUN_IPV6_CHAIN] in norm
    assert ["ip6tables", "-X", TUN_IPV6_CHAIN] in norm
    assert ["iptables", "-t", "nat", "-D", "OUTPUT", "-j", TUN_DNS_CHAIN] in norm
    assert ["iptables", "-t", "nat", "-F", TUN_DNS_CHAIN] in norm
    assert ["iptables", "-t", "nat", "-X", TUN_DNS_CHAIN] in norm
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

_TUN_HIJACKED = (
    b"default dev xray0 scope link metric 50 \n"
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
    recorder = _route_recorder(_NO_TUN)
    with patch("asyncio.create_subprocess_exec", recorder):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_no_bypass_interface_when_only_tun_route_exists():
    recorder = _route_recorder(b"default dev xray0 scope link metric 50 \n")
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
