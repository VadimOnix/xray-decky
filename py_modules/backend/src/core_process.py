"""
Shared core-process helpers for xray-core and sing-box.

Handles private 0o700 config directories, 0o600 temporary config files,
startup stale-config purging, and bounded chunked stdout/stderr PIPE draining
(preventing 64 KiB kernel pipe deadlocks during long-running proxy sessions).
"""

import asyncio
import json
import os
import stat
import tempfile
from collections import deque
from pathlib import Path
from typing import Any, Deque, Dict, Optional

_MAX_DRAIN_LINES = 50
_MAX_LINE_CHARS = 512
_READ_CHUNK_BYTES = 4096


def _verify_private_dir(path: Path) -> None:
    """Ensure path is a real directory owned by the current effective UID."""
    if path.is_symlink():
        raise RuntimeError(f"Refusing to use symlink config directory: {path}")
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise RuntimeError(f"Config path is not a directory: {path}")
    if st.st_uid != os.geteuid():
        raise RuntimeError(f"Config directory has unexpected owner: {path}")


def resolve_config_dir() -> Path:
    """
    Resolve and secure (0o700) the private directory for generated core configs.

    Prefers ``$DECKY_PLUGIN_RUNTIME_DIR/configs`` when running under Decky;
    falls back to a per-UID private directory under ``tempfile.gettempdir()``
    (rejecting symlinks and wrong ownership).
    """
    runtime_dir = os.environ.get("DECKY_PLUGIN_RUNTIME_DIR", "").strip()
    if runtime_dir:
        config_dir = Path(runtime_dir) / "configs"
        if config_dir.is_symlink():
            raise RuntimeError(
                f"Refusing to use symlink config directory: {config_dir}"
            )
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        _verify_private_dir(config_dir)
        os.chmod(config_dir, 0o700)
        return config_dir

    config_dir = Path(tempfile.gettempdir()) / f"xray-decky-{os.geteuid()}"
    if config_dir.is_symlink():
        raise RuntimeError(f"Refusing to use symlink config directory: {config_dir}")
    if not config_dir.exists():
        config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    _verify_private_dir(config_dir)
    os.chmod(config_dir, 0o700)
    return config_dir


def write_private_config(core: str, data: Dict[str, Any]) -> str:
    """Write a core JSON config atomically with 0o600 permissions inside the private dir."""
    config_dir = resolve_config_dir()
    path: Optional[str] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f"{core}-config-",
            suffix=".json",
            dir=str(config_dir),
            delete=False,
        ) as f:
            path = f.name
            os.chmod(path, 0o600)
            json.dump(data, f, indent=2)
        return path
    except Exception:
        if path:
            remove_config_file(path)
        raise


def remove_config_file(path: Optional[str]) -> None:
    """Best-effort removal of a generated core config file."""
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


def _purge_matching_files(directory: Path, patterns: tuple[str, ...]) -> int:
    if not directory.exists() or directory.is_symlink() or not directory.is_dir():
        return 0
    removed = 0
    euid = os.geteuid()
    for pattern in patterns:
        for candidate in directory.glob(pattern):
            try:
                if candidate.is_symlink():
                    continue
                st = os.lstat(candidate)
                if not stat.S_ISREG(st.st_mode) or st.st_uid != euid:
                    continue
                candidate.unlink()
                removed += 1
            except OSError:
                continue
    return removed


def purge_stale_configs() -> int:
    """
    Remove leftover generated core config files from previous runs/crashes.

    Cleans persistent ``$DECKY_PLUGIN_RUNTIME_DIR/configs``, the per-UID fallback
    directory, and legacy ``/tmp/{xray,singbox}-config-*.json`` paths.
    """
    removed = 0
    runtime_dir = os.environ.get("DECKY_PLUGIN_RUNTIME_DIR", "").strip()
    if runtime_dir:
        removed += _purge_matching_files(
            Path(runtime_dir) / "configs", ("*-config-*.json",)
        )

    tmp_root = Path(tempfile.gettempdir())
    fallback_dir = tmp_root / f"xray-decky-{os.geteuid()}"
    try:
        if fallback_dir.exists() and not fallback_dir.is_symlink():
            st = os.lstat(fallback_dir)
            if stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid():
                removed += _purge_matching_files(fallback_dir, ("*-config-*.json",))
    except OSError:
        pass

    removed += _purge_matching_files(
        tmp_root, ("xray-config-*.json", "singbox-config-*.json")
    )
    return removed


class PipeDrainer:
    """
    Continuously drains a subprocess PIPE into a bounded ring buffer.

    Reads in fixed-size chunks (never ``readline()``) so unbounded log lines
    never raise ``asyncio.LimitOverrunError`` and full 64 KiB kernel pipe
    buffers can never deadlock a running core subprocess.
    """

    def __init__(self, stream: Optional[asyncio.StreamReader]) -> None:
        self._lines: Deque[str] = deque(maxlen=_MAX_DRAIN_LINES)
        self._task: Optional[asyncio.Task] = (
            asyncio.create_task(self._drain(stream)) if stream is not None else None
        )

    async def _drain(self, stream: asyncio.StreamReader) -> None:
        import codecs

        decoder = codecs.getincrementaldecoder("utf-8")("ignore")
        partial = ""
        truncated = False
        try:
            while True:
                chunk = await stream.read(_READ_CHUNK_BYTES)
                if not chunk:
                    tail = decoder.decode(b"", final=True)
                    if tail and not truncated:
                        partial += tail[: _MAX_LINE_CHARS - len(partial)]
                    break
                text = decoder.decode(chunk, final=False)
                if not text:
                    continue
                parts = text.split("\n")
                for idx, segment in enumerate(parts):
                    if idx > 0:
                        self._lines.append(partial.rstrip("\r"))
                        partial = ""
                        truncated = False
                    if not truncated and segment:
                        remaining = _MAX_LINE_CHARS - len(partial)
                        if len(segment) > remaining:
                            partial += segment[:remaining]
                            truncated = True
                        else:
                            partial += segment
            if partial.strip():
                self._lines.append(partial.rstrip("\r"))
        except asyncio.CancelledError:
            raise
        except Exception:
            pass

    async def finish(self, timeout: float = 1.0) -> None:
        """Wait for EOF up to ``timeout`` seconds, cancelling if still open."""
        task = self._task
        if task is None:
            return
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        except asyncio.TimeoutError:
            await self.cancel()
        except Exception:
            pass

    async def cancel(self) -> None:
        """Cancel and await the drain task cleanly."""
        task = self._task
        self._task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if current is not None and current.cancelling():
                raise
        except Exception:
            pass

    def text(self) -> str:
        """Return buffered lines joined with newlines."""
        return "\n".join(line for line in self._lines if line).strip()
