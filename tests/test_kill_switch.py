"""Tests for the fwmark-based KillSwitch firewall lifecycle."""

import asyncio
from typing import List, Tuple
from unittest.mock import patch

from backend.src.kill_switch import CHAIN, TUN_INTERFACE, KillSwitch, _IPV6
from backend.src.net_env import LAN_IPV4_CIDRS, LAN_IPV6_CIDRS, PROXY_FWMARK_HEX


class _FakeProcess:
    """Minimal stand-in for an asyncio subprocess."""

    def __init__(self, returncode: int, stderr: bytes = b""):
        self.returncode = returncode
        self._stderr = stderr

    async def communicate(self):
        return (b"", self._stderr)


class _Recorder:
    """Records every iptables/ip6tables invocation and returns scripted codes."""

    def __init__(
        self,
        ipv6_present: bool = True,
        ipv6_rc: int = 127,
        ipv6_stderr: bytes = b"",
        hooked: bool = False,
    ):
        self.calls: List[Tuple[str, Tuple[str, ...]]] = []
        self.envs: List[dict | None] = []
        self.ipv6_present = ipv6_present
        self.ipv6_rc = ipv6_rc
        self.ipv6_stderr = ipv6_stderr
        self.hooked = hooked
        self._delete_budget = {"iptables": 1, "ip6tables": 1}

    def __call__(self, *args, **kwargs) -> "_FakeProcess":
        binary = args[0]
        rest = list(args[1:])
        if rest[:1] == ["-w"]:
            rest = rest[2:]
        self.calls.append((binary, tuple(rest)))
        self.envs.append(kwargs.get("env"))

        if binary == _IPV6 and not self.ipv6_present:
            return _FakeProcess(self.ipv6_rc, self.ipv6_stderr)

        if rest[:2] == ["-D", "OUTPUT"]:
            if self._delete_budget.get(binary, 0) > 0:
                self._delete_budget[binary] -= 1
                return _FakeProcess(0)
            return _FakeProcess(1)

        if rest[:2] == ["-C", "OUTPUT"]:
            return _FakeProcess(0 if self.hooked else 1)

        return _FakeProcess(0)

    def args_for(self, binary: str) -> List[Tuple[str, ...]]:
        return [a for b, a in self.calls if b == binary]


def _patch(recorder: "_Recorder", ipv6_proc: bool = True):
    async def _fake_exec(*args, **kwargs):
        return recorder(*args, **kwargs)

    return (
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
        patch("backend.src.kill_switch.ipv6_available", lambda: ipv6_proc),
    )


