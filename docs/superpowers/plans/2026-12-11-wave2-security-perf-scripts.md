# Wave 2: Backend Security, Steam Deck Battery & Polling, Shell Scripts & Bundle — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Harden LAN/backend security and core subprocess stability, eliminate Steam Deck battery-draining polling storms and critical QAM/web-admin UI bugs, and harden shell scripts while removing production sourcemaps and `react-icons` across three sequential, TDD-backed PRs.

**Architecture:** Deliver Wave 2 in three sequential stages branching from `master`: (1) PR 2.1 (`fix/wave2-backend-security-stability`) introduces a dedicated rotating `#token=` import token (`X-Import-Token`) with pre-auth CSRF/Content-Type checks, shared `RateLimiter`, CSP/security headers, manual `/import` token fallback, atomic `0o600` TLS/core config files, chunked core stdout/stderr pipe drainers, hardened `curl`/update-checker/exporter/bulk-import filtering, and deadlock-free `_connection_lock`/`_binary_lock`/`_lan_lock` lifecycle serialization; (2) PR 2.2 (`perf/wave2-battery-polling-ui-fixes`) eliminates the 2 s `ip tuntap` and gameplay `statsquery` storms, adds `TrafficStats` locking/caching/reaping, makes `_main()` non-blocking, batches latency commits, caches SSL context, parallelizes update checks, and fixes all critical QAM React and `admin.js` bugs; (3) PR 2.3 (`chore/wave2-scripts-and-bundle`) hardens all shell scripts cleanly under ShellCheck, strips production `.map` files in Rollup and staging, and replaces `react-icons` with an 8-icon local SVG module under pnpm 9. Every PR passes full local checks, GitHub Actions CI, and an `@opus-rev-3` (`claude-opus-5-5-high`) review before squash-merge.

**Tech Stack:** Python 3.11+ asyncio (`aiohttp`, `pytest`, `ruff`), TypeScript / React 19 (`@decky/ui`, `@decky/api`, `qrcode.react`, `@decky/rollup`, Vitest 5, jsdom 30, ESLint 9, Prettier), vanilla browser JS/HTML/CSS (`defaults/static/`), Bash (`shellcheck`), Node.js 22 LTS + pnpm 9 (`lockfileVersion: '9.0'`), `gh` CLI.

**Spec:** `docs/superpowers/specs/2026-12-11-wave2-security-perf-scripts-design.md`

## Global Constraints

- **Runtime targets:** Node.js 22 LTS (`>=22.22.2`, pnpm 9 in CI, `lockfileVersion: '9.0'`), Python 3.11+ (SteamOS runtime alignment, pinned `requirements-dev.txt`), SteamOS immutable filesystem with KDE Plasma 6 (`kwriteconfig6`, fallback `kwriteconfig5`).
- **Local VM pnpm mismatch:** Global `pnpm` on the VM is `12.21.0`. Always invoke pnpm 9 (`npx --yes pnpm@9 ...`) for installs/scripts/lockfile updates and verify `head -n 1 pnpm-lock.yaml` remains `lockfileVersion: '9.0'`. Never add `"packageManager"` to `package.json` (conflicts with `pnpm/action-setup@v6` `version: 9`).
- **No release bump & no internal jargon:** Keep `package.json` `.version` at `"2.3.2"` across all Wave 2 PRs so `.github/workflows/auto-release.yml` cleanly no-ops. Never put internal "Wave" labels in public PR titles/descriptions, commit messages (outside `docs/superpowers/`), or `CHANGELOG.md`.
- **1-tap QR onboarding preserved:** `lan_access_enabled()` default stays `True` (user decision). Hand-typed `/import` URLs must work via a manual token-entry fallback.
- **Decky Loader & PyInstaller sandbox quirks:**
  - System binaries (`openssl`, `curl`) must use `net_env.clean_subprocess_env()`.
  - `Plugin` has no `__init__` and tests instantiate `Plugin()` directly without calling `_main()`; every `asyncio.Lock` or runtime attribute on `Plugin` must be lazily initialized and bound to the current instance/loop.
  - Decky Loader scans every subdirectory of `~/homebrew/plugins/` for `plugin.json`; installers must never stage `.new`/`.bak` directories inside `PLUGINS_DIR`.
  - `defaults/static/` ships as `<plugin>/static/` with zero build step (`scripts/stage-plugin.sh`), is linted under `eslint.config.mjs` (`sourceType: 'script'`), and is tested in jsdom (`tests/frontend/admin-panel-*.test.ts`, `import-page-boot.test.ts`).
- **Ruff, ESLint & i18n contracts:** Ruff rule set is pinned in `pyproject.toml` (`select = ["E4","E7","E9","F"]`; `main.py` ignores `E402`). `admin-panel-contract.test.ts` parses `admin.js` EN/RU dictionary keys with `/^ {6}'([^']+)':/gm`, requires exact EN/RU parity, and forbids `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`. `i18n.test.ts` enforces exact EN/RU parity in `src/utils/i18n.ts`.

## Review Focus

1. **Cross-site / non-JSON lockout DoS & body-less `/api/v1/*` POSTs:** If auth failure is recorded before `Sec-Fetch-Site` (403) and `Content-Type` (415) checks, any webpage visited by the user's phone can lock the phone out of both `/import` and `/admin` via 15 no-cors probes; conversely, demanding `Content-Type: application/json` unconditionally on body-less POSTs breaks `/api/v1/killswitch/deactivate`, `/api/v1/profiles/ping`, and `/api/v1/subscription/refresh` → pinned by pre-auth ordering and body-less POST tests in Task 2.
2. **Import token replay, hand-typed `/import` dead-end & open-redirect `adminUrl`:** Freezing `importToken` at startup instead of reading dynamically via a getter lets replayed QR URLs hijack traffic or harvest `adminUrl` after reset; omitting a manual token-entry form dead-ends users typing `/import`; naive `startsWith('/admin')` allows `//evil.com` or `/\evil.com` redirects → pinned by dynamic rotation tests in Task 2 and manual-entry + malicious `adminUrl` tests in Task 3.
3. **Core 64 KiB pipe deadlock, failed-`start()` credential leak & `curl` directive injection:** Unread core stdout/stderr `PIPE`s freeze VPN traffic once 64 KiB of warnings accumulate; failed `start()` leaks `0o600` configs; `\r`/`\n`/`"` in a subscription URL can inject directives into `curl --config -` stdin → pinned by > 256 KiB live-drain + failed-start cleanup tests in Task 5 and control-char/quote-escaping + chunked oversize reap tests in Task 6.
4. **Lock deadlocks during `_unload`/`_uninstall`, long binary downloads, or supervisor races:** Holding `_connection_lock` across a 300 s download, taking `_connection_lock` in `_unload` before cancelling `_supervisor`/`_import_runner`, re-entering `_connection_lock` in `set_active_profile()`, or failing `deactivate_kill_switch()` to stop `_supervisor` either deadlocks Decky or silently reconnects after Unblock → pinned by concurrent lock, cancellable-download, Phase-1 unload, and supervisor tests in Task 7.
5. **Docked Ethernet route clobbering, `pnpm 12` lockfile drift & duplicate Decky plugin discovery:** Using `ip route replace` deletes NetworkManager's metric-100 Ethernet default route; bare `pnpm` on the VM breaks `lockfileVersion: '9.0'`; staging inside `PLUGINS_DIR` makes Decky load duplicate plugins → pinned by Ethernet metric-100 collision tests in Task 9, `$tmpdir`-only staging check in Task 15, and pnpm-9 `lockfileVersion: '9.0'` check in Task 16.

---

## File Structure

