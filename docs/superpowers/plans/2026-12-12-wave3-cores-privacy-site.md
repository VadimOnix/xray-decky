# Wave 3: Core Updates & Downloader Hardening, TUN Privacy / `fwmark` Kill Switch / Safe `x-hwid`, Site & Docs Hygiene — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver hardened version-pinned core downloaders and verified `xray-core v26.11.9` / `sing-box v1.14.9` updates, close TUN IPv6/DNS leaks with a proactive `fwmark` Kill Switch and safe pseudonymous `x-hwid` (Issue #93), and overhaul the Astro marketing site, legal notices, READMEs, and docs across three sequential, TDD-backed PRs while keeping `package.json` `.version` at `"2.3.2"`.

**Architecture:** Execute Wave 3 in three sequential PRs branching from merged `master`: (1) PR 3.1 (`chore/wave3-cores-and-downloaders`) adds sidecar `.version` + binary `version` probe drift detection, same-filesystem atomic `os.replace()` installation, fail-closed pin/`sha256` enforcement, hardened HTTPS-only `curl`, required geo-file archive validation, per-core upgrade-failure fallback policy, `release.yml` sidecar stamps, and verified `xray-core v26.11.9` (with `tun.settings.name = "xray0"` and `streamSettings.sockopt.domainStrategy`) + `sing-box v1.14.9` bumps; (2) PR 3.2 (`feat/wave3-tun-privacy-killswitch-hwid`) adds shared `net_env.py` firewall/DNS primitives, `ROUTE_METRIC = 50`, fail-closed `XRAY_TUN_IPV6_BLOCK` (`REJECT` with `DROP` fallback) and `XRAY_TUN_DNS` (`nat/OUTPUT` DNAT), core `fwmark` (`0x5852`) + `direct` binding + TUN DNS/bootstrap configs, proactive `fwmark` Kill Switch with `armed` vs `isActive` split and fail-closed `set_active_profile(keep_armed=True)`, unconditional boot cleanup, `recover.sh` parity, and HTTPS-only same-origin `x-hwid` with one-time `DECKY_USER_HOME` migration and Admin Panel controls; (3) PR 3.3 (`chore/wave3-site-docs-and-notices`) removes 22.6 MB dead site assets, converts `changelog.astro` to build-time Vite `?raw` rendering, bundles CSS/JS with `prefetch: true`, fixes RTL/a11y/progressive-enhancement/OG/JSON-LD/i18n across 5 locales, ships accurate `THIRD_PARTY_NOTICES.md` inside packaged ZIPs, syncs `README×5`, updates drifted docs, and consolidates `CHANGELOG.md` `[Unreleased]`. Every PR passes full local checks, GitHub Actions CI, and `@opus-rev-5` (`claude-opus-5-5-high`) review before squash-merge.

**Tech Stack:** Python 3.11+ asyncio (`aiohttp`, `pytest`, `ruff`), TypeScript / React 19 (`@decky/api`, Vitest, jsdom, ESLint, Prettier), vanilla browser JS/HTML/CSS (`defaults/static/`), Astro 5 + Vite (`site/`), Bash (`shellcheck`), Node.js 22 LTS + pnpm 9 (`lockfileVersion: '9.0'`), `gh` CLI.

**Spec:** `docs/superpowers/specs/2026-12-12-wave3-cores-privacy-site-design.md`

## Global Constraints