def test_activate_installs_exact_fwmark_dns_drop_and_lan_rules_both_families(monkeypatch):
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI")
    ks = KillSwitch()
    assert not hasattr(ks, "allow_uid")
    rec = _Recorder()

    p_exec, p_v6 = _patch(rec)
    with p_exec, p_v6:
        result = asyncio.run(ks.activate(4242))

    assert result["success"] is True
    assert ks.is_active is True
    assert all("LD_LIBRARY_PATH" not in (e or {}) for e in rec.envs)

    # Never uses --uid-owner or --pid-owner!
    assert all("--uid-owner" not in a for _, a in rec.calls)
    assert all("--pid-owner" not in a for _, a in rec.calls)

    v4_adds = [a for a in rec.args_for("iptables") if a[:1] == ("-A",)]
    expected_v4 = [
        ("-A", CHAIN, "-o", "lo", "-j", "ACCEPT"),
        ("-A", CHAIN, "-o", TUN_INTERFACE, "-j", "ACCEPT"),
        ("-A", CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"),
        ("-A", CHAIN, "-p", "udp", "--dport", "53", "-j", "DROP"),
        ("-A", CHAIN, "-p", "tcp", "--dport", "53", "-j", "DROP"),
        ("-A", CHAIN, "-p", "tcp", "--dport", "853", "-j", "DROP"),
        *[("-A", CHAIN, "-d", cidr, "-j", "ACCEPT") for cidr in LAN_IPV4_CIDRS],
        ("-A", CHAIN, "-j", "DROP"),
    ]
    assert v4_adds == expected_v4
    # CGNAT 100.64.0.0/10 must stay strictly blocked!
    assert all("100.64.0.0/10" not in a for a in v4_adds)
    assert ("-I", "OUTPUT", "1", "-j", CHAIN) in rec.args_for("iptables")

    v6_adds = [a for a in rec.args_for("ip6tables") if a[:1] == ("-A",)]
    expected_v6 = [
        ("-A", CHAIN, "-o", "lo", "-j", "ACCEPT"),
        ("-A", CHAIN, "-o", TUN_INTERFACE, "-j", "ACCEPT"),
        ("-A", CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"),
        ("-A", CHAIN, "-p", "udp", "--dport", "53", "-j", "DROP"),
        ("-A", CHAIN, "-p", "tcp", "--dport", "53", "-j", "DROP"),
        ("-A", CHAIN, "-p", "tcp", "--dport", "853", "-j", "DROP"),
        *[("-A", CHAIN, "-d", cidr, "-j", "ACCEPT") for cidr in LAN_IPV6_CIDRS],
        ("-A", CHAIN, "-j", "DROP"),
    ]
    assert v6_adds == expected_v6
    assert ("-I", "OUTPUT", "1", "-j", CHAIN) in rec.args_for("ip6tables")


def test_activate_skips_ipv6_cleanly_on_disabled_kernel_legacy_and_nft():
    # 1) /proc/sys/net/ipv6 absent -> zero ip6tables calls, IPv4 stays active.
    ks = KillSwitch()
    rec_no_proc = _Recorder()
    p_exec, p_v6 = _patch(rec_no_proc, ipv6_proc=False)
    with p_exec, p_v6:
        res = asyncio.run(ks.activate(4242))
    assert res["success"] is True
    assert rec_no_proc.args_for("ip6tables") == []
    assert ("-A", CHAIN, "-j", "DROP") in rec_no_proc.args_for("iptables")

    # 2) Missing binary (127), legacy module absent (3), iptables-nft table missing (1)
    for rc, stderr in (
        (127, b"ip6tables command not found"),
        (3, b"modprobe ip6_tables failed"),
        (1, b"ip6tables v1.8.10 (nf_tables): Table does not exist"),
    ):
        ks2 = KillSwitch()
        rec = _Recorder(ipv6_present=False, ipv6_rc=rc, ipv6_stderr=stderr)
        p_exec, p_v6 = _patch(rec, ipv6_proc=True)
        with p_exec, p_v6:
            res2 = asyncio.run(ks2.activate(4242))
        assert res2["success"] is True
        assert ks2.is_active is True
        assert ("-A", CHAIN, "-j", "DROP") in rec.args_for("iptables")


def test_deactivate_removes_chain_and_jump():
    ks = KillSwitch()
    p_exec, p_v6 = _patch(_Recorder())
    with p_exec, p_v6:
        asyncio.run(ks.activate(4242))

    rec = _Recorder(hooked=False)
    p_exec, p_v6 = _patch(rec)
    with p_exec, p_v6:
        result = asyncio.run(ks.deactivate())

    assert result["success"] is True
    assert ks.is_active is False
    v4 = rec.args_for("iptables")
    assert ("-D", "OUTPUT", "-j", CHAIN) in v4
    assert ("-F", CHAIN) in v4
    assert ("-X", CHAIN) in v4


def test_deactivate_preserves_is_active_true_when_still_hooked():
    """If teardown fails to unhook the chain, is_active MUST remain True."""
    ks = KillSwitch()
    p_exec, p_v6 = _patch(_Recorder())
    with p_exec, p_v6:
        asyncio.run(ks.activate(4242))

    rec = _Recorder(hooked=True)
    p_exec, p_v6 = _patch(rec)
    with p_exec, p_v6:
        result = asyncio.run(ks.deactivate())

    assert result["success"] is False
    assert result["errorCode"] == "IPTABLES_FAILED"
    assert ks.is_active is True
    assert ks.activated_at is not None


def test_deactivate_when_not_active_is_safe():
    ks = KillSwitch()
    rec = _Recorder(hooked=False)
    p_exec, p_v6 = _patch(rec)
    with p_exec, p_v6:
        result = asyncio.run(ks.deactivate())
    assert result["success"] is True
    assert ("-X", CHAIN) in rec.args_for("iptables")


def test_activate_rolls_back_on_rule_failure():
    ks = KillSwitch()

    class _FailDrop(_Recorder):
        def __call__(self, *args, **kwargs):
            proc = super().__call__(*args, **kwargs)
            rest = list(args[1:])
            if rest[:1] == ["-w"]:
                rest = rest[2:]
            if args[0] == "iptables" and rest == ["-A", CHAIN, "-j", "DROP"]:
                return _FakeProcess(1, b"Permission denied")
            return proc

    rec = _FailDrop()
    p_exec, p_v6 = _patch(rec)
    with p_exec, p_v6:
        result = asyncio.run(ks.activate(4242))

    assert result["success"] is False
    assert result["errorCode"] == "IPTABLES_FAILED"
    assert ks.is_active is False
    assert ("-X", CHAIN) in rec.args_for("iptables")


def test_double_activate_verifies_hook_and_reapplies_if_externally_unhooked():
    ks = KillSwitch()
    p_exec, p_v6 = _patch(_Recorder(hooked=False))
    with p_exec, p_v6:
        asyncio.run(ks.activate(4242))

    # Still hooked -> zero teardown, just updates pid.
    rec_hooked = _Recorder(hooked=True)
    p_exec, p_v6 = _patch(rec_hooked)
    with p_exec, p_v6:
        res1 = asyncio.run(ks.activate(9999))
    assert res1["success"] is True
    assert ks.xray_process_id == 9999
    assert ("-D", "OUTPUT", "-j", CHAIN) not in rec_hooked.args_for("iptables")

    # Externally unhooked while is_active=True -> MUST re-apply!
    rec_unhooked = _Recorder(hooked=False)
    p_exec, p_v6 = _patch(rec_unhooked)
    with p_exec, p_v6:
        res2 = asyncio.run(ks.activate(1111))
    assert res2["success"] is True
    assert ks.xray_process_id == 1111
    assert ("-I", "OUTPUT", "1", "-j", CHAIN) in rec_unhooked.args_for("iptables")


def test_is_chain_hooked_exposes_hook_state():
    ks = KillSwitch()
    p_exec, p_v6 = _patch(_Recorder(hooked=True))
    with p_exec, p_v6:
        assert asyncio.run(ks.is_chain_hooked()) is True
    p_exec, p_v6 = _patch(_Recorder(hooked=False))
    with p_exec, p_v6:
        assert asyncio.run(ks.is_chain_hooked()) is False
