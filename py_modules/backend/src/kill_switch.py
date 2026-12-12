"""
Kill Switch - Blocks non-tunnel internet traffic when the proxy is armed or down.

Uses a dedicated firewall chain (XRAY_KILLSWITCH) hooked into OUTPUT on both
IPv4 (iptables) and IPv6 (ip6tables) so rules can always be removed cleanly,
even after a plugin reload or crash where in-memory state is gone.

While active, the chain permits only:
  * loopback (SOCKS/HTTP inbounds and local DNS live on 127.0.0.1),
  * the TUN interface (xray0 — game/app traffic entering the encrypted tunnel),
  * sockets explicitly marked with PROXY_FWMARK (0x5852) by xray-core / sing-box
    for the upstream proxy tunnel and bootstrap DNS (replacing the legacy
    --uid-owner 0 rule that let every root process bypass the kill switch), and
  * non-DNS local LAN, link-local, mDNS, and Steam Remote Play broadcast
    traffic (after explicitly dropping unmarked UDP/TCP 53 and TCP 853), so the
    phone Web Admin Panel (:8765), SSH, and LAN play remain reachable while
    CGNAT (100.64.0.0/10) and all public internet traffic stay strictly dropped.
"""

import time
from typing import Any, Dict, List, Optional, Tuple

from .net_env import (
    LAN_IPV4_CIDRS,
    LAN_IPV6_CIDRS,
    PROXY_FWMARK_HEX,
    TUN_INTERFACE,
    ipv6_available,
    is_iptables_unavailable,
    run_iptables,
)

# Dedicated chain name. Keeping our rules in their own chain means teardown is a
# surgical flush+delete that never touches the user's own firewall rules, and is
# idempotent: deactivate() works even if we no longer know which rules we added
# (e.g. after the plugin was reloaded while the kill switch was active).
CHAIN = "XRAY_KILLSWITCH"

# iptables/ip6tables binaries (IPv4 is required; IPv6 is skipped cleanly when
# disabled or unsupported on legacy or iptables-nft kernels).
_IPV4 = "iptables"
_IPV6 = "ip6tables"

# How many times to retry removing the OUTPUT->CHAIN jump. A previous session
# that crashed before cleanup could have left more than one jump in place.
_MAX_JUMP_DELETES = 10


