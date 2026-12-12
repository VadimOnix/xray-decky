"""
Xray downloader - ensures the xray-core binary and geo data files are present
and match the pinned release version.

Why this exists:
SteamOS uses an immutable root filesystem and atomic system updates. The plugin
ships the xray-core binary in its ``bin/`` directory, but on some devices that
binary (and the ``geoip.dat`` / ``geosite.dat`` data files next to it) can be
wiped after a reboot or system update, or an older cached copy may persist in
``DECKY_PLUGIN_RUNTIME_DIR/bin/`` across plugin upgrades.

This module downloads/upgrades xray-core + geo data files into a writable,
persistent location (DECKY_PLUGIN_RUNTIME_DIR, the same place TLS certs are
stored) whenever they are missing or out of date. The download source mirrors
the release workflow (.github/workflows/release.yml): the official
XTLS/Xray-core GitHub releases, ``Xray-linux-64.zip`` for the Steam Deck's
x86_64 CPU.

Network calls use the system ``curl`` over HTTPS-only with a cleaned
environment and explicit system CA bundle because the Decky sandbox sets
LD_LIBRARY_PATH/LD_PRELOAD/SSL_CERT_* overrides that break system tools (see
net_env.py). Extraction uses the stdlib ``zipfile`` module and installs
atomically via same-filesystem staging + ``os.replace()`` so a running binary
is never truncated or hit with ``ETXTBSY``.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .net_env import clean_subprocess_env, system_ca_bundle

XRAY_REPO = "XTLS/Xray-core"
XRAY_ASSET = "Xray-linux-64.zip"
BINARY_NAME = "xray-core"
VERSION_STAMP_NAME = "xray-core.version"
GEO_FILES = ("geoip.dat", "geosite.dat")

# Name of the binary inside the official release archive.
ARCHIVE_BINARY_NAME = "xray"

# Pinned version metadata lives next to this module so the release workflow and
# the runtime downloader share a single source of truth (no drift between the
# bundled binary and a re-downloaded one).
_VERSION_FILE = Path(__file__).resolve().parent / "xray_version.json"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_TAG_RE = re.compile(r"^[vV]?\d+(?:\.\d+)+(?:[-+._a-zA-Z0-9]*)?$")
_XRAY_VERSION_RE = re.compile(r"Xray\s+(\d+(?:\.\d+)+)")

# Network timeout (seconds) for the release download.
_DOWNLOAD_TIMEOUT = 300
_PROBE_TIMEOUT = 5


def _is_valid_sha256(value: Any) -> bool:
    """True when value is a 64-character hex SHA-256 digest string."""
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value.strip().lower()))


def _normalize_version(value: Any) -> Optional[str]:
    """Return a stripped non-empty version string, or None."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_tag(value: Any) -> Optional[str]:
    """Normalize a version tag (e.g. '26.11.9' or 'v26.11.9') to 'v...'."""
    cleaned = _normalize_version(value)
    if not cleaned or not _VERSION_TAG_RE.fullmatch(cleaned):
        return None
    if cleaned[0] in ("v", "V"):
        return "v" + cleaned[1:]
    return "v" + cleaned


