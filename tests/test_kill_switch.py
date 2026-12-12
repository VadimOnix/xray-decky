"""Tests for the fwmark-based KillSwitch firewall lifecycle with stateful iptables fake."""

import asyncio
from typing import Dict, List, Optional, Tuple
from unittest.mock import patch

from backend.src.kill_switch import CHAIN, TUN_INTERFACE, KillSwitch, _IPV6
from backend.src.net_env import LAN_IPV4_CIDRS, LAN_IPV6_CIDRS, PROXY_FWMARK_HEX

_BUILTIN_TARGETS = {"ACCEPT", "DROP", "RETURN", "REJECT", "DNAT"}


class _FakeProcess:
    """Minimal stand-in for an asyncio subprocess."""

    def __init__(self, returncode: int, stdout: bytes = b"", stderr: bytes = b""):
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr

    async def communicate(self):
        return (self._stdout, self._stderr)


class _StatefulIptables:
    """
    Stateful fake iptables/ip6tables matching real Linux legacy & nft behavior:
    - Built-in OUTPUT chain exists on every supported (binary, table).
    - -F / -C / -D / -X / -S / -A / -I on a nonexistent chain return
      rc=1 + "<bin>: No chain/target/match by that name.\\n".
    - -N on an existing chain returns rc=1 + "<bin>: Chain already exists.\\n".
    - -X refuses non-empty or still-referenced chains.
    """

    def __init__(
        self,
        *,
        ipv6_unavailable: Optional[Tuple[int, bytes]] = None,
        fail_delete: bool = False,
        fail_rule: Optional[Tuple[str, Tuple[str, ...]]] = None,
        prehooked_v4: bool = False,
    ):
        self.calls: List[Tuple[str, Tuple[str, ...]]] = []
        self.envs: List[Optional[dict]] = []
        self.ipv6_unavailable = ipv6_unavailable
        self.fail_delete = fail_delete
        self.fail_rule = fail_rule
        self.tables: Dict[Tuple[str, str], Dict[str, List[Tuple[str, ...]]]] = {
            ("iptables", "filter"): {"OUTPUT": []},
            ("ip6tables", "filter"): {"OUTPUT": []},
        }
        if prehooked_v4:
            self.tables[("iptables", "filter")][CHAIN] = []
            self.tables[("iptables", "filter")]["OUTPUT"].append(("-j", CHAIN))

    def _no_chain(self, binary: str) -> _FakeProcess:
        return _FakeProcess(
            1, stderr=f"{binary}: No chain/target/match by that name.\n".encode()
        )

    def __call__(self, *args, **kwargs) -> _FakeProcess:
        binary = args[0]
        rest = list(args[1:])
        if rest[:1] == ["-w"]:
            rest = rest[2:]
        self.calls.append((binary, tuple(rest)))
        self.envs.append(kwargs.get("env"))

        if binary == _IPV6 and self.ipv6_unavailable is not None:
            rc, stderr = self.ipv6_unavailable
            return _FakeProcess(rc, stderr=stderr)

        table = "filter"
        if len(rest) >= 2 and rest[0] == "-t":
            table = rest[1]
            rest = rest[2:]

        if self.fail_rule is not None and (binary, tuple(rest)) == self.fail_rule:
            return _FakeProcess(1, stderr=b"Permission denied\n")

        chains = self.tables.setdefault((binary, table), {"OUTPUT": []})
        if not rest:
            return _FakeProcess(2, stderr=b"no command\n")

        op = rest[0]
        if op == "-S":
            if len(rest) == 1:
                return _FakeProcess(0)
            chain = rest[1]
            if chain not in chains:
                return self._no_chain(binary)
            return _FakeProcess(0)

        if op == "-N":
            chain = rest[1]
            if chain in chains:
                return _FakeProcess(
                    1, stderr=f"{binary}: Chain already exists.\n".encode()
                )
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
            rule = tuple(rest[2:])
            if chain not in chains:
                return self._no_chain(binary)
            chains[chain].append(rule)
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
            if self.fail_delete:
                return _FakeProcess(1, stderr=b"Permission denied\n")
            if chain not in chains or rule not in chains[chain]:
                return _FakeProcess(
                    1, stderr=f"{binary}: Bad rule (does a matching rule exist in that chain?).\n".encode()
                )
            chains[chain].remove(rule)
            return _FakeProcess(0)

        return _FakeProcess(0)

    def args_for(self, binary: str) -> List[Tuple[str, ...]]:
        return [a for b, a in self.calls if b == binary]


