"""Tests for backend.src.stats (statsquery parsing, speed, TTL cache, locking, reaping)."""

import asyncio
import json
from unittest.mock import patch

from backend.src.stats import TrafficStats


class _FakeProcess:
    def __init__(self, returncode: int, stdout: bytes, delay: float = 0.0):
        self.returncode = returncode
        self._stdout = stdout
        self._delay = delay
        self.killed = False
        self.waited = False

    async def communicate(self):
        if self._delay:
            await asyncio.sleep(self._delay)
        return self._stdout, b""

    def kill(self):
        self.killed = True
        self.returncode = -9

    async def wait(self):
        self.waited = True
        return self.returncode


def _statsquery_output(uplink, downlink):
    return json.dumps(
        {
            "stat": [
                {"name": "outbound>>>proxy>>>traffic>>>uplink", "value": str(uplink)},
                {
                    "name": "outbound>>>proxy>>>traffic>>>downlink",
                    "value": str(downlink),
                },
                {"name": "outbound>>>direct>>>traffic>>>uplink", "value": "999999"},
            ]
        }
    ).encode()


def _patch_exec(process):
    async def fake_exec(*_args, **_kwargs):
        return process

    return patch("asyncio.create_subprocess_exec", fake_exec)


def test_query_totals_parses_proxy_counters_only():
    stats = TrafficStats()
    with _patch_exec(_FakeProcess(0, _statsquery_output(100, 2000))):
        totals = asyncio.run(stats.query_totals("/bin/xray"))
    assert totals == {"uplink": 100, "downlink": 2000}


def test_query_totals_failures():
    stats = TrafficStats()
    with _patch_exec(_FakeProcess(1, b"")):
        assert asyncio.run(stats.query_totals("/bin/xray")) is None
    with _patch_exec(_FakeProcess(0, b"not json")):
        assert asyncio.run(stats.query_totals("/bin/xray")) is None


def test_query_totals_kills_and_reaps_on_timeout():
    stats = TrafficStats()
    proc = _FakeProcess(None, b"", delay=10.0)
    with _patch_exec(proc):
        res = asyncio.run(stats.query_totals("/bin/xray", timeout=0.05))
    assert res is None
    assert proc.killed is True
    assert proc.waited is True


def test_sample_computes_speeds_between_samples():
    stats = TrafficStats()
    clock = {"t": 100.0}

    def monotonic():
        return clock["t"]

    async def scenario():
        with _patch_exec(_FakeProcess(0, _statsquery_output(1000, 5000))):
            first = await stats.sample("/bin/xray", monotonic=monotonic)
        clock["t"] += 2.0
        with _patch_exec(_FakeProcess(0, _statsquery_output(3000, 15000))):
            second = await stats.sample("/bin/xray", monotonic=monotonic)
        return first, second

    first, second = asyncio.run(scenario())
    # First sample has no baseline: zero speeds.
    assert first["uplinkSpeed"] == 0
    assert first["downlinkSpeed"] == 0
    # (3000-1000)/2s and (15000-5000)/2s
    assert second["uplinkSpeed"] == 1000
    assert second["downlinkSpeed"] == 5000
    assert second["uplink"] == 3000
    assert second["downlink"] == 15000


def test_sample_clamps_counter_reset_and_reset_clears_baseline():
    stats = TrafficStats()
    clock = {"t": 0.0}

    def monotonic():
        return clock["t"]

    async def scenario():
        with _patch_exec(_FakeProcess(0, _statsquery_output(5000, 5000))):
            await stats.sample("/bin/xray", monotonic=monotonic)
        # Advance past the 1.5 s TTL cache window so a fresh sample is queried.
        clock["t"] += 2.0
        # xray restarted: counters went backwards -> speeds clamp to 0.
        with _patch_exec(_FakeProcess(0, _statsquery_output(100, 100))):
            after_reset = await stats.sample("/bin/xray", monotonic=monotonic)

        stats.reset()
        clock["t"] += 0.5  # reset() must clear TTL cache too
        with _patch_exec(_FakeProcess(0, _statsquery_output(200, 200))):
            fresh = await stats.sample("/bin/xray", monotonic=monotonic)
        return after_reset, fresh

    after_reset, fresh = asyncio.run(scenario())
    assert after_reset["uplinkSpeed"] == 0
    assert after_reset["downlinkSpeed"] == 0
    # After reset() the next sample has no baseline again and reflects new counters.
    assert fresh["uplink"] == 200
    assert fresh["uplinkSpeed"] == 0


def test_sample_ttl_cache_and_concurrent_coalescing():
    stats = TrafficStats(cache_ttl=1.5)
    clock = {"t": 50.0}
    spawns = 0

    async def fake_exec(*_args, **_kwargs):
        nonlocal spawns
        spawns += 1
        return _FakeProcess(0, _statsquery_output(spawns * 1000, spawns * 2000), delay=0.05)

    async def scenario():
        with patch("asyncio.create_subprocess_exec", fake_exec):
            # Two concurrent callers (e.g. QAM + Admin panel) must coalesce to 1 spawn.
            r1, r2 = await asyncio.gather(
                stats.sample("/bin/xray", monotonic=lambda: clock["t"]),
                stats.sample("/bin/xray", monotonic=lambda: clock["t"]),
            )
            assert spawns == 1
            assert r1 == r2

            # Calling again within 1.5 s serves the cached sample (no spawn).
            clock["t"] += 1.0
            r3 = await stats.sample("/bin/xray", monotonic=lambda: clock["t"])
            assert spawns == 1
            assert r3 == r1

            # Calling at >= 1.5 s spawns a fresh query and computes speed.
            clock["t"] += 1.0
            r4 = await stats.sample("/bin/xray", monotonic=lambda: clock["t"])
            assert spawns == 2
            assert r4["uplink"] == 2000
            assert r4["uplinkSpeed"] == 500  # 1000 / 2.0 s

    asyncio.run(scenario())
