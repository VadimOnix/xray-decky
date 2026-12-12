"""
TLS certificate utilities for the import HTTPS server.

Generates and stores a self-signed certificate in DECKY_PLUGIN_RUNTIME_DIR
so the import page is served over HTTPS (secure context for Paste).
Uses OpenSSL via subprocess so no extra Python deps (e.g. cryptography) are
required in Decky Loader runtime.
Contract: specs/002-vless-import-qr (HTTPS for import page).
"""

import os
import secrets
import subprocess
from pathlib import Path

from .net_env import clean_subprocess_env

# Auto-renew certificates expiring within 30 days (or already expired/corrupt).
_RENEW_WINDOW_SECONDS = 30 * 86400


def _openssl_binary() -> str:
    """Use system OpenSSL on Linux (Decky sandbox PATH has incompatible bundled openssl)."""
    if os.path.isfile("/usr/bin/openssl") and os.access("/usr/bin/openssl", os.X_OK):
        return "/usr/bin/openssl"
    return "openssl"


def _cert_valid_for_window(cert_path: Path, env: dict[str, str]) -> bool:
    """Return True iff cert_path is a valid X.509 cert not expiring within the renewal window."""
    try:
        check = subprocess.run(
            [
                _openssl_binary(),
                "x509",
                "-checkend",
                str(_RENEW_WINDOW_SECONDS),
                "-noout",
                "-in",
                str(cert_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        return check.returncode == 0
    except Exception:
        return False


def ensure_cert_key(runtime_dir: Path) -> tuple[Path, Path]:
    """
    Ensure cert.pem and key.pem exist in runtime_dir, have safe permissions,
    and are not expired or near expiry. If missing/expired/corrupt, generate
    a self-signed certificate (valid 365 days, with localhost/127.0.0.1 SAN)
    via OpenSSL and replace both files atomically.
    Returns (cert_path, key_path). Raises on failure.
    """
    runtime_dir = Path(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    cert_path = runtime_dir / "cert.pem"
    key_path = runtime_dir / "key.pem"
    env = clean_subprocess_env()

    if cert_path.is_file() and key_path.is_file():
        os.chmod(key_path, 0o600)
        if _cert_valid_for_window(cert_path, env):
            return (cert_path, key_path)

    suffix = secrets.token_hex(8)
    tmp_key = runtime_dir / f".key.{suffix}.pem.tmp"
    tmp_cert = runtime_dir / f".cert.{suffix}.pem.tmp"

    try:
        # Pre-create the temporary private key with 0o600 so it is never
        # world-readable at any instant during OpenSSL key generation.
        fd = os.open(tmp_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)

        cmd = [
            _openssl_binary(),
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            str(tmp_key),
            "-out",
            str(tmp_cert),
            "-days",
            "365",
            "-nodes",
            "-subj",
            "/CN=localhost/O=Xray Decky Import",
            "-addext",
            "subjectAltName=DNS:localhost,IP:127.0.0.1",
        ]
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(runtime_dir),
            env=env,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"OpenSSL cert generation failed: {result.stderr or result.stdout or 'unknown'}"
            )

        os.chmod(tmp_key, 0o600)
        os.chmod(tmp_cert, 0o644)
        os.replace(tmp_key, key_path)
        os.replace(tmp_cert, cert_path)
    except Exception:
        for leftover in (tmp_key, tmp_cert):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass
        raise

    return (cert_path, key_path)