def _patch(fw: _StatefulIptables, ipv6_proc: bool = True):
    async def _fake_exec(*args, **kwargs):
        return fw(*args, **kwargs)

    return (
        patch("asyncio.create_subprocess_exec", side_effect=_fake_exec),
        patch("backend.src.kill_switch.ipv6_available", lambda: ipv6_proc),
    )


def test_activate_on_clean_firewall_creates_hooks_and_rules_on_both_families(monkeypatch):
    """
    C1/C2 regression test: on a clean firewall where XRAY_KILLSWITCH does NOT
    exist yet (-F returns rc=1 'No chain/target/match'), activate() MUST create
    and hook XRAY_KILLSWITCH on BOTH IPv4 and IPv6!
    """
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI")
    ks = KillSwitch()
    assert not hasattr(ks, "allow_uid")
    fw = _StatefulIptables()

    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        result = asyncio.run(ks.activate(4242))

    assert result["success"] is True, result
    assert ks.is_active is True
    assert all("LD_LIBRARY_PATH" not in (e or {}) for e in fw.envs)
    assert all("--uid-owner" not in a for _, a in fw.calls)
    assert all("--pid-owner" not in a for _, a in fw.calls)

    # Verify ACTUAL resulting firewall state on BOTH IPv4 and IPv6!
    v4 = fw.tables[("iptables", "filter")]
    assert v4["OUTPUT"] == [("-j", CHAIN)]
    assert v4[CHAIN] == [
        ("-o", "lo", "-j", "ACCEPT"),
        ("-o", TUN_INTERFACE, "-j", "ACCEPT"),
        ("-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"),
        ("-p", "udp", "--dport", "53", "-j", "DROP"),
        ("-p", "tcp", "--dport", "53", "-j", "DROP"),
        ("-p", "tcp", "--dport", "853", "-j", "DROP"),
        *[("-d", cidr, "-j", "ACCEPT") for cidr in LAN_IPV4_CIDRS],
        ("-j", "DROP"),
    ]
    assert all("100.64.0.0/10" not in r for r in v4[CHAIN])

    v6 = fw.tables[("ip6tables", "filter")]
    assert v6["OUTPUT"] == [("-j", CHAIN)]
    assert v6[CHAIN] == [
        ("-o", "lo", "-j", "ACCEPT"),
        ("-o", TUN_INTERFACE, "-j", "ACCEPT"),
        ("-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"),
        ("-p", "udp", "--dport", "53", "-j", "DROP"),
        ("-p", "tcp", "--dport", "53", "-j", "DROP"),
        ("-p", "tcp", "--dport", "853", "-j", "DROP"),
        *[("-d", cidr, "-j", "ACCEPT") for cidr in LAN_IPV6_CIDRS],
        ("-j", "DROP"),
    ]


def test_activate_skips_ipv6_cleanly_on_disabled_kernel_legacy_and_nft():
    # 1) /proc/sys/net/ipv6 absent -> zero ip6tables calls, IPv4 active.
    ks = KillSwitch()
    fw_no_proc = _StatefulIptables()
    p_exec, p_v6 = _patch(fw_no_proc, ipv6_proc=False)
    with p_exec, p_v6:
        res = asyncio.run(ks.activate(4242))
    assert res["success"] is True
    assert fw_no_proc.args_for("ip6tables") == []
    assert fw_no_proc.tables[("iptables", "filter")]["OUTPUT"] == [("-j", CHAIN)]

    # 2) Missing binary (127), legacy module absent (3), iptables-nft table missing (1)
    for rc, stderr in (
        (127, b"ip6tables command not found"),
        (3, b"modprobe ip6_tables failed"),
        (1, b"ip6tables v1.8.10 (nf_tables): Table does not exist"),
    ):
        ks2 = KillSwitch()
        fw = _StatefulIptables(ipv6_unavailable=(rc, stderr))
        p_exec, p_v6 = _patch(fw, ipv6_proc=True)
        with p_exec, p_v6:
            res2 = asyncio.run(ks2.activate(4242))
        assert res2["success"] is True, res2
        assert ks2.is_active is True
        assert fw.tables[("iptables", "filter")]["OUTPUT"] == [("-j", CHAIN)]


