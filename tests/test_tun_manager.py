"""Tests for TUNManager (CAP_NET_ADMIN, metric 50, stateful IPv6 block + OS DNS DNAT)."""

import asyncio
import builtins
import io
from typing import Dict, List, Optional, Tuple
from unittest.mock import patch

from backend.src.net_env import PROXY_FWMARK_HEX, TUN_DNS_TARGET
from backend.src.tun_manager import TUN_DNS_CHAIN, TUN_IPV6_CHAIN, TUNManager

_BUILTIN_TARGETS = {"ACCEPT", "DROP", "RETURN", "REJECT", "DNAT"}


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


class _StatefulNetExec:
    """
    Stateful fake subprocess runner combining scripted `ip` responses with a
    realistic stateful `iptables` / `ip6tables` engine (returns rc=1
    'No chain/target/match by that name.' on nonexistent chains, matching both
    iptables-legacy and iptables-nft).
    """

    def __init__(
        self,
        ip_script=None,
        *,
        ipv6_unavailable: Optional[Tuple[int, bytes]] = None,
        nat_unavailable: Optional[Tuple[int, bytes]] = None,
        reject_missing: bool = False,
        fail_iptables_on=None,
    ):
        self.ip_script = list(ip_script or [])
        self.ipv6_unavailable = ipv6_unavailable
        self.nat_unavailable = nat_unavailable
        self.reject_missing = reject_missing
        self.fail_iptables_on = fail_iptables_on
        self.calls: List[List[str]] = []
        self.tables: Dict[Tuple[str, str], Dict[str, List[Tuple[str, ...]]]] = {
            ("iptables", "filter"): {"OUTPUT": []},
            ("iptables", "nat"): {"OUTPUT": []},
            ("ip6tables", "filter"): {"OUTPUT": []},
        }

    def _no_chain(self, binary: str) -> _FakeProcess:
        return _FakeProcess(
            1, stderr=f"{binary}: No chain/target/match by that name.\n".encode()
        )

    async def __call__(self, *args, **kwargs):
        cmd = list(args)
        self.calls.append(cmd)
        binary = cmd[0]
        if binary == "ip":
            for predicate, result in self.ip_script:
                if predicate(cmd):
                    return result(cmd) if callable(result) else result
            raise AssertionError(f"Unexpected ip command: {cmd}")

        if binary in ("iptables", "ip6tables"):
            return self._handle_iptables(binary, cmd[1:])
        raise AssertionError(f"Unexpected command: {cmd}")

    def _handle_iptables(self, binary: str, rest: List[str]) -> _FakeProcess:
        if rest[:1] == ["-w"]:
            rest = rest[2:]
        table = "filter"
        if len(rest) >= 2 and rest[0] == "-t":
            table = rest[1]
            rest = rest[2:]

        if binary == "ip6tables" and self.ipv6_unavailable is not None:
            rc, stderr = self.ipv6_unavailable
            return _FakeProcess(rc, stderr=stderr)
        if binary == "iptables" and table == "nat" and self.nat_unavailable is not None:
            rc, stderr = self.nat_unavailable
            return _FakeProcess(rc, stderr=stderr)
        if self.fail_iptables_on is not None and self.fail_iptables_on(binary, table, rest):
            return _FakeProcess(1, stderr=b"Permission denied\n")
        if self.reject_missing and "REJECT" in rest:
            return _FakeProcess(
                1, stderr=f"{binary}: No chain/target/match by that name.\n".encode()
            )

        chains = self.tables.setdefault((binary, table), {"OUTPUT": []})
        op = rest[0]
        if op in ("-S", "-L"):
            if len(rest) == 1:
                return _FakeProcess(0)
            chain = rest[1]
            if chain not in chains:
                return self._no_chain(binary)
            return _FakeProcess(0)
        if op == "-N":
            chain = rest[1]
            if chain in chains:
                return _FakeProcess(1, stderr=f"{binary}: Chain already exists.\n".encode())
            chains[chain] = []
            return _FakeProcess(0)
        if op == "-F":
            chain = rest[1]
            if chain not in chains:
                return self._no_chain(binary)
            chains[chain] = []
            return _FakeProcess(0)
        if op == "-X":
            chain = rest[1]
            if chain not in chains or chain == "OUTPUT":
                return self._no_chain(binary)
            if chains[chain]:
                return _FakeProcess(1, stderr=b"iptables: Directory not empty.\n")
            if any(("-j", chain) == r for rules in chains.values() for r in rules):
                return _FakeProcess(1, stderr=b"iptables: Too many links.\n")
            del chains[chain]
            return _FakeProcess(0)
        if op == "-A":
            chain = rest[1]
            if chain not in chains:
                return self._no_chain(binary)
            chains[chain].append(tuple(rest[2:]))
            return _FakeProcess(0)
        if op == "-I":
            chain = rest[1]
            if chain not in chains:
                return self._no_chain(binary)
            idx = 0
            rule_start = 2
            if len(rest) > 2 and rest[2].isdigit():
                idx = max(0, int(rest[2]) - 1)
                rule_start = 3
            rule = tuple(rest[rule_start:])
            if "-j" in rule:
                target = rule[rule.index("-j") + 1]
                if target not in _BUILTIN_TARGETS and target not in chains:
                    return self._no_chain(binary)
            chains[chain].insert(idx, rule)
            return _FakeProcess(0)
        if op == "-C":
            chain = rest[1]
            rule = tuple(rest[2:])
            if chain not in chains:
                return self._no_chain(binary)
            if "-j" in rule:
                target = rule[rule.index("-j") + 1]
                if target not in _BUILTIN_TARGETS and target not in chains:
                    return self._no_chain(binary)
            return _FakeProcess(0 if rule in chains[chain] else 1)
        if op == "-D":
            chain = rest[1]
            rule = tuple(rest[2:])
            if chain not in chains or rule not in chains[chain]:
                return _FakeProcess(1, stderr=b"iptables: Bad rule.\n")
            chains[chain].remove(rule)
            return _FakeProcess(0)
        return _FakeProcess(0)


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


