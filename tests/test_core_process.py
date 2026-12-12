"""Tests for core_process, private 0600 configs, boot purge, and PIPE draining."""

import asyncio
import os
import stat
from pathlib import Path

import pytest

from backend.src import core_process
from backend.src.singbox_manager import SingBoxManager
from backend.src.xray_manager import XrayManager

UUID = "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75"

VLESS_PROFILE = {
    "protocol": "vless",
    "uuid": UUID,
    "address": "example.com",
    "port": 443,
    "network": "tcp",
    "security": "tls",
}

HY2_PROFILE = {
    "protocol": "hysteria2",
    "core": "sing-box",
    "password": "secret",
    "address": "h2.example.com",
    "port": 443,
    "tlsConfig": {"serverName": "h2.example.com"},
}


def _fake_binary(tmp_path: Path, name: str, script: str) -> str:
    path = tmp_path / name
    path.write_text(f"#!/bin/sh\n{script}\n")
    os.chmod(path, 0o755)
    return str(path)


def test_configs_written_0600_in_0700_runtime_dir(monkeypatch, tmp_path: Path):
    runtime_dir = tmp_path / "runtime"
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(runtime_dir))

    xm = XrayManager()
    x_cfg = Path(xm.generate_config(VLESS_PROFILE))
    assert x_cfg.parent == runtime_dir / "configs"
    assert stat.S_IMODE(os.stat(x_cfg.parent).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(x_cfg).st_mode) == 0o600
    assert x_cfg.name.startswith("xray-config-")

    # Calling generate_config() again while not running cleans up the prior file.
    x_cfg2 = Path(xm.generate_config(VLESS_PROFILE))
    assert not x_cfg.exists()
    assert x_cfg2.exists()
    x_cfg2.unlink()

    sm = SingBoxManager()
    s_cfg = Path(sm.generate_config(HY2_PROFILE))
    assert s_cfg.parent == runtime_dir / "configs"
    assert stat.S_IMODE(os.stat(s_cfg).st_mode) == 0o600
    assert s_cfg.name.startswith("singbox-config-")
    s_cfg.unlink()


def test_fallback_dir_rejects_symlink(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("DECKY_PLUGIN_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(core_process.tempfile, "gettempdir", lambda: str(tmp_path))

    target = tmp_path / "attacker-target"
    target.mkdir()
    symlink_dir = tmp_path / f"xray-decky-{os.geteuid()}"
    symlink_dir.symlink_to(target)

    with pytest.raises(RuntimeError, match="symlink|unsafe|owner"):
        core_process.resolve_config_dir()


def test_purge_stale_configs_cleans_runtime_fallback_and_legacy(
    monkeypatch, tmp_path: Path
):
    runtime_dir = tmp_path / "runtime"
    fake_tmp = tmp_path / "tmp"
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(runtime_dir))
    monkeypatch.setattr(core_process.tempfile, "gettempdir", lambda: str(fake_tmp))

    rt_configs = runtime_dir / "configs"
    rt_configs.mkdir(parents=True)
    fallback_dir = fake_tmp / f"xray-decky-{os.geteuid()}"
    fallback_dir.mkdir(parents=True)

    stale_files = [
        rt_configs / "xray-config-abc.json",
        rt_configs / "singbox-config-def.json",
        fallback_dir / "xray-config-123.json",
        fake_tmp / "xray-config-999.json",
        fake_tmp / "singbox-config-888.json",
    ]
    keep_files = [
        rt_configs / "keep-other.json",
        fake_tmp / "unrelated.json",
    ]
    for f in stale_files + keep_files:
        f.write_text("{}")

    removed = core_process.purge_stale_configs()
    assert removed == len(stale_files)
    for f in stale_files:
        assert not f.exists(), f"{f} should have been purged"
    for f in keep_files:
        assert f.exists(), f"{f} must not be deleted"


@pytest.mark.parametrize("core_cls", [XrayManager, SingBoxManager])
def test_failed_start_unlinks_config_and_clears_state(
    monkeypatch, tmp_path: Path, core_cls
):
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(tmp_path / "rt"))
    profile = VLESS_PROFILE if core_cls is XrayManager else HY2_PROFILE

    # 1) Immediate exit -> PROCESS_START_FAILED, config deleted, state cleared.
    bad_bin = _fake_binary(tmp_path, "crash-bin", 'echo "startup boom" >&2; exit 1')
    mgr = core_cls(bad_bin)
    cfg = Path(mgr.generate_config(profile))
    assert cfg.exists()
    res = asyncio.run(mgr.start(str(cfg)))
    assert res["success"] is False
    assert res["errorCode"] == "PROCESS_START_FAILED"
    assert "startup boom" in res["error"]
    assert not cfg.exists()
    assert mgr.process is None
    assert mgr.process_id is None
    assert mgr.config_file is None

    # 2) BINARY_NOT_FOUND -> config deleted, state cleared.
    mgr_missing = core_cls(str(tmp_path / "does-not-exist"))
    cfg2 = Path(mgr_missing.generate_config(profile))
    res2 = asyncio.run(mgr_missing.start(str(cfg2)))
    assert res2["success"] is False
    assert res2["errorCode"] == "BINARY_NOT_FOUND"
    assert not cfg2.exists()
    assert mgr_missing.config_file is None

    # 3) BINARY_NOT_EXECUTABLE -> config deleted, state cleared.
    non_exec = tmp_path / "non-exec"
    non_exec.write_text("#!/bin/sh\n")
    os.chmod(non_exec, 0o644)
    mgr_noexec = core_cls(str(non_exec))
    cfg3 = Path(mgr_noexec.generate_config(profile))
    res3 = asyncio.run(mgr_noexec.start(str(cfg3)))
    assert res3["success"] is False
    assert res3["errorCode"] == "BINARY_NOT_EXECUTABLE"
    assert not cfg3.exists()
    assert mgr_noexec.config_file is None