def _load_pin() -> Dict[str, Any]:
    """
    Read the pinned metadata (repo, asset, version, sha256).

    Returns an empty dict on any problem, including a file that parses to a
    non-object (bare string / list), so callers fail closed cleanly.
    """
    try:
        with open(_VERSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pinned_version() -> Optional[str]:
    """The pinned xray-core release tag, or None if missing/corrupt."""
    return _normalize_version(_load_pin().get("version"))


def pinned_repo() -> str:
    """The GitHub repo the pinned xray-core release is fetched from."""
    repo = _normalize_version(_load_pin().get("repo"))
    return repo or XRAY_REPO


def pinned_sha256() -> Optional[str]:
    """Expected lowercase 64-hex sha256 of the release asset, or None if invalid."""
    value = _load_pin().get("sha256")
    return value.strip().lower() if _is_valid_sha256(value) else None


def _sha256(path: Path) -> str:
    """Compute the sha256 hex digest of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_env() -> Dict[str, str]:
    """Environment for system binaries, without the Decky sandbox overrides."""
    return clean_subprocess_env()


def binary_present(binary_path: Path) -> bool:
    """True if the xray-core binary exists and is executable."""
    binary_path = Path(binary_path)
    return binary_path.is_file() and os.access(binary_path, os.X_OK)


def geo_files_present(directory: Path) -> bool:
    """True if both geoip.dat and geosite.dat exist in directory."""
    directory = Path(directory)
    return all((directory / name).is_file() for name in GEO_FILES)


def _write_version_stamp(stamp_path: Path, version: str) -> None:
    """Atomically write ``version`` to ``stamp_path`` with 0o644 permissions."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=".xray-ver-", dir=str(stamp_path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{version}\n")
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, stamp_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def installed_version(binary_path: Path) -> Optional[str]:
    """
    Determine the installed xray-core version tag (e.g. ``v26.11.9``).

    Fast path reads the sibling ``xray-core.version`` sidecar (zero subprocess
    cost on steady-state startups). If absent or invalid, probes
    ``xray-core version`` once and best-effort caches the sidecar.
    """
    binary_path = Path(binary_path)
    if not binary_present(binary_path):
        return None

    stamp_path = binary_path.parent / VERSION_STAMP_NAME
    try:
        if stamp_path.is_file():
            with open(stamp_path, "r", encoding="utf-8", errors="ignore") as f:
                raw = f.read(128)
            tag = _normalize_tag(raw)
            if tag:
                return tag
    except OSError:
        pass

    try:
        result = subprocess.run(
            [str(binary_path), "version"],
            capture_output=True,
            text=True,
            timeout=_PROBE_TIMEOUT,
            env=_clean_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if result.returncode != 0:
        return None

    output = f"{result.stdout or ''}\n{result.stderr or ''}"
    match = _XRAY_VERSION_RE.search(output)
    if not match:
        return None

    tag = f"v{match.group(1)}"
    try:
        _write_version_stamp(stamp_path, tag)
    except OSError:
        pass
    return tag


def _download_file(url: str, dest: Path) -> Tuple[bool, str]:
    """Download ``url`` to ``dest`` over HTTPS-only curl. Returns ``(ok, error)``."""
    cmd = [
        "curl",
        "-fsSL",
        "--proto",
        "=https",
        "--proto-redir",
        "=https",
        "--connect-timeout",
        "15",
        "--max-time",
        str(_DOWNLOAD_TIMEOUT),
        "--retry",
        "2",
    ]
    bundle = system_ca_bundle()
    if bundle:
        cmd.extend(["--cacert", bundle])
    cmd.extend(["-o", str(dest), url])

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=_DOWNLOAD_TIMEOUT + 15,
            env=_clean_env(),
        )
        if result.returncode == 0 and Path(dest).is_file():
            return (True, "")
        stderr_line = " ".join((result.stderr or "").split())[:240]
        if stderr_line:
            return (False, stderr_line)
        if result.returncode != 0:
            return (False, f"curl exited with status {result.returncode}")
        return (False, "downloaded file missing")
    except subprocess.TimeoutExpired:
        return (False, f"curl timed out after {_DOWNLOAD_TIMEOUT + 15}s")
    except FileNotFoundError:
        return (False, "curl binary not found")
    except Exception as e:
        detail = " ".join(str(e).split())[:200]
        return (False, f"{type(e).__name__}: {detail}" if detail else type(e).__name__)


def _extract(zip_path: Path, stage_dir: Path) -> None:
    """
    Extract the xray binary and required geo data files from the release
    archive into ``stage_dir``. Raises if the binary or any geo file is missing.
    """
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        required = (ARCHIVE_BINARY_NAME, *GEO_FILES)
        missing = [member for member in required if member not in names]
        if missing:
            raise RuntimeError(
                f"Required files missing from archive: {', '.join(missing)}"
            )

        wanted = {ARCHIVE_BINARY_NAME: BINARY_NAME}
        for geo in GEO_FILES:
            wanted[geo] = geo

        for member, dest_name in wanted.items():
            with zf.open(member) as src, open(stage_dir / dest_name, "wb") as dst:
                shutil.copyfileobj(src, dst)