def test_setup_system_route_on_clean_firewall_installs_ipv6_block_and_nat_dns():
    """
    C1/C2 regression test: on a clean firewall where neither XRAY_TUN_IPV6_BLOCK
    nor XRAY_TUN_DNS exists yet (-F returns rc=1 'No chain/target/match'),
    setup_system_route() MUST install all 9 IPv6 rules + hook AND all 10 nat DNS
    rules + hook!
    """
    net = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))]
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result == {"success": True}
    assert ["ip", "route", "add", "default", "dev", "xray0", "metric", "50"] in net.calls

    v6 = net.tables[("ip6tables", "filter")]
    assert v6["OUTPUT"] == [("-j", TUN_IPV6_CHAIN)]
    assert v6[TUN_IPV6_CHAIN] == [
        ("-o", "lo", "-j", "RETURN"),
        ("-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"),
        ("-p", "udp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"),
        ("-p", "tcp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"),
        ("-p", "tcp", "--dport", "853", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"),
        ("-d", "fe80::/10", "-j", "RETURN"),
        ("-d", "fc00::/7", "-j", "RETURN"),
        ("-d", "ff02::/16", "-j", "RETURN"),
        ("-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"),
    ]

    nat = net.tables[("iptables", "nat")]
    assert nat["OUTPUT"] == [("-j", TUN_DNS_CHAIN)]
    assert nat[TUN_DNS_CHAIN] == [
        ("-o", "lo", "-j", "RETURN"),
        ("-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"),
        ("-d", "10.0.0.0/8", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "10.0.0.0/8", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "172.16.0.0/12", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "172.16.0.0/12", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "192.168.0.0/16", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "192.168.0.0/16", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "100.64.0.0/10", "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
        ("-d", "100.64.0.0/10", "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"),
    ]


def test_ensure_system_route_noop_when_present_and_repairs_dropped_chains():
    net = _StatefulNetExec(
        [
            (
                lambda a: a[:3] == ["ip", "route", "show"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 50\n"),
            ),
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
        ]
    )
    tm = TUNManager()
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                assert asyncio.run(tm.setup_system_route()) == {"success": True}

                # Both route and chains intact -> restored=False noop!
                noop = asyncio.run(tm.ensure_system_route())
                assert noop == {"success": True, "restored": False}

                # Simulate firewall flush wiping chains while IPv4 route stays -> repairs both!
                net.tables[("ip6tables", "filter")] = {"OUTPUT": []}
                net.tables[("iptables", "nat")] = {"OUTPUT": []}
                repaired = asyncio.run(tm.ensure_system_route())
                assert repaired == {"success": True, "restored": True}
                assert net.tables[("ip6tables", "filter")]["OUTPUT"] == [("-j", TUN_IPV6_CHAIN)]
                assert net.tables[("iptables", "nat")]["OUTPUT"] == [("-j", TUN_DNS_CHAIN)]


def test_missing_route_is_restored_using_sysfs_poll_with_metric_50_and_chains():
    net = _StatefulNetExec(
        [
            (lambda a: a[:3] == ["ip", "route", "show"], _FakeProcess(0, stdout=b"")),
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().ensure_system_route())
    assert result["success"] is True
    assert result["restored"] is True
    assert ["ip", "route", "add", "default", "dev", "xray0", "metric", "50"] in net.calls
    assert all(a[:3] != ["ip", "link", "show"] for a in net.calls)
    assert all(a[:3] != ["ip", "route", "replace"] for a in net.calls)
    assert net.tables[("ip6tables", "filter")]["OUTPUT"] == [("-j", TUN_IPV6_CHAIN)]
    assert net.tables[("iptables", "nat")]["OUTPUT"] == [("-j", TUN_DNS_CHAIN)]


def test_setup_ipv6_block_falls_back_to_drop_when_ip6t_reject_missing():
    net = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))],
        reject_missing=True,
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True
    v6 = net.tables[("ip6tables", "filter")]
    assert v6["OUTPUT"] == [("-j", TUN_IPV6_CHAIN)]
    assert ("-p", "udp", "--dport", "53", "-j", "DROP") in v6[TUN_IPV6_CHAIN]
    assert v6[TUN_IPV6_CHAIN][-1] == ("-j", "DROP")


def test_setup_skips_ipv6_cleanly_when_disabled_or_unavailable_legacy_and_nft():
    # 1) /proc/sys/net/ipv6 absent -> zero ip6tables subprocesses, nat DNS still installed!
    net1 = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))]
    )
    with patch("asyncio.create_subprocess_exec", net1):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: False):
                res1 = asyncio.run(TUNManager().setup_system_route())
    assert res1["success"] is True
    assert all(c[0] != "ip6tables" for c in net1.calls)
    assert net1.tables[("iptables", "nat")]["OUTPUT"] == [("-j", TUN_DNS_CHAIN)]

    # 2) Missing binary (127), legacy module absent (3), iptables-nft table missing (1)
    for rc, stderr in (
        (127, b"ip6tables not found"),
        (3, b"modprobe ip6_tables failed"),
        (1, b"ip6tables v1.8.10 (nf_tables): Table does not exist"),
    ):
        net = _StatefulNetExec(
            [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))],
            ipv6_unavailable=(rc, stderr),
        )
        with patch("asyncio.create_subprocess_exec", net):
            with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
                with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                    res = asyncio.run(TUNManager().setup_system_route())
        assert res["success"] is True
        assert net.tables[("iptables", "nat")]["OUTPUT"] == [("-j", TUN_DNS_CHAIN)]