def test_deactivate_removes_chain_and_jump_on_both_families():
    ks = KillSwitch()
    fw = _StatefulIptables()
    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        assert asyncio.run(ks.activate(4242))["success"] is True
        result = asyncio.run(ks.deactivate())

    assert result["success"] is True
    assert ks.is_active is False
    assert fw.tables[("iptables", "filter")] == {"OUTPUT": []}
    assert fw.tables[("ip6tables", "filter")] == {"OUTPUT": []}


def test_deactivate_preserves_is_active_true_when_still_hooked():
    ks = KillSwitch()
    fw = _StatefulIptables()
    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        assert asyncio.run(ks.activate(4242))["success"] is True
        fw.fail_delete = True
        result = asyncio.run(ks.deactivate())

    assert result["success"] is False
    assert result["errorCode"] == "IPTABLES_FAILED"
    assert ks.is_active is True
    assert ks.activated_at is not None


def test_deactivate_when_not_active_is_safe():
    ks = KillSwitch()
    fw = _StatefulIptables()
    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        result = asyncio.run(ks.deactivate())
    assert result["success"] is True
    assert fw.tables[("iptables", "filter")] == {"OUTPUT": []}


def test_activate_rolls_back_on_rule_failure():
    ks = KillSwitch()
    fw = _StatefulIptables(
        fail_rule=("iptables", ("-A", CHAIN, "-j", "DROP"))
    )
    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        result = asyncio.run(ks.activate(4242))

    assert result["success"] is False
    assert result["errorCode"] == "IPTABLES_FAILED"
    assert ks.is_active is False
    assert fw.tables[("iptables", "filter")] == {"OUTPUT": []}


def test_double_activate_verifies_hook_and_reapplies_if_externally_unhooked():
    ks = KillSwitch()
    fw = _StatefulIptables()
    p_exec, p_v6 = _patch(fw)
    with p_exec, p_v6:
        assert asyncio.run(ks.activate(4242))["success"] is True

        # Still hooked -> zero teardown, just updates pid.
        calls_before = len(fw.calls)
        res1 = asyncio.run(ks.activate(9999))
        assert res1["success"] is True
        assert ks.xray_process_id == 9999
        assert all(
            a[:2] != ("-D", "OUTPUT") for _, a in fw.calls[calls_before:]
        )

        # Externally unhooked while is_active=True -> MUST re-apply on both families!
        fw.tables[("iptables", "filter")]["OUTPUT"].clear()
        fw.tables[("ip6tables", "filter")]["OUTPUT"].clear()
        res2 = asyncio.run(ks.activate(1111))
        assert res2["success"] is True
        assert ks.xray_process_id == 1111
        assert fw.tables[("iptables", "filter")]["OUTPUT"] == [("-j", CHAIN)]
        assert fw.tables[("ip6tables", "filter")]["OUTPUT"] == [("-j", CHAIN)]


def test_is_chain_hooked_exposes_hook_state():
    ks = KillSwitch()
    fw_hooked = _StatefulIptables(prehooked_v4=True)
    p_exec, p_v6 = _patch(fw_hooked)
    with p_exec, p_v6:
        assert asyncio.run(ks.is_chain_hooked()) is True

    fw_clean = _StatefulIptables()
    p_exec, p_v6 = _patch(fw_clean)
    with p_exec, p_v6:
        assert asyncio.run(ks.is_chain_hooked()) is False