def download_xray(
    target_dir: Path,
    version: Optional[str] = None,
    expected_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Download, verify, and atomically install xray-core + geo files into
    ``target_dir``.

    Fails closed (``PIN_INVALID``) when the pinned version metadata or expected
    SHA-256 checksum is missing or malformed — never downloads unverified
    binaries.
    """
    pin = _load_pin()
    repo = _normalize_version(pin.get("repo")) or XRAY_REPO
    asset = _normalize_version(pin.get("asset")) or XRAY_ASSET
    pin_version = _normalize_version(pin.get("version"))
    pin_sha_raw = pin.get("sha256")
    pin_sha = pin_sha_raw.strip().lower() if _is_valid_sha256(pin_sha_raw) else None

    if version is None:
        resolved_version = pin_version
    else:
        resolved_version = _normalize_version(version)

    if expected_sha256 is not None:
        resolved_sha = (
            expected_sha256.strip().lower()
            if _is_valid_sha256(expected_sha256)
            else None
        )
    elif version is None or (resolved_version and resolved_version == pin_version):
        resolved_sha = pin_sha
    else:
        resolved_sha = None

    if not resolved_version or not resolved_sha:
        return {
            "success": False,
            "error": (
                "Missing or invalid xray-core version pin / SHA-256 checksum; "
                "refusing unverified download"
            ),
            "errorCode": "PIN_INVALID",
        }

    target_dir = Path(target_dir)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        # Sweep stale staging directories left behind by an earlier crash/SIGKILL
        # (download_xray is serialized under _binary_lock).
        for stale in target_dir.glob(".xray-stage-*"):
            shutil.rmtree(stale, ignore_errors=True)
        # Stage directly inside target_dir to guarantee same-filesystem
        # os.replace() (no EXDEV) and detect read-only dirs before downloading.
        stage_dir = Path(
            tempfile.mkdtemp(prefix=".xray-stage-", dir=str(target_dir))
        )
    except OSError as e:
        return {
            "success": False,
            "error": f"Cannot write to target directory {target_dir}: {e}",
            "errorCode": "TARGET_DIR_ERROR",
        }

    url = f"https://github.com/{repo}/releases/download/{resolved_version}/{asset}"
    tmp_dir: Optional[Path] = None
    try:
        tmp_dir = Path(tempfile.mkdtemp(prefix="xray-dl-"))
        zip_path = tmp_dir / (Path(asset).name or XRAY_ASSET)
        ok, dl_err = _download_file(url, zip_path)
        if not ok:
            detail = f": {dl_err}" if dl_err else ""
            return {
                "success": False,
                "error": f"Failed to download {url}{detail}",
                "errorCode": "DOWNLOAD_FAILED",
            }

        actual_sha = _sha256(zip_path)
        if actual_sha != resolved_sha:
            return {
                "success": False,
                "error": (
                    f"Checksum mismatch for {asset}: "
                    f"expected {resolved_sha}, got {actual_sha}"
                ),
                "errorCode": "CHECKSUM_MISMATCH",
            }

        try:
            _extract(zip_path, stage_dir)
        except (zipfile.BadZipFile, RuntimeError) as e:
            return {
                "success": False,
                "error": f"Failed to extract xray-core archive: {e}",
                "errorCode": "ARCHIVE_INVALID",
            }

        staged_binary = stage_dir / BINARY_NAME
        os.chmod(staged_binary, 0o755)
        for geo in GEO_FILES:
            os.chmod(stage_dir / geo, 0o644)

        staged_stamp = stage_dir / VERSION_STAMP_NAME
        staged_stamp.write_text(f"{resolved_version}\n", encoding="utf-8")
        os.chmod(staged_stamp, 0o644)

        # Atomic same-filesystem replacement avoids ETXTBSY on a running binary.
        # Move the version stamp LAST so an interrupted install still retries.
        os.replace(staged_binary, target_dir / BINARY_NAME)
        for geo in GEO_FILES:
            os.replace(stage_dir / geo, target_dir / geo)
        os.replace(staged_stamp, target_dir / VERSION_STAMP_NAME)

        return {
            "success": True,
            "version": resolved_version,
            "path": str(target_dir / BINARY_NAME),
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to install xray-core: {e}",
            "errorCode": "DOWNLOAD_ERROR",
        }
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def ensure_xray_binary(
    binary_path: Path,
    version: Optional[str] = None,
    expected_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ensure the xray-core binary and geo data files exist next to ``binary_path``
    and match the desired (pinned) version.

    Returns ``alreadyPresent: True`` only when the binary is executable, both
    geo files exist, and ``installed_version(binary_path) == desired_version``.
    """
    binary_path = Path(binary_path)
    target_dir = binary_path.parent
    desired_version = (
        _normalize_version(version) if version is not None else pinned_version()
    )
    if not desired_version:
        return {
            "success": False,
            "error": "xray_version.json is missing or invalid",
            "errorCode": "PIN_INVALID",
        }

    if (
        binary_present(binary_path)
        and geo_files_present(target_dir)
        and installed_version(binary_path) == desired_version
    ):
        return {
            "success": True,
            "alreadyPresent": True,
            "version": desired_version,
            "path": str(binary_path),
        }

    return download_xray(
        target_dir, version=version, expected_sha256=expected_sha256
    )