def test_setup_rolls_back_ipv4_route_on_unexpected_ipv6_error():
    net = _StatefulNetExec(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (lambda a: a[:3] == ["ip", "rule", "del"], _FakeProcess(2)),
            (lambda a: a[:3] == ["ip", "route", "del"], _FakeProcess(0)),
        ],
        fail_iptables_on=lambda b, t, r: b == "ip6tables" and r[:1] == ["-I"],
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is False
    assert ["ip", "route", "del", "default", "dev", "xray0"] in net.calls
    assert net.tables[("ip6tables", "filter")] == {"OUTPUT": []}


def test_setup_skips_nat_dns_cleanly_when_iptable_nat_unavailable():
    net = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))],
        nat_unavailable=(1, b"iptables: can't initialize iptables table `nat'"),
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True
    assert net.tables[("ip6tables", "filter")]["OUTPUT"] == [("-j", TUN_IPV6_CHAIN)]


def test_ensure_ipv6_block_first_reorders_jump_to_output_1():
    net = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0))]
    )
    tm = TUNManager()
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                assert asyncio.run(tm.setup_system_route()) == {"success": True}
                # Simulate KillSwitch inserting ahead of XRAY_TUN_IPV6_BLOCK
                net.tables[("ip6tables", "filter")]["XRAY_KILLSWITCH"] = []
                net.tables[("ip6tables", "filter")]["OUTPUT"].insert(0, ("-j", "XRAY_KILLSWITCH"))
                assert net.tables[("ip6tables", "filter")]["OUTPUT"] == [
                    ("-j", "XRAY_KILLSWITCH"),
                    ("-j", TUN_IPV6_CHAIN),
                ]
                asyncio.run(tm.ensure_ipv6_block_first())
                assert net.tables[("ip6tables", "filter")]["OUTPUT"] == [
                    ("-j", TUN_IPV6_CHAIN),
                    ("-j", "XRAY_KILLSWITCH"),
                ]


