"""Tests for backend.src.singbox_downloader (no network access)."""

import io
import os
import stat
import subprocess
import tarfile
from pathlib import Path

from backend.src import singbox_downloader


def _make_release_tar(path: Path, *, binary_name: str = "sing-box") -> None:
    """Create a fake sing-box-<v>-linux-amd64.tar.gz with the member layout."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        data = b"#!/bin/sh\necho sing-box\n"
        info = tarfile.TarInfo(name=f"sing-box-1.14.9-linux-amd64/{binary_name}")
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    path.write_bytes(buf.getvalue())


def _tar_sha256(tmp_path: Path, **kwargs) -> str:
    probe = tmp_path / "_probe.tar.gz"
    _make_release_tar(probe, **kwargs)
    sha = singbox_downloader._sha256(probe)
    probe.unlink()
    return sha


def test_binary_present(tmp_path: Path) -> None:
    binary = tmp_path / "sing-box"
    assert not singbox_downloader.binary_present(binary)
    binary.write_text("binary")
    os.chmod(binary, 0o644)
    assert not singbox_downloader.binary_present(binary)
    os.chmod(binary, 0o755)
    assert singbox_downloader.binary_present(binary)


def test_resolve_asset_strips_v() -> None:
    resolved = singbox_downloader._resolve_asset(
        "sing-box-{version_no_v}-linux-amd64.tar.gz", "v1.14.9"
    )
    assert resolved == "sing-box-1.14.9-linux-amd64.tar.gz"


def test_pin_returns_none_when_version_file_missing_or_corrupt(
    monkeypatch, tmp_path: Path
) -> None:
    assert not hasattr(singbox_downloader, "FALLBACK_SINGBOX_VERSION")

    monkeypatch.setattr(singbox_downloader, "_VERSION_FILE", Path("/nonexistent/s.json"))
    assert singbox_downloader.pinned_version() is None
    assert singbox_downloader.pinned_sha256() is None

    bad = tmp_path / "bad.json"
    bad.write_text('"just a string"')
    monkeypatch.setattr(singbox_downloader, "_VERSION_FILE", bad)
    assert singbox_downloader._load_pin() == {}
    assert singbox_downloader.pinned_version() is None
    assert singbox_downloader.pinned_sha256() is None


def test_version_file_is_valid_and_pins_version_and_sha256() -> None:
    version = singbox_downloader.pinned_version()
    sha = singbox_downloader.pinned_sha256()
    assert isinstance(version, str) and version.startswith("v")
    assert isinstance(sha, str) and len(sha) == 64


def test_download_fails_closed_on_invalid_pin_without_network(
    monkeypatch, tmp_path: Path
) -> None:
    called = False

    def _never_download(*_a, **_kw):
        nonlocal called
        called = True
        return (True, "")

    monkeypatch.setattr(singbox_downloader, "_download_file", _never_download)

    monkeypatch.setattr(singbox_downloader, "_load_pin", lambda: {})
    res = singbox_downloader.download_singbox(tmp_path / "install")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    monkeypatch.setattr(
        singbox_downloader,
        "_load_pin",
        lambda: {"version": "v1.14.9", "sha256": None},
    )
    res = singbox_downloader.download_singbox(tmp_path / "install")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    monkeypatch.setattr(
        singbox_downloader,
        "_load_pin",
        lambda: {"version": "v1.14.9", "sha256": "b" * 64},
    )
    res = singbox_downloader.download_singbox(tmp_path / "install", version="v1.12.0")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    assert called is False


def test_download_stages_atomically_and_writes_version_stamp(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / "install"
    target.mkdir()
    stale_stage = target / ".singbox-stage-oldcrash"
    stale_stage.mkdir()
    (stale_stage / "partial").write_text("junk")
    existing = target / "sing-box"
    existing.write_text("old")
    os.chmod(existing, 0o755)
    old_inode = existing.stat().st_ino

    good_sha = _tar_sha256(tmp_path)

    def fake_download(url, dest):
        assert "v1.14.9" in url
        _make_release_tar(Path(dest))
        return (True, "")

    replace_calls = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replace_calls.append((Path(src), Path(dst)))
        assert Path(src).parent.parent == target
        return real_replace(src, dst)

    monkeypatch.setattr(singbox_downloader, "_download_file", fake_download)
    monkeypatch.setattr(os, "replace", spy_replace)
    monkeypatch.setattr(
        singbox_downloader,
        "_load_pin",
        lambda: {
            "repo": "SagerNet/sing-box",
            "asset": "sing-box-{version_no_v}-linux-amd64.tar.gz",
            "version": "v1.14.9",
            "sha256": good_sha,
        },
    )

    result = singbox_downloader.download_singbox(target)
    assert result["success"] is True, result
    assert result["version"] == "v1.14.9"
    assert singbox_downloader.binary_present(existing)
    assert existing.stat().st_ino != old_inode
    assert stat.S_IMODE(existing.stat().st_mode) == 0o755

    stamp = target / singbox_downloader.VERSION_STAMP_NAME
    assert stamp.read_text(encoding="utf-8") == "v1.14.9\n"
    assert stat.S_IMODE(stamp.stat().st_mode) == 0o644
    assert [dst.name for _, dst in replace_calls] == [
        singbox_downloader.BINARY_NAME,
        singbox_downloader.VERSION_STAMP_NAME,
    ]
    assert not list(target.glob(".singbox-stage-*"))


def test_download_checksum_mismatch_preserves_existing(
    monkeypatch, tmp_path: Path
) -> None:
    target = tmp_path / "install"
    target.mkdir()
    existing = target / "sing-box"
    existing.write_text("keep")
    os.chmod(existing, 0o755)

    monkeypatch.setattr(
        singbox_downloader,
        "_download_file",
        lambda url, dest: (_make_release_tar(Path(dest)) is None, ""),
    )
    monkeypatch.setattr(
        singbox_downloader,
        "_load_pin",
        lambda: {
            "asset": "sing-box-{version_no_v}-linux-amd64.tar.gz",
            "version": "v1.14.9",
            "sha256": "00" * 32,
        },
    )

    result = singbox_downloader.download_singbox(target)
    assert result["success"] is False
    assert result["errorCode"] == "CHECKSUM_MISMATCH"
    assert existing.read_text() == "keep"


def test_download_bad_archive(monkeypatch, tmp_path: Path) -> None:
    target = tmp_path / "install"
    bad_bytes = b"not a tarball"
    probe = tmp_path / "bad.tar.gz"
    probe.write_bytes(bad_bytes)
    bad_sha = singbox_downloader._sha256(probe)

    monkeypatch.setattr(
        singbox_downloader,
        "_download_file",
        lambda url, dest: (Path(dest).write_bytes(bad_bytes) > 0, ""),
    )
    monkeypatch.setattr(
        singbox_downloader,
        "_load_pin",
        lambda: {
            "asset": "sing-box-{version_no_v}-linux-amd64.tar.gz",
            "version": "v1.14.9",
            "sha256": bad_sha,
        },
    )

    result = singbox_downloader.download_singbox(target)
    assert result["success"] is False
    assert result["errorCode"] == "ARCHIVE_INVALID"


def test_installed_version_sidecar_and_probe(tmp_path: Path, monkeypatch) -> None:
    binary = tmp_path / "sing-box"
    binary.write_text(
        '#!/bin/sh\necho "sing-box version 1.11.15"\necho "Environment: go1.23"\n'
    )
    os.chmod(binary, 0o755)

    assert singbox_downloader.installed_version(binary) == "v1.11.15"
    stamp = tmp_path / singbox_downloader.VERSION_STAMP_NAME
    assert stamp.read_text(encoding="utf-8") == "v1.11.15\n"

    # Second read uses sidecar without invoking subprocess.
    def _fail_run(*_a, **_kw):
        raise AssertionError("subprocess.run should not run when sidecar exists")

    monkeypatch.setattr(subprocess, "run", _fail_run)
    assert singbox_downloader.installed_version(binary) == "v1.11.15"


def test_is_compatible_singbox_enforces_min_version(tmp_path: Path) -> None:
    binary = tmp_path / "sing-box"
    assert singbox_downloader.is_compatible_singbox(binary) is False

    binary.write_text("#!/bin/sh\necho 'sing-box version 1.11.15'\n")
    os.chmod(binary, 0o755)
    assert singbox_downloader.is_compatible_singbox(binary) is False

    (tmp_path / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.12.0\n")
    assert singbox_downloader.is_compatible_singbox(binary) is True

    (tmp_path / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.14.9\n")
    assert singbox_downloader.is_compatible_singbox(binary) is True


def test_ensure_skips_when_matching_and_upgrades_on_drift(
    monkeypatch, tmp_path: Path
) -> None:
    binary = tmp_path / "sing-box"
    binary.write_text("x")
    os.chmod(binary, 0o755)
    (tmp_path / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.14.9\n")

    monkeypatch.setattr(singbox_downloader, "pinned_version", lambda: "v1.14.9")
    calls = []

    def fake_download(target_dir, version=None, expected_sha256=None):
        calls.append((target_dir, version, expected_sha256))
        return {"success": True, "version": "v1.14.9", "path": str(binary)}

    monkeypatch.setattr(singbox_downloader, "download_singbox", fake_download)

    result = singbox_downloader.ensure_singbox_binary(binary)
    assert result["alreadyPresent"] is True
    assert calls == []

    # Old cached v1.11.15 triggers upgrade.
    (tmp_path / singbox_downloader.VERSION_STAMP_NAME).write_text("v1.11.15\n")
    result2 = singbox_downloader.ensure_singbox_binary(binary)
    assert result2["success"] is True
    assert not result2.get("alreadyPresent")
    assert len(calls) == 1

    # Missing pin fails closed.
    monkeypatch.setattr(singbox_downloader, "pinned_version", lambda: None)
    result3 = singbox_downloader.ensure_singbox_binary(binary)
    assert result3["success"] is False
    assert result3["errorCode"] == "PIN_INVALID"


def test_download_file_uses_hardened_https_curl_and_captures_stderr(
    tmp_path: Path, monkeypatch
) -> None:
    dest = tmp_path / "sing-box.tar.gz"
    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            cmd, 28, stdout="", stderr="curl: (28) Connection timed out\n"
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(
        singbox_downloader,
        "system_ca_bundle",
        lambda: "/etc/ssl/certs/ca-certificates.crt",
    )
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI")

    ok, err = singbox_downloader._download_file("https://github.com/example/sb.tar.gz", dest)
    assert ok is False
    assert "Connection timed out" in err
    cmd = captured["cmd"]
    assert cmd[0] == "curl"
    assert "-fsSL" in cmd
    assert cmd[cmd.index("--proto") + 1] == "=https"
    assert cmd[cmd.index("--proto-redir") + 1] == "=https"
    assert cmd[cmd.index("--connect-timeout") + 1] == "15"
    assert cmd[cmd.index("--cacert") + 1] == "/etc/ssl/certs/ca-certificates.crt"
    assert "LD_LIBRARY_PATH" not in captured["kwargs"]["env"]