```text
Part 1 — PR 2.1 (fix/wave2-backend-security-stability):
  docs/superpowers/specs/2026-12-11-wave2-security-perf-scripts-design.md   # Status -> Approved
  docs/superpowers/plans/2026-12-11-wave2-security-perf-scripts.md          # This plan
  py_modules/backend/src/admin_api.py             # importToken helpers, security_headers_middleware, pre-auth Sec-Fetch-Site/CT, header-only auth, sub name cap
  py_modules/backend/src/import_server.py         # dynamic importToken + RateLimiter + pre-auth guards + JSON-only + rotation + #token= adminUrl + client_max_size
  py_modules/backend/src/profile_store.py         # MAX_PROFILES = 500, MAX_SUBSCRIPTION_NAME_LEN = 128
  py_modules/backend/src/cert_utils.py            # clean_subprocess_env, atomic 0o600 key, SAN, -checkend auto-renewal
  py_modules/backend/src/core_process.py          # NEW: 0o700 dir, 0o600 temp config writer, purge_stale_configs, chunked PIPE drainers
  py_modules/backend/src/xray_manager.py          # adopt core_process helpers, drain tasks, failed-start cleanup
  py_modules/backend/src/singbox_manager.py       # adopt core_process helpers, drain tasks, failed-start cleanup
  py_modules/backend/src/net_env.py               # shared read_capped(stream, max_bytes)
  py_modules/backend/src/importer.py              # hardened _fetch_via_curl (stdin --config -, --proto, read_capped, reap), _filter_compatible_nodes, MAX_PROFILES
  py_modules/backend/src/update_checker.py        # read_capped(resp.content, _MAX_BODY_BYTES)
  py_modules/backend/src/exporter.py              # _format_uri_host for IPv6 (VMess bare)
  py_modules/backend/src/singbox_import.py        # _format_uri_host for IPv6 (VMess bare)
  py_modules/backend/src/config_parser.py         # legacy ss:// bracket stripping, validate_share_link base64 core_rejection_reason check
  py_modules/backend/src/supervisor.py            # log restart exception type
  py_modules/backend/src/connection_manager.py    # reset live connected/connecting on startup load
  py_modules/backend/src/kill_switch.py           # public async is_chain_hooked()
  main.py                                         # lazy locks, _connect_locked/_disconnect_locked, cancellable binary ensure, Phase-1/2 _unload/_uninstall, boot reconciliation, pure get_connection_status, shared limiter, rotate_import_token, remove dead code & settings_* RPCs
  defaults/static/import.html                     # remove inline script & form action/method; add hidden #token-section fallback
  defaults/static/import.js                       # NEW: #token= hash extract/strip, manual token form, JSON+X-Import-Token POST, safe adminUrl validation
  defaults/static/import.css                      # styles for #token-section / #token-form
  defaults/static/admin.js                        # #token= first + ?token= fallback, clear state.lastExport in hideExport()
  src/services/api.ts                             # token? & allowLan? on ImportServerUrlResponse
  src/components/QRImportBlock.tsx                # #token= QR URL + visible import token
  src/components/AdminPanelBlock.tsx              # ?token= -> #token=
  src/utils/i18n.ts                               # qr.token (en + ru)
  eslint.config.mjs                               # add navigator, URL, localStorage to defaults/static/**/*.js globals
  tests/test_admin_api.py, tests/test_import_server.py, tests/test_profile_store.py,
  tests/test_cert_utils.py (NEW), tests/test_core_process.py (NEW), tests/test_singbox_manager.py,
  tests/test_importer.py, tests/test_update_checker.py, tests/test_exporter.py,
  tests/test_singbox_import.py, tests/test_config_parser.py, tests/test_supervisor.py,
  tests/test_plugin_lifecycle.py (NEW), tests/frontend/admin-panel-boot.test.ts,
  tests/frontend/import-page-boot.test.ts (NEW), CHANGELOG.md

Part 2 — PR 2.2 (perf/wave2-battery-polling-ui-fixes, branched from post-PR-2.1 master):
  py_modules/backend/src/tun_manager.py           # CAP_NET_ADMIN /proc/self/status check, 1h TTL cache, _run_ip timeout/reap, /sys/class/net poll, safe "File exists" check, unconditional remove_system_route
  py_modules/backend/src/stats.py                 # lazy lock, 1.5s TTL cache, TimeoutError/CancelledError reap
  py_modules/backend/src/profile_store.py         # batched set_latencies()
  py_modules/backend/src/net_env.py               # @lru_cache(maxsize=1) on client_ssl_context
  py_modules/backend/src/update_checker.py        # parallel asyncio.gather for plugin + cores
  main.py                                         # non-blocking _main() _xray_ensure_task, cached get_tun_mode_status, batched set_latencies, asyncio.to_thread for ensure_cert_key & _get_lan_ip
  src/components/StatusDisplay.tsx                # useQuickAccessVisible gate, sequential setTimeout, derived speeds, 0s uptime fix
  src/hooks/usePluginPanelState.ts, src/types/ui.ts, src/index.tsx,
  src/components/layouts/ConfiguredLayout.tsx, src/components/AdminPanelBlock.tsx,
  src/components/QRImportBlock.tsx, src/components/ConnectionToggle.tsx,
  src/components/ServerPicker.tsx, src/services/api.ts, src/utils/i18n.ts
  defaults/static/admin.js, defaults/static/admin.css, eslint.config.mjs
  tests/test_tun_manager.py, tests/test_stats.py, tests/test_profile_store.py,
  tests/test_net_env.py, tests/test_update_checker.py, tests/frontend/admin-panel-boot.test.ts, CHANGELOG.md

Part 3 — PR 2.3 (chore/wave2-scripts-and-bundle, branched from post-PR-2.2 master):
  defaults/recover.sh                             # sing-box pkill, persistent runtime config cleanup, XDG/DBUS env, kwriteconfig6/5 + KIO reparse
  scripts/install-xray-decky.sh                   # global tmpdir/cleanup trap, SUDO_USER home, curl retries, stage/backup inside $tmpdir, SteamOS missing-tool guidance
  scripts/Install-Xray-Decky.desktop              # temp-file download (TTY intact for sudo) + Enter pause
  scripts/setup-decky-restart.sh                  # validate PLUGIN_DIR, mktemp + chmod 0440 + visudo -c + atomic install
  scripts/README.md                               # replace pacman advice
  rollup.config.js                                # disable sourcemap post-deckyPlugin when !ROLLUP_WATCH
  scripts/stage-plugin.sh                         # strip dist/*.map
  src/components/ui/icons.tsx                     # NEW: 8 local 24x24 SVG icons
  src/index.tsx, src/components/layouts/ConfiguredLayout.tsx, src/components/ConfigImport.tsx,
  src/components/KillSwitchToggle.tsx, src/components/ResetConfigurationButton.tsx,
  src/components/TUNModeToggle.tsx, package.json, pnpm-lock.yaml (pnpm 9), CHANGELOG.md
```

---

## Part 1 — PR 2.1: `fix/wave2-backend-security-stability`

### Task 1: Branch Setup and Approved Spec & Plan Commit

**Files:**
- Modify: `docs/superpowers/specs/2026-12-11-wave2-security-perf-scripts-design.md:4`
- Create: `docs/superpowers/plans/2026-12-11-wave2-security-perf-scripts.md`

**Interfaces:**
- Consumes: Clean `master` synced with `origin/master` and user-approved Wave 2 design spec.
- Produces: Feature branch `fix/wave2-backend-security-stability` with approved spec and plan committed as commit 1.

- [ ] **Step 1: Verify clean `master` and create `fix/wave2-backend-security-stability`**

Run: `git fetch origin && git checkout -b fix/wave2-backend-security-stability`
Expected: New branch created from `origin/master`.

- [ ] **Step 2: Mark spec `Approved`, save this plan, self-review against spec, and commit**

```bash
git add docs/superpowers/specs/2026-12-11-wave2-security-perf-scripts-design.md docs/superpowers/plans/2026-12-11-wave2-security-perf-scripts.md
git commit -m "docs(superpowers): add Wave 2 security, perf, and scripts spec and plan"
```

Expected: Clean commit touching only `docs/superpowers/`.

---

### Task 2: Rotating `importToken`, Security Headers, Pre-Auth Guards, Shared `RateLimiter` & Input Caps

**Files:**
- Modify: `py_modules/backend/src/admin_api.py`
- Modify: `py_modules/backend/src/import_server.py`
- Modify: `py_modules/backend/src/profile_store.py`
- Test: `tests/test_admin_api.py`
- Test: `tests/test_import_server.py`
- Test: `tests/test_profile_store.py`

**Interfaces:**
- Consumes: Existing `RateLimiter`, `ProfileStore`, `import_link`.
- Produces:
  - `admin_api.py`: `ensure_import_token(settings) -> str`, `rotate_import_token(settings) -> str`, `security_headers_middleware` (`@web.middleware`), `check_pre_auth_request(request: web.Request, *, require_json: bool = False, allow_empty_body: bool = False) -> Optional[web.Response]`, `MAX_SUBSCRIPTION_NAME_LEN = 128` (imported from `profile_store`).
  - `import_server.py`: `create_import_app(settings, static_dir: Path, on_vless_saved: Optional[Callable[[], Awaitable[None]]] = None, get_import_token: Optional[Callable[[], str]] = None, rate_limiter: Optional[RateLimiter] = None) -> web.Application` with `client_max_size=2 * 1024 * 1024`.
  - `profile_store.py`: `MAX_PROFILES = 500`, `MAX_SUBSCRIPTION_NAME_LEN = 128`; `ProfileStore.add()` raises `ValueError` at cap; `ProfileStore.rename_subscription()` clamps to `MAX_SUBSCRIPTION_NAME_LEN`.

- [ ] **Step 1: Write failing tests in `tests/test_import_server.py`, `tests/test_admin_api.py`, and `tests/test_profile_store.py`**

