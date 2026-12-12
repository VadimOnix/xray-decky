"""Tests for hardened shell scripts and plugin staging/packaging invariants."""

from pathlib import Path
import os
import stat
import subprocess
import zipfile

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_stage_plugin_strips_sourcemaps_and_sets_recover_executable(tmp_path: Path):
    dest = tmp_path / "staged"
    dist_dir = REPO_ROOT / "dist"
    created_dist_dir = not dist_dir.exists()
    dummy_js = dist_dir / "index.js"
    dummy_map = dist_dir / "index.js.map"
    created_js = not dummy_js.exists()
    created_map = not dummy_map.exists()

    if created_dist_dir:
        dist_dir.mkdir(exist_ok=True)
    if created_js:
        dummy_js.write_text("// bundle\n")
    if created_map:
        dummy_map.write_text('{"version":3}')
    try:
        res = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "stage-plugin.sh"), str(dest)],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        assert res.returncode == 0
        assert (dest / "dist" / "index.js").is_file()
        assert list((dest / "dist").rglob("*.map")) == []
        assert (dest / "static" / "import.js").is_file()
        assert (dest / "static" / "admin.js").is_file()
        assert (dest / "THIRD_PARTY_NOTICES.md").is_file()
        recover_mode = stat.S_IMODE((dest / "recover.sh").stat().st_mode)
        assert recover_mode & 0o111, f"recover.sh must be executable, got {oct(recover_mode)}"
    finally:
        if created_map:
            dummy_map.unlink(missing_ok=True)
        if created_js:
            dummy_js.unlink(missing_ok=True)
        if created_dist_dir:
            try:
                dist_dir.rmdir()
            except OSError:
                pass


def test_installer_preserves_existing_install_on_bad_archive_and_cleans_tmpdir(tmp_path: Path):
    fake_home = tmp_path / "home"
    plugins_dir = fake_home / "homebrew" / "plugins"
    existing = plugins_dir / "xray-decky"
    existing.mkdir(parents=True)
    (existing / "plugin.json").write_text('{"name":"existing-v1"}')

    fake_tmp = tmp_path / "tmp"
    fake_tmp.mkdir()

    # Build a corrupt/incomplete zip missing xray-decky/plugin.json
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("wrong-dir/readme.txt", "oops")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    curl_shim = fake_bin / "curl"
    curl_shim.write_text(
        "#!/usr/bin/env bash\n"
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$prev" == "-o" ]]; then cp '
        + f'"{bad_zip}" "$arg"; exit 0; fi\n'
        '  prev="$arg"\n'
        "done\n"
        'echo \'"browser_download_url": "https://example.invalid/xray-decky-v9.zip"\'\n'
    )
    curl_shim.chmod(0o755)

    env = dict(os.environ)
    env["HOME"] = str(fake_home)
    env["TMPDIR"] = str(fake_tmp)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env.pop("SUDO_USER", None)

    res = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "install-xray-decky.sh")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 4
    # Existing install must remain completely untouched.
    assert (existing / "plugin.json").read_text() == '{"name":"existing-v1"}'
    # Global tmpdir EXIT trap must leave TMPDIR completely clean.
    assert list(fake_tmp.iterdir()) == []


def test_installer_rolls_back_previous_install_on_copy_failure(tmp_path: Path):
    fake_home = tmp_path / "home"
    plugins_dir = fake_home / "homebrew" / "plugins"
    existing = plugins_dir / "xray-decky"
    existing.mkdir(parents=True)
    (existing / "plugin.json").write_text('{"name":"existing-v1"}')

    fake_tmp = tmp_path / "tmp"
    fake_tmp.mkdir()

    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("xray-decky/plugin.json", '{"name":"broken-v2"}')
        zf.writestr("xray-decky/main.py", "class Plugin: pass\n")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "curl").write_text(
        "#!/usr/bin/env bash\n"
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$prev" == "-o" ]]; then cp '
        + f'"{good_zip}" "$arg"; exit 0; fi\n'
        '  prev="$arg"\n'
        "done\n"
        'echo \'"browser_download_url": "https://example.invalid/xray-decky-v2.zip"\'\n'
    )
    (fake_bin / "curl").chmod(0o755)
    # Stub sudo to fail specifically when installing the extracted tree into target.
    (fake_bin / "sudo").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "cp" && "${3:-}" == *"/extracted/"* ]]; then exit 1; fi\n'
        'if [[ "${1:-}" == "chown" ]]; then exit 0; fi\n'
        'exec "$@"\n'
    )
    (fake_bin / "sudo").chmod(0o755)

    env = dict(os.environ)
    env["HOME"] = str(fake_home)
    env["TMPDIR"] = str(fake_tmp)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env.pop("SUDO_USER", None)

    res = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "install-xray-decky.sh")],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 1
    # Rollback must restore the previous installation intact!
    assert (existing / "plugin.json").read_text() == '{"name":"existing-v1"}'
    assert sorted(p.name for p in plugins_dir.iterdir()) == ["xray-decky"]
    assert list(fake_tmp.iterdir()) == []


