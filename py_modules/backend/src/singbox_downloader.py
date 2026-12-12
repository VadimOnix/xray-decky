"""
sing-box downloader — fetches and updates the sing-box binary on demand.

The sing-box core (Hysteria2 / TUIC) is downloaded into a writable,
persistent location (DECKY_PLUGIN_RUNTIME_DIR) the first time it is needed,
rather than bundled in the plugin zip, to keep the release archive small.

Mirrors xray_downloader (fail-closed pinned version JSON + mandatory sha256,
sidecar version stamp + binary probe drift detection, same-filesystem atomic
staging via ``os.replace()``, and HTTPS-only system curl with cleaned
environment and explicit CA bundle) for sing-box's ``.tar.gz`` release layout:
the archive contains ``sing-box-<version>-linux-amd64/sing-box``.
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .net_env import clean_subprocess_env, system_ca_bundle

SINGBOX_REPO = "SagerNet/sing-box"
BINARY_NAME = "sing-box"
VERSION_STAMP_NAME = "sing-box.version"
# Name of the binary inside the official release archive.
ARCHIVE_BINARY_NAME = "sing-box"

# Minimum sing-box release supporting typed DNS servers & default_domain_resolver.
MIN_COMPATIBLE_SINGBOX_VERSION: Tuple[int, int, int] = (1, 12, 0)

_VERSION_FILE = Path(__file__).resolve().parent / "singbox_version.json"
_DEFAULT_ASSET = "sing-box-{version_no_v}-linux-amd64.tar.gz"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_VERSION_TAG_RE = re.compile(r"^[vV]?\d+(?:\.\d+)+(?:[-+._a-zA-Z0-9]*)?$")
_SINGBOX_VERSION_RE = re.compile(r"sing-box\s+version\s+(\d+(?:\.\d+)+)")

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
    """Normalize a version tag (e.g. '1.14.9' or 'v1.14.9') to 'v...'."""
    cleaned = _normalize_version(value)
    if not cleaned or not _VERSION_TAG_RE.fullmatch(cleaned):
        return None
    if cleaned[0] in ("v", "V"):
        return "v" + cleaned[1:]
    return "v" + cleaned


def _parse_version_tuple(tag: Any) -> Tuple[int, ...]:
    """Parse leading numeric version components from a tag like ``v1.14.9``."""
    if not isinstance(tag, str):
        return ()
    text = tag.strip()
    if text[:1] in ("v", "V"):
        text = text[1:]
    parts: List[int] = []
    for chunk in text.split("."):
        if chunk.isdigit():
            parts.append(int(chunk))
            continue
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            parts.append(int(digits))
        break
    return tuple(parts)


def _load_pin() -> Dict[str, Any]:
    """Read the pinned metadata; empty dict on any problem (incl. non-object)."""
    try:
        with open(_VERSION_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def pinned_version() -> Optional[str]:
    """The pinned sing-box release tag, or None if missing/corrupt."""
    return _normalize_version(_load_pin().get("version"))


def pinned_repo() -> str:
    """The GitHub repo the pinned sing-box release is fetched from."""
    repo = _normalize_version(_load_pin().get("repo"))
    return repo or SINGBOX_REPO


def pinned_sha256() -> Optional[str]:
    """Expected lowercase 64-hex sha256 of the release asset, or None if invalid."""
    value = _load_pin().get("sha256")
    return value.strip().lower() if _is_valid_sha256(value) else None


def _resolve_asset(asset_template: str, version: str) -> str:
    """Fill the {version_no_v} placeholder in an asset name."""
    version_no_v = version[1:] if version.startswith(("v", "V")) else version
    return asset_template.replace("{version_no_v}", version_no_v)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _clean_env() -> Dict[str, str]:
    """Environment for system binaries, without the Decky sandbox overrides."""
    return clean_subprocess_env()


def binary_present(binary_path: Path) -> bool:
    """True if the sing-box binary exists and is executable."""
    binary_path = Path(binary_path)
    return binary_path.is_file() and os.access(binary_path, os.X_OK)


def _write_version_stamp(stamp_path: Path, version: str) -> None:
    """Atomically write ``version`` to ``stamp_path`` with 0o644 permissions."""
    fd, tmp_name = tempfile.mkstemp(
        prefix=".singbox-ver-", dir=str(stamp_path.parent)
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
    Determine the installed sing-box version tag (e.g. ``v1.14.9``).

    Fast path reads the sibling ``sing-box.version`` sidecar. If absent or
    invalid, probes ``sing-box version`` once and best-effort caches the stamp.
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
    match = _SINGBOX_VERSION_RE.search(output)
    if not match:
        return None

    tag = f"v{match.group(1)}"
    try:
        _write_version_stamp(stamp_path, tag)
    except OSError:
        pass
    return tag


def is_compatible_singbox(binary_path: Path) -> bool:
    """
    True when ``binary_path`` is an executable sing-box binary meeting
    ``MIN_COMPATIBLE_SINGBOX_VERSION`` (>= v1.12.0).
    """
    binary_path = Path(binary_path)
    if not binary_present(binary_path):
        return False
    parsed = _parse_version_tuple(installed_version(binary_path))
    if not parsed:
        return False
    width = len(MIN_COMPATIBLE_SINGBOX_VERSION)
    padded = parsed + (0,) * max(0, width - len(parsed))
    return padded[:width] >= MIN_COMPATIBLE_SINGBOX_VERSION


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


def _extract(tar_path: Path, stage_dir: Path) -> None:
    """
    Extract the sing-box binary from the release tarball into ``stage_dir``.

    The binary lives at ``<something>/sing-box`` inside the archive; it is
    written to ``stage_dir/sing-box``. Raises if the binary is absent.
    """
    with tarfile.open(tar_path, "r:gz") as tf:
        member = None
        for candidate in tf.getmembers():
            if candidate.isfile() and os.path.basename(candidate.name) == (
                ARCHIVE_BINARY_NAME
            ):
                member = candidate
                break
        if member is None:
            names = [m.name for m in tf.getmembers()]
            raise RuntimeError(
                f"'{ARCHIVE_BINARY_NAME}' not found in archive (contents: {names})"
            )
        src = tf.extractfile(member)
        if src is None:
            raise RuntimeError("Could not read sing-box binary from archive")
        with src, open(stage_dir / BINARY_NAME, "wb") as dst:
            shutil.copyfileobj(src, dst)


def download_singbox(
    target_dir: Path,
    version: Optional[str] = None,
    expected_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Download, verify, and atomically install sing-box into ``target_dir``.

    Fails closed (``PIN_INVALID``) when the pinned version metadata or expected
    SHA-256 checksum is missing or malformed — never downloads unverified
    binaries.
    """
    pin = _load_pin()
    repo = _normalize_version(pin.get("repo")) or SINGBOX_REPO
    asset_template = _normalize_version(pin.get("asset")) or _DEFAULT_ASSET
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
                "Missing or invalid sing-box version pin / SHA-256 checksum; "
                "refusing unverified download"
            ),
            "errorCode": "PIN_INVALID",
        }

    target_dir = Path(target_dir)
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        # Sweep stale staging directories left behind by an earlier crash/SIGKILL
        # (download_singbox is serialized under _binary_lock).
        for stale in target_dir.glob(".singbox-stage-*"):
            shutil.rmtree(stale, ignore_errors=True)
        # Stage directly inside target_dir to guarantee same-filesystem
        # os.replace() (no EXDEV) and detect read-only dirs before downloading.
        stage_dir = Path(
            tempfile.mkdtemp(prefix=".singbox-stage-", dir=str(target_dir))
        )
    except OSError as e:
        return {
            "success": False,
            "error": f"Cannot write to target directory {target_dir}: {e}",
            "errorCode": "TARGET_DIR_ERROR",
        }

    asset = _resolve_asset(asset_template, resolved_version)
    url = f"https://github.com/{repo}/releases/download/{resolved_version}/{asset}"

    tmp_dir: Optional[Path] = None
    try:
        tmp_dir = Path(tempfile.mkdtemp(prefix="singbox-dl-"))
        tar_path = tmp_dir / (Path(asset).name or "sing-box.tar.gz")
        ok, dl_err = _download_file(url, tar_path)
        if not ok:
            detail = f": {dl_err}" if dl_err else ""
            return {
                "success": False,
                "error": f"Failed to download {url}{detail}",
                "errorCode": "DOWNLOAD_FAILED",
            }

        actual_sha = _sha256(tar_path)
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
            _extract(tar_path, stage_dir)
        except (tarfile.TarError, RuntimeError) as e:
            return {
                "success": False,
                "error": f"Failed to extract sing-box archive: {e}",
                "errorCode": "ARCHIVE_INVALID",
            }

        staged_binary = stage_dir / BINARY_NAME
        os.chmod(staged_binary, 0o755)
        staged_stamp = stage_dir / VERSION_STAMP_NAME
        staged_stamp.write_text(f"{resolved_version}\n", encoding="utf-8")
        os.chmod(staged_stamp, 0o644)

        # Atomic same-filesystem replacement avoids ETXTBSY on a running binary.
        # Move the version stamp LAST so an interrupted install still retries.
        os.replace(staged_binary, target_dir / BINARY_NAME)
        os.replace(staged_stamp, target_dir / VERSION_STAMP_NAME)

        return {
            "success": True,
            "version": resolved_version,
            "path": str(target_dir / BINARY_NAME),
        }
    except Exception as e:
        return {
            "success": False,
            "error": f"Failed to install sing-box: {e}",
            "errorCode": "DOWNLOAD_ERROR",
        }
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
        if tmp_dir is not None:
            shutil.rmtree(tmp_dir, ignore_errors=True)


def ensure_singbox_binary(
    binary_path: Path,
    version: Optional[str] = None,
    expected_sha256: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ensure the sing-box binary exists at ``binary_path`` and matches the
    desired (pinned) version.

    Returns ``alreadyPresent: True`` only when the binary is executable and
    ``installed_version(binary_path) == desired_version``.
    """
    binary_path = Path(binary_path)
    desired_version = (
        _normalize_version(version) if version is not None else pinned_version()
    )
    if not desired_version:
        return {
            "success": False,
            "error": "singbox_version.json is missing or invalid",
            "errorCode": "PIN_INVALID",
        }

    if binary_present(binary_path) and installed_version(binary_path) == desired_version:
        return {
            "success": True,
            "alreadyPresent": True,
            "version": desired_version,
            "path": str(binary_path),
        }

    return download_singbox(
        binary_path.parent, version=version, expected_sha256=expected_sha256
    )