Add/update tests covering:
- `test_import_server.py`:
  - `test_first_import_returns_admin_url_fragment_and_rotates_token`: POST JSON with live `X-Import-Token` returns `200`, `adminUrl == f"/admin#token={ensure_admin_token(settings)}"`, and `ensure_import_token(settings)` changed from `old_token`; replaying `old_token` gets `401`.
  - `test_second_import_with_rotated_token_omits_admin_url`: uses rotated token after first import → `200`, `"adminUrl" not in data`.
  - `test_import_rejects_missing_wrong_and_admin_tokens`: missing/wrong/`adminToken` return `401`; `importToken` rejected on `/api/v1/status` (`401`).
  - `test_import_pre_auth_csrf_and_content_type_do_not_burn_rate_limit`: 5 requests with `Sec-Fetch-Site: cross-site` (`403`) + 5 form-encoded (`415`) on a `RateLimiter(max_failures=2)` leave the client unblocked so the next valid token succeeds (`200`).
  - `test_import_rate_limits_shared_with_admin`: repeated bad tokens on `/import` trigger `429` with `Retry-After` on both `/import` and `/api/v1/status` when sharing a `RateLimiter`.
  - `test_import_non_dict_json_returns_400_and_oversized_returns_413`: JSON `[1, 2]` → `400`; > 2 MiB body → `413` with security headers still attached.
  - `test_import_security_headers_and_no_store`: `/import` and `/import/static/import.css` carry `Content-Security-Policy` (with `frame-ancestors 'none'` and `manifest-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`; `/import` carries `Cache-Control: no-store`, static CSS does not.
- `test_admin_api.py`:
  - Update `test_status_accepts_query_token_and_reports_prefs` → `test_status_rejects_query_token_and_reports_prefs_via_header` (`?token=` → `401`; `X-Admin-Token` → `200`).
  - Update `test_connection_toggle_calls_handler` malformed JSON test to send `Content-Type: application/json` (`400`); add `test_non_json_post_returns_415_without_burning_rate_limit` and `test_cross_site_returns_403_without_burning_rate_limit`.
  - `test_bodyless_posts_allow_empty_content_type_and_reject_form`: `/api/v1/killswitch/deactivate`, `/api/v1/profiles/ping`, `/api/v1/subscription/refresh` succeed with no `Content-Type` and reject `application/x-www-form-urlencoded` with `415`.
  - `test_subscription_rename_rejects_over_128_chars`: 129-char name → `400`, 128-char name → `200`.
  - `test_admin_security_headers_and_cache_control`: verifies CSP, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store` on `/admin` and `/api/v1/status` (including 401/404 responses).
  - `test_ensure_and_rotate_import_token_distinct_from_admin_and_malformed_safe`: distinct from `adminToken`, rotates cleanly, tolerates non-dict `adminPanel` setting.
- `test_profile_store.py`:
  - `test_add_raises_at_max_profiles`: adding `MAX_PROFILES + 1` raises `ValueError`.
  - `test_rename_subscription_clamps_to_max_len`: 200-char name clamped to `MAX_SUBSCRIPTION_NAME_LEN` (128).

- [ ] **Step 2: Run targeted pytest to verify tests fail**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_import_server.py tests/test_admin_api.py tests/test_profile_store.py -v`
Expected: FAIL (missing `ensure_import_token`, `rotate_import_token`, `MAX_PROFILES`, old query-token/form-encoded behavior).

- [ ] **Step 3: Implement changes in `profile_store.py`, `admin_api.py`, and `import_server.py`**

- In `profile_store.py`: define `MAX_PROFILES = 500`, `MAX_SUBSCRIPTION_NAME_LEN = 128`; enforce limit in `add()`; clamp in `rename_subscription()` (and in `set_subscription()` if `name` provided).
- In `admin_api.py`:
  - Harden `ensure_admin_token(settings)` for non-dict `adminPanel` and distinctness from `importToken`; add `ensure_import_token(settings) -> str` and `rotate_import_token(settings) -> str`.
  - Add `SECURITY_CSP` constant and `@web.middleware async def security_headers_middleware(request, handler)` applying headers on normal responses and `except web.HTTPException as ex:` before re-raising, plus `Cache-Control: no-store` when `request.path.startswith("/api/v1/") or request.path.rstrip("/") in ("/import", "/admin")`.
  - Add `check_pre_auth_request(request, *, require_json=False, allow_empty_body=False) -> Optional[web.Response]` checking `Sec-Fetch-Site` (`403` when present and `.strip().lower() not in ("same-origin", "none")`) then `Content-Type` (`415` when `require_json` and `request.content_type.lower() != "application/json"`, or when `allow_empty_body` and either an explicit non-JSON `Content-Type` header is sent or an untyped non-empty body is sent).
  - In `register_admin_routes()`: attach `security_headers_middleware` if not already in `app.middlewares`; update `_guard(request, *, require_json=False, allow_empty_body=False)` to run `check_pre_auth_request` before rate-limiter/token check and read `request.headers.get("X-Admin-Token", "")` only (dropping `?token=`); enforce `len(name.strip()) > MAX_SUBSCRIPTION_NAME_LEN` → `400` in `api_subscription_rename`.
- In `import_server.py`:
  - Update `create_import_app(settings, static_dir, on_vless_saved=None, get_import_token=None, rate_limiter=None)` with `web.Application(client_max_size=2 * 1024 * 1024, middlewares=[security_headers_middleware])`.
  - In `post_import`: run `check_pre_auth_request(request, require_json=True)` → rate-limiter `is_blocked` (`429` + `Retry-After`) → `secrets.compare_digest(presented, token_getter())` (`401` + `record_failure`, or `record_success`) → parse JSON requiring `isinstance(body, dict)` (`400`) → `import_link(store, link)` → on success `rotate_import_token(settings)`, `await on_vless_saved()`, and if `first_import` set `payload["adminUrl"] = f"/admin#token={ensure_admin_token(settings)}"`.

- [ ] **Step 4: Run full backend test suite and ruff**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`
Expected: All tests pass, 0 ruff errors.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/admin_api.py py_modules/backend/src/import_server.py py_modules/backend/src/profile_store.py tests/test_admin_api.py tests/test_import_server.py tests/test_profile_store.py
git commit -m "fix(security): authenticate POST /import with rotating token, CSP headers, and pre-auth CSRF guards"
```

---

### Task 3: External `import.js`, Manual Token Fallback, `#token=` Fragment Migration & QAM Components

**Files:**
- Create: `defaults/static/import.js`
- Modify: `defaults/static/import.html`
- Modify: `defaults/static/import.css`
- Modify: `defaults/static/admin.js`
- Modify: `src/services/api.ts`
- Modify: `src/components/QRImportBlock.tsx`
- Modify: `src/components/AdminPanelBlock.tsx`
- Modify: `src/utils/i18n.ts`
- Modify: `eslint.config.mjs`
- Modify: `tests/frontend/admin-panel-boot.test.ts`
- Create: `tests/frontend/import-page-boot.test.ts`

**Interfaces:**
- Consumes: `POST /import` JSON + `X-Import-Token` contract from Task 2; `get_import_server_url()` returning `{ baseUrl, path, token, allowLan }` (wired in Task 7).
- Produces: CSP-clean `import.html` + `import.js` with `#token=` hash extraction and `#token-section` manual fallback; `#token=` fragment auth in `admin.js` (with temporary `?token=` fallback) + cleared `state.lastExport` on `hideExport()`; `#token=` QR URLs in `QRImportBlock.tsx` (with visible `qr.token`) and `AdminPanelBlock.tsx`.

- [ ] **Step 1: Write failing Vitest tests in `tests/frontend/import-page-boot.test.ts` and `tests/frontend/admin-panel-boot.test.ts`**

- `tests/frontend/import-page-boot.test.ts`:
  - Verifies `import.html` has no inline `<script>` body, references `<script src="/import/static/import.js">`, has no `action="/import"` / `method="post"` on `#import-form`, and `import.js` uses no `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`.
  - Boot with `#token=imp-123`: stores token in `sessionStorage` (`xray-decky-import-token`), strips `#token` via `replaceState` (`location.hash === ''`), hides `#token-section`, shows `#import-form`.
  - Boot without token (hand-typed `/import`): shows `#token-section`, hides `#import-form`; submitting non-empty token in `#token-form` saves it, hides `#token-section`, shows `#import-form`.
  - Submitting a link sends `POST /import` with `Content-Type: application/json`, `X-Import-Token: imp-123`, JSON body `{"link": "..."}`; on `200` clears stored token and redirects only when `data.adminUrl` is same-origin `/admin`; rejects `https://evil.com/admin`, `//evil.com/admin`, `javascript:alert(1)`, and `/\evil.com`.
  - On `401`: clears stored token, reveals `#token-section`, shows re-scan/re-enter error. On `429`: shows server rate-limit error. On non-JSON `413`/`500`: shows HTTP error instead of `"Network error"`.
  - Tolerates `sessionStorage` throwing `SecurityError` (falls back to in-memory `currentToken`).
- `tests/frontend/admin-panel-boot.test.ts`:
  - Add tests for `#token=s3cret-hash` extraction, hash stripping, preserving unrelated hash/query params (`?keep=1#token=abc`), and `hideExport()` clearing exported credentials so clicking copy after hiding does not copy stale links (and `exportText.value === ''`).

- [ ] **Step 2: Run Vitest to verify new tests fail**

Run: `npx --yes pnpm@9 test`
Expected: FAIL (`import.js` does not exist, `#token=` not parsed in `admin.js`, `state.lastExport` not cleared).

- [ ] **Step 3: Implement static & React updates**

- Create `defaults/static/import.js` (IIFE, `var`, ESLint `sourceType: 'script'` clean, zero dangerous DOM sinks, `URL` origin+pathname validation on `adminUrl`, defensive `res.json().catch(() => ({}))`, `try/catch` around `sessionStorage`).
- Update `defaults/static/import.html` (remove inline `<script>` and `action`/`method` attributes; add accessible `<section id="token-section" hidden>` with `<form id="token-form">`, `<label for="token-input">`, `<input id="token-input" type="password" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" required>`, `<button type="submit">Continue</button>`, and `<script src="/import/static/import.js"></script>`).
- Style `#token-section` / `#token-form` cleanly in `defaults/static/import.css` with visible `:focus-visible` outlines.
- Update `defaults/static/admin.js`:
  - `loadToken()`: inspect `window.location.hash` (`#token=`) first, then `window.location.search` (`?token=`); save in `sessionStorage` inside `try/catch`; strip `token` from both search & hash while keeping all other query/hash params via `replaceState`.
  - `hideExport()`: set `state.lastExport = null` alongside `els.exportText.value = ''`.
- Update `src/services/api.ts`: add `token?: string; allowLan?: boolean;` to `ImportServerUrlResponse`.
- Update `src/utils/i18n.ts`: add `'qr.token': 'Import token'` (`en`) and `'qr.token': 'Токен импорта'` (`ru`).
- Update `src/components/QRImportBlock.tsx`: encode `#token=<token>` into QR URL, show clean base URL (`baseUrl + path`) plus clearly labeled `t('qr.token')` when `urlInfo.token` is present.
- Update `src/components/AdminPanelBlock.tsx`: change `'?token='` → `'#token='`.
- Update `eslint.config.mjs`: add `navigator`, `URL`, `localStorage` to `defaults/static/**/*.js` globals.

- [ ] **Step 4: Run Vitest, ESLint, Prettier, and TypeScript checks**

Run: `npx --yes pnpm@9 test && npx --yes pnpm@9 run lint && npx --yes pnpm@9 run lint:ts`
Expected: All Vitest tests pass, 0 lint/format/TS errors.

- [ ] **Step 5: Commit**

```bash
git add defaults/static/import.html defaults/static/import.js defaults/static/import.css defaults/static/admin.js src/services/api.ts src/components/QRImportBlock.tsx src/components/AdminPanelBlock.tsx src/utils/i18n.ts eslint.config.mjs tests/frontend/admin-panel-boot.test.ts tests/frontend/import-page-boot.test.ts
git commit -m "fix(security): extract import.js for CSP, add manual token fallback, and migrate to #token= fragments"
```

---

### Task 4: TLS Certificate Hardening (`cert_utils.py`)

**Files:**
- Modify: `py_modules/backend/src/cert_utils.py`
- Create: `tests/test_cert_utils.py`

**Interfaces:**
- Consumes: `net_env.clean_subprocess_env`.
- Produces: Hardened `ensure_cert_key(runtime_dir: Path) -> tuple[Path, Path]` with `_RENEW_WINDOW_SECONDS = 30 * 86400`, atomic `0o600` key generation, SAN (`DNS:localhost,IP:127.0.0.1`), and expiry auto-renewal.

- [ ] **Step 1: Write failing tests in `tests/test_cert_utils.py`**

Tests:
- `test_generates_cert_with_0600_key_and_san`: calls real `ensure_cert_key(tmp_path)`, checks `stat(key).st_mode & 0o777 == 0o600`, `stat(cert).st_mode & 0o777 == 0o644`, and `openssl x509 -noout -ext subjectAltName` includes `DNS:localhost` and `IP Address:127.0.0.1`.
- `test_reuses_valid_cert_and_repairs_loose_key_permissions`: generates cert, `chmod(key, 0o644)`, calls `ensure_cert_key` again → same cert content/serial reused, key mode repaired to `0o600`.
- `test_renews_expiring_or_corrupt_cert`: mocks/writes expired or corrupt `cert.pem` → `ensure_cert_key` regenerates a fresh valid cert with `0o600` key and leaves no temp files behind.
- `test_uses_clean_subprocess_env`: patches `os.environ` with `LD_LIBRARY_PATH`, `SSL_CERT_FILE`, `OPENSSL_CONF` and spies on `subprocess.run` → confirms none of `SANDBOX_ENV_VARS` are passed to `openssl`.

- [ ] **Step 2: Run pytest to verify failure**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_cert_utils.py -v`
Expected: FAIL (missing SAN, loose key permissions, no expiry check, `SSL_CERT_FILE` leaked in env).

- [ ] **Step 3: Implement hardened `ensure_cert_key()` in `py_modules/backend/src/cert_utils.py`**

- Use `clean_subprocess_env()` from `.net_env`.
- If `cert.pem` and `key.pem` exist: `os.chmod(key_path, 0o600)` and run `[_openssl_binary(), "x509", "-checkend", str(_RENEW_WINDOW_SECONDS), "-noout", "-in", str(cert_path)]` (`timeout=10`, `env=clean_subprocess_env()`); return `(cert_path, key_path)` if `returncode == 0`.
- Generate into sibling temp files created in `runtime_dir`, pre-creating `tmp_key` with `os.open(tmp_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` (closed immediately) and passing `-addext "subjectAltName=DNS:localhost,IP:127.0.0.1"`; enforce `0o600`/`0o644`, atomically `os.replace(tmp_key, key_path)` and `os.replace(tmp_cert, cert_path)`, cleaning temp files on any error.

- [ ] **Step 4: Run pytest and ruff**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_cert_utils.py -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`
Expected: PASS, 0 ruff errors.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/cert_utils.py tests/test_cert_utils.py
git commit -m "fix(security): harden TLS cert generation with atomic 0600 keys, SAN, and expiry auto-renewal"
```

---

### Task 5: Core Process Security & Pipe-Deadlock Prevention (`core_process.py`, `xray_manager.py`, `singbox_manager.py`)

**Files:**
- Create: `py_modules/backend/src/core_process.py`
- Modify: `py_modules/backend/src/xray_manager.py`
- Modify: `py_modules/backend/src/singbox_manager.py`
- Create: `tests/test_core_process.py`
- Modify: `tests/test_singbox_manager.py`

**Interfaces:**
- Consumes: `DECKY_PLUGIN_RUNTIME_DIR` env var (optional).
- Produces:
  - `core_process.py`: `resolve_config_dir() -> Path`, `write_private_config(core: str, data: Dict[str, Any]) -> str`, `remove_config_file(path: Optional[str]) -> None`, `purge_stale_configs() -> int`, `PipeDrainer` (chunked `stream.read(4096)` into `deque(maxlen=50)` clamping lines to 512 chars, `await finish(timeout=1.0)`, `await cancel()`, `text() -> str`).
  - `XrayManager` and `SingBoxManager`: `generate_config()` writes `0o600` file in `0o700` dir (cleaning unrunning stale `self.config_file`), `start()` starts stdout/stderr `PipeDrainer`s, uses `asyncio.wait_for(process.wait(), timeout=0.5)`, cleans config+drainers+refs on every failure branch; `stop()` cancels/awaits drainers and removes config.

- [ ] **Step 1: Write failing tests in `tests/test_core_process.py` and `tests/test_singbox_manager.py`**

Tests:
- `test_config_written_0600_in_0700_runtime_dir`: with `DECKY_PLUGIN_RUNTIME_DIR` set, `generate_config` creates `<runtime>/configs` with `0o700` and file with `0o600` for both `XrayManager` and `SingBoxManager`.
- `test_fallback_dir_rejects_symlink_or_wrong_owner`: fallback `tempdir/xray-decky-<euid>` verifies non-symlink and euid ownership.
- `test_purge_stale_configs_cleans_runtime_fallback_and_legacy_tmp`: removes `*-config-*.json` in `DECKY_PLUGIN_RUNTIME_DIR/configs`, fallback dir, and legacy `/tmp/{xray,singbox}-config-*.json` without touching unrelated files.
- `test_failed_start_unlinks_config_and_clears_state`: immediate exit, `BINARY_NOT_FOUND`, and `BINARY_NOT_EXECUTABLE` all unlink the generated config file and reset `process`/`process_id`/`config_file` to `None`.
- `test_pipe_drainer_prevents_256kb_deadlock_and_cleans_tasks`: spawns fake core script writing > 256 KiB continuously to both stdout and stderr (including a > 64 KiB single line without newline to verify no `LimitOverrunError`) then sleeping; verifies core remains alive (`is_running() is True`) and `stop()` cancels all drain tasks cleanly and removes the config file.

- [ ] **Step 2: Run pytest to verify failure**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_core_process.py tests/test_singbox_manager.py -v`
Expected: FAIL (`core_process` not defined, 256 KiB pipe writer blocks or config permissions are `0o644` in `/tmp`).

- [ ] **Step 3: Implement `core_process.py` and wire into `xray_manager.py` and `singbox_manager.py`**

- Implement `core_process.py` cleanly:
  - `resolve_config_dir()`: `DECKY_PLUGIN_RUNTIME_DIR/configs` if set, else `Path(tempfile.gettempdir()) / f"xray-decky-{os.geteuid()}"` verifying `not path.is_symlink()` and `st.st_uid == os.geteuid()`; `mkdir(mode=0o700, parents=True, exist_ok=True)` and `os.chmod(path, 0o700)`.
  - `write_private_config(core, data)`: `NamedTemporaryFile(mode="w", encoding="utf-8", prefix=f"{core}-config-", suffix=".json", dir=str(config_dir), delete=False)` + `os.chmod(path, 0o600)` + `json.dump`; unlink on write exception.
  - `purge_stale_configs()`: globs `*-config-*.json` in runtime `configs/`, fallback dir (when owned and not symlink), and legacy `xray-config-*.json` / `singbox-config-*.json` in `tempfile.gettempdir()`.
  - `PipeDrainer`: starts `asyncio.create_task` reading `stream.read(4096)`, splits into lines (clamping stored entries to 512 chars in `deque(maxlen=50)`), handles partial trailing line on EOF; provides `finish(timeout=1.0)`, `cancel()`, `text()`.
- Update `XrayManager` and `SingBoxManager`:
  - Track `_stdout_drainer` / `_stderr_drainer`.
  - In `generate_config()`: if `self.config_file` exists and `not self.is_running()`, unlink stale file first; write via `write_private_config()`.
  - In `start(config_file)`: unlink `config_file` on `BINARY_NOT_FOUND`, `BINARY_NOT_EXECUTABLE`, immediate crash (`PROCESS_START_FAILED`), and `except Exception`; attach `PipeDrainer`s immediately after `create_subprocess_exec`; wait via `try: await asyncio.wait_for(self.process.wait(), timeout=0.5) except asyncio.TimeoutError: pass`; on crash await drainers (1 s timeout) for error message, clean up and reset state.
  - In `stop()`: terminate/kill + wait, cancel/await drainers, remove `config_file`, clear refs.

- [ ] **Step 4: Run full pytest suite and ruff**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`
Expected: All tests pass, 0 ruff errors.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/core_process.py py_modules/backend/src/xray_manager.py py_modules/backend/src/singbox_manager.py tests/test_core_process.py tests/test_singbox_manager.py
git commit -m "fix(security): store core configs 0600 in private dir, purge on boot, and drain core pipes"
```

---

### Task 6: Importer, Update Checker, Exporter & Parser Hardening

**Files:**
- Modify: `py_modules/backend/src/net_env.py`
- Modify: `py_modules/backend/src/importer.py`
- Modify: `py_modules/backend/src/update_checker.py`
- Modify: `py_modules/backend/src/exporter.py`
- Modify: `py_modules/backend/src/singbox_import.py`
- Modify: `py_modules/backend/src/config_parser.py`
- Test: `tests/test_importer.py`, `tests/test_update_checker.py`, `tests/test_exporter.py`, `tests/test_singbox_import.py`, `tests/test_config_parser.py`

**Interfaces:**
- Consumes: `ProfileStore.MAX_PROFILES` from Task 2, `config_parser.core_rejection_reason`.
- Produces:
  - `net_env.py`: `async def read_capped(stream: Any, max_bytes: int) -> bytes` (aliased as `_read_capped` in `importer.py`).
  - `importer.py`: `_MAX_HEADER_BYTES = 64 * 1024`; hardened `_fetch_via_curl()` using `--proto =http,https`, `--proto-redir =http,https`, `--max-redirs 5`, `--config -` stdin URL quoting, incremental `read_capped` + `proc.kill(); await proc.wait()` on timeout/oversize; `_filter_compatible_nodes(nodes)` applied to subscription URL, sing-box JSON, and pasted base64 imports (`skippedCount` returned when > 0, failure with `first_reason` when all rejected); `MAX_PROFILES` enforcement on single and bulk imports.
  - `exporter.py` & `singbox_import.py`: `_format_uri_host(host: str) -> str` for IPv6 brackets (keeping VMess `"add"` unbracketed).
  - `config_parser.py`: legacy `ss://` bracket stripping + `validate_share_link` base64 `core_rejection_reason()` validation.

- [ ] **Step 1: Write failing tests across `test_importer.py`, `test_update_checker.py`, `test_exporter.py`, `test_singbox_import.py`, `test_config_parser.py`**

- `test_importer.py`:
  - Update `_captured_curl_call` stub `_Proc` to expose `stdin`, `stdout` (`_ChunkedStream`), `wait`, `kill`, and also return stdin bytes captured.
  - Tests for: URL absent from `argv` and passed via `stdin` as `url = "..."\n` with `"` and `\` escaped; `--proto =http,https`, `--proto-redir =http,https`, `--max-redirs 5` present in `argv`; URL with `\r`, `\n`, or `\x00` rejected without spawning `curl`; chunked oversized stdout aborts early and calls `kill()` + `wait()`; timeout calls `kill()` + `wait()`.
  - Mixed-subscription tests (URL, pasted base64, sing-box JSON): 1 rejected node + 1 valid node imports the valid node with `skippedCount == 1`; all-rejected nodes fail with `success is False` and exact `core_rejection_reason` error.
  - `MAX_PROFILES` tests: single import at 500 returns `{"success": False, "error": ...}`; bulk subscription with 499 manual profiles truncates incoming subscription to 1 (total 500); bulk subscription with 500 manual profiles fails cleanly.
- `test_update_checker.py`:
  - `test_fetch_latest_tag_reads_multi_chunk_response`: chunked `resp.content` stream (`[b'{"tag_', b'name": "v2.0.0"}']`) succeeds instead of failing on partial read; oversized chunked response returns `None`.
- `test_exporter.py`:
  - IPv6 round-trip tests (`2001:db8::1`) across all 7 protocols (`vless`, `vmess`, `trojan`, `shadowsocks`, `socks`, `hysteria2`, `tuic`), verifying bracketed `[2001:db8::1]` in URL-authority schemes and bare `2001:db8::1` in VMess JSON `"add"`.
- `test_singbox_import.py`:
  - IPv6 `server: "2001:db8::1"` outbound tests across vless, trojan, shadowsocks, vmess, hysteria2, tuic.
- `test_config_parser.py`:
  - Legacy `ss://base64(aes-256-gcm:pw@[2001:db8::1]:8388)` parses `address == "2001:db8::1"`.
  - `validate_share_link` on base64 subscription with only rejected nodes returns `(False, reason)`; mixed base64 returns `(True, None)`.

- [ ] **Step 2: Run targeted pytest to verify failures**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_importer.py tests/test_update_checker.py tests/test_exporter.py tests/test_singbox_import.py tests/test_config_parser.py -v`
Expected: FAIL on all new assertions.

- [ ] **Step 3: Implement fixes in `net_env.py`, `importer.py`, `update_checker.py`, `exporter.py`, `singbox_import.py`, `config_parser.py`**

- Move `read_capped` to `net_env.py`; alias `_read_capped = read_capped` in `importer.py`; use `read_capped(resp.content, _MAX_BODY_BYTES)` in `update_checker.py`.
- Harden `_fetch_via_curl` in `importer.py`: reject `any(c in url for c in ("\r", "\n", "\x00"))`; add `--proto =http,https --proto-redir =http,https --max-redirs 5 --config -`; remove `"--", url`; spawn with `stdin=asyncio.subprocess.PIPE`; write `f'url = "{escaped}"\n'.encode("utf-8")` where `\` → `\\` and `"` → `\"`, drain and close stdin; read `proc.stdout` via `read_capped(proc.stdout, _MAX_BODY_BYTES + _MAX_HEADER_BYTES)` inside `asyncio.wait_for(..., timeout + 5)`; on oversize, timeout, or any error while `proc.returncode is None`, kill + await `proc.wait()`.
- Implement `_filter_compatible_nodes(nodes)` and apply to all 3 bulk import paths in `importer.py`; enforce `MAX_PROFILES` in single (`try: store.add(...) except ValueError`) and bulk (`available = MAX_PROFILES - len(kept_manual)`) paths.
- Add `_format_uri_host(host: str) -> str` in `exporter.py` and `singbox_import.py` (keeping VMess `"add": host.strip("[]")`); strip `[`/`]` on legacy `ss://` host in `config_parser.py`; update `validate_share_link` base64 branch.

- [ ] **Step 4: Run full backend pytest and ruff**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`
Expected: All tests pass, 0 ruff errors.

- [ ] **Step 5: Commit**

```bash
git add py_modules/backend/src/net_env.py py_modules/backend/src/importer.py py_modules/backend/src/update_checker.py py_modules/backend/src/exporter.py py_modules/backend/src/singbox_import.py py_modules/backend/src/config_parser.py tests/test_importer.py tests/test_update_checker.py tests/test_exporter.py tests/test_singbox_import.py tests/test_config_parser.py
git commit -m "fix(security): harden curl subscription fetch, chunked reads, IPv6 export, and bulk import filtering"
```

---

### Task 7: Connection Concurrency, Deadlock-Free Locking & Lifecycle Reliability (`main.py`, `supervisor.py`, `connection_manager.py`, `kill_switch.py`)

**Files:**
- Modify: `main.py`
- Modify: `py_modules/backend/src/supervisor.py`
- Modify: `py_modules/backend/src/connection_manager.py`
- Modify: `py_modules/backend/src/kill_switch.py`
- Modify: `tests/test_supervisor.py`
- Modify: `tests/test_kill_switch.py`
- Create: `tests/test_plugin_lifecycle.py`

**Interfaces:**
- Consumes: `admin_api.RateLimiter`, `admin_api.ensure_import_token`, `admin_api.rotate_import_token`, `core_process.purge_stale_configs`.
- Produces:
  - `KillSwitch.is_chain_hooked() -> bool`
  - `load_connection_state_from_settings(settings)` resetting `"connected"`/`"connecting"` to `DISCONNECTED` and persisting it.
  - `Plugin`: lazy `_get_connection_lock()`, `_get_binary_lock()`, `_get_lan_lock()`; `_connect_locked()`, `_disconnect_locked()`; fast-fail overlapping `toggle_connection(True)` + pre-lock cancellable `_pending_binary_task` + stale `CONNECTING` recovery; Phase-1/Phase-2 deadlock-free `_unload()` and `_uninstall()`; pure read-only `get_connection_status()`; boot reconciliation in `_main()`; supervisor `restart()` fail-closed on TUN route failure + `on_gave_up()` clearing system proxy/TUN + superseded-supervisor guard; `deactivate_kill_switch()` stopping `_supervisor` under lock; shared `RateLimiter` in `_start_import_server()`; `rotate_import_token()` in `reset_vless_config()`; `token` in `get_import_server_url()`; `skippedCount` forwarded by `import_vless_config()`; dead branch `main.py:1553-1576` and 4 `settings_*` RPCs removed.

- [ ] **Step 1: Write failing tests in `tests/test_plugin_lifecycle.py`, `tests/test_supervisor.py`, and `tests/test_kill_switch.py`**

Tests:
- `test_kill_switch.py`: `test_is_chain_hooked_exposes_hook_state` (True when hooked, False when not).
- `test_supervisor.py`: `test_restart_exception_logs_type_name` (captures stdout via `capsys`, verifies exception class name logged without credentials).
- `test_plugin_lifecycle.py` (loads `main.py` cleanly like `test_plugin_latency.py` with fake settings/mocks):
  1. `test_overlapping_toggle_connection_fails_fast_with_connection_active`: concurrent `toggle_connection(True)` while first connect is awaiting binary ensure or inside `_connection_lock` immediately returns `ErrorCode.CONNECTION_ACTIVE`.
  2. `test_disconnect_cancels_pending_binary_download_without_blocking`: starts `toggle_connection(True)` blocked on slow `_ensure_singbox_binary()`, calls `toggle_connection(False)` → cancels download task promptly and ends `DISCONNECTED`.
  3. `test_stale_connecting_inside_lock_recovers_cleanly`: sets `connection_state.status = ConnectionStatus.CONNECTING` with no running core → `toggle_connection(True)` proceeds and connects instead of wedging.
  4. `test_set_active_profile_reconnects_without_lock_reentry_deadlock`: while `CONNECTED`, `set_active_profile()` switches profile and reconnects cleanly under `_connection_lock`.
  5. `test_get_connection_status_is_pure_read_only`: with `status == CONNECTED` and `is_running() == False`, `get_connection_status()` does NOT call `kill_switch.activate()`, `tun_manager.remove_system_route()`, or `core.stop()`.
  6. `test_boot_reconciliation_resets_connected_connecting_and_unhooked_blocked`: `load_connection_state_from_settings` resets `"connected"`/`"connecting"` → `DISCONNECTED` and persists; `_main()` clears `"blocked"` when `is_chain_hooked() is False`, preserves `"blocked"` when `is_chain_hooked() is True` (crash/`SIGKILL` recovery), and calls `purge_stale_configs()`.
  7. `test_unload_and_uninstall_stop_both_cores_and_never_deadlock_during_download`: during an active download / in-flight `CONNECTING` or `ERROR` state, `_unload()` and `_uninstall()` complete Phase 1 (stop supervisor, cancel tasks, clean `_import_runner`) before taking `_connection_lock`, then stop both `xray_manager` and `singbox_manager`, clear system proxy/TUN, and deactivate kill switch.
  8. `test_supervisor_restart_fails_closed_on_tun_route_failure`: when `tun_manager.setup_system_route()` fails during `restart()`, `manager.stop()` is called, kill switch stays active (`deactivate` NOT called), and `restart()` returns `False`.
  9. `test_supervisor_on_gave_up_clears_system_proxy_and_tun`: verifies `clear_system_proxy()` and TUN cleanup run on `on_gave_up()`.
  10. `test_deactivate_kill_switch_stops_supervisor_under_lock`: verifies `deactivate_kill_switch()` stops `_supervisor` so it cannot silently reconnect after Unblock.
  11. `test_reset_vless_config_rotates_import_token_and_get_import_url_includes_token`: `get_import_server_url()` includes `token`; `reset_vless_config()` rotates it before emitting `vless_config_updated`.
  12. `test_removed_settings_rpcs_absent`: `Plugin` has no `settings_read`, `settings_commit`, `settings_getSetting`, `settings_setSetting` attributes.

- [ ] **Step 2: Run pytest to verify failure**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_plugin_lifecycle.py tests/test_supervisor.py tests/test_kill_switch.py -v`
Expected: FAIL on all new lifecycle/concurrency assertions.

- [ ] **Step 3: Implement changes in `kill_switch.py`, `connection_manager.py`, `supervisor.py`, and `main.py`**

- `kill_switch.py`: add `async def is_chain_hooked(self) -> bool: return await self._chain_still_hooked()`.
- `connection_manager.py`: in `load_connection_state_from_settings(settings)`, if `status_str in ("connected", "connecting")`, set `ConnectionStatus.DISCONNECTED` and persist `{"status": "disconnected"}` + `settings.commit()`.
- `supervisor.py`: in `_run()` `except Exception as e:`, print `f"Xray Decky Plugin: supervisor restart attempt {attempt} failed: {type(e).__name__}"`.
- `main.py`:
  - Add lazy `_get_connection_lock`, `_get_binary_lock`, `_get_lan_lock` (storing `(lock, loop)` or recreating if loop changed across test `asyncio.run()` calls — safe and zero shared state across tests!).
  - Guard `_ensure_xray_binary`, `redownload_xray_binary`, `_ensure_singbox_binary` with `async with self._get_binary_lock():`.
  - Wire `purge_stale_configs()` + boot `BLOCKED` reconciliation (`await kill_switch.is_chain_hooked()`) in `_main()`.
  - Share one `RateLimiter()` across `create_import_app` and `register_admin_routes` in `_start_import_server()`, and serialize `set_lan_access()` under `_get_lan_lock()`.
  - Implement `_connect_locked()` and `_disconnect_locked()` (deleting dead lines 1553–1576), fast-fail + pre-lock cancellable `_pending_binary_task` in `toggle_connection()`, stale `CONNECTING` recovery, lock coverage on `set_active_profile`, `remove_profile`, `reset_vless_config` (plus `rotate_import_token(settings)`), `handle_resume`, `deactivate_kill_switch` (stopping `_supervisor` first), `toggle_kill_switch`, `toggle_tun_mode`, and supervisor callbacks (`on_crash`, `restart`, `on_gave_up` with superseded-supervisor guard `if self._supervisor is not supervisor: return False`).
  - Implement strict two-phase `_unload()` and `_uninstall()`.
  - Make `get_connection_status()` pure read-only (`return get_connection_state().to_dict()`).
  - Return `"token": ensure_import_token(settings)` in `get_import_server_url()`.
  - Forward `"skippedCount"` in `import_vless_config()` when present and > 0.
  - Delete the 4 unused `settings_*` RPC methods.

- [ ] **Step 4: Run full backend pytest and ruff**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`
Expected: All tests pass, 0 ruff errors.

- [ ] **Step 5: Commit**

```bash
git add main.py py_modules/backend/src/supervisor.py py_modules/backend/src/connection_manager.py py_modules/backend/src/kill_switch.py tests/test_supervisor.py tests/test_kill_switch.py tests/test_plugin_lifecycle.py
git commit -m "fix(stability): serialize connection lifecycle with deadlock-free locks and boot reconciliation"
```

---

### Task 8: PR 2.1 `CHANGELOG.md`, Full Local Verification, PR Creation & CI Hand-off

**Files:**
- Modify: `CHANGELOG.md` (under `## [Unreleased]`, no internal wave labels)

**Interfaces:**
- Consumes: Completed Tasks 1–7 on `fix/wave2-backend-security-stability`.
- Produces: Verified PR 2.1 open against `master` with all GitHub Actions checks green, handed off to `@opus-rev-3`.

- [ ] **Step 1: Add concise user-facing PR 2.1 entries under `## [Unreleased]` in `CHANGELOG.md` and commit**

Ensure `package.json` `.version` is still `"2.3.2"` and no "Wave" text appears in `CHANGELOG.md`.

```bash
git add CHANGELOG.md
git commit -m "docs(changelog): document backend security and stability fixes"
```

- [ ] **Step 2: Run full local verification suite**

```bash
/tmp/xray-pyvenv/bin/pytest tests/ -v
/tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py
npx --yes pnpm@9 install --frozen-lockfile
npx --yes pnpm@9 run lint
npx --yes pnpm@9 run lint:ts
npx --yes pnpm@9 test
./scripts/package-local.sh
unzip -l xray-decky-v2.3.2.zip | grep 'static/import.js'
rm -f xray-decky-v2.3.2.zip
node scripts/seo-check.mjs --readme
jq -r '.version' package.json
```

Expected: All tests pass, 0 lint/TS/ruff errors, `static/import.js` present in packaged zip, zip deleted (clean `git status`), `seo-check --readme` passes, `package.json` version == `2.3.2`.

- [ ] **Step 3: Push, open PR 2.1, wait for ALL live GitHub Actions checks green, hand off to `@opus-rev-3`**

```bash
git push -u origin fix/wave2-backend-security-stability
gh pr create -R VadimOnix/xray-decky --base master --head fix/wave2-backend-security-stability \
  --title "fix(security): harden import/admin server, core configs, pipe drain, and connection locking" \
  --body "..."
```

Wait for `Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, and `CodeQL` to pass via `gh pr checks`, then post to `@opus-rev-3` with PR number/URL, `BASE_SHA`, `HEAD_SHA`, summary, test counts, and CI status. Wait for `@opus-rev-3` approval and coordinator merge instruction before starting Part 2.

---

## Part 2 — PR 2.2: `perf/wave2-battery-polling-ui-fixes`

*(Execute ONLY after PR 2.1 is merged to `master`; branch cleanly from updated `master`.)*

### Task 9: Zero-Subprocess TUN Privilege Checks & Safe Route Management (`tun_manager.py`, `main.py`)

**Files:**
- Modify: `py_modules/backend/src/tun_manager.py`
- Modify: `main.py`
- Modify: `tests/test_tun_manager.py`

**Interfaces:**
- Consumes: `_get_connection_lock()` on `Plugin` (from Task 7).
- Produces: `_PRIVILEGE_CACHE_TTL = 3600.0`, `_CAP_NET_ADMIN_BIT = 12`, `TUNManager.check_privileges(self, force: bool = False, monotonic=time.monotonic)`, `TUNManager._run_ip(self, *args: str, timeout: float = 5.0)`, safe `ip route add` `"File exists"` verification, unconditional `remove_system_route()`, and cached/persisted `get_tun_mode_status()`.

- [ ] **Step 1: Write failing tests in `tests/test_tun_manager.py`**

Update `_FakeProcess` (`communicate()`, `kill()`) and existing `setup_system_route` tests (`os.path.exists` for `/sys/class/net/xray0`), and add tests for:
- `CapEff` bit 12 on (`True`, method `"cap_net_admin"`) and off (`False`, never falling back to `ip link show` or `open("/dev/net/tun")`); missing `/dev/net/tun` → `False`; unreadable `/proc/self/status` → `os.geteuid() == 0` fallback (`"root"`).
- TTL caching (`< 3600 s` returns `"cached"` without re-reading; `force=True` bypasses cache).
- `setup_system_route()`: keeps `ip route add default dev xray0 metric 100` (never `replace`); `"File exists"` + non-empty `ip route show default dev xray0` → `success: True`; `"File exists"` + empty `ip route show default dev xray0` (docked Ethernet metric-100 collision) → `success: False`.
- `remove_system_route()` runs `ip route del default dev xray0` even when `_route_added` is `False`.

- [ ] **Step 2: Run pytest to verify failure**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_tun_manager.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement `tun_manager.py` and `main.py` TUN privilege caching**

- Replace `_test_tun_creation`/`_test_ip_command`/`_test_tun_device_access` with `/dev/net/tun` + `/proc/self/status` `CapEff` bit 12 + TTL cache.
- Add `_run_ip` with `wait_for(communicate(), timeout)` + `kill(); wait()` on timeout.
- Poll `os.path.exists(f"/sys/class/net/{dev}")` in `setup_system_route()`; keep `ip route add`, verify `"file exists"` via `ip route show default dev <dev>`; drop `if not self._route_added:` gate in `remove_system_route()`.
- In `main.py`: `check_tun_privileges()` and `toggle_tun_mode(True)` call `check_privileges(force=True)` and persist `privilegeCheckAt`; `get_tun_mode_status()` re-checks only when `tun_manager.last_check is None` or `privilegeCheckAt < time.time() - 3600`, persisting `hasPrivileges` and `privilegeCheckAt` once.

- [ ] **Step 4: Run full pytest and ruff, then commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`

```bash
git add py_modules/backend/src/tun_manager.py main.py tests/test_tun_manager.py
git commit -m "perf(tun): check CAP_NET_ADMIN without subprocesses, cache privileges, and handle existing routes safely"
```

---

### Task 10: `TrafficStats` Lock, 1.5 s TTL Cache & Timeout Reaping (`stats.py`)

**Files:**
- Modify: `py_modules/backend/src/stats.py`
- Modify: `tests/test_stats.py`

**Interfaces:**
- Consumes: `stats.py` existing `TrafficStats` API.
- Produces: `TrafficStats(cache_ttl: float = 1.5)` with lazy `_get_lock()`, TTL cache cleared in `reset()`, and subprocess `kill(); wait()` reaping on `TimeoutError`/`CancelledError`.

- [ ] **Step 1: Update & write failing tests in `tests/test_stats.py`**

Update `test_sample_clamps_counter_reset_and_reset_clears_baseline` (`clock["t"] += 2.0`), add `kill()`/`wait()` to `_FakeProcess`, and add tests for cache hit (`< 1.5 s`), cache miss (`>= 1.5 s`), concurrent `asyncio.gather(sample(), sample())` spawning 1 subprocess, and timeout reaping (`kill()` + `wait()` called).

- [ ] **Step 2: Run pytest to verify failure, implement `stats.py`, re-verify & commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/test_stats.py -v` → FAIL → implement → `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py` → PASS.

```bash
git add py_modules/backend/src/stats.py tests/test_stats.py
git commit -m "perf(stats): serialize TrafficStats queries with 1.5s TTL cache and timeout reaping"
```

---

### Task 11: Non-Blocking `_main()`, Batched Latency Commits, Cached SSL Context, Parallel Update Checks & Thread Offloading

**Files:**
- Modify: `main.py`
- Modify: `py_modules/backend/src/profile_store.py`
- Modify: `py_modules/backend/src/net_env.py`
- Modify: `py_modules/backend/src/update_checker.py`
- Modify: `tests/test_profile_store.py`, `tests/test_net_env.py`, `tests/test_update_checker.py`, `tests/test_plugin_lifecycle.py`

**Interfaces:**
- Consumes: `_get_binary_lock()`, `_pending_binary_task`, and Phase-1 `_unload()` cancellation from Task 7.
- Produces: `ProfileStore.set_latencies(results: Dict[str, Optional[int]]) -> None`, cached `net_env.client_ssl_context()`, parallel `update_checker.check_core_updates()` / `check_updates()`, non-blocking `_main()` scheduling `self._xray_ensure_task`, and `asyncio.to_thread` for `ensure_cert_key` / `_get_lan_ip`.

- [ ] **Step 1: Write failing tests**

- `tests/test_profile_store.py`: `test_set_latencies_batches_single_commit` (`settings.commits == 1` for 3 profiles; empty dict does 0 commits).
- `tests/test_net_env.py`: `test_client_ssl_context_is_cached` (`client_ssl_context() is client_ssl_context()`) + `cache_clear()` around patched tests.
- `tests/test_update_checker.py`: `test_check_updates_fetches_in_parallel_preserving_order` (concurrency barrier verifying all 3 requests enter before any completes, output order `[plugin, xray-core, sing-box]`).
- `tests/test_plugin_lifecycle.py`: `test_main_does_not_block_on_slow_xray_download` (starts `_main()` while `_ensure_xray_binary()` awaits an unresolved event; `_main()` returns promptly with HTTPS server started and `_xray_ensure_task` pending; `_unload()` cancels it cleanly).

- [ ] **Step 2: Run pytest to verify failure, implement all 4 files, verify full suite & commit**

Run: `/tmp/xray-pyvenv/bin/pytest tests/ -v && /tmp/xray-pyvenv/bin/ruff check py_modules/ tests/ main.py conftest.py`

```bash
git add main.py py_modules/backend/src/profile_store.py py_modules/backend/src/net_env.py py_modules/backend/src/update_checker.py tests/test_profile_store.py tests/test_net_env.py tests/test_update_checker.py tests/test_plugin_lifecycle.py
git commit -m "perf(backend): make startup non-blocking, batch latency commits, cache SSL context, and parallelize update checks"
```

---

### Task 12: QAM React Polling & Bug Fixes (`src/`)

**Files:**
- Modify: `src/components/StatusDisplay.tsx`
- Modify: `src/hooks/usePluginPanelState.ts`
- Modify: `src/types/ui.ts`
- Modify: `src/index.tsx`
- Modify: `src/components/layouts/ConfiguredLayout.tsx`
- Modify: `src/components/AdminPanelBlock.tsx`
- Modify: `src/components/QRImportBlock.tsx`
- Modify: `src/components/ConnectionToggle.tsx`
- Modify: `src/components/ServerPicker.tsx`
- Modify: `src/services/api.ts`
- Modify: `src/utils/i18n.ts`

**Interfaces:**
- Consumes: Backend RPC shapes from `src/services/api.ts`.
- Produces: Visibility-gated sequential `StatusDisplay` polling + `0s` uptime fix; StrictMode-safe sequential `usePluginPanelState` with shallow-equality setters, error-guarded `applyConfigResult`, `tunInterface`, and `configVersion`; cleaned `ConfiguredLayout` without global arrow-key hijack; safe error/unmount/quiet-zone QR blocks; accurate `ConnectionToggle` connecting/disconnecting text; unmount-safe/memoized `ServerPicker`.

- [ ] **Step 1: Implement all §2.2 QAM React fixes**

Follow spec §2.2 items 1–6 verbatim:
1. `StatusDisplay.tsx`: `useQuickAccessVisible()`, sequential `setTimeout`, derived `visibleSpeeds` keyed by `connectedAt ?? null` (removing `eslint-disable`), `seconds == null || seconds < 0` in `formatUptime`.
2. `usePluginPanelState.ts`, `src/types/ui.ts`, `src/index.tsx`: reset `isMountedRef.current = true` inside effect, sequential `setTimeout`, drop `lastUpdatedAt`, shallow-compare `ConnectionState`/`OptionsState`/`VLESSConfig`, guard `applyConfigResult` on `success === false || typeof exists !== 'boolean'`, add `tunInterface` and `configVersion`, try/catch `saveConfig` and `handleSave` + `useRef` timer cleanup.
3. `ConfiguredLayout.tsx`: remove `TAB_IDS`, `goPrev`, `goNext`, global `keydown` listener; pass `refreshKey={configVersion}` to `<ServerPicker />` and `tunInterface={options.tunInterface}` to `<TUNModeToggle />`.
4. `AdminPanelBlock.tsx`, `QRImportBlock.tsx`, `src/services/api.ts`: optional `success`/`error`/`allowLan` on URL responses, validate before `setUrlInfo`, `isMountedRef` after every `await` in `AdminPanelBlock`, `marginSize={4}` on both `<QRCodeSVG>`, hide QR in `QRImportBlock` when `allowLan === false`.
5. `ConnectionToggle.tsx`: track `pendingEnable: boolean | null` for accurate `"Connecting…"` vs `"Disconnecting…"`.
6. `ServerPicker.tsx` & `src/utils/i18n.ts`: `isMountedRef` guard after `await`, `t('servers.pingFailed')`, `useMemo` for `dropdownOptions`, remove unused `'servers.menuLabel'` from EN & RU.

- [ ] **Step 2: Run Vitest, ESLint, Prettier, TypeScript, and build**

Run: `npx --yes pnpm@9 test && npx --yes pnpm@9 run lint && npx --yes pnpm@9 run lint:ts && npx --yes pnpm@9 run build`
Expected: All tests pass, 0 lint/TS/build errors.

- [ ] **Step 3: Commit**

```bash
git add src/
git commit -m "fix(ui): pause gameplay stats polling, fix QAM hook/toggle/QR races, and stop hijacking arrow keys"
```

---

### Task 13: Web Admin Panel Critical Fixes (`defaults/static/admin.js`, `admin.css`) & Fake-Timer Tests

**Files:**
- Modify: `defaults/static/admin.js`
- Modify: `defaults/static/admin.css`
- Modify: `eslint.config.mjs`
- Modify: `tests/frontend/admin-panel-boot.test.ts`

**Interfaces:**
- Consumes: `/api/v1/*` contract from Task 2.
- Produces: Generation-guarded polling stopping immediately on 401/429, `visibilitychange` pause/resume, tiered 10 s / 60 s request timeouts, valid sibling `.server-select` + `.server-delete` buttons inside `<div class="server-row">`, safe `storage*` wrappers, and EN/RU `lock.rateLimited`.

- [ ] **Step 1: Write failing fake-timer and DOM tests in `tests/frontend/admin-panel-boot.test.ts`**

Add the 5 tests from Spec §2.3.5:
1. `401` on `/api/v1/status` stops polling across 15 s of fake timers and clears `sessionStorage` + token.
2. `429` on `tokenForm` submit displays the rate-limit error and re-enables the submit button.
3. `document.visibilitychange` (`hidden = true`) pauses polling across 15 s and resumes immediately on `hidden = false`.
4. `renderProfiles()` renders zero nested `<button>` elements (`doc.querySelectorAll('button button').length === 0`), sets `aria-current="true"` on active `.server-select`, and keeps `.server-delete` as a sibling button.
5. Boot succeeds cleanly when `localStorage` / `sessionStorage` throw `SecurityError`.

- [ ] **Step 2: Run Vitest to verify failure, implement §2.3 in `admin.js`, `admin.css`, `eslint.config.mjs`, re-verify & commit**

Run: `npx --yes pnpm@9 test && npx --yes pnpm@9 run lint && npx --yes pnpm@9 run lint:ts`
Expected: All Vitest tests (including `admin-panel-contract.test.ts`) and linters pass.

```bash
git add defaults/static/admin.js defaults/static/admin.css eslint.config.mjs tests/frontend/admin-panel-boot.test.ts
git commit -m "fix(admin): stop 401 polling loop, pause hidden tabs, fix nested buttons, and add request timeouts"
```

---

### Task 14: PR 2.2 `CHANGELOG.md`, Full Verification, PR Creation & CI Hand-off

- [ ] **Step 1:** Update `CHANGELOG.md` `[Unreleased]`, run full pytest + ruff + pnpm@9 lint/lint:ts/test + `./scripts/package-local.sh` (remove `.zip`), verify `package.json` version == `2.3.2`.
- [ ] **Step 2:** Push `perf/wave2-battery-polling-ui-fixes`, create PR via `gh pr create`, wait for all CI checks green, hand off to `@opus-rev-3`.

---

## Part 3 — PR 2.3: `chore/wave2-scripts-and-bundle`

*(Execute ONLY after PR 2.2 is merged to `master`; branch cleanly from updated `master`.)*

### Task 15: Shell Scripts Hardening (ShellCheck-clean)

**Files:**
- Modify: `defaults/recover.sh`
- Modify: `scripts/install-xray-decky.sh`
- Modify: `scripts/Install-Xray-Decky.desktop`
- Modify: `scripts/setup-decky-restart.sh`
- Modify: `scripts/README.md`

**Interfaces:**
- Consumes: Persistent runtime config path `~/homebrew/data/xray-decky/configs` (from Task 5).
- Produces: ShellCheck-clean scripts with safe `sing-box` + config + Plasma 6 recovery, `$tmpdir`-only installer staging/rollback, TTY-preserving `.desktop` launcher, and validated atomic sudoers installation.

- [ ] **Step 1: Implement all §3.1 hardening edits across all 5 files**

Follow Spec §3.1 items 1–4 verbatim (including staging/backups strictly inside global `$tmpdir` outside `PLUGINS_DIR`, and `kwriteconfig6` + `kwriteconfig5` + KIO D-Bus reparse signal with `HOME`/`XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS`).

- [ ] **Step 2: Verify ShellCheck, syntax, and staging invariant**

Run:
```bash
shellcheck *.sh scripts/*.sh defaults/recover.sh
bash -n defaults/recover.sh scripts/install-xray-decky.sh scripts/setup-decky-restart.sh
! rg '\.new|\.bak' scripts/install-xray-decky.sh
```

Expected: 0 ShellCheck warnings, 0 syntax errors, no `.new`/`.bak` directories inside `PLUGINS_DIR`.

- [ ] **Step 3: Commit**

```bash
git add defaults/recover.sh scripts/install-xray-decky.sh scripts/Install-Xray-Decky.desktop scripts/setup-decky-restart.sh scripts/README.md
git commit -m "fix(scripts): harden recovery, atomic installer staging, desktop launcher, and sudoers setup"
```

---

### Task 16: Production Sourcemap Removal & `react-icons` Replacement

**Files:**
- Modify: `rollup.config.js`
- Modify: `scripts/stage-plugin.sh`
- Create: `src/components/ui/icons.tsx`
- Modify: `src/index.tsx`, `src/components/layouts/ConfiguredLayout.tsx`, `src/components/ConfigImport.tsx`, `src/components/KillSwitchToggle.tsx`, `src/components/ResetConfigurationButton.tsx`, `src/components/TUNModeToggle.tsx`
- Modify: `package.json`, `pnpm-lock.yaml` (via **pnpm 9 ONLY**)

**Interfaces:**
- Consumes: `@decky/rollup` default output object.
- Produces: Sourcemap-free production builds + staging strip; `src/components/ui/icons.tsx` exporting `IconProps`, `IconComponent`, `NetworkIcon`, `PlugIcon`, `InfoCircleIcon`, `SlidersIcon`, `SaveIcon`, `PowerOffIcon`, `UndoIcon`, `ShieldIcon`; `react-icons` removed with `lockfileVersion: '9.0'`.

- [ ] **Step 1: Update `rollup.config.js` and `scripts/stage-plugin.sh`**

Mutate `config.output.sourcemap = false` after `deckyPlugin({})` when `!process.env.ROLLUP_WATCH`; add `find "$DEST/dist" -name '*.map' -delete` in `scripts/stage-plugin.sh`.

- [ ] **Step 2: Create `src/components/ui/icons.tsx`, migrate all 8 icon usages, remove `react-icons` using pnpm 9**

Run:
```bash
npx --yes pnpm@9 remove react-icons
head -n 1 pnpm-lock.yaml
```

Verify `head -n 1 pnpm-lock.yaml` outputs `lockfileVersion: '9.0'`, `jq -r '.version' package.json` is `2.3.2`, `jq 'has("packageManager")' package.json` is `false`, and `rg "react-icons" src/ package.json pnpm-lock.yaml` returns zero matches.

- [ ] **Step 3: Verify build, bundle size, no `.map` files in zip, tests, and linters**

```bash
npx --yes pnpm@9 install --frozen-lockfile
npx --yes pnpm@9 run lint
npx --yes pnpm@9 run lint:ts
npx --yes pnpm@9 test
./scripts/package-local.sh
stat -c%s dist/index.js
! unzip -l xray-decky-v2.3.2.zip | grep -q '\.map'
rm -f xray-decky-v2.3.2.zip
```

Expected: `dist/index.js` < `131491` bytes, zero `.map` entries in zip, all checks pass.

- [ ] **Step 4: Commit**

```bash
git add rollup.config.js scripts/stage-plugin.sh src/components/ui/icons.tsx src/index.tsx src/components/layouts/ConfiguredLayout.tsx src/components/ConfigImport.tsx src/components/KillSwitchToggle.tsx src/components/ResetConfigurationButton.tsx src/components/TUNModeToggle.tsx package.json pnpm-lock.yaml
git commit -m "chore(bundle): disable production sourcemaps and replace react-icons with local SVG icons"
```

---

### Task 17: PR 2.3 `CHANGELOG.md`, Full Verification, PR Creation & CI Hand-off

- [ ] **Step 1:** Update `CHANGELOG.md` `[Unreleased]`, run ShellCheck + `bash -n` + full pytest + ruff + pnpm@9 lint/lint:ts/test + `./scripts/package-local.sh` (verify no `.map`, remove `.zip`), verify `package.json` version == `2.3.2` and `lockfileVersion: '9.0'`.
- [ ] **Step 2:** Push `chore/wave2-scripts-and-bundle`, open PR via `gh pr create`, wait for ALL GitHub Actions checks (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, `ShellCheck`, `CodeQL`) green, hand off to `@opus-rev-3`.