class KillSwitch:
    """
    Manages kill switch functionality using a dedicated fwmark-based firewall chain.

    When activated, blocks all outgoing internet and DNS traffic except loopback,
    the TUN interface, fwmarked proxy-core sockets, and non-DNS local LAN peers.
    """

    def __init__(self):
        """Initialize KillSwitch."""
        self.is_active: bool = False
        self.activated_at: Optional[float] = None
        self.xray_process_id: Optional[int] = None

    async def _run(self, cmd: str, args: List[str]) -> Tuple[int, str]:
        """Run an iptables/ip6tables command with scrubbed env and bounded timeout."""
        return await run_iptables(cmd, args, timeout=10.0)

    def _chain_rules(self, cmd: str) -> List[List[str]]:
        """The ACCEPT/DROP rules that go inside the chain, in exact order."""
        rules: List[List[str]] = [
            ["-A", CHAIN, "-o", "lo", "-j", "ACCEPT"],
            ["-A", CHAIN, "-o", TUN_INTERFACE, "-j", "ACCEPT"],
            ["-A", CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"],
            # Block unmarked DNS/DoT before permitting LAN CIDRs so router DNS
            # (192.168.x.1:53 / fe80::1:53) cannot leak in plaintext.
            ["-A", CHAIN, "-p", "udp", "--dport", "53", "-j", "DROP"],
            ["-A", CHAIN, "-p", "tcp", "--dport", "53", "-j", "DROP"],
            ["-A", CHAIN, "-p", "tcp", "--dport", "853", "-j", "DROP"],
        ]
        cidrs = LAN_IPV6_CIDRS if cmd == _IPV6 else LAN_IPV4_CIDRS
        for cidr in cidrs:
            rules.append(["-A", CHAIN, "-d", cidr, "-j", "ACCEPT"])
        rules.append(["-A", CHAIN, "-j", "DROP"])
        return rules

    async def _apply_family(self, cmd: str, required: bool) -> Optional[str]:
        """
        Build and hook the chain for one address family.

        Returns None on success (or graceful skip for unavailable IPv6 on legacy
        or iptables-nft kernels), or an error string on failure.
        """
        if not required and not ipv6_available():
            return None

        # Probe the built-in OUTPUT chain so missing custom CHAIN never looks
        # like an unavailable binary/table/family.
        rc, err = await self._run(cmd, ["-S", "OUTPUT"])
        if rc != 0:
            if not required and is_iptables_unavailable(rc, err):
                return None
            return err or f"{cmd} unavailable"

        rc, err = await self._run(cmd, ["-N", CHAIN])
        if rc != 0 and "already exists" not in err.lower():
            if not required and is_iptables_unavailable(rc, err):
                return None
            return err or f"{cmd} -N {CHAIN} failed"
        rc, err = await self._run(cmd, ["-F", CHAIN])
        if rc != 0:
            if not required and is_iptables_unavailable(rc, err):
                return None
            return err or f"{cmd} -F {CHAIN} failed"

        for rule in self._chain_rules(cmd):
            rc, err = await self._run(cmd, rule)
            if rc != 0:
                if not required and is_iptables_unavailable(rc, err):
                    return None
                return err or f"{cmd} rule failed"

        # Hook the chain into OUTPUT, avoiding a duplicate jump if one exists.
        rc, _ = await self._run(cmd, ["-C", "OUTPUT", "-j", CHAIN])
        if rc != 0:
            rc, err = await self._run(cmd, ["-I", "OUTPUT", "1", "-j", CHAIN])
            if rc != 0:
                if not required and is_iptables_unavailable(rc, err):
                    return None
                return err or f"{cmd} OUTPUT hook failed"
        return None

    async def activate(self, xray_process_id: int) -> Dict[str, Any]:
        """
        Activate (or verify already-active) kill switch.

        Args:
            xray_process_id: PID of proxy core (kept for status/logging; rules
                             match by PROXY_FWMARK, surviving core restarts).

        Returns:
            Dictionary with activation result.
        """
        try:
            if self.is_active and await self._chain_still_hooked():
                # Already hooked: update PID without tearing down the chain
                # (zero leak gap during proactive-arm -> crash transitions).
                self.xray_process_id = xray_process_id
                return {"success": True, "message": "Kill switch already active"}

            # Always start from a clean slate: a prior session may have left the
            # chain or duplicate OUTPUT jumps behind.
            await self._teardown()

            # IPv4 is required; IPv6 is best-effort (skipped cleanly if disabled/absent).
            err = await self._apply_family(_IPV4, required=True)
            if err is None:
                err = await self._apply_family(_IPV6, required=False)
            if err is not None:
                await self._teardown()
                return {
                    "success": False,
                    "error": f"Failed to apply kill switch rules: {err}",
                    "errorCode": "IPTABLES_FAILED",
                }

            self.is_active = True
            self.activated_at = time.time()
            self.xray_process_id = xray_process_id

            return {"success": True, "activatedAt": int(self.activated_at)}

        except Exception as e:
            # Best-effort cleanup so we never leave a half-applied DROP in place.
            await self._teardown()
            return {
                "success": False,
                "error": f"Failed to activate kill switch: {str(e)}",
                "errorCode": "KILL_SWITCH_ERROR",
            }

    async def deactivate(self) -> Dict[str, Any]:
        """
        Deactivate kill switch - remove the chain and its OUTPUT hook.

        Safe to call at any time, including after a plugin reload when the
        in-memory rule state was lost: teardown targets the named chain, not
        tracked rule numbers. Reports failure and preserves ``is_active = True``
        if the chain is still hooked into OUTPUT afterwards, so the UI cannot
        claim "off" while traffic is still blocked.
        """
        try:
            await self._teardown()

            still_hooked = await self._chain_still_hooked()
            if still_hooked:
                self.is_active = True
                return {
                    "success": False,
                    "error": (
                        "Kill switch rules could not be fully removed; the "
                        f"{CHAIN} chain is still active. Traffic may remain "
                        "blocked."
                    ),
                    "errorCode": "IPTABLES_FAILED",
                }

            self.is_active = False
            self.activated_at = None
            self.xray_process_id = None
            return {"success": True}

        except Exception as e:
            return {
                "success": False,
                "error": f"Failed to deactivate kill switch: {str(e)}",
                "errorCode": "KILL_SWITCH_ERROR",
            }

    async def _teardown(self) -> None:
        """
        Remove every OUTPUT->CHAIN jump and delete the chain, on both families.

        Idempotent: missing chain / missing jump / missing binary are treated as
        success. This is the operation that actually unblocks traffic, so it must
        never raise.
        """
        families = (_IPV4, _IPV6) if ipv6_available() else (_IPV4,)
        for cmd in families:
            for _ in range(_MAX_JUMP_DELETES):
                rc, _err = await self._run(cmd, ["-D", "OUTPUT", "-j", CHAIN])
                if rc != 0:
                    break
            await self._run(cmd, ["-F", CHAIN])
            await self._run(cmd, ["-X", CHAIN])

    async def is_chain_hooked(self) -> bool:
        """True if the kill-switch firewall chain is currently hooked into OUTPUT."""
        return await self._chain_still_hooked()

    async def _chain_still_hooked(self) -> bool:
        """True if the OUTPUT->CHAIN jump still exists on any present family."""
        families = (_IPV4, _IPV6) if ipv6_available() else (_IPV4,)
        for cmd in families:
            rc, _ = await self._run(cmd, ["-C", "OUTPUT", "-j", CHAIN])
            if rc == 0:
                return True
        return False

    def get_status(self) -> Dict[str, Any]:
        """
        Get current kill switch status.

        Returns:
            Dictionary with status information.
        """
        return {
            "isActive": self.is_active,
            "activatedAt": int(self.activated_at) if self.activated_at else None,
            "processId": self.xray_process_id,
            "chain": CHAIN,
        }