- **No release bump & no internal jargon:** Always keep `package.json` `.version` at `"2.3.2"` across all Wave 3 PRs (user chose Option 1: stop before releasing `v2.4.0` so real Steam Deck hardware smoke-testing runs first). Zero internal "Wave" labels in public PR titles/descriptions, commits (outside `docs/superpowers/`), `CHANGELOG.md`, or user-facing docs.
- **Runtime targets:** Node.js `>=22.22.2` (pnpm 9 in CI, `lockfileVersion: '9.0'`), Python `3.11+` (`requirements-dev.txt` in `/tmp/xray-pyvenv`), SteamOS immutable root filesystem (`systemd-resolved` + NetworkManager, KDE Plasma 6, `iptables`/`ip6tables` — legacy OR `iptables-nft` — with `xt_mark`, `ip6t_REJECT`, and `iptable_nat` when available).
- **Local VM pnpm mismatch:** Global `pnpm` on the VM is `12.21.0`; ALWAYS use pnpm 9 (`npx --yes pnpm@9 ...`) and verify `head -n 1 pnpm-lock.yaml` stays `lockfileVersion: '9.0'`. Neither root nor `site/` `package.json` needs dependency edits in Wave 3.
- **Decky Loader & PyInstaller sandbox quirks:**
  - Plugin runs as `root` (`"flags": ["root"]`), so `~` / `Path.home()` resolves to `/root`, NOT `/home/deck`. Any Deck-user path (specifically `#93` HWID migration) MUST resolve `DECKY_USER_HOME` (env var / `decky.DECKY_USER_HOME`) → `pwd.getpwnam(DECKY_USER).pw_dir` (if `DECKY_USER` is set) → `Path.home()` (non-root/tests).
  - All external commands (`curl`, `iptables`, `ip6tables`, `xray-core version`, `sing-box version`) must use `net_env.clean_subprocess_env()`.
  - `Plugin` has no `__init__` and tests instantiate `Plugin()` without `_main()`; never assume `_main()` ran.
  - `defaults/static/` ships unbundled as `<plugin>/static/` and is governed by `tests/frontend/admin-panel-contract.test.ts` (matching DOM IDs, EN/RU key parity with exact 6-space indentation `/^ {6}'([^']+)':/gm`, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`) and `eslint.config.mjs`.
- **Ruff & SEO contracts:** Keep `[tool.ruff.lint]` pinned (`select = ["E4","E7","E9","F"]`; `main.py` ignores `E402`). Keep Astro `build.format: 'preserve'`, `compressHTML: false`, `base: '/xray-decky'`, `site: 'https://vadimonix.github.io'`, `"VPN & proxy client for Steam Deck"`, two-word `"Steam Deck"`, two install channels (never Decky Plugin Store), single source of truth `site/src/lib/donations.ts`, and `README×5` parity (`node scripts/seo-check.mjs --readme` and `--site`).

## Review Focus

1. **Cross-filesystem `EXDEV` / `ETXTBSY`, fail-open pins, missing geo files, and legacy `sing-box` `< 1.12` offline:** Staging outside `target_dir` fails `os.replace()` across mounts (`EXDEV`); overwriting in place triggers `ETXTBSY`; corrupt/empty `*_version.json` or missing `sha256` must fail closed (`PIN_INVALID`) without calling `curl`; missing `geoip.dat`/`geosite.dat` must return `ARCHIVE_INVALID` (no infinite re-download loop); an offline legacy `sing-box v1.11.15` binary must be refused with `"sing-box update required"` while an older `xray-core` falls back cleanly → pinned by tests in Tasks 2, 3, and 5.
2. **Xray `v26.11.9` random `utun*` interface regression & `freedom.settings.domainStrategy` deprecation:** Omitting `tun.settings.name = "xray0"` passes `xray run -test` yet creates random `utun10..utun1024` at runtime, breaking `tun_manager` and `kill_switch` → pinned by config assertions and live `xray run -test` / `sing-box check` verification in Task 4.
3. **IPv6 SYN hangs, same-subnet router DNS LPM bypass, `iptables-nft` `rc=1` skip, and stale TUN chains after `SIGKILL`:** Silent `DROP` stalls dual-stack games without Happy Eyeballs; `192.168.x.1:53` bypasses `default dev xray0` via `/24` LPM unless `XRAY_TUN_DNS` DNATs it; `iptables-nft` returns `rc=1` (not `3`) on missing tables; a `SIGKILL` leaves `XRAY_TUN_DNS`/`XRAY_TUN_IPV6_BLOCK` active unless `_main()` unconditionally cleans routes → pinned by tests in Tasks 6, 7, and 10.
4. **Fail-closed server switch while armed, false `"Blocked"` UI alarms, and `deactivate()` state corruption:** Rolling back `XRAY_KILLSWITCH` on failed `set_active_profile(keep_armed=True)` leaks traffic; reporting `killSwitch.isActive=True` during `CONNECTED` shows false block banners; clearing `self.is_active=False` before checking `still_hooked` masks failed unhooks → pinned by tests in Tasks 9 and 10.
5. **Root-home `/root` `#93` HWID migration miss, cross-origin/HTTP `x-hwid` leak, and Vite `?raw` / packaging / `README×5` drift:** Running as `root` makes `Path.home()` resolve to `/root`, silently skipping `/home/deck/.config/xray-decky/hwid` unless `DECKY_USER_HOME` is checked first; `curl -L` or plaintext `http://` leaks `x-hwid`; `readFileSync(new URL(...))` breaks Astro builds; missing `THIRD_PARTY_NOTICES.md` or unsynced READMEs break CI → pinned by tests in Tasks 11, 13, 14, and 15.

---

## File Structure

```text
Part 1 — PR 3.1 (chore/wave3-cores-and-downloaders):
  docs/superpowers/specs/2026-12-12-wave3-cores-privacy-site-design.md   # Status -> Approved + #53 DECKY_USER_HOME fix
  docs/superpowers/plans/2026-12-12-wave3-cores-privacy-site.md          # This plan
  py_modules/backend/src/xray_version.json                               # v26.11.9 + verified sha256 + fail-closed comment
  py_modules/backend/src/singbox_version.json                            # v1.14.9 + verified sha256 + updated comment
  py_modules/backend/src/xray_downloader.py                              # fail-closed pin/sha256, .version + probe, atomic os.replace, required geo, hardened curl
  py_modules/backend/src/singbox_downloader.py                           # same hardening + MIN_COMPATIBLE_SINGBOX_VERSION & is_compatible_singbox()
  py_modules/backend/src/xray_manager.py                                 # tun.settings.name="xray0", direct streamSettings.sockopt.domainStrategy="UseIP"
  py_modules/backend/src/update_checker.py                               # skip core cleanly when pinned_version() is None
  main.py                                                                # version-aware _resolve_*_path, TARGET_DIR_ERROR fallback, per-core offline policy
  .github/workflows/release.yml                                          # emit bin/xray-core.version sidecar + assert present after staging
  tests/test_xray_downloader.py, tests/test_singbox_downloader.py,
  tests/test_xray_config.py, tests/test_update_checker.py,
  tests/test_plugin_lifecycle.py, CHANGELOG.md

Part 2 — PR 3.2 (feat/wave3-tun-privacy-killswitch-hwid, branched from post-PR-3.1 master):
  py_modules/backend/src/net_env.py                                      # PROXY_FWMARK, LAN/DNS CIDRs, system_bootstrap_dns, is_ip_literal, run_iptables, ipv6_available, is_iptables_unavailable
  py_modules/backend/src/tun_manager.py                                  # ROUTE_METRIC=50, XRAY_TUN_IPV6_BLOCK, ensure_ipv6_block_first, XRAY_TUN_DNS, unconditional teardown
  py_modules/backend/src/xray_manager.py                                 # fwmark, direct interface bind, bootstrap outbound + dns, TUN port-53 rules
  py_modules/backend/src/singbox_manager.py                              # routing_mark, direct bind_interface, typed v1.14.9 dns + default_domain_resolver, TUN port-53 rules
  py_modules/backend/src/kill_switch.py                                  # fwmark 0x5852 (no --uid-owner), DNS DROP + LAN/RemotePlay/mDNS permits, legacy+nft IPv6 skip, deactivate fix
  py_modules/backend/src/profile_store.py                                # read-only .settings property
  py_modules/backend/src/importer.py                                     # x-hwid persistence, DECKY_USER_HOME migration, HTTPS-only + manual redirects, stdin-only curl, allow_interface_bypass
  py_modules/backend/src/import_server.py                                # is_kill_switch_armed callback forwarded to import_link
  py_modules/backend/src/admin_api.py                                    # /api/v1/status armed + hwid, POST /api/v1/hwid, POST /api/v1/hwid/regenerate
  main.py                                                                # proactive TUN arming, armed vs isActive, keep_armed server switch, live toggle, BLOCKED guards, boot cleanup, HWID RPCs
  defaults/recover.sh                                                    # remove XRAY_KILLSWITCH, XRAY_TUN_IPV6_BLOCK, XRAY_TUN_DNS
  defaults/static/admin.html, defaults/static/admin.js, defaults/static/admin.css
  src/services/api.ts                                                    # KillSwitchStatusResponse.armed?, HwidStatusResponse, getHwidStatus/toggleHwid/regenerateHwid
  tests/test_net_env.py, tests/test_tun_manager.py, tests/test_kill_switch.py,
  tests/test_xray_config.py, tests/test_singbox_manager.py, tests/test_importer.py,
  tests/test_admin_api.py, tests/test_plugin_lifecycle.py,
  tests/frontend/admin-panel-boot.test.ts, CHANGELOG.md

Part 3 — PR 3.3 (chore/wave3-site-docs-and-notices, branched from post-PR-3.2 master):
  site/public/assets/** (delete 31 unused), site/optimize-images.sh (delete),
  site/public/scripts/** (delete), site/public/styles/** (delete),
  site/src/styles/main.css, site/src/scripts/demo.ts, site/src/scripts/donate.ts,
  site/src/lib/changelog.ts, site/astro.config.mjs, site/src/layouts/Base.astro,
  site/src/components/{Landing,Guide,JsonLd,LangSwitcher}.astro, site/src/pages/changelog.astro,
  site/src/i18n/{locales,types,en,ru,zh,fa,es}.ts,
  THIRD_PARTY_NOTICES.md, scripts/stage-plugin.sh, .github/workflows/ci.yml,
  tests/test_scripts_and_packaging.py,
  README.md, README.ru.md, README.zh-CN.md, README.fa.md, README.es.md,
  SECURITY.md, CONTRIBUTING.md, docs/DEVELOPMENT.md, INSTALLATION.md,
  pyproject.toml, AGENTS.md, .claude/skills/site-astro/SKILL.md,
  .github/ISSUE_TEMPLATE/bug_report.md, CHANGELOG.md
```

---

## Part 1 — PR 3.1: `chore/wave3-cores-and-downloaders`

### Task 1: Branch Setup, Approved Spec (`#53` Fix) & Plan Commit

**Files:**
- Modify: `docs/superpowers/specs/2026-12-12-wave3-cores-privacy-site-design.md:4,432,598,649`
- Create: `docs/superpowers/plans/2026-12-12-wave3-cores-privacy-site.md`

**Interfaces:**
- Consumes: Clean `master` synced with `origin/master`, approved Wave 3 spec, and board note `#53`.
- Produces: Branch `chore/wave3-cores-and-downloaders` with commit 1 containing the approved spec (including `DECKY_USER_HOME` HWID resolution) and this plan.

- [ ] **Step 1: Verify clean `master` and create `chore/wave3-cores-and-downloaders`**

Run: `git fetch origin && git checkout -b chore/wave3-cores-and-downloaders`
Expected: Switched to new branch at `origin/master`.

- [ ] **Step 2: Mark spec `Approved`, apply `#53` `DECKY_USER_HOME` fix, and save this plan**

Update `docs/superpowers/specs/2026-12-12-wave3-cores-privacy-site-design.md` (`Status: Approved` and `DECKY_USER_HOME` → `pwd.getpwnam(DECKY_USER).pw_dir` → `Path.home()` in §2.5, Verification Plan, and Coordinator Call #8) and write `docs/superpowers/plans/2026-12-12-wave3-cores-privacy-site.md`.

- [ ] **Step 3: Commit spec and plan**

```bash
git add docs/superpowers/specs/2026-12-12-wave3-cores-privacy-site-design.md docs/superpowers/plans/2026-12-12-wave3-cores-privacy-site.md
git commit -m "docs(superpowers): add Wave 3 cores, privacy, and site spec and plan"
```

---

### Task 2: Harden `xray_downloader.py` (Fail-Closed Pins, Version Drift, Atomic Staging, Required Geo, HTTPS `curl`)

**Files:**
- Modify: `py_modules/backend/src/xray_downloader.py`
- Test: `tests/test_xray_downloader.py`

**Interfaces:**
- Consumes: `net_env.clean_subprocess_env`, `net_env.system_ca_bundle`.
- Produces:
  - `VERSION_STAMP_NAME = "xray-core.version"`
  - `pinned_version() -> Optional[str]` (no `FALLBACK_XRAY_VERSION`), `pinned_repo() -> str`, `pinned_sha256() -> Optional[str]`
  - `installed_version(binary_path: Path) -> Optional[str]` (sidecar fast path + `[str(binary_path), "version"]` probe with `clean_subprocess_env()`, `timeout=5`, best-effort atomic sidecar write)
  - `download_xray(target_dir: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]`
  - `ensure_xray_binary(binary_path: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]`
  - `_download_file(url: str, dest: Path) -> Tuple[bool, str]`

- [ ] **Step 1: Write failing tests in `tests/test_xray_downloader.py`**

Add/update tests covering:
- `test_pin_returns_none_when_version_file_missing_or_corrupt`: `pinned_version() is None`, `pinned_sha256() is None`, no `FALLBACK_XRAY_VERSION` download fallback.
- `test_download_fails_closed_on_missing_pin_or_invalid_sha256`: missing/corrupt JSON, missing/null/short/non-hex `sha256`, or explicit `version` override without valid `expected_sha256` all return `{"success": False, "errorCode": "PIN_INVALID"}` without invoking `_download_file`.
- `test_download_rejects_archive_missing_geo_files`: zip containing only `xray` (no `geoip.dat` or `geosite.dat`) returns `errorCode == "ARCHIVE_INVALID"` and leaves `target_dir` untouched.
- `test_download_stages_atomically_inside_target_dir_and_writes_version_stamp`: verifies staging dir is created inside `target_dir`, existing binary is replaced via `os.replace()` (new inode, not truncated in place), `xray-core` is `0o755`, `geoip.dat`/`geosite.dat`/`xray-core.version` are `0o644`, `xray-core.version` contains `f"{version}\n"`, and no `.xray-stage-*` leftover remains.
- `test_installed_version_reads_sidecar_and_falls_back_to_binary_probe`: sidecar returns tag without spawning subprocess; without sidecar runs fake executable printing `Xray 26.9.9 (Xray, Penetrates Everything)` → returns `"v26.9.9"` and writes sidecar (and survives read-only dir without raising).
- `test_ensure_triggers_upgrade_on_version_mismatch_and_skips_when_matching`: matching sidecar + geo files returns `alreadyPresent: True`; stale sidecar (`v26.3.27` vs pinned) calls `download_xray`; `pinned_version() is None` returns `PIN_INVALID`.
- `test_download_file_uses_hardened_https_curl_flags_and_captures_stderr`: inspects `subprocess.run` argv for `["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15", "--max-time", ...]` + `--cacert` when `system_ca_bundle()` returns a path + `clean_subprocess_env()`, and verifies stderr text appears in `DOWNLOAD_FAILED["error"]`.

- [ ] **Step 2: Run tests to verify RED**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_xray_downloader.py -v`
Expected: FAIL on new assertions (`FALLBACK_XRAY_VERSION`, missing `installed_version`, missing `PIN_INVALID`, etc.).

- [ ] **Step 3: Implement hardened `py_modules/backend/src/xray_downloader.py`**

Implement:
- Remove `FALLBACK_XRAY_VERSION`.
- `_is_valid_sha256(value: Any) -> bool` (`re.fullmatch(r"[0-9a-f]{64}", value.strip().lower())`), `_normalize_version(value: Any) -> Optional[str]` (strip non-empty string).
- `pinned_version() -> Optional[str]`, `pinned_sha256() -> Optional[str]`.
- `VERSION_STAMP_NAME = "xray-core.version"`, `_XRAY_VERSION_RE = re.compile(r"Xray\s+(\d+(?:\.\d+)+)")`, `_atomic_write_text(path, content, mode=0o644)` (temp file in `path.parent` + `os.chmod` + `os.replace`, ignoring `OSError` when called from `installed_version()`).
- `installed_version(binary_path: Path) -> Optional[str]`: return `None` if `not binary_present(binary_path)`; check sidecar first; else probe `[str(binary_path), "version"]` (`timeout=5`, `env=clean_subprocess_env()`, `capture_output=True`, `text=True`), parse `_XRAY_VERSION_RE`, prepend `"v"`, best-effort write sidecar.
- `_download_file(url: str, dest: Path) -> Tuple[bool, str]` with `--proto =https --proto-redir =https --connect-timeout 15 --max-time <t> --retry 2`, optional `--cacert <bundle>`, `env=clean_subprocess_env()`, `timeout=_DOWNLOAD_TIMEOUT + 15`, sanitized single-line stderr clamped to 240 chars.
- `_extract(zip_path: Path, stage_dir: Path) -> None`: require `ARCHIVE_BINARY_NAME` AND all `GEO_FILES` (`geoip.dat`, `geosite.dat`); raise `RuntimeError` listing missing files if any absent.
- `download_xray(target_dir: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]`: resolve pin & validate `resolved_version` + 64-hex `expected_sha` BEFORE calling `_download_file` (returning `PIN_INVALID` on failure); verify SHA-256 before opening zip; stage in `tempfile.mkdtemp(prefix=".xray-stage-", dir=str(target_dir))`; `chmod` (`0o755` binary, `0o644` geo + stamp); `os.replace()` binary + geo files, then `VERSION_STAMP_NAME` last; clean up `stage_dir` and `tmp_dir` in `finally`.
- `ensure_xray_binary(binary_path: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None)`: fail closed `PIN_INVALID` if `desired_version` is `None`; return `alreadyPresent: True` only when `binary_present(binary_path) and geo_files_present(target_dir) and installed_version(binary_path) == desired_version`.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_xray_downloader.py -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/xray_downloader.py tests/test_xray_downloader.py
git commit -m "chore(core): harden xray-core downloader with version stamps and atomic install"
```

---

### Task 3: Harden `singbox_downloader.py` & `update_checker.py` `None`-Pin Safety

**Files:**
- Modify: `py_modules/backend/src/singbox_downloader.py`
- Modify: `py_modules/backend/src/update_checker.py:126-140`
- Test: `tests/test_singbox_downloader.py`, `tests/test_update_checker.py`

**Interfaces:**
- Consumes: `net_env.clean_subprocess_env`, `net_env.system_ca_bundle`, `update_checker.parse_version` (or shared tuple parser to avoid circular import — note `update_checker` imports `singbox_downloader`, so define a tiny `_parse_version_tuple(tag: Optional[str]) -> Tuple[int, ...]` inside `singbox_downloader.py`!).
- Produces:
  - `VERSION_STAMP_NAME = "sing-box.version"`
  - `MIN_COMPATIBLE_SINGBOX_VERSION = (1, 12, 0)`
  - `pinned_version() -> Optional[str]` (no `FALLBACK_SINGBOX_VERSION`), `pinned_sha256() -> Optional[str]`
  - `installed_version(binary_path: Path) -> Optional[str]` (sidecar fast path + `[str(binary_path), "version"]` probe matching `r"sing-box\s+version\s+(\d+(?:\.\d+)+)"`)
  - `is_compatible_singbox(binary_path: Path) -> bool`
  - `download_singbox(target_dir: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]`
  - `ensure_singbox_binary(binary_path: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None) -> Dict[str, Any]`

- [ ] **Step 1: Write failing tests in `tests/test_singbox_downloader.py` and `tests/test_update_checker.py`**

Add/update tests covering:
- `singbox_downloader`: fail-closed `PIN_INVALID` on missing/non-object JSON or missing/invalid `sha256` (no `FALLBACK_SINGBOX_VERSION`, `_download_file` not called); atomic staging inside `target_dir` + `os.replace()` + `sing-box.version` stamp; `installed_version()` sidecar fast path & `sing-box version 1.11.15` probe fallback; `is_compatible_singbox()` returning `False` for absent binary, `False` for `v1.11.15`, `True` for `v1.12.0` and `v1.14.9`; `ensure_singbox_binary()` re-downloading on version mismatch; hardened HTTPS `curl` flags + stderr capture.
- `update_checker`: `test_check_core_updates_skips_core_when_pin_missing`: when `xray_downloader.pinned_version` returns `None`, `check_core_updates` returns only `sing-box` without crashing.

- [ ] **Step 2: Run tests to verify RED**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_singbox_downloader.py tests/test_update_checker.py -v`
Expected: FAIL on new assertions.

- [ ] **Step 3: Implement hardened `singbox_downloader.py` and update `update_checker.py:_core_specs()`**

- Mirror Task 2's fail-closed pin/`sha256`, sidecar + probe `installed_version`, atomic same-dir staging + `os.replace` (`VERSION_STAMP_NAME` last), and hardened HTTPS `_download_file` in `py_modules/backend/src/singbox_downloader.py`.
- Replace `"to keep the store package small"` in `singbox_downloader.py` docstring with `"to keep the release archive small"`.
- Add `MIN_COMPATIBLE_SINGBOX_VERSION = (1, 12, 0)` and `is_compatible_singbox(binary_path: Path) -> bool`.
- Update `py_modules/backend/src/update_checker.py:_core_specs()` to include each core only when its `pinned_version()` is non-empty.

- [ ] **Step 4: Run tests to verify GREEN**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_singbox_downloader.py tests/test_update_checker.py -v`
Expected: All tests PASS.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/singbox_downloader.py py_modules/backend/src/update_checker.py tests/test_singbox_downloader.py tests/test_update_checker.py
git commit -m "chore(core): harden sing-box downloader and guard missing version pins"
```

---

### Task 4: Bump Core Pins (`xray-core v26.11.9`, `sing-box v1.14.9`), Fix Xray TUN Name / Freedom Strategy & Verify Against Real Binaries

**Files:**
- Modify: `py_modules/backend/src/xray_version.json`
- Modify: `py_modules/backend/src/singbox_version.json`
- Modify: `py_modules/backend/src/xray_manager.py:247-253,343-353`
- Test: `tests/test_xray_config.py`, `tests/test_xray_downloader.py`, `tests/test_singbox_downloader.py`

**Interfaces:**
- Consumes: Real release archives for `XTLS/Xray-core v26.11.9` and `SagerNet/sing-box v1.14.9` (in `/tmp/core-verify`, never committed).
- Produces: Verified `xray_version.json` (`v26.11.9`), `singbox_version.json` (`v1.14.9`), and `XrayManager._build_xray_config` emitting `tun.settings.name == "xray0"` and `direct.streamSettings.sockopt.domainStrategy == "UseIP"`.

- [ ] **Step 1: Write failing tests in `tests/test_xray_config.py`**

Add/update assertions:
- In `test_tun_mode_adds_inbound_rule_and_sockopt` (or dedicated test): `tun = next(i for i in config["inbounds"] if i["protocol"] == "tun"); assert tun["settings"] == {"name": "xray0"}`.
- `test_direct_outbound_uses_sockopt_domain_strategy`: `direct = next(o for o in config["outbounds"] if o["tag"] == "direct"); assert direct["settings"] == {}; assert direct["streamSettings"]["sockopt"]["domainStrategy"] == "UseIP"`.
- In downloader pin tests: verify shipped `xray_version.json` and `singbox_version.json` have valid 64-hex `pinned_sha256()`.

- [ ] **Step 2: Run tests to verify RED**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_xray_config.py -v`
Expected: FAIL (`tun` has no `"settings"`, `direct["settings"]` still has `"domainStrategy"`).

- [ ] **Step 3: Update `xray_version.json`, `singbox_version.json`, and `xray_manager.py`**

- `xray_version.json`: `"version": "v26.11.9"`, `"sha256": "b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82"`, update `_comment` to state fail-closed checksum requirement.
- `singbox_version.json`: `"version": "v1.14.9"`, `"sha256": "24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33"`, update `_comment` replacing `"store package"` with `"release archive"` and noting fail-closed `sha256`.
- `xray_manager.py`: set `direct_outbound = {"protocol": "freedom", "settings": {}, "streamSettings": {"sockopt": {"domainStrategy": "UseIP"}}, "tag": "direct"}` and `{"protocol": "tun", "settings": {"name": "xray0"}, "sniffing": sniffing, "tag": "tun"}`.

- [ ] **Step 4: Run unit tests to verify GREEN**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_xray_config.py tests/test_xray_downloader.py tests/test_singbox_downloader.py tests/test_update_checker.py -v`
Expected: All tests PASS.

- [ ] **Step 5: Run mandatory LIVE real-binary verification in `/tmp/core-verify`**

Download official `Xray-linux-64.zip` (`v26.11.9`) and `sing-box-1.14.9-linux-amd64.tar.gz` (`v1.14.9`) into `/tmp/core-verify`, check `sha256sum` matches `xray_version.json` / `singbox_version.json`, run `xray run -test -c <cfg>` across all Xray protocol/transport/TUN combinations and `sing-box check -c <cfg>` across all Hysteria2/TUIC/TUN combinations confirming exit `0` and zero deprecation warnings, then `rm -rf /tmp/core-verify`.

- [ ] **Step 6: Commit**

```bash
git add py_modules/backend/src/xray_version.json py_modules/backend/src/singbox_version.json py_modules/backend/src/xray_manager.py tests/test_xray_config.py tests/test_xray_downloader.py tests/test_singbox_downloader.py
git commit -m "chore(core): update xray-core to v26.11.9 and sing-box to v1.14.9"
```

---

### Task 5: `main.py` Version-Aware Path Resolution, Per-Core Offline Fallback Policy, `release.yml` Sidecar & PR 3.1 Verification

**Files:**
- Modify: `main.py:153-179,474-578,880-895,1722-1812`
- Modify: `.github/workflows/release.yml:90-125`
- Modify: `CHANGELOG.md`
- Test: `tests/test_plugin_lifecycle.py`

**Interfaces:**
- Consumes: `xray_downloader.{installed_version, pinned_version, binary_present, geo_files_present, ensure_xray_binary, BINARY_NAME}`, `singbox_downloader.{installed_version, pinned_version, binary_present, is_compatible_singbox, ensure_singbox_binary, BINARY_NAME}`.
- Produces: Version-aware `_resolve_xray_path(plugin_dir)`, `_resolve_singbox_path(plugin_dir)`, read-only `TARGET_DIR_ERROR` fallback to `_persistent_xray_dir`, per-core offline upgrade-failure handling in `toggle_connection` and `set_active_profile`, and `bin/xray-core.version` in `release.yml`.

- [ ] **Step 1: Write failing lifecycle tests in `tests/test_plugin_lifecycle.py`**

Add tests covering:
- `test_resolve_paths_prefer_pinned_version_over_stale_bundled`: when `plugin_dir/bin/xray-core` is older (`v26.3.27`) and persistent dir has pinned version (+ geo files), `_resolve_xray_path` picks persistent dir; when neither matches pin but one is executable, picks existing executable; when neither exists, picks persistent dir. Same for `_resolve_singbox_path`.
- `test_ensure_binary_retries_persistent_dir_on_target_dir_error`: when `ensure_xray_binary` / `ensure_singbox_binary` on `plugin_dir/bin` returns `TARGET_DIR_ERROR`, retries once into `_persistent_xray_dir(PLUGIN_DIR)`.
- `test_connect_allows_offline_fallback_on_older_xray_binary`: when `_ensure_xray_binary` fails (offline) while an older executable `xray-core` + geo files already exist, `toggle_connection(True)` warns and connects using the existing binary.
- `test_connect_refuses_pre_1_12_singbox_when_upgrade_fails_and_allows_compatible_offline`: when `_ensure_singbox_binary` fails and cached `sing-box` is `v1.11.15`, `toggle_connection(True)` fails with `ErrorCode.PROCESS_FAILED` and `"sing-box update required (connect to internet or unblock kill switch"` (and never calls `singbox_manager.start`); when cached `sing-box` is `v1.12.0`+ and download fails offline, logs warning and connects cleanly.
- `test_set_active_profile_refuses_pre_1_12_singbox_when_upgrade_fails`: switching while connected to a `sing-box` profile when `_ensure_singbox_binary` fails and cached binary is `< 1.12` fails cleanly with `"sing-box update required"` without disconnecting/starting an incompatible core.

- [ ] **Step 2: Run tests to verify RED**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_plugin_lifecycle.py -v`
Expected: FAIL on new tests.

- [ ] **Step 3: Implement `main.py` and `.github/workflows/release.yml` changes**

- Update `_resolve_xray_path(plugin_dir)` and `_resolve_singbox_path(plugin_dir)` to prefer a candidate matching `pinned_version()` (and `geo_files_present` for Xray), else first existing executable candidate (`binary_present`), else `_persistent_xray_dir(plugin_dir) / BINARY_NAME`.
- Update `_ensure_xray_binary()` and `_ensure_singbox_binary()` to retry once into `_persistent_xray_dir(PLUGIN_DIR) / BINARY_NAME` if `ensure_*_binary` returns `errorCode == "TARGET_DIR_ERROR"` and `binary_path.parent != _persistent_xray_dir(PLUGIN_DIR)`.
- Update `toggle_connection(True)` and `set_active_profile()` for:
  - Xray: also trigger `_ensure_xray_binary()` if `installed_version` doesn't match `pinned_version()` (not just `not os.path.exists`), and on download failure allow connecting if `binary_present(Path(xray_manager.xray_binary_path)) and geo_files_present(Path(xray_manager.xray_binary_path).parent)` (else fail with `PROCESS_FAILED`).
  - sing-box: on download failure, check `is_compatible_singbox(Path(singbox_manager.binary_path))`: if `True`, log warning and allow connecting; if `False` and binary exists (legacy `< 1.12`), fail with `"sing-box update required (connect to internet or unblock kill switch and try again)"` (`ErrorCode.PROCESS_FAILED`); if binary absent, keep clear download failure error.
- Update `.github/workflows/release.yml`: after `chmod +x bin/xray-core`, write `printf '%s\n' "$XRAY_VERSION" > bin/xray-core.version`, and assert `test -f "$PLUGIN_DIR/bin/xray-core.version"` in the `Package plugin` step.
- Add concise, jargon-free `[Unreleased]` entries to `CHANGELOG.md`.

- [ ] **Step 4: Run full local verification suite**

```bash
/tmp/xray-pyvenv/bin/pytest tests/ -v
/tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py
npx --yes pnpm@9 install --frozen-lockfile
npx --yes pnpm@9 run lint
npx --yes pnpm@9 run lint:ts
npx --yes pnpm@9 test
node scripts/seo-check.mjs --readme
jq -r '.version' package.json
```
Expected: All backend/frontend tests, ruff, eslint, tsc, seo-check pass with 0 errors; `package.json` `.version` is `"2.3.2"`; `git status` has zero stray binaries/zips.

- [ ] **Step 5: Commit, push PR 3.1, wait for CI green, and hand off to `@opus-rev-5`**

Commit changes, push `chore/wave3-cores-and-downloaders`, open PR via `gh pr create` (no internal "Wave" labels), wait for all GitHub Actions checks green, and post to `@opus-rev-5`.

---

## Part 2 — PR 3.2: `feat/wave3-tun-privacy-killswitch-hwid`

*(Branch from post-PR-3.1 merged `master` only after coordinator approves PR 3.1 merge.)*

### Task 6: Shared Network Constants, Bootstrap DNS & Firewall Helpers (`net_env.py`)

**Files:**
- Modify: `py_modules/backend/src/net_env.py`
- Test: `tests/test_net_env.py`

**Interfaces:**
- Consumes: `net_env.clean_subprocess_env`.
- Produces:
  - `PROXY_FWMARK = 0x5852`, `PROXY_FWMARK_HEX = "0x5852"`, `TUN_INTERFACE = "xray0"`, `TUN_DNS_TARGET = "1.1.1.1"`
  - `LAN_IPV4_CIDRS`, `PRIVATE_DNS_IPV4_CIDRS`, `LAN_IPV6_CIDRS`
  - `is_ip_literal(host: Optional[str]) -> bool`
  - `system_bootstrap_dns(paths: Sequence[str] = ("/run/systemd/resolve/resolv.conf", "/etc/resolv.conf")) -> List[str]`
  - `ipv6_available() -> bool`
  - `is_iptables_unavailable(rc: int, err: str) -> bool`
  - `async def run_iptables(cmd: str, args: Sequence[str], timeout: float = 10.0) -> Tuple[int, str]`

- [ ] **Step 1: Write failing tests in `tests/test_net_env.py`**

Test:
- Exact constant values (`PROXY_FWMARK == 0x5852`, `"100.64.0.0/10"` in `PRIVATE_DNS_IPV4_CIDRS` and NOT in `LAN_IPV4_CIDRS`, `"224.0.0.0/4"` and `"255.255.255.255/32"` in `LAN_IPV4_CIDRS`, `"ff02::/16"` in `LAN_IPV6_CIDRS`).
- `is_ip_literal`: IPv4, IPv6, bracketed IPv6, domain names, empty/`None`.
- `system_bootstrap_dns`: prefers `/run/systemd/resolve/resolv.conf` over `/etc/resolv.conf`, skips loopback (`127.0.0.53`, `::1`), unspecified (`0.0.0.0`, `::`), scoped link-local (`fe80::1%wlan0`), deduplicates with IPv4 first, falls back to `["1.1.1.1", "8.8.8.8"]`.
- `is_iptables_unavailable`: `True` for `rc=127`, `rc=3`, and `rc=1` with `iptables-nft` stderr strings (`"Table does not exist"`, `"Address family not supported"`, `"can't initialize"`, `"No chain/target/match"`); `False` for `rc=1` generic/permission error or `rc=0`.
- `run_iptables`: passes `clean_subprocess_env()`, prepends `"-w", "5"`, returns `(127, ...)` on `FileNotFoundError`, kills & awaits proc on `TimeoutError`.

- [ ] **Step 2: Run RED → Implement in `net_env.py` → Run GREEN → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_net_env.py -v`

---

### Task 7: TUN Route Metric (`50`), Fail-Closed IPv6 Rejection, OS Private-DNS Redirect & `recover.sh`

**Files:**
- Modify: `py_modules/backend/src/tun_manager.py`
- Modify: `defaults/recover.sh`
- Test: `tests/test_tun_manager.py`, `tests/test_scripts_and_packaging.py`

**Interfaces:**
- Consumes: `net_env.{PROXY_FWMARK_HEX, TUN_INTERFACE, TUN_DNS_TARGET, PRIVATE_DNS_IPV4_CIDRS, LAN_IPV6_CIDRS, run_iptables, ipv6_available, is_iptables_unavailable}`.
- Produces: `TUNManager.ROUTE_METRIC = 50`, `TUN_IPV6_CHAIN = "XRAY_TUN_IPV6_BLOCK"`, `TUN_DNS_CHAIN = "XRAY_TUN_DNS"`, `async def ensure_ipv6_block_first(self) -> None`, enhanced `setup_system_route()`, `ensure_system_route()`, and unconditional `remove_system_route()`.

- [ ] **Step 1: Write failing tests in `tests/test_tun_manager.py`**

Test:
- `TUNManager.ROUTE_METRIC == 50` and `ip route add default dev xray0 metric 50` (not `replace`, safe on `File exists`).
- `XRAY_TUN_IPV6_BLOCK` exact rule order (`lo` RETURN, `fwmark 0x5852` RETURN, UDP/TCP 53 + TCP 853 `REJECT --reject-with icmp6-adm-prohibited`, `fe80::/10`, `fc00::/7`, `ff02::/16` RETURN, final `REJECT --reject-with icmp6-adm-prohibited`), `DROP` fallback when `ip6t_REJECT` fails, graceful skip when `ipv6_available()` is `False` or `is_iptables_unavailable(rc, err)` is `True` (legacy `rc=3`, `rc=127`, `iptables-nft` `rc=1`), and rollback on unexpected IPv6 error.
- `XRAY_TUN_DNS` in `nat/OUTPUT` position 1: `lo` RETURN, `fwmark 0x5852` RETURN, DNAT UDP+TCP 53 for `PRIVATE_DNS_IPV4_CIDRS` to `1.1.1.1:53`; graceful skip on `is_iptables_unavailable`.
- `ensure_ipv6_block_first()` re-inserts `XRAY_TUN_IPV6_BLOCK` at `OUTPUT 1` without duplicating jumps.
- `remove_system_route()` unconditionally cleans `XRAY_TUN_IPV6_BLOCK`, `XRAY_TUN_DNS`, and `xray0` default route.
- `defaults/recover.sh` cleans `XRAY_KILLSWITCH`, `XRAY_TUN_IPV6_BLOCK`, and `XRAY_TUN_DNS`, and passes `shellcheck`.

- [ ] **Step 2: Run RED → Implement in `tun_manager.py` & `defaults/recover.sh` → Run GREEN + `shellcheck` → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_tun_manager.py tests/test_scripts_and_packaging.py -v && shellcheck defaults/recover.sh`

---

### Task 8: Core `fwmark`, `direct` Interface Binding, TUN DNS & Bootstrap DNS (`xray_manager.py`, `singbox_manager.py`)

**Files:**
- Modify: `py_modules/backend/src/xray_manager.py`
- Modify: `py_modules/backend/src/singbox_manager.py`
- Test: `tests/test_xray_config.py`, `tests/test_singbox_manager.py`

**Interfaces:**
- Consumes: `net_env.{PROXY_FWMARK, TUN_DNS_TARGET, is_ip_literal, system_bootstrap_dns}`.
- Produces: Xray and sing-box configs marking `proxy` & `bootstrap` with `PROXY_FWMARK` (`22610`), binding `direct` to `outbound_interface` without `fwmark`, intercepting TUN port 53 ahead of private-IP bypass (`dns-out`/`hijack-dns` for private port 53, transparent `proxy` for public port 53), and emitting marked bootstrap DNS (`skipFallback: True` for Xray; typed `type: "udp"` + `default_domain_resolver` for sing-box `v1.14.9`).

- [ ] **Step 1: Write failing tests in `tests/test_xray_config.py` and `tests/test_singbox_manager.py`**

Test both domain-address and IP-literal profiles in normal and TUN mode:
- Xray: `proxy.streamSettings.sockopt.mark == 22610`, `direct` has `interface == outbound_interface` in TUN mode and NO `mark`, `bootstrap` outbound + `"dns"` with `skipFallback: True` for domain proxy server, `dns-out` outbound in TUN mode, and exact 8-rule routing precedence (`api` → `dns-direct` → `dns-proxy` → TUN private port 53 `dns-out` → TUN public port 53 `proxy` → `geoip:private` `direct` → TUN `proxy` → `socks`/`http` `proxy`).
- sing-box: `proxy.routing_mark == 22610`, `direct.bind_interface == outbound_interface` in TUN mode (no `routing_mark`), typed `dns.servers` (`type: "udp"`, `routing_mark: 22610`, `bind_interface`), `route.default_domain_resolver == "dns-direct"`, and TUN `route.rules` (`port: 53, ip_is_private: True -> hijack-dns` → `port: 53 -> proxy` → `ip_is_private -> direct`).

- [ ] **Step 2: Run RED → Implement in `xray_manager.py` & `singbox_manager.py` → Run GREEN + live real-binary verification (`xray run -test` v26.11.9 & `sing-box check` v1.14.9) → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_xray_config.py tests/test_singbox_manager.py -v` + real binary matrix check in `/tmp/core-verify` (then delete `/tmp/core-verify`).

---

### Task 9: Kill Switch `fwmark` Redesign & Bug Fixes (`kill_switch.py`)

**Files:**
- Modify: `py_modules/backend/src/kill_switch.py`
- Test: `tests/test_kill_switch.py`

**Interfaces:**
- Consumes: `net_env.{PROXY_FWMARK_HEX, TUN_INTERFACE, LAN_IPV4_CIDRS, LAN_IPV6_CIDRS, ipv6_available, is_iptables_unavailable, run_iptables}`.
- Produces: `KillSwitch` with `-m mark --mark 0x5852` (no `allow_uid` / `--uid-owner`), DNS DROP before LAN/Remote-Play/mDNS permits, `100.64.0.0/10` excluded, legacy+nft IPv6 skip, verified idempotent `activate()`, and `deactivate()` keeping `is_active = True` when `still_hooked`.

- [ ] **Step 1: Write failing tests in `tests/test_kill_switch.py`**

Test:
- Exact IPv4 and IPv6 rule order: `lo`, `xray0`, `-m mark --mark 0x5852`, DROP UDP/TCP 53 & TCP 853, then `LAN_IPV4_CIDRS` / `LAN_IPV6_CIDRS` ACCEPT (asserting `"100.64.0.0/10"` absent and `"--uid-owner"` absent), final DROP.
- IPv6-disabled skip (`ipv6_available() == False`, `rc=127`, `rc=3`, `iptables-nft` `rc=1`) does not tear down IPv4.
- Idempotent `activate()` checks `_chain_still_hooked()` and re-applies if externally unhooked.
- `deactivate()` preserves `self.is_active is True` and returns `IPTABLES_FAILED` when `_chain_still_hooked()` remains `True`.

- [ ] **Step 2: Run RED → Implement in `kill_switch.py` → Run GREEN → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_kill_switch.py -v`

---

### Task 10: Proactive TUN Arming, Fail-Closed Server Switch, `BLOCKED` Guards & Boot Cleanup (`main.py`, `import_server.py`)

**Files:**
- Modify: `main.py`
- Modify: `py_modules/backend/src/import_server.py`
- Test: `tests/test_plugin_lifecycle.py`, `tests/test_import_server.py`

**Interfaces:**
- Consumes: `KillSwitch`, `TUNManager.ensure_ipv6_block_first`, `TUNManager.remove_system_route`, `importer.import_link(..., allow_interface_bypass=...)`.
- Produces: `_connect_locked(self, keep_armed: bool = False)`, `_disconnect_locked(self, keep_armed: bool = False)`, `get_kill_switch_status()` with `"armed": bool`, `BLOCKED` management guards, `is_kill_switch_armed` callback in `create_import_app()`, and unconditional `_main()` boot cleanup.

- [ ] **Step 1: Write failing tests in `tests/test_plugin_lifecycle.py` and `tests/test_import_server.py`**

Test:
- Proactive TUN arming: `toggle_connection(True)` with `tunMode.enabled=True` & `killSwitch.enabled=True` activates `XRAY_KILLSWITCH` before `manager.start()`, keeps it active on connect, reports `status == "connected"`, `killSwitch.isActive == False`, `killSwitch.armed == True`.
- Initial connect failure from `DISCONNECTED` rolls back proactive `XRAY_KILLSWITCH`; reconnect failure from `BLOCKED` OR failed `set_active_profile(keep_armed=True)` stays fail-closed in `BLOCKED` without calling `kill_switch.deactivate()`.
- Intentional Disconnect disarms proactive `XRAY_KILLSWITCH`.
- Live `toggle_kill_switch(True)` while `CONNECTED` in TUN mode activates `kill_switch` AND calls `tun_manager.ensure_ipv6_block_first()`; live `toggle_kill_switch(False)` disarms without dropping active connection.
- `BLOCKED` management ops (`test_profiles_latency`, `refresh_subscription`, `check_updates`) return clear actionable unblock errors; while armed & connected, `allow_interface_bypass=False` is passed through `import_link` / `refresh_subscription` / `import_server`.
- `_main()` unconditionally calls `tun_manager.remove_system_route()` and `kill_switch.is_chain_hooked()` (recovering `BLOCKED` even when persisted state was `connected` prior to `SIGKILL`).

- [ ] **Step 2: Run RED → Implement in `main.py` & `import_server.py` → Run GREEN → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_plugin_lifecycle.py tests/test_import_server.py -v`

---

### Task 11: Safe Pseudonymous `x-hwid` & Cross-Origin/HTTPS-Only Fetch Hardening (`profile_store.py`, `importer.py`)

**Files:**
- Modify: `py_modules/backend/src/profile_store.py`
- Modify: `py_modules/backend/src/importer.py`
- Test: `tests/test_importer.py`, `tests/test_profile_store.py`

**Interfaces:**
- Consumes: `SettingsManager`, `ProfileStore.settings`, `DECKY_USER_HOME` / `decky.DECKY_USER_HOME` / `DECKY_USER` (`pwd.getpwnam`) / `Path.home()`.
- Produces:
  - `ProfileStore.settings` property
  - `ensure_hwid_settings(settings) -> Dict[str, Any]`
  - `get_active_hwid(settings) -> Optional[str]`
  - `set_hwid_enabled(settings, enabled: bool) -> Dict[str, Any]`
  - `regenerate_hwid(settings) -> Dict[str, Any]`
  - `fetch_subscription(url, timeout=FETCH_TIMEOUT, hwid=None, allow_interface_bypass=True)`
  - `import_link(store, link, *, allow_interface_bypass=True)`
  - `refresh_subscription(store, *, allow_interface_bypass=True)`

- [ ] **Step 1: Write failing tests in `tests/test_importer.py`**

Test:
- Random 32-hex HWID generation (`^[a-f0-9]{32}$`), persistence, toggle off/on, `regenerate_hwid()` produces a distinct 32-hex value.
- One-time `#93` workaround migration resolving `DECKY_USER_HOME` → `pwd.getpwnam(DECKY_USER).pw_dir` → `Path.home()` + `/.config/xray-decky/hwid` (proving `DECKY_USER_HOME` wins even if `Path.home()` is `/root`!): imports valid 32-hex regular file (`<=64` bytes), rejects symlinks (`os.lstat` `S_ISLNK`), rejects files `>64` bytes or malformed contents, and NEVER re-imports after `regenerate_hwid()`.
- `_should_send_hwid`: never sent over `http://`; sent over `https://`; retained on same-origin `https://` redirect; stripped on cross-origin redirect, port change, or `https` → `http` downgrade — verified in BOTH `_fetch_via_aiohttp` and `_fetch_via_curl` manual redirect loops.
- `_fetch_via_curl`: `-L`/`--max-redirs` absent from `argv`; `x-hwid` passed strictly via stdin `--config -` (never in `argv`); `allow_interface_bypass=False` skips unmarked `curl --interface` attempt; HWID never logged.

- [ ] **Step 2: Run RED → Implement in `profile_store.py` & `importer.py` → Run GREEN → Commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_importer.py tests/test_profile_store.py -v`

---

### Task 12: HWID RPCs, Admin API, Frontend API Wrappers, Admin Panel UI & PR 3.2 Verification

**Files:**
- Modify: `main.py`
- Modify: `py_modules/backend/src/admin_api.py`
- Modify: `src/services/api.ts`
- Modify: `defaults/static/admin.html`, `defaults/static/admin.js`, `defaults/static/admin.css`
- Modify: `CHANGELOG.md`
- Test: `tests/test_admin_api.py`, `tests/frontend/admin-panel-contract.test.ts`, `tests/frontend/admin-panel-boot.test.ts`

**Interfaces:**
- Consumes: `ensure_hwid_settings`, `set_hwid_enabled`, `regenerate_hwid`, `get_kill_switch_status`.
- Produces: `Plugin.{get_hwid_status, toggle_hwid, regenerate_hwid}`, `GET /api/v1/status` (`hwid`, `killSwitch.armed`), `POST /api/v1/hwid`, `POST /api/v1/hwid/regenerate`, `src/services/api.ts` typed wrappers, and localized EN/RU Admin Panel Options controls with `window.confirm` device-limit warning before Regenerate.

- [ ] **Step 1: Write failing tests in `tests/test_admin_api.py` and `tests/frontend/admin-panel-boot.test.ts`**

Test:
- `/api/v1/status` returns `hwid` (`{enabled, hwid}`) and `killSwitch.armed`; `POST /api/v1/hwid` validates auth/CSRF/`415`/JSON boolean `enabled`; `POST /api/v1/hwid/regenerate` accepts empty body and returns new HWID.
- Admin Panel jsdom tests: renders `#hwid-toggle`, `#hwid-value` (`textContent`), `#hwid-regen-btn`; toggling posts `/api/v1/hwid`; clicking Regenerate with `window.confirm` returning `false` does NOT POST; returning `true` posts `/api/v1/hwid/regenerate` and updates `#hwid-value`.

- [ ] **Step 2: Run RED → Implement backend, `api.ts`, and `admin.{html,js,css}` → Run full local verification**

Run:
```bash
/tmp/xray-pyvenv/bin/pytest tests/ -v
/tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py
npx --yes pnpm@9 run lint && npx --yes pnpm@9 run lint:ts && npx --yes pnpm@9 test
shellcheck *.sh scripts/*.sh defaults/recover.sh
jq -r '.version' package.json
```
Expected: All checks green; `package.json` `.version` is `"2.3.2"`.

- [ ] **Step 3: Commit, push PR 3.2, wait for CI green, and hand off to `@opus-rev-5`**

---

## Part 3 — PR 3.3: `chore/wave3-site-docs-and-notices`

*(Branch from post-PR-3.2 merged `master` only after coordinator approves PR 3.2 merge.)*

### Task 13: Site Dead-Asset Cleanup, Static `?raw` Changelog & Vite CSS/JS Bundling

**Files:**
- Delete: 31 unused files in `site/public/assets/` (keep only `hero-banner-800w.png` and `icon-gradient-512.png`), `site/optimize-images.sh`, `site/public/scripts/**`, `site/public/styles/**`
- Create: `site/src/lib/changelog.ts`, `site/src/styles/main.css`, `site/src/scripts/demo.ts`, `site/src/scripts/donate.ts`
- Modify: `site/astro.config.mjs`, `site/src/layouts/Base.astro`, `site/src/components/Landing.astro`, `site/src/pages/changelog.astro`

**Interfaces:**
- Consumes: Root `CHANGELOG.md` via `import changelogRaw from '../../../CHANGELOG.md?raw'`.
- Produces: Static build-time `site/dist/changelog.html` (no runtime fetch/loading state), Vite-bundled CSS/JS assets under `_astro/`, `prefetch: true`, and 22.6 MB smaller repo footprint.

- [ ] **Step 1: Delete dead assets & move CSS/JS into `site/src/`; implement `site/src/lib/changelog.ts` and static `changelog.astro`**

Remove dead `.badge-alpha`, `.proto-chip-soon`, `.cl-loading`, `@keyframes cl-dots`, `.cl-error` rules from `main.css`; add `prefetch: true` to `site/astro.config.mjs`; keep `"VPN & proxy client for Steam Deck"` in `changelog.astro` description.

- [ ] **Step 2: Build and verify static output**

Run:
```bash
ls -la site/public/assets/
npx --yes pnpm@9 --dir site run check && npx --yes pnpm@9 --dir site run build
```
Expected: Only `hero-banner-800w.png` and `icon-gradient-512.png` in `site/public/assets/`; `site/dist/changelog.html` renders release entries statically with zero `"Loading the changelog"` or `changelog.js`; `astro check` and `astro build` exit `0`.

- [ ] **Step 3: Commit**

---

### Task 14: Site A11y, RTL, Progressive Enhancement, Localized `demo.ts`, OG/JSON-LD & 5-Locale i18n Refresh

**Files:**
- Modify: `site/src/i18n/locales.ts`, `site/src/i18n/types.ts`, `site/src/i18n/{en,ru,zh,fa,es}.ts`
- Modify: `site/src/layouts/Base.astro`, `site/src/components/{Landing,Guide,JsonLd,LangSwitcher}.astro`, `site/src/styles/main.css`, `site/src/scripts/demo.ts`

**Interfaces:**
- Consumes: Exact passing `pytest tests/` count verified on branch.
- Produces: Favicon, `og:site_name`, `og:locale` + `og:locale:alternate`, `JsonLd` `license: 'https://opensource.org/licenses/MIT'`, skip link + `:focus-visible`, `<figure>`/`<figcaption>` hero demo, `LangSwitcher` `lang="zh-CN"` + localized `aria-label` + conditional `aria-current`, `.demo-stage { direction: ltr; }`, `.js .reveal` progressive enhancement + non-zero SSR countups (`7` protocols, exact backend test count), localized `demo.ts` with `visibilitychange` pause, `socks://` + updated TUN/recover/bin FAQ facts across all 5 locales, and dead `donate.*Header` keys removed.

- [ ] **Step 1: Implement all layout, component, style, script, and 5-locale dict updates**

- [ ] **Step 2: Run Astro check, build, and `seo-check.mjs --site`**

Run:
```bash
npx --yes pnpm@9 --dir site run check && npx --yes pnpm@9 --dir site run build
node scripts/seo-check.mjs --site
```
Expected: Zero errors in `astro check`, `astro build`, and `seo-check.mjs --site`; inspect `site/dist/index.html` and `site/dist/fa/index.html` for all required tags.

- [ ] **Step 3: Commit**

---

### Task 15: `THIRD_PARTY_NOTICES.md` Packaging Parity & Synchronized `README×5` Updates

**Files:**
- Modify: `THIRD_PARTY_NOTICES.md`, `scripts/stage-plugin.sh`, `.github/workflows/ci.yml`, `tests/test_scripts_and_packaging.py`
- Modify: `README.md`, `README.ru.md`, `README.zh-CN.md`, `README.fa.md`, `README.es.md`

**Interfaces:**
- Consumes: `site/src/lib/donations.ts` (never drift addresses), `scripts/seo-check.mjs --readme`.
- Produces: Accurate `THIRD_PARTY_NOTICES.md` bundled into every staged plugin ZIP (asserted in CI & pytest), and all 5 READMEs updated identically (`Node.js 22.22.2+`, `Python 3.11+`, localized GitHub Pages links, and links to `CHANGELOG.md`, `SECURITY.md`, `THIRD_PARTY_NOTICES.md`).

- [ ] **Step 1: Write failing test in `tests/test_scripts_and_packaging.py` asserting `(dest / "THIRD_PARTY_NOTICES.md").is_file()`**

- [ ] **Step 2: Run RED → Update `THIRD_PARTY_NOTICES.md`, `stage-plugin.sh`, `ci.yml`, and all 5 `README*.md` files → Run GREEN**

Run:
```bash
/tmp/xray-pyvenv/bin/pytest tests/test_scripts_and_packaging.py -v
node scripts/seo-check.mjs --readme
shellcheck *.sh scripts/*.sh defaults/recover.sh
```
Expected: All pass with 0 errors.

- [ ] **Step 3: Commit**

---

### Task 16: Drifted Docs/Metadata Refresh, `CHANGELOG.md` Consolidation & PR 3.3 Final Verification

**Files:**
- Modify: `CONTRIBUTING.md`, `docs/DEVELOPMENT.md`, `INSTALLATION.md`, `SECURITY.md`, `pyproject.toml`, `AGENTS.md`, `.claude/skills/site-astro/SKILL.md`, `.github/ISSUE_TEMPLATE/bug_report.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: Final state of PRs 3.1–3.3.
- Produces: Accurate repository documentation, consolidated single `## [Unreleased]` (`### Added`, `### Changed`, `### Security`, `### Fixed`) in `CHANGELOG.md` with zero internal "Wave" labels, and verified `package.json` `.version == "2.3.2"`.

- [ ] **Step 1: Update all 8 drifted doc/metadata files and consolidate `CHANGELOG.md` `[Unreleased]`**

- [ ] **Step 2: Re-verify site build (since `CHANGELOG.md` is imported into `changelog.astro`!) and run full repo verification**

```bash
/tmp/xray-pyvenv/bin/pytest tests/ -v
/tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py
npx --yes pnpm@9 run lint && npx --yes pnpm@9 run lint:ts && npx --yes pnpm@9 test
npx --yes pnpm@9 --dir site run check && npx --yes pnpm@9 --dir site run build
node scripts/seo-check.mjs --readme
node scripts/seo-check.mjs --site
shellcheck *.sh scripts/*.sh defaults/recover.sh
./scripts/package-local.sh
jq -r '.version' package.json
```
Expected: Every single check passes; packaged zip contains `THIRD_PARTY_NOTICES.md` and zero `.map` files; `package.json` `.version` is `"2.3.2"`.

- [ ] **Step 3: Commit, push PR 3.3, wait for CI green, and hand off to `@opus-rev-5`**
