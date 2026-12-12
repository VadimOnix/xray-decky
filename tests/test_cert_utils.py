"""Tests for backend.src.cert_utils (TLS cert generation, permissions, SAN, renewal)."""

import os
import stat
import subprocess
from pathlib import Path
from unittest.mock import patch

from backend.src import cert_utils
from backend.src.net_env import SANDBOX_ENV_VARS


def _cert_text(cert_path: Path) -> str:
    res = subprocess.run(
        ["openssl", "x509", "-in", str(cert_path), "-noout", "-text"],
        capture_output=True,
        text=True,
        check=True,
    )
    return res.stdout


def test_generates_cert_with_0600_key_and_san(tmp_path: Path):
    cert_path, key_path = cert_utils.ensure_cert_key(tmp_path)

    assert cert_path == tmp_path / "cert.pem"
    assert key_path == tmp_path / "key.pem"
    assert cert_path.is_file() and key_path.is_file()

    key_mode = stat.S_IMODE(os.stat(key_path).st_mode)
    cert_mode = stat.S_IMODE(os.stat(cert_path).st_mode)
    assert key_mode == 0o600
    assert cert_mode == 0o644

    text = _cert_text(cert_path)
    assert "Subject Alternative Name" in text
    assert "DNS:localhost" in text
    assert "IP Address:127.0.0.1" in text
    # No stray temp files left behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cert.pem", "key.pem"]


def test_reuses_valid_cert_and_repairs_loose_key_permissions(tmp_path: Path):
    cert_path, key_path = cert_utils.ensure_cert_key(tmp_path)
    original_cert = cert_path.read_bytes()

    # Simulate pre-existing world-readable key from an older release.
    os.chmod(key_path, 0o644)
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o644

    cert2, key2 = cert_utils.ensure_cert_key(tmp_path)
    assert (cert2, key2) == (cert_path, key_path)
    assert cert2.read_bytes() == original_cert
    assert stat.S_IMODE(os.stat(key2).st_mode) == 0o600


def test_renews_corrupt_or_expiring_cert(tmp_path: Path):
    # Corrupt cert triggers regeneration.
    (tmp_path / "cert.pem").write_text("not-a-cert")
    (tmp_path / "key.pem").write_text("not-a-key")
    os.chmod(tmp_path / "key.pem", 0o644)

    cert_path, key_path = cert_utils.ensure_cert_key(tmp_path)
    assert "BEGIN CERTIFICATE" in cert_path.read_text()
    assert stat.S_IMODE(os.stat(key_path).st_mode) == 0o600

    # Near-expiry cert (simulate -checkend returning non-zero) triggers renewal.
    before = cert_path.read_bytes()
    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "-checkend" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=1, stdout="", stderr="")
        return real_run(cmd, *args, **kwargs)

    with patch.object(cert_utils.subprocess, "run", side_effect=fake_run):
        cert_after, key_after = cert_utils.ensure_cert_key(tmp_path)

    assert cert_after.read_bytes() != before
    assert stat.S_IMODE(os.stat(key_after).st_mode) == 0o600
    assert sorted(p.name for p in tmp_path.iterdir()) == ["cert.pem", "key.pem"]


def test_openssl_receives_scrubbed_subprocess_env(tmp_path: Path):
    dirty = {"PATH": os.environ.get("PATH", "/usr/bin")}
    for var in SANDBOX_ENV_VARS:
        dirty[var] = "/tmp/_MEI_poison"

    seen_envs = []
    real_run = subprocess.run

    def spy_run(cmd, *args, **kwargs):
        seen_envs.append(dict(kwargs.get("env") or {}))
        return real_run(cmd, *args, **kwargs)

    with patch.dict(os.environ, dirty, clear=True):
        with patch.object(cert_utils.subprocess, "run", side_effect=spy_run):
            cert_utils.ensure_cert_key(tmp_path)
            # Second call runs x509 -checkend — must also be scrubbed.
            cert_utils.ensure_cert_key(tmp_path)

    assert len(seen_envs) == 2
    for env in seen_envs:
        for var in SANDBOX_ENV_VARS:
            assert var not in env, f"{var} leaked to openssl"