def test_setup_route_file_exists_succeeds_when_xray0_route_present():
    net = _StatefulNetExec(
        [
            (
                lambda a: a[:3] == ["ip", "route", "add"],
                _FakeProcess(2, stderr=b"RTNETLINK answers: File exists\n"),
            ),
            (
                lambda a: a[:5] == ["ip", "route", "show", "default", "dev"],
                _FakeProcess(0, stdout=b"default dev xray0 scope link metric 50\n"),
            ),
        ]
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is True


def test_setup_route_file_exists_fails_on_metric_collision():
    net = _StatefulNetExec(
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
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            result = asyncio.run(TUNManager().setup_system_route())
    assert result["success"] is False
    assert "exists" in result["error"].lower()


def test_remove_system_route_unconditionally_cleans_ipv6_nat_dns_and_routes():
    net = _StatefulNetExec(
        [
            (lambda a: a[:3] == ["ip", "route", "add"], _FakeProcess(0)),
            (lambda a: a[:3] == ["ip", "rule", "del"], _FakeProcess(2)),
            (lambda a: a[:3] == ["ip", "route", "del"], _FakeProcess(0)),
        ]
    )
    with patch("asyncio.create_subprocess_exec", net):
        with patch("os.path.exists", lambda p: p == "/sys/class/net/xray0"):
            with patch("backend.src.tun_manager.ipv6_available", lambda: True):
                assert asyncio.run(TUNManager().setup_system_route()) == {"success": True}
                # Fresh instance simulating plugin reload (no in-memory flag)
                tm = TUNManager()
                assert tm._route_added is False
                result = asyncio.run(tm.remove_system_route())
    assert result["success"] is True
    assert net.tables[("ip6tables", "filter")] == {"OUTPUT": []}
    assert net.tables[("iptables", "nat")] == {"OUTPUT": []}
    assert ["ip", "route", "del", "default", "dev", "xray0"] in net.calls


def test_restore_failure_reported():
    net = _StatefulNetExec(
        [(lambda a: a[:3] == ["ip", "route", "show"], _FakeProcess(0, stdout=b""))]
    )

    async def instant_sleep(_delay):
        return None

    with patch("asyncio.create_subprocess_exec", net):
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
    return _StatefulNetExec(
        [
            (
                lambda a: a[:4] == ["ip", "-4", "route", "show"],
                _FakeProcess(returncode, stdout=stdout),
            )
        ]
    )


def test_bypass_interface_is_physical_nic_while_tun_hijacks_default():
    net = _route_recorder(_TUN_HIJACKED)
    with patch("asyncio.create_subprocess_exec", net):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) == "wlan0"


def test_no_bypass_interface_when_tun_route_absent():
    net = _route_recorder(_NO_TUN)
    with patch("asyncio.create_subprocess_exec", net):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_no_bypass_interface_when_only_tun_route_exists():
    net = _route_recorder(b"default dev xray0 scope link metric 50 \n")
    with patch("asyncio.create_subprocess_exec", net):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_bypass_interface_none_when_ip_command_fails():
    net = _route_recorder(b"", returncode=1)
    with patch("asyncio.create_subprocess_exec", net):
        assert asyncio.run(TUNManager().get_tunnel_bypass_interface()) is None


def test_physical_interface_still_skips_tun_device():
    net = _route_recorder(_TUN_HIJACKED)
    with patch("asyncio.create_subprocess_exec", net):
        assert asyncio.run(TUNManager().get_physical_interface()) == "wlan0"
