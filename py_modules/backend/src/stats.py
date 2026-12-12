"""
Traffic statistics via the xray-core StatsService.

The generated config enables the stats API on a localhost-only inbound;
totals are read with `xray api statsquery` (no extra gRPC dependencies)
and per-second speeds are derived by diffing successive samples.
"""

import asyncio
import json
import time
from typing import Any, Dict, Optional, Tuple

API_PORT = 10085
_QUERY_TIMEOUT = 5.0
_DEFAULT_CACHE_TTL = 1.5

_UPLINK_KEY = "outbound>>>proxy>>>traffic>>>uplink"
_DOWNLINK_KEY = "outbound>>>proxy>>>traffic>>>downlink"


class TrafficStats:
    """Samples cumulative counters with lock-serialized TTL caching."""

    def __init__(self, cache_ttl: float = _DEFAULT_CACHE_TTL) -> None:
        self._last: Optional[Dict[str, float]] = None
        self._cache_ttl: float = max(0.0, float(cache_ttl))
        self._cached_sample: Optional[Dict[str, Any]] = None
        self._cached_at: float = 0.0
        self._lock_entry: Optional[Tuple[asyncio.AbstractEventLoop, asyncio.Lock]] = (
            None
        )

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._lock_entry is not None and self._lock_entry[0] is loop:
            return self._lock_entry[1]
        lock = asyncio.Lock()
        self._lock_entry = (loop, lock)
        return lock

    def reset(self) -> None:
        """Forget previous baseline and cached sample (call on connect/disconnect)."""
        self._last = None
        self._cached_sample = None
        self._cached_at = 0.0

    async def query_totals(
        self,
        xray_binary: str,
        api_port: int = API_PORT,
        timeout: float = _QUERY_TIMEOUT,
    ) -> Optional[Dict[str, int]]:
        """Read cumulative uplink/downlink bytes; None if unavailable."""
        process = None
        try:
            process = await asyncio.create_subprocess_exec(
                xray_binary,
                "api",
                "statsquery",
                f"--server=127.0.0.1:{api_port}",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
            if process.returncode != 0:
                return None
            data = json.loads(stdout.decode("utf-8", errors="ignore") or "{}")
        except asyncio.TimeoutError:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                await process.wait()
            return None
        except asyncio.CancelledError:
            if process is not None and process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
                try:
                    await process.wait()
                except Exception:
                    pass
            raise
        except (OSError, json.JSONDecodeError, ValueError):
            return None

        uplink = downlink = 0
        for item in data.get("stat", []):
            if not isinstance(item, dict):
                continue
            try:
                value = int(item.get("value") or 0)
            except (ValueError, TypeError):
                continue
            name = item.get("name", "")
            if name == _UPLINK_KEY:
                uplink = value
            elif name == _DOWNLINK_KEY:
                downlink = value
        return {"uplink": uplink, "downlink": downlink}

    async def sample(
        self,
        xray_binary: str,
        api_port: int = API_PORT,
        monotonic=time.monotonic,
    ) -> Optional[Dict[str, Any]]:
        """
        One stats sample: cumulative totals plus bytes/second computed
        against the previous sample. Serialized with a short TTL cache so
        concurrent QAM and Web Admin callers coalesce into one subprocess.
        """
        async with self._get_lock():
            now = monotonic()
            if (
                self._cached_sample is not None
                and self._cache_ttl > 0
                and (now - self._cached_at) < self._cache_ttl
            ):
                return dict(self._cached_sample)

            totals = await self.query_totals(xray_binary, api_port)
            if totals is None:
                return None

            now = monotonic()
            uplink_speed = downlink_speed = 0
            if self._last is not None:
                elapsed = now - self._last["t"]
                if elapsed > 0:
                    # Counters reset when xray restarts; clamp negative deltas.
                    uplink_speed = int(
                        max(0, totals["uplink"] - self._last["up"]) / elapsed
                    )
                    downlink_speed = int(
                        max(0, totals["downlink"] - self._last["down"]) / elapsed
                    )

            self._last = {
                "t": now,
                "up": float(totals["uplink"]),
                "down": float(totals["downlink"]),
            }
            result: Dict[str, Any] = {
                "uplink": totals["uplink"],
                "downlink": totals["downlink"],
                "uplinkSpeed": uplink_speed,
                "downlinkSpeed": downlink_speed,
            }
            self._cached_sample = result
            self._cached_at = now
            return dict(result)
