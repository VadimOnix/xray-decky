"""Tests for backend.src.xray_downloader (no network access)."""

import io
import os
import stat
import subprocess
import zipfile
from pathlib import Path

from backend.src import xray_downloader


def _make_release_zip(
    path: Path, *, with_geo: bool = True, missing_geo: tuple[str, ...] = ()
) -> None:
    """Create a fake Xray-linux-64.zip with the expected member layout."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(xray_downloader.ARCHIVE_BINARY_NAME, b"#!/bin/sh\necho xray\n")
        if with_geo:
            for name, payload in (
                ("geoip.dat", b"geoip-data"),
                ("geosite.dat", b"geosite-data"),
            ):
                if name not in missing_geo:
                    zf.writestr(name, payload)
    path.write_bytes(buf.getvalue())


def _zip_sha256(tmp_path: Path, **kwargs) -> str:
    probe = tmp_path / "_probe.zip"
    _make_release_zip(probe, **kwargs)
    sha = xray_downloader._sha256(probe)
    probe.unlink()
    return sha


def test_binary_present(tmp_path: Path) -> None:
    binary = tmp_path / "xray-core"
    assert not xray_downloader.binary_present(binary)

    binary.write_text("binary")
    os.chmod(binary, 0o644)
    assert not xray_downloader.binary_present(binary)

    os.chmod(binary, 0o755)
    assert xray_downloader.binary_present(binary)


def test_geo_files_present(tmp_path: Path) -> None:
    assert not xray_downloader.geo_files_present(tmp_path)
    (tmp_path / "geoip.dat").write_text("a")
    assert not xray_downloader.geo_files_present(tmp_path)
    (tmp_path / "geosite.dat").write_text("b")
    assert xray_downloader.geo_files_present(tmp_path)


def test_pin_returns_none_when_version_file_missing_or_corrupt(
    tmp_path: Path, monkeypatch
) -> None:
    assert not hasattr(xray_downloader, "FALLBACK_XRAY_VERSION")

    monkeypatch.setattr(xray_downloader, "_VERSION_FILE", Path("/nonexistent/x.json"))
    assert xray_downloader.pinned_version() is None
    assert xray_downloader.pinned_sha256() is None

    bad = tmp_path / "xray_version.json"
    bad.write_text('"v9.9.9"')  # bare JSON string, not an object
    monkeypatch.setattr(xray_downloader, "_VERSION_FILE", bad)
    assert xray_downloader._load_pin() == {}
    assert xray_downloader.pinned_version() is None
    assert xray_downloader.pinned_sha256() is None

    bad_sha = tmp_path / "bad_sha.json"
    bad_sha.write_text('{"version": "v9.9.9", "sha256": "not-a-valid-hex-hash"}')
    monkeypatch.setattr(xray_downloader, "_VERSION_FILE", bad_sha)
    assert xray_downloader.pinned_version() == "v9.9.9"
    assert xray_downloader.pinned_sha256() is None


def test_version_file_is_valid_and_pins_version_and_sha256() -> None:
    version = xray_downloader.pinned_version()
    sha = xray_downloader.pinned_sha256()
    assert isinstance(version, str) and version.startswith("v")
    assert isinstance(sha, str) and len(sha) == 64


def test_download_fails_closed_on_invalid_pin_without_network(
    tmp_path: Path, monkeypatch
) -> None:
    called = False

    def _never_download(*_args, **_kwargs):
        nonlocal called
        called = True
        return (True, "")

    monkeypatch.setattr(xray_downloader, "_download_file", _never_download)

    # Missing/corrupt pin file
    monkeypatch.setattr(xray_downloader, "_load_pin", lambda: {})
    res = xray_downloader.download_xray(tmp_path / "bin")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    # Pin missing sha256
    monkeypatch.setattr(
        xray_downloader, "_load_pin", lambda: {"version": "v9.9.9", "sha256": None}
    )
    res = xray_downloader.download_xray(tmp_path / "bin")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    # Pin malformed sha256
    monkeypatch.setattr(
        xray_downloader, "_load_pin", lambda: {"version": "v9.9.9", "sha256": "abc123"}
    )
    res = xray_downloader.download_xray(tmp_path / "bin")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    # Explicit version override without expected_sha256
    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {"version": "v9.9.9", "sha256": "a" * 64},
    )
    res = xray_downloader.download_xray(tmp_path / "bin", version="v1.2.3")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    # Explicit invalid expected_sha256 even when version is None
    res = xray_downloader.download_xray(tmp_path / "bin", expected_sha256="bad")
    assert res["success"] is False
    assert res["errorCode"] == "PIN_INVALID"

    assert called is False


def test_download_stages_atomically_in_target_dir_and_writes_version_stamp(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "bin"
    target.mkdir()
    stale_stage = target / ".xray-stage-oldcrash"
    stale_stage.mkdir()
    (stale_stage / "partial").write_text("junk")
    existing_binary = target / xray_downloader.BINARY_NAME
    existing_binary.write_text("old-binary")
    os.chmod(existing_binary, 0o755)
    old_inode = existing_binary.stat().st_ino

    good_sha = _zip_sha256(tmp_path)
    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {
            "repo": "acme/fork",
            "asset": "custom.zip",
            "version": "v9.9.9",
            "sha256": good_sha.upper(),
        },
    )

    captured = {}

    def _fake_download_file(url: str, dest: Path):
        captured["url"] = url
        _make_release_zip(Path(dest), with_geo=True)
        return (True, "")

    replace_calls = []
    real_replace = os.replace

    def _spy_replace(src, dst):
        replace_calls.append((Path(src), Path(dst)))
        # Staging file must be on the same filesystem inside target_dir (no EXDEV).
        assert Path(src).parent.parent == target
        return real_replace(src, dst)

    monkeypatch.setattr(xray_downloader, "_download_file", _fake_download_file)
    monkeypatch.setattr(os, "replace", _spy_replace)

    result = xray_downloader.download_xray(target)
    assert result["success"] is True, result
    assert result["version"] == "v9.9.9"
    assert "acme/fork" in captured["url"]
    assert "custom.zip" in captured["url"]
    assert "v9.9.9" in captured["url"]

    # Binary replaced atomically (new inode, not overwritten in place).
    assert existing_binary.stat().st_ino != old_inode
    assert stat.S_IMODE(existing_binary.stat().st_mode) == 0o755
    assert stat.S_IMODE((target / "geoip.dat").stat().st_mode) == 0o644
    assert stat.S_IMODE((target / "geosite.dat").stat().st_mode) == 0o644

    stamp = target / xray_downloader.VERSION_STAMP_NAME
    assert stamp.read_text(encoding="utf-8") == "v9.9.9\n"
    assert stat.S_IMODE(stamp.stat().st_mode) == 0o644

    # Version stamp must be atomically moved LAST.
    assert [dst.name for _, dst in replace_calls][-1] == xray_downloader.VERSION_STAMP_NAME

    # No leftover staging directories.
    assert not list(target.glob(".xray-stage-*"))


def test_download_explicit_version_succeeds_with_matching_expected_sha256(
    tmp_path: Path, monkeypatch
) -> None:
    good_sha = _zip_sha256(tmp_path)
    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {"version": "v9.9.9", "sha256": "00" * 32},
    )
    monkeypatch.setattr(
        xray_downloader,
        "_download_file",
        lambda url, dest: (_make_release_zip(Path(dest)) is None, ""),
    )

    result = xray_downloader.download_xray(
        tmp_path / "bin", version="v1.2.3", expected_sha256=good_sha
    )
    assert result["success"] is True, result
    assert result["version"] == "v1.2.3"


def test_download_rejects_checksum_mismatch_without_touching_existing(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "bin"
    target.mkdir()
    existing = target / xray_downloader.BINARY_NAME
    existing.write_text("keep-me")
    os.chmod(existing, 0o755)

    monkeypatch.setattr(
        xray_downloader,
        "_download_file",
        lambda url, dest: (_make_release_zip(Path(dest)) is None, ""),
    )
    monkeypatch.setattr(
        xray_downloader, "_load_pin", lambda: {"version": "v9.9.9", "sha256": "00" * 32}
    )

    result = xray_downloader.download_xray(target)
    assert result["success"] is False
    assert result["errorCode"] == "CHECKSUM_MISMATCH"
    assert existing.read_text() == "keep-me"
    assert not list(target.glob(".xray-stage-*"))


def test_download_rejects_archive_missing_geo_files(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "bin"
    target.mkdir()
    good_sha = _zip_sha256(tmp_path, missing_geo=("geosite.dat",))

    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {"version": "v9.9.9", "sha256": good_sha},
    )
    monkeypatch.setattr(
        xray_downloader,
        "_download_file",
        lambda url, dest: (
            _make_release_zip(Path(dest), missing_geo=("geosite.dat",)) is None,
            "",
        ),
    )

    result = xray_downloader.download_xray(target)
    assert result["success"] is False
    assert result["errorCode"] == "ARCHIVE_INVALID"
    assert "geosite.dat" in result["error"]
    assert not (target / xray_downloader.BINARY_NAME).exists()
    assert not (target / xray_downloader.VERSION_STAMP_NAME).exists()


def test_download_reports_download_failure_with_stderr_detail(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {"version": "v9.9.9", "sha256": "a" * 64},
    )
    monkeypatch.setattr(
        xray_downloader,
        "_download_file",
        lambda url, dest: (False, "curl: (6) Could not resolve host: github.com"),
    )
    result = xray_downloader.download_xray(tmp_path / "bin")
    assert result["success"] is False
    assert result["errorCode"] == "DOWNLOAD_FAILED"
    assert "Could not resolve host" in result["error"]


def test_download_reports_invalid_archive(tmp_path: Path, monkeypatch) -> None:
    bad_bytes = b"not a zip file"
    probe = tmp_path / "bad.zip"
    probe.write_bytes(bad_bytes)
    bad_sha = xray_downloader._sha256(probe)

    def _bad_zip(url: str, dest: Path):
        Path(dest).write_bytes(bad_bytes)
        return (True, "")

    monkeypatch.setattr(xray_downloader, "_download_file", _bad_zip)
    result = xray_downloader.download_xray(
        tmp_path / "bin", version="v9.9.9", expected_sha256=bad_sha
    )
    assert result["success"] is False
    assert result["errorCode"] == "ARCHIVE_INVALID"


def test_download_readonly_existing_target_dir_returns_target_dir_error(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "ro-bin"
    target.mkdir()
    monkeypatch.setattr(
        xray_downloader,
        "_load_pin",
        lambda: {"version": "v9.9.9", "sha256": "a" * 64},
    )
    monkeypatch.setattr(
        xray_downloader.tempfile,
        "mkdtemp",
        lambda *a, **kw: (_ for _ in ()).throw(PermissionError("Read-only file system")),
    )
    called = False

    def _never_download(*_a, **_kw):
        nonlocal called
        called = True
        return (True, "")

    monkeypatch.setattr(xray_downloader, "_download_file", _never_download)

    result = xray_downloader.download_xray(target)
    assert result["success"] is False
    assert result["errorCode"] == "TARGET_DIR_ERROR"
    assert called is False


def test_installed_version_reads_sidecar_without_spawning_subprocess(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / xray_downloader.BINARY_NAME
    binary.write_text("#!/bin/sh\nexit 1\n")
    os.chmod(binary, 0o755)
    (tmp_path / xray_downloader.VERSION_STAMP_NAME).write_text("v26.11.9\n")

    def _fail_run(*_a, **_kw):
        raise AssertionError("subprocess.run should not run when sidecar exists")

    monkeypatch.setattr(subprocess, "run", _fail_run)
    assert xray_downloader.installed_version(binary) == "v26.11.9"


def test_installed_version_probes_legacy_binary_and_writes_sidecar(
    tmp_path: Path,
) -> None:
    binary = tmp_path / xray_downloader.BINARY_NAME
    binary.write_text(
        '#!/bin/sh\necho "Xray 26.3.27 (Xray, Penetrates Everything) 1234567"\n'
    )
    os.chmod(binary, 0o755)

    assert xray_downloader.installed_version(binary) == "v26.3.27"
    stamp = tmp_path / xray_downloader.VERSION_STAMP_NAME
    assert stamp.read_text(encoding="utf-8") == "v26.3.27\n"


def test_installed_version_probe_survives_readonly_sidecar_write(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / xray_downloader.BINARY_NAME
    binary.write_text('#!/bin/sh\necho "Xray 26.9.9 (Xray)"\n')
    os.chmod(binary, 0o755)
    monkeypatch.setattr(
        xray_downloader,
        "_write_version_stamp",
        lambda *_a, **_kw: (_ for _ in ()).throw(PermissionError("ro")),
    )
    assert xray_downloader.installed_version(binary) == "v26.9.9"


def test_installed_version_returns_none_on_failing_probe(tmp_path: Path) -> None:
    binary = tmp_path / xray_downloader.BINARY_NAME
    binary.write_text('#!/bin/sh\necho "Xray 26.9.9"\nexit 1\n')
    os.chmod(binary, 0o755)
    assert xray_downloader.installed_version(binary) is None
    assert not (tmp_path / xray_downloader.VERSION_STAMP_NAME).exists()


def test_ensure_skips_when_matching_and_upgrades_on_drift(
    tmp_path: Path, monkeypatch
) -> None:
    binary = tmp_path / xray_downloader.BINARY_NAME
    binary.write_text("binary")
    os.chmod(binary, 0o755)
    (tmp_path / "geoip.dat").write_text("a")
    (tmp_path / "geosite.dat").write_text("b")
    (tmp_path / xray_downloader.VERSION_STAMP_NAME).write_text("v26.11.9\n")

    monkeypatch.setattr(xray_downloader, "pinned_version", lambda: "v26.11.9")
    dl_calls = []

    def _fake_download(target_dir, version=None, expected_sha256=None):
        dl_calls.append((target_dir, version, expected_sha256))
        return {"success": True, "version": "v26.11.9", "path": str(binary)}

    monkeypatch.setattr(xray_downloader, "download_xray", _fake_download)

    # Matching version + geo files -> skip download
    res = xray_downloader.ensure_xray_binary(binary)
    assert res["success"] is True
    assert res["alreadyPresent"] is True
    assert dl_calls == []

    # Stale sidecar -> triggers upgrade download
    (tmp_path / xray_downloader.VERSION_STAMP_NAME).write_text("v26.3.27\n")
    res2 = xray_downloader.ensure_xray_binary(binary)
    assert res2["success"] is True
    assert not res2.get("alreadyPresent")
    assert len(dl_calls) == 1

    # Missing pin -> fails closed with PIN_INVALID
    monkeypatch.setattr(xray_downloader, "pinned_version", lambda: None)
    res3 = xray_downloader.ensure_xray_binary(binary)
    assert res3["success"] is False
    assert res3["errorCode"] == "PIN_INVALID"


def test_download_file_uses_hardened_https_curl_and_captures_stderr(
    tmp_path: Path, monkeypatch
) -> None:
    dest = tmp_path / "Xray-linux-64.zip"
    captured = {}

    def _fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["kwargs"] = kwargs
        return subprocess.CompletedProcess(
            cmd, 22, stdout="", stderr="curl: (22) The requested URL returned error: 404\n"
        )

    monkeypatch.setattr(subprocess, "run", _fake_run)
    monkeypatch.setattr(
        xray_downloader, "system_ca_bundle", lambda: "/etc/ssl/certs/ca-certificates.crt"
    )
    monkeypatch.setenv("LD_LIBRARY_PATH", "/tmp/_MEI123")
    monkeypatch.setenv("SSL_CERT_FILE", "/tmp/_MEI123/cacert.pem")

    ok, err = xray_downloader._download_file("https://github.com/example/a.zip", dest)
    assert ok is False
    assert "404" in err

    cmd = captured["cmd"]
    assert cmd[0] == "curl"
    assert "-fsSL" in cmd
    assert cmd[cmd.index("--proto") + 1] == "=https"
    assert cmd[cmd.index("--proto-redir") + 1] == "=https"
    assert cmd[cmd.index("--connect-timeout") + 1] == "15"
    assert cmd[cmd.index("--cacert") + 1] == "/etc/ssl/certs/ca-certificates.crt"
    assert "LD_LIBRARY_PATH" not in captured["kwargs"]["env"]
    assert "SSL_CERT_FILE" not in captured["kwargs"]["env"]