@pytest.mark.parametrize("core_cls", [XrayManager, SingBoxManager])
def test_pipe_drainer_prevents_256kb_deadlock_and_cleans_up(
    monkeypatch, tmp_path: Path, core_cls
):
    """
    A core that writes > 256 KiB continuously to stdout and stderr (including
    a single line > 64 KiB without newlines) must never block on a full kernel
    pipe buffer, and stop() must cleanly cancel drain tasks and unlink config.
    """
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(tmp_path / "rt"))
    profile = VLESS_PROFILE if core_cls is XrayManager else HY2_PROFILE

    # Write 300 KiB to stdout (including one 80 KiB unbroken line) and 300 KiB
    # to stderr, then signal readiness by creating a marker file and sleeping.
    marker = tmp_path / f"done-{core_cls.__name__}"
    py_script = (
        "import sys, time, pathlib; "
        "sys.stdout.write('A' * 80000 + '\\n'); "
        "sys.stdout.write(('warn line\\n') * 25000); sys.stdout.flush(); "
        "sys.stderr.write('B' * 80000 + '\\n'); "
        "sys.stderr.write(('err line\\n') * 25000); sys.stderr.flush(); "
        f"pathlib.Path({str(marker)!r}).write_text('ok'); "
        "time.sleep(30)"
    )
    import shlex
    import sys

    fake_bin = _fake_binary(
        tmp_path,
        f"noisy-{core_cls.__name__}",
        f"exec {shlex.quote(sys.executable)} -c {shlex.quote(py_script)}",
    )
    mgr = core_cls(fake_bin)
    cfg = Path(mgr.generate_config(profile))

    async def scenario():
        res = await mgr.start(str(cfg))
        assert res["success"] is True

        # Wait up to 3s for all 600 KiB of stdout+stderr to drain without blocking.
        for _ in range(60):
            if marker.exists():
                break
            await asyncio.sleep(0.05)
        assert marker.exists(), "Core deadlocked writing >256 KiB to stdout/stderr pipes"
        assert mgr.is_running() is True

        stop_res = await mgr.stop()
        assert stop_res["success"] is True
        assert mgr.is_running() is False
        assert not cfg.exists()
        # Drain tasks must be done/cleared (no leaked background tasks).
        assert mgr._stdout_drainer is None
        assert mgr._stderr_drainer is None

    asyncio.run(scenario())


@pytest.mark.parametrize("core_cls", [XrayManager, SingBoxManager])
def test_cancelled_start_kills_process_and_unlinks_config(
    monkeypatch, tmp_path: Path, core_cls
):
    monkeypatch.setenv("DECKY_PLUGIN_RUNTIME_DIR", str(tmp_path / "rt"))
    profile = VLESS_PROFILE if core_cls is XrayManager else HY2_PROFILE
    fake_bin = _fake_binary(tmp_path, f"sleep-{core_cls.__name__}", "exec sleep 30")
    mgr = core_cls(fake_bin)
    cfg = Path(mgr.generate_config(profile))

    async def scenario():
        task = asyncio.create_task(mgr.start(str(cfg)))
        # Wait until subprocess has actually spawned during the 0.5 s startup wait.
        for _ in range(40):
            if mgr.process is not None:
                break
            await asyncio.sleep(0.01)
        proc = mgr.process
        assert proc is not None

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert proc.returncode is not None, "cancelled start() orphaned running core"
        assert mgr.process is None
        assert mgr.is_running() is False
        assert not cfg.exists()

    asyncio.run(scenario())


def test_pipe_drainer_preserves_multibyte_utf8_across_chunk_boundary():
    class _SplitStream:
        def __init__(self, chunks):
            self._chunks = list(chunks)

        async def read(self, _n):
            return self._chunks.pop(0) if self._chunks else b""

    # U+1F680 (🚀) is 4 UTF-8 bytes (\xf0\x9f\x9a\x80) split 2+2 across chunks.
    rocket = "🚀".encode("utf-8")

    async def scenario():
        drainer = core_process.PipeDrainer(
            _SplitStream([b"hello " + rocket[:2], rocket[2:] + b" world\n"])
        )
        await drainer.finish(timeout=1.0)
        assert drainer.text() == "hello 🚀 world"

    asyncio.run(scenario())