def test_installer_installs_valid_zip_sets_recover_exec_and_cleans_tmpdir(tmp_path: Path):
    fake_home = tmp_path / "home"
    plugins_dir = fake_home / "homebrew" / "plugins"
    existing = plugins_dir / "xray-decky"
    existing.mkdir(parents=True)
    (existing / "plugin.json").write_text('{"name":"old"}')

    fake_tmp = tmp_path / "tmp"
    fake_tmp.mkdir()

    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("xray-decky/plugin.json", '{"name":"new-v2"}')
        zf.writestr("xray-decky/main.py", "class Plugin: pass\n")
        zf.writestr("xray-decky/recover.sh", "#!/bin/bash\necho ok\n")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    # Stub curl, sudo (runs command directly without root), and systemctl (no-op).
    (fake_bin / "curl").write_text(
        "#!/usr/bin/env bash\n"
        'prev=""\n'
        'for arg in "$@"; do\n'
        '  if [[ "$prev" == "-o" ]]; then cp '
        + f'"{good_zip}" "$arg"; exit 0; fi\n'
        '  prev="$arg"\n'
        "done\n"
        'echo \'"browser_download_url": "https://example.invalid/xray-decky-v2.zip"\'\n'
    )
    (fake_bin / "curl").chmod(0o755)
    (fake_bin / "sudo").write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-n" ]]; then shift; fi\n'
        'if [[ "${1:-}" == "chown" ]]; then exit 0; fi\n'
        'exec "$@"\n'
    )
    (fake_bin / "sudo").chmod(0o755)
    (fake_bin / "systemctl").write_text("#!/usr/bin/env bash\nexit 0\n")
    (fake_bin / "systemctl").chmod(0o755)

    env = dict(os.environ)
    env["HOME"] = str(fake_home)
    env["TMPDIR"] = str(fake_tmp)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env.pop("SUDO_USER", None)

    res = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "install-xray-decky.sh")],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.returncode == 0
    assert (existing / "plugin.json").read_text() == '{"name":"new-v2"}'
    recover_mode = stat.S_IMODE((existing / "recover.sh").stat().st_mode)
    assert recover_mode & 0o111
    # Only xray-decky may exist inside PLUGINS_DIR (no backup/staging leftovers).
    assert sorted(p.name for p in plugins_dir.iterdir()) == ["xray-decky"]
    assert list(fake_tmp.iterdir()) == []


def test_setup_decky_restart_rejects_unsafe_plugin_dir():
    for bad in ("/home/deck/bad dir,ALL", "/home/deck/foo=bar", "relative/path", "/home/deck/../etc"):
        env = dict(os.environ)
        env["DECK_PLUGINS_DIR"] = bad
        res = subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "setup-decky-restart.sh")],
            env=env,
            capture_output=True,
            text=True,
        )
        assert res.returncode != 0, f"expected rejection for {bad!r}"
        assert "unsafe" in res.stderr.lower()


def test_recover_script_cleans_all_firewall_chains():
    content = (REPO_ROOT / "defaults" / "recover.sh").read_text(encoding="utf-8")
    assert "XRAY_KILLSWITCH" in content
    assert "XRAY_TUN_IPV6_BLOCK" in content
    assert "XRAY_TUN_DNS" in content
    assert "-t nat" in content

