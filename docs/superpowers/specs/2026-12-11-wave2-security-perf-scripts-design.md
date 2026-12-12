# Wave 2: Backend Security, Steam Deck Battery & Polling, Shell Scripts & Bundle — Design

**Date:** 2026-12-11
**Status:** Approved
**Wave:** 2 of 3 (Security, core stability, Steam Deck battery/polling, QAM/admin bug fixes, shell script hardening, and bundle optimization; Wave 1 landed CI/deps/PR #101; Wave 3 covers core binary bumps, IPv6/DNS/kill-switch `fwmark` redesign, `x-hwid`, site asset cleanup, and `v2.4.0` release)
**Baseline:** `master` at `15592e7` (`package.json` `"version": "2.3.2"`)

---

## Intent & Why

With Wave 1's consolidated Node 22 CI, cleaned lockfiles, and PR #101 (`ServerPicker` QAM ping controls) merged on `master`, four high-impact engineering gaps remain across the live plugin runtime:

1. **LAN security & core stability risks (Backend):**
   - `POST /import` (`py_modules/backend/src/import_server.py:34-105`) accepts unauthenticated `application/x-www-form-urlencoded` requests on `0.0.0.0:8765`, making it reachable from any LAN peer or cross-origin `<form>` CSRF and exposing first-import `adminUrl` bootstrap tokens.
   - Embedded HTTP responses emit no security headers (`CSP`, `X-Frame-Options`, `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store`), `import.html:67-162` relies on an inline `<script>`, and admin URLs carry `?token=` in query strings (`admin_api.py:247-249`, `AdminPanelBlock.tsx:104`, `import_server.py:99`).
   - `cert_utils.py:34-72` never checks certificate expiration, omits SANs, writes `key.pem` with default umask (`0o644`), and manually strips only two `LD_*` env vars instead of calling `net_env.clean_subprocess_env()`.
   - `xray_manager.py:58-68` and `singbox_manager.py:171-175` write proxy credentials to world-readable `/tmp/{core}-config-{pid}.json`, leak those files on failed `start()`, and spawn cores with unread `stdout`/`stderr` `PIPE`s (`xray_manager.py:388-389`, `singbox_manager.py:206-207`) that deadlock all VPN traffic once 64 KiB of warnings accumulate.
   - `importer.py:174-237` passes subscription URLs (credentials) on `curl`'s argv, buffers unbounded chunked responses via `proc.communicate()`, skips `proc.wait()` on timeout, and allows arbitrary redirect protocols; `update_checker.py:100` reads only one chunk (`resp.content.read()`); `exporter.py` and `singbox_import.py` break IPv6 literal hosts; bulk imports bypass `core_rejection_reason()`.
   - `main.py` has no lock serializing connection lifecycle transitions, mutates state/kills processes inside read-only `get_connection_status()` (`main.py:1703-1738`) racing `XraySupervisor`, restores stale `CONNECTED`/`CONNECTING` from `settings.json` on boot (`connection_manager.py:139-149`), only stops cores during `_unload()` when `status == CONNECTED` (`main.py:532`), lets supervisor `restart()` lift the kill switch even when `setup_system_route()` fails (`main.py:1260-1282`), omits system-proxy cleanup in `on_gave_up()`, and carries a dead kill-switch branch (`main.py:1553-1576`) plus four unused raw `settings_*` RPCs (`main.py:573-605`).

2. **Steam Deck battery drain & polling storms (Backend + QAM + Admin):**
   - `main.py:1107-1112` calls `tun_manager.check_privileges()` on every 2 s QAM poll because `get_tun_mode_status()` never persists `privilegeCheckAt`, and `tun_manager.py:78-180` spawns `ip tuntap add/del test-tun0` while falling back to false-positive unprivileged `ip link show` and `open("/dev/net/tun")` checks.
   - `StatusDisplay.tsx:42-70` polls `getTrafficStats()` every 2 s whenever `status === 'connected'` without checking `useQuickAccessVisible()`, forking `xray api statsquery` continuously throughout gameplay while the QAM is closed.
   - `stats.py:31-106` has no lock or TTL cache (concurrent QAM + Admin polls fork duplicate subprocesses and corrupt `self._last` speed deltas) and leaks processes on `TimeoutError`.
   - `main.py:213` blocks `_main()` on `_ensure_xray_binary()` (up to 300 s offline) before starting the HTTPS server; `main.py:937-938` calls `settings.commit()` N times during latency tests; `net_env.client_ssl_context()` re-parses the system CA bundle on every request; `update_checker.py` queries 3 GitHub endpoints sequentially; `ensure_cert_key()` and `_get_lan_ip()` block the event loop.

3. **Critical QAM & Web Admin UI bugs:**
   - `defaults/static/admin.js:1128-1156` schedules `setTimeout(tick, 3000)` in `.then()` *after* `poll()` called `stopPolling()` on `401` and never clears `state.token`, turning an expired token into an infinite 401 loop that triggers a 429 lockout; `renderProfiles()` (`admin.js:742-827`) nests `<button class="server-delete">` inside `<button class="server-row">` (invalid HTML); `server-delete` and `tokenForm` lack error/429 handling; `localStorage`/`sessionStorage` calls can throw in private browsing.
   - `ConfiguredLayout.tsx:138-152` hijacks `ArrowLeft`/`ArrowRight` globally on `window` and never passes `refreshKey` to `ServerPicker` or `tunInterface` to `TUNModeToggle`; `usePluginPanelState.ts` has a StrictMode `isMountedRef` bug, overlapping `setInterval`, full-tree 2 s re-renders via `lastUpdatedAt`, and flips `configExists` to `false` on transient `get_vless_config` error objects; `AdminPanelBlock.tsx` and `QRImportBlock.tsx` crash on `{ success: false }` error responses and render QR codes without a quiet zone; `ConnectionToggle.tsx:27` shows `"Disconnecting…"` while connecting from `'disconnected'`; `StatusDisplay.tsx:103` renders blank uptime at `0s`.

4. **Fragile shell scripts & oversized frontend bundle:**
   - `defaults/recover.sh` ignores `sing-box`, leaves `/tmp/*-config-*.json`, drops `XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS` under `sudo -u`, and lacks KDE Plasma 6 (`kwriteconfig6`) support.
   - `scripts/install-xray-decky.sh` leaks `tmpdir` (declared `local` inside `main()` before `EXIT` trap), breaks under `sudo` (`$HOME` = `/root`), wipes the installed plugin before validating the downloaded zip, and suggests `sudo pacman -S` on immutable SteamOS.
   - `scripts/Install-Xray-Decky.desktop` pipes `curl | bash` (breaking `sudo` TTY password prompts) and closes Konsole before users can read output.
   - `scripts/setup-decky-restart.sh` writes `/etc/sudoers.d/zzz-decky-restart` before `chmod 0440` and `visudo -c`.
   - `dist/index.js.map` (1.6 MB) ships in every plugin package, and `react-icons` (83 MB on disk in `node_modules`) is pulled in solely for 8 simple icons.

Wave 2 resolves all four problem areas in three clean, sequential, TDD-backed PRs while preserving 1-tap QR onboarding on Steam Deck (`allowLan` default `True`).

---

## Goals, Non-Goals & Anti-Goals

### Goals

- **PR 2.1 (`fix/wave2-backend-security-stability`):** Authenticate `POST /import` via a dedicated, rotating `#token=` import token (`X-Import-Token`) + shared `RateLimiter` + JSON-only + strict CSP/security headers while keeping `allowLan` default `True`; reject cross-site/non-JSON requests *before* token checks without burning rate-limit budget; migrate `/admin` and `/import` to `#token=` fragments and header-only `/api/v1/*` auth; add a hand-typed token fallback on `/import`; harden `cert_utils.py`, core config permissions (`0o600` in `0o700` dir, purged on boot), core pipe draining, `curl`/update-checker/exporter/sing-box-import, and serialize connection, kill-switch, TUN, and supervisor lifecycles under deadlock-free locks.
- **PR 2.2 (`perf/wave2-battery-polling-ui-fixes`):** Eliminate the 2 s `ip tuntap` fork storm and background `StatusDisplay` `statsquery` polling during gameplay; add `TrafficStats` lock + 1.5 s cache + timeout reaping; make `_main()` non-blocking (with a dedicated binary lock separate from the connection lock), latency commits batched, SSL context cached, update checks parallel, and blocking calls offloaded; fix all critical QAM React and Web Admin Panel (`admin.js`) bugs with Vitest coverage.
- **PR 2.3 (`chore/wave2-scripts-and-bundle`):** Harden `defaults/recover.sh` (including persistent runtime config cleanup), `scripts/install-xray-decky.sh` (staging and backups outside `PLUGINS_DIR`), `scripts/Install-Xray-Decky.desktop`, and `scripts/setup-decky-restart.sh` (all ShellCheck-clean); exclude `dist/*.map` from production builds and staging; replace the 8 `react-icons/fa` usages with a tiny `src/components/ui/icons.tsx` module and drop `react-icons` from `package.json` / `pnpm-lock.yaml` (pnpm 9 format).
- **Disciplined delivery:** Every PR follows TDD (failing test first where applicable), passes all CI checks (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, `ShellCheck`), and completes an `@opus-rev-2` (`claude-opus-5-5-high`) review before squash-merging sequentially to `master`.

### Non-Goals (Deferred to Wave 3)

- Core binary bumps (`xray-core v26.11.9`, `sing-box v1.14.9`) and runtime downloader version-drift checks.
- IPv6 TUN routing/blocking, DNS leak prevention, Ethernet route-metric redesign, and Kill Switch `fwmark` redesign (PR 2.2 includes only the zero-subprocess `CAP_NET_ADMIN` check, safe `ip route add` `"File exists"` handling, and `remove_system_route()` post-reload fix).
- `x-hwid` subscription header (Issue #93).
- `site/` 22.6 MB dead assets cleanup, static `changelog.astro`, and site i18n/RTL fixes.
- `THIRD_PARTY_NOTICES.md`, large `main.py` decomposition into sub-services, `print()` → `decky.logger` migration, and the `v2.4.0` release bump.

### Anti-Goals (Failure Conditions Even If Technically Green)

- **Breaking 1-tap QR onboarding:** Changing `allowLan` default from `True` to `False` (explicitly rejected by the user), breaking phone-to-Deck QR scanning over LAN, or dead-ending users who type `/import` manually.
- **Replayable or over-privileged import QR URLs:** Reusing `adminToken` as the import token, or leaving `importToken` permanent so an old setup QR can overwrite the active proxy or capture `adminUrl` after a config reset.
- **Cross-site lockout DoS:** Counting cross-site `<form>`/`<img>` or non-JSON probes toward the shared auth rate limiter so any webpage visited by the user's phone can lock the phone out of `/admin` and `/import`.
- **Clobbering wired Ethernet dock routes:** Using `ip route replace default dev xray0 metric 100`, which would overwrite NetworkManager's metric-100 Ethernet default route on a docked Steam Deck.
- **Lock deadlocks during unload or long downloads:** Holding `self._connection_lock` across a 300 s binary download, acquiring `self._connection_lock` in `_unload`/`_uninstall` before stopping the supervisor/background tasks/HTTP runner, or re-entering `self._connection_lock` from `set_active_profile()`.
- **Accidental release trigger:** Changing `package.json` `.version` (`"2.3.2"`) in Wave 2, which would trigger `.github/workflows/auto-release.yml`.
- **Breaking `pnpm 9` lockfile compatibility in PR 2.3:** Regenerating `pnpm-lock.yaml` with the VM's global pnpm 12 (`12.21.0`) instead of pnpm 9 (`lockfileVersion: '9.0'`).
- **Breaking `@decky/rollup` sourcemap override:** Passing `{ output: { sourcemap: false } }` *into* `deckyPlugin(...)`, where `@decky/rollup`'s `mergeAndConcat(options, defaultOptions)` silently overwrites it back to `true`.
- **Stray Decky plugin copies:** Creating `.new` or `.bak` staging directories inside `~/homebrew/plugins/` where Decky Loader scans for `plugin.json`.
- **Leaking internal wave jargon:** Including "Wave 2" or similar internal labels in public PR titles/descriptions, commit messages, or `CHANGELOG.md`.

---

## Constraints

- **Runtime targets:** Node.js 22 LTS (`>=22.22.2`, pnpm 9 in CI, `lockfileVersion: '9.0'`), Python 3.11+ (SteamOS runtime alignment, pinned `requirements-dev.txt`), SteamOS immutable filesystem with KDE Plasma 6 (`kwriteconfig6`, fallback `kwriteconfig5`).
- **Local VM pnpm mismatch:** Global `pnpm` on the VM is `12.21.0`. Any manifest/lockfile update (PR 2.3 removing `react-icons`) **must** run pnpm 9 (e.g., `npx --yes pnpm@9 ...`) and verify `head -n 1 pnpm-lock.yaml` stays `lockfileVersion: '9.0'`. Do not add `"packageManager"` to `package.json` (conflicts with `pnpm/action-setup@v6` `version: 9`).
- **Decky Loader & PyInstaller sandbox quirks:**
  - Plugin runs with `"flags": ["root"]` (`plugin.json:4`), inheriting PyInstaller `LD_LIBRARY_PATH`, `LD_PRELOAD`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `CURL_CA_BUNDLE`, `REQUESTS_CA_BUNDLE`, `OPENSSL_CONF`. System binaries (`openssl`, `curl`) must use `net_env.clean_subprocess_env()`.
  - `Plugin` has no `__init__` and unit tests (`tests/test_plugin_latency.py:69`) instantiate `Plugin()` directly without calling `_main()`. Any `asyncio.Lock` or runtime attribute on `Plugin` must be lazily initialized (never assuming `_main()` ran, and never sharing loop-bound state across `asyncio.run()` invocations).
  - Decky Loader scans every subdirectory of `~/homebrew/plugins/` for `plugin.json` and loads each match as a separate plugin, and persists plugin runtime data under `DECKY_PLUGIN_RUNTIME_DIR` (typically `~/homebrew/data/xray-decky/`).
  - `defaults/static/` ships as `<plugin>/static/` with zero build step (`scripts/stage-plugin.sh:54-55`) and is linted by ESLint under `eslint.config.mjs:15-29` (`sourceType: 'script'`, explicit browser globals list) and tested in jsdom by `tests/frontend/admin-panel-*.test.ts`.
- **Ruff & ESLint rules:** Ruff rule set is pinned in `pyproject.toml` (`select = ["E4","E7","E9","F"]`; `main.py` ignores `E402`). `tests/frontend/admin-panel-contract.test.ts:30` parses `admin.js` EN/RU dictionary keys with `/^ {6}'([^']+)':/gm`, requires exact EN/RU key parity, and forbids `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`. `tests/frontend/i18n.test.ts:115` enforces exact EN/RU parity in `src/utils/i18n.ts`.
- **Auto-release & CI contracts:** `.github/workflows/auto-release.yml` runs on pushes touching `package.json` and no-ops only while `"version"` stays `"2.3.2"`. `.github/workflows/ci.yml:60-65` asserts the 10 required zip entries (none of which is a `.map` file). `.github/workflows/shellcheck.yml` runs `shellcheck *.sh scripts/*.sh defaults/recover.sh`.

---

## Approaches Considered

### Approach for `POST /import` Authentication & `allowLan` Default (User Decision)

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **Option A: Dedicated rotating `#token=` import token + `allowLan` default `True`** | Embed a separate per-install `importToken` in the QR URL (`/import#token=<importToken>`), require `X-Import-Token` + shared `RateLimiter` + JSON-only on `POST /import`, rotate `importToken` after every successful `POST /import` and on `reset_vless_config`, and keep `allowLan` default `True`. | Preserves frictionless 1-tap QR scanning on Steam Deck; blocks unauthenticated LAN writes and cross-origin `<form>` CSRF; prevents replay of old setup QR URLs (both traffic hijacking and post-reset `adminUrl` capture); keeps `importToken` strictly separated from `/api/v1/*`. | **Chosen (user + coordinator decision)** |
| **Option B: Default `allowLan: False`** | Bind the embedded HTTPS server to `127.0.0.1` by default and require users to toggle LAN access on before QR import works. | Breaks out-of-the-box QR onboarding from a phone on first install. | **Rejected (user decision)** |
| **Option C: Reuse `adminToken` or static `importToken` for `/import`** | Embed `adminPanel.token` or a non-rotating `importToken` in `/import#token=...`. | Violates least privilege: an old setup QR photo/copy could permanently call `/api/v1/export` (with `adminToken`) or overwrite the active proxy and harvest `adminUrl` after a config reset (with a static `importToken`). | **Rejected (Builder Check + coordinator call)** |

### Approach for PR Decomposition (User Decision)

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **1. Three focused sequential PRs (2.1 Security/Stability → 2.2 Battery/Polling/UI → 2.3 Scripts/Bundle)** | Split by blast radius and review domain; merge each after TDD + green CI + `@opus-rev-2` review. | Clean, reviewable diffs; PR 2.1's auth/lock/subprocess invariants settle before PR 2.2's performance & UI polling refactors; PR 2.3's lockfile & shell changes stay isolated. | **Chosen (user decision)** |
| **2. Single monolithic Wave 2 PR** | Bundle backend security, battery polling, QAM/admin UI fixes, shell scripts, and `react-icons` removal into one ~45-file PR. | Hard to review rigorously; mixes security-critical auth/locking changes with UI and lockfile churn; harder to bisect regressions on Steam Deck hardware. | Rejected |

---

## Detailed Design

### Execution Order

```
PR 2.1 (fix/wave2-backend-security-stability)
  └─► TDD + local checks ─► CI green ─► @opus-rev-2 review ─► squash-merge to master
        └─► PR 2.2 (perf/wave2-battery-polling-ui-fixes)
              └─► TDD + local checks ─► CI green ─► @opus-rev-2 review ─► squash-merge to master
                    └─► PR 2.3 (chore/wave2-scripts-and-bundle)
                          └─► TDD + local checks ─► CI + ShellCheck green ─► @opus-rev-2 review ─► squash-merge to master
```

Each PR branches from the latest merged `master`, adds concise user-facing bullets under `## [Unreleased]` in `CHANGELOG.md` (with no internal "Wave" labels), and leaves `package.json` `"version"` at `"2.3.2"`.

---

### Part 1 — PR 2.1: `fix/wave2-backend-security-stability` (Backend Security & Core Stability)

#### 1.1 Token Model, `POST /import` Auth & Admin API Hardening

**Files:** `py_modules/backend/src/admin_api.py`, `py_modules/backend/src/import_server.py`, `py_modules/backend/src/profile_store.py`, `main.py`, `defaults/static/import.html`, `defaults/static/import.js` *(new)*, `defaults/static/import.css`, `defaults/static/admin.js`, `src/services/api.ts`, `src/components/QRImportBlock.tsx`, `src/components/AdminPanelBlock.tsx`, `src/utils/i18n.ts`, `eslint.config.mjs`, `tests/test_import_server.py`, `tests/test_admin_api.py`, `tests/frontend/admin-panel-boot.test.ts`, `tests/frontend/import-page-boot.test.ts` *(new)*.

1. **Dedicated rotating `importToken` (least-privilege single-use pairing):** *(coordinator call)*
   - Add `ensure_import_token(settings) -> str` and `rotate_import_token(settings) -> str` alongside `ensure_admin_token(settings)` in `admin_api.py`.
   - Harden `ensure_admin_token`, `ensure_import_token`, and `rotate_import_token` with `if not isinstance(admin_config, dict): admin_config = {}` (matching `save_lan_access()` at `admin_api.py:178`).
   - Store the import token at `settings["adminPanel"]["importToken"]`, generated with `secrets.token_urlsafe(16)` (128-bit entropy), guaranteed distinct from `adminPanel["token"]`, and committed to settings.
   - **Rotation lifecycle:**
     - `POST /import` rotates `importToken` via `rotate_import_token(settings)` immediately after every **successful** import. Because the just-used token is invalidated right away, an old QR URL can never be replayed to hijack the active proxy or harvest `adminUrl` after a later reset.
     - `main.py:reset_vless_config()` calls `rotate_import_token(settings)` immediately after `profile_store.clear()` and before emitting `vless_config_updated`, so when the QAM returns to `SetupLayout` and mounts `QRImportBlock`, a brand-new `importToken` is shown.
   - **Strict capability separation:** `importToken` authorizes **only** `POST /import` via header `X-Import-Token` (never `/api/v1/*`). `adminToken` authorizes **only** `/api/v1/*` via header `X-Admin-Token` (the admin panel already imports via `POST /api/v1/import`).
   - Keep `lan_access_enabled()` default `True` (Option A).

2. **Shared `RateLimiter`, pre-auth CSRF/Content-Type rejection & `POST /import` contract (`import_server.py`, `admin_api.py`):** *(coordinator call)*
   - Update `create_import_app` so the import token is read **dynamically per request** (never frozen at startup):
     ```python
     def create_import_app(
         settings,
         static_dir: Path,
         on_vless_saved: Optional[Callable[[], Awaitable[None]]] = None,
         get_import_token: Optional[Callable[[], str]] = None,
         rate_limiter: Optional[RateLimiter] = None,
     ) -> web.Application:
     ```
     When `get_import_token is None`, default to `lambda: ensure_import_token(settings)`. When `rate_limiter is None`, instantiate a fresh `RateLimiter()`.
   - In `main.py:_start_import_server()` (lines 284–314), create **one** `limiter = RateLimiter()` per server startup and pass it to both `create_import_app(..., rate_limiter=limiter)` and `register_admin_routes(..., token=ensure_admin_token(settings), rate_limiter=limiter)`.
   - Set `client_max_size=2 * 1024 * 1024` (2 MiB, matching `importer._MAX_BODY_BYTES`) on `web.Application(...)` in `create_import_app`.
   - **Pre-auth request validation order (prevents cross-site lockout DoS):**
     Malicious websites visited by the user's phone can fire no-cors `<form>` POSTs or `<img>` GETs carrying no auth header. Rejecting cross-site and non-JSON requests **before** token verification and **without** calling `limiter.record_failure()` ensures hostile pages cannot lock out the user's IP:
     1. **`Sec-Fetch-Site` check first (no rate-limit penalty):** On `POST /import` and all `/api/v1/*` endpoints, if the `Sec-Fetch-Site` header is present and its lowercased value is not in `("same-origin", "none")`, immediately return `403` (`{"success": False, "error": "Cross-site requests are not allowed"}`) without recording a failure. Non-browser clients / `TestClient` omit `Sec-Fetch-Site` and proceed.
     2. **Content-Type check second (no rate-limit penalty):**
        - On `POST /import` and all body-bearing `/api/v1/*` POST endpoints (`/api/v1/connection`, `/api/v1/tun`, `/api/v1/killswitch`, `/api/v1/import`, `/api/v1/profiles/activate`, `/api/v1/profiles/remove`, `/api/v1/subscription/rename`, `/api/v1/subscription/interval`): require `request.content_type == "application/json"`; reject `application/x-www-form-urlencoded`, `multipart/form-data`, `text/plain`, or missing `Content-Type` with `415` (`{"success": False, "error": "Content-Type must be application/json"}`) without recording a failure.
        - On the 3 body-less `/api/v1/*` POST endpoints (`/api/v1/killswitch/deactivate`, `/api/v1/profiles/ping`, `/api/v1/subscription/refresh`, which `admin.js` and existing tests call with no body and no `Content-Type` header): allow an absent `Content-Type` (when no body is sent) or `application/json`, and reject any explicit non-JSON `Content-Type` (such as `application/x-www-form-urlencoded`, `multipart/form-data`, `text/plain`) with `415` without recording a failure.
     3. **Rate-limit & token guard third:** Check `limiter.is_blocked(key)` → `429` (`Retry-After`). Compare `request.headers.get("X-Import-Token", "")` (for `POST /import`) or `request.headers.get("X-Admin-Token", "")` (for `/api/v1/*`) using `secrets.compare_digest` against the live token; on mismatch/missing record failure and return `401`; on match call `limiter.record_success(key)`.
     4. **Body validation (`POST /import`):** Parse JSON; verify `isinstance(body, dict)` (fixes existing `AttributeError` → `500` when JSON is a list/scalar, returning `400`). Extract `link = body.get("link") or body.get("vless")`, require non-empty `str`.
     5. **Rotate & first-import bootstrap (`POST /import`):** On successful `import_link(store, link)`: call `rotate_import_token(settings)` and `await on_vless_saved()`. If `first_import` (`not store.list_profiles()` prior to import) was `True`, include `"adminUrl": f"/admin#token={ensure_admin_token(settings)}"` (fragment `#token=`, never `?token=`). On any subsequent import (`first_import is False`), omit `"adminUrl"`.

3. **Security headers middleware (`admin_api.py` + `import_server.py`):**
   - Define a shared `@web.middleware` `security_headers_middleware` in `admin_api.py` (imported by `import_server.py`), handling both normal responses and `except web.HTTPException as ex:` (applying headers before re-raising so 404/405/413/415 responses carry the same headers).
   - Attach `middlewares=[security_headers_middleware]` in `create_import_app()`, and in `register_admin_routes()` defensively append it if `security_headers_middleware not in app.middlewares` (so standalone `web.Application()` tests of `register_admin_routes` get identical headers without duplicate execution in `main.py`).
   - Headers set on **all** responses:
     - `Content-Security-Policy`: `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` *(Note: `manifest-src 'self'` is included because `defaults/static/import.html:13` links `/import/static/assets/image/site.webmanifest`; verified zero inline styles or CSS `url()`s in `defaults/static/`.)*
     - `X-Frame-Options: DENY`
     - `X-Content-Type-Options: nosniff`
     - `Referrer-Policy: no-referrer`
   - Additional header on sensitive routes (`request.path.startswith("/api/v1/")` or `request.path.rstrip("/") in ("/import", "/admin")`):
     - `Cache-Control: no-store`

4. **`defaults/static/import.html` & `defaults/static/import.js` (CSP-compliant external script + manual token fallback):** *(coordinator call)*
   - Move the inline `<script>` (`import.html:67-162`) into `defaults/static/import.js`, loaded via `<script src="/import/static/import.js"></script>` at the end of `<body>`. Remove `action="/import" method="post"` from `<form id="import-form">` so browsers cannot accidentally submit form-encoded credentials.
   - **Token extraction & manual-entry fallback (for hand-typed `/import` URLs):**
     - On load, parse `window.location.hash` (`hash.replace(/^#/, '')`) via `URLSearchParams`: read `token`, store in `sessionStorage` under `'xray-decky-import-token'` (wrapped in `try/catch` with an in-memory `currentToken` variable fallback), delete `token` from hash params, and strip it from browser history via `window.history.replaceState(null, '', cleanUrl)` (producing `/import` with `location.hash === ''` when no other hash params remain).
     - Add a compact, hidden-by-default token-entry section in `import.html` (`#token-section`, `#token-form`, `#token-input`, mirroring `admin.html`'s `#locked`/`#token-form`):
       - When `#token=` was supplied (1-tap QR flow) or present in `sessionStorage`: keep `#token-section` `hidden` and display `#import-form` directly (zero extra taps for QR users).
       - When no token is present (user manually typed `https://<ip>:<port>/import`): show `#token-section` prompting for the import token shown on the Steam Deck QAM (or to scan the QR code), and reveal `#import-form` once a non-empty token is entered.
   - Submit flow:
     - `fetch('/import', { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-Import-Token': currentToken }, body: JSON.stringify({ link: link }) })`.
     - Parse JSON defensively (`res.json().catch(function () { return {}; })`) so non-JSON 413/5xx responses show a real error instead of `"Network error"`.
     - On `401`: clear stored import token (`currentToken = null`, `sessionStorage.removeItem(...)`), reveal `#token-section`, and show an actionable re-scan/re-enter error. On `429`: show server's rate-limit error.
     - On `200 && data.success`: clear the just-rotated import token from memory & `sessionStorage`. Before calling `window.location.assign(data.adminUrl)`, validate `data.adminUrl` with `new window.URL(data.adminUrl, window.location.origin)` — require `typeof data.adminUrl === 'string'`, `parsed.origin === window.location.origin`, and `parsed.pathname === '/admin'` (blocks `https://evil.com`, `//evil.com`, `javascript:`, `/\evil.com`).

5. **`#token=` fragment migration across Admin API, `admin.js`, `main.py`, and QAM components:**
   - **`admin_api.py:247-249`:** Stop accepting `?token=` query parameter on `/api/v1/*`. Read header only: `presented = request.headers.get("X-Admin-Token", "")`.
   - **`defaults/static/admin.js:436-448` (`loadToken()`):**
     - Check `window.location.hash` (`#token=`) first; fall back to `window.location.search` (`?token=`) temporarily for already-bookmarked tabs during upgrades.
     - Store found token in `sessionStorage` (wrapped in `try/catch`), delete `token` from **both** search params and hash params while preserving all other params (e.g., `?keep=1` tested by `admin-panel-boot.test.ts:181-184`), and strip via `window.history.replaceState(null, '', clean)`.
   - **`defaults/static/admin.js:944-951` (`hideExport()`):** Clear `state.lastExport = null` alongside `els.exportText.value = ''` so exported credentials do not remain in JS memory after hiding.
   - **`main.py:660-682` (`get_import_server_url()`):** Return `{"baseUrl": base_url, "path": "/import", "token": ensure_import_token(settings), "allowLan": allow_lan}`.
   - **`src/services/api.ts:124-127` (`ImportServerUrlResponse`):** Add `token?: string;` and `allowLan?: boolean;`.
   - **`src/components/QRImportBlock.tsx:81-128`:**
     - Build `importUrl = urlInfo.baseUrl.replace(/\/$/, '') + urlInfo.path + (urlInfo.token ? '#token=' + encodeURIComponent(urlInfo.token) : '')` for the QR code.
     - In the URL text box, show the clean import address (`baseUrl + path`) alongside the short import token (`t('qr.token')`, added in both `en` and `ru` in `src/utils/i18n.ts`) — or the full URL + clearly labeled token — so users typing the URL manually can easily read and enter the token without mistyping `#token=...`.
   - **`src/components/AdminPanelBlock.tsx:101-105`:** Change `'?token='` to `'#token='`.
   - **`eslint.config.mjs:19-27`:** Add `navigator`, `URL`, `localStorage` to the `defaults/static/**/*.js` globals list so `import.js` and `admin.js` pass ESLint cleanly.

6. **Input caps (`profile_store.py`, `importer.py`, `admin_api.py`):** *(author call on cap values)*
   - `MAX_PROFILES = 500` in `profile_store.py`:
     - `ProfileStore.add()`: raise `ValueError(f"Profile limit reached ({MAX_PROFILES})")` when `len(data["items"]) >= MAX_PROFILES`; `importer.import_link()` checks capacity and returns `{"success": False, "error": ...}` (HTTP `400`) cleanly.
     - Bulk imports (`replace_subscription_profiles` / subscription URL / base64 / sing-box): compute `available = MAX_PROFILES - len(kept_manual)`; if `available <= 0` fail with the limit error, otherwise truncate incoming nodes to `available` (`configs[:available]`) and log a warning so large legitimate subscriptions stay usable while bounding `settings.json` strictly to ≤ 500 entries.
   - `MAX_SUBSCRIPTION_NAME_LEN = 128`:
     - `admin_api.py:api_subscription_rename`: reject `len(name.strip()) > MAX_SUBSCRIPTION_NAME_LEN` with HTTP `400`.
     - `ProfileStore.rename_subscription()`: defensively clamp `name.strip()[:MAX_SUBSCRIPTION_NAME_LEN]`.

7. **Test updates required by contract changes:**
   - `tests/test_import_server.py`: update `_post_import` to send JSON + live `X-Import-Token` and assert `data["adminUrl"] == f"/admin#token={ensure_admin_token(settings)}"`; verify token rotation (replaying the first token returns `401`, using the rotated token succeeds without `adminUrl`, and `rotate_import_token` invalidates old tokens); test missing/wrong token (`401`), rate-limit (`429`), non-JSON content-type (`415` without burning rate-limit budget), `Sec-Fetch-Site: cross-site` (`403` without burning rate-limit budget), non-dict JSON (`400`), oversized payload (`413`), security headers + `Cache-Control: no-store`, and confirming `importToken` is rejected on `/api/v1/status`.
   - `tests/test_admin_api.py:260-279, 303-308`: update `test_status_accepts_query_token_and_reports_prefs` to assert `?token=` returns `401` and `X-Admin-Token` header returns `200` with prefs; update `test_connection_toggle_calls_handler` malformed-JSON check (`data=b"not json"`) to include `Content-Type: application/json` for `400` and add a separate test verifying non-JSON `Content-Type` returns `415` without counting toward rate limit; verify body-less POSTs (`/api/v1/killswitch/deactivate`, `/api/v1/profiles/ping`, `/api/v1/subscription/refresh`) still work without `Content-Type` while rejecting `application/x-www-form-urlencoded` with `415`; test security headers, `Cache-Control: no-store`, `Sec-Fetch-Site: cross-site` (`403` without rate-limit penalty), and subscription name > 128 chars (`400`).
   - `tests/frontend/admin-panel-boot.test.ts` + new `tests/frontend/import-page-boot.test.ts`: test `#token=` extraction & hash stripping (plus `?token=` fallback), `hideExport()` clearing credentials, and `import.html` + `import.js` end-to-end boot (QR `#token=` direct form, hand-typed manual token fallback form, JSON POST with `X-Import-Token`, token cleared after `200`/`401`, safe `adminUrl` redirect validation rejecting `https://evil.com` / `//evil.com` / `javascript:`).

---

#### 1.2 TLS Certificate Hardening (`py_modules/backend/src/cert_utils.py`)

**Files:** `py_modules/backend/src/cert_utils.py`, `tests/test_cert_utils.py` *(new)*.

- Replace manual `LD_LIBRARY_PATH`/`LD_PRELOAD` popping (`cert_utils.py:39-41`) with `clean_subprocess_env()` from `.net_env`.
- **Expiration & permission check on existing files (`cert_utils.py:34-35`):**
  - If both `cert.pem` and `key.pem` exist:
    1. Repair permissions unconditionally via `os.chmod(key_path, 0o600)`.
    2. Check expiration via `[_openssl_binary(), "x509", "-checkend", str(_RENEW_WINDOW_SECONDS), "-noout", "-in", str(cert_path)]` (`_RENEW_WINDOW_SECONDS = 30 * 86400`, `timeout=10`, `env=clean_subprocess_env()`).
    3. Return `(cert_path, key_path)` only when `returncode == 0`; otherwise regenerate (auto-renews expiring, expired, or corrupt certs).
- **Atomic generation with `0o600` key permissions & SAN:**
  - Create sibling temp files in `runtime_dir` (same filesystem for atomic `os.replace`): pre-create temp key file with `os.open(tmp_key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)` so `key.pem` is never world-readable at any instant.
  - Add `-addext "subjectAltName=DNS:localhost,IP:127.0.0.1"` to the `openssl req -x509` command (supported by OpenSSL 1.1.1+ / SteamOS OpenSSL 3.x).
  - After OpenSSL exits `0`, enforce `os.chmod(tmp_key, 0o600)` and `os.chmod(tmp_cert, 0o644)`, then atomically `os.replace(tmp_key, key_path)` and `os.replace(tmp_cert, cert_path)`. Clean up temp files in `except`/failure paths.
- Add `tests/test_cert_utils.py` covering fresh generation (`0o600` key mode, SAN contains `DNS:localhost` and `IP:127.0.0.1`), reuse of valid cert, permission repair of `0o644` key, auto-renewal of expired/near-expiry cert, and scrubbed subprocess env.

---

#### 1.3 Core Process Security & Pipe-Deadlock Prevention (`xray_manager.py`, `singbox_manager.py`)

**Files:** `py_modules/backend/src/core_process.py` *(new shared helper — builder discretion on module name)*, `py_modules/backend/src/xray_manager.py`, `py_modules/backend/src/singbox_manager.py`, `main.py`, `tests/test_xray_config.py` / `tests/test_core_process.py` *(new)*, `tests/test_singbox_manager.py`.

1. **Private `0o700` config dir, `0o600` config files & boot purge:** *(coordinator call on boot purge)*
   - Resolve config directory via a shared helper:
     - Prefer `Path(os.environ["DECKY_PLUGIN_RUNTIME_DIR"]) / "configs"` when `DECKY_PLUGIN_RUNTIME_DIR` is set.
     - Fallback (unit tests / non-Decky): `Path(tempfile.gettempdir()) / f"xray-decky-{os.geteuid()}"`, verifying the directory is not a symlink and is owned by `os.geteuid()`.
     - `mkdir(mode=0o700, parents=True, exist_ok=True)` and `os.chmod(config_dir, 0o700)`.
   - Write JSON via `tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", prefix=f"{core}-config-", suffix=".json", dir=str(config_dir), delete=False)` + explicit `os.chmod(path, 0o600)`. Unlink on write failure.
   - If `self.config_file` already pointed to an uncleaned prior config file when `generate_config()` is called while not running, unlink the stale file cleanly.
   - **Boot purge (`purge_stale_configs()`):** Because `DECKY_PLUGIN_RUNTIME_DIR/configs` lives on persistent disk (unlike tmpfs `/tmp`), an unclean crash or power loss could leave credential config files behind across reboots. Call `purge_stale_configs()` in `main.py:_main()` (before any core starts) to remove leftover `*-config-*.json` files from `DECKY_PLUGIN_RUNTIME_DIR/configs`, fallback `/tmp/xray-decky-<euid>/`, and legacy `/tmp/{xray,singbox}-config-*.json`. (`defaults/recover.sh` mirrors this cleanup in PR 2.3.)

2. **Continuous `stdout`/`stderr` PIPE draining (eliminates 64 KiB kernel pipe deadlock):**
   - Immediately after `asyncio.create_subprocess_exec(..., stdout=PIPE, stderr=PIPE)`, start two background `asyncio.Task` drainers reading `stream.read(4096)` (chunk-based rather than `readline()` so lines > 64 KiB never trigger `asyncio.LimitOverrunError`) into bounded ring buffers (`collections.deque(maxlen=50)` for stderr and `deque(maxlen=50)` for stdout, clamping individual stored lines to 512 chars).
   - For startup health verification, replace `await asyncio.sleep(0.5)` with `try: await asyncio.wait_for(self.process.wait(), timeout=0.5) except asyncio.TimeoutError: pass` (fails fast on immediate crash while still waiting 0.5 s for healthy cores).
   - If `self.process.returncode is not None` after startup wait:
     - Await drain tasks to EOF (bounded 1 s timeout, then cancel if stuck), build `error_msg = stderr_text or stdout_text or "Unknown error"`.
     - **Full failure cleanup:** cancel/clear drain tasks, unlink `config_file` if it exists, and reset `self.process = None`, `self.process_id = None`, `self.config_file = None` before returning `PROCESS_START_FAILED`. Apply the same cleanup in the `except Exception` and `BINARY_NOT_FOUND` / `BINARY_NOT_EXECUTABLE` branches (removing `config_file` when owned/present).
   - In `stop()`: after terminating/killing and awaiting `self.process.wait()`, cancel and await all drain tasks (`asyncio.gather(..., return_exceptions=True)`), remove `self.config_file`, and clear process/config/buffer references.
   - Add a regression test spawning a fake core that writes > 256 KiB continuously to stdout+stderr without blocking or exiting, verifying the core stays alive and `stop()` cleanly cancels drain tasks and removes the `0o600` config file.

---

#### 1.4 Importer, Update Checker & Exporter Hardening

**Files:** `py_modules/backend/src/net_env.py`, `py_modules/backend/src/importer.py`, `py_modules/backend/src/update_checker.py`, `py_modules/backend/src/exporter.py`, `py_modules/backend/src/singbox_import.py`, `py_modules/backend/src/config_parser.py`, `main.py`, `tests/test_importer.py`, `tests/test_update_checker.py`, `tests/test_exporter.py`, `tests/test_singbox_import.py`, `tests/test_config_parser.py`.

1. **Shared `read_capped()` helper (`net_env.py`, `importer.py`, `update_checker.py`):**
   - Move `_read_capped(stream, max_bytes)` from `importer.py:90-107` into `net_env.py` as `read_capped(stream, max_bytes)` and alias `_read_capped = read_capped` in `importer.py` (preserving existing `tests/test_importer.py:378-395` imports).
   - Update `update_checker.py:100` from `raw = await resp.content.read(_MAX_BODY_BYTES + 1)` to `raw = await read_capped(resp.content, _MAX_BODY_BYTES)` so multi-chunk GitHub release JSON is never truncated.

2. **Hardened `_fetch_via_curl()` (`importer.py:174-237`):**
   - Reject URLs containing `\r`, `\n`, or `\x00` before spawning `curl` (prevents config-file directive injection).
   - Add flags to `argv`: `"--proto", "=http,https"`, `"--proto-redir", "=http,https"`, `"--max-redirs", "5"`, `"--config", "-"`. Remove `"--", url` from `argv` so subscription credentials never appear in `/proc/<pid>/cmdline`.
   - Pass the URL via `proc.stdin` formatted per curl's config quoting rules (`\` → `\\`, `"` → `\"`): `f'url = "{escaped}"\n'.encode("utf-8")`, then drain and close `proc.stdin`.
   - Read `proc.stdout` incrementally using `read_capped(proc.stdout, _MAX_BODY_BYTES + _MAX_HEADER_BYTES)` (`_MAX_HEADER_BYTES = 64 * 1024`), bounded by `asyncio.wait_for(..., timeout + 5)`.
   - If `len(raw) > _MAX_BODY_BYTES + _MAX_HEADER_BYTES`, on `asyncio.TimeoutError`, or on any exception while `proc.returncode is None`: `try: proc.kill() except ProcessLookupError: pass; await proc.wait()` (never leak zombie curl processes or OOM on chunked streams).
   - Still enforce `len(body) <= _MAX_BODY_BYTES` after `_split_curl_output(raw)`.
   - Update `tests/test_importer.py:330-351` `_captured_curl_call` stub `_Proc` to provide `stdin`, `stdout`, `wait`, `kill`, and add unit tests for argv redaction, `--proto`/`--proto-redir`/`--max-redirs`, control-char rejection, chunked oversize abort+reap, and timeout kill+wait.

3. **IPv6 literal host bracketing (`exporter.py`, `singbox_import.py`, `config_parser.py`):**
   - Add `_format_uri_host(host: str) -> str` in `exporter.py` and `singbox_import.py`: strip any existing `[`/`]`, then wrap in `f"[{bare}]"` if `":" in bare`.
   - Use `_format_uri_host(host)` in all URL-authority builders (`_vless_link`, `_trojan_link`, `_shadowsocks_link`, `_socks_link`, `_hysteria2_link`, `_tuic_link`).
   - **Important VMess exception:** `_vmess_link` emits JSON (`{"add": host, ...}`), NOT a URL authority; `config_parser._parse_vmess()` validates `"add"` via `ip_address(host)` which rejects brackets. Keep bare unbracketed IPv6 (`host.strip("[]")`) in VMess `"add"`.
   - In `config_parser.py:376` (legacy `ss://base64(method:password@host:port)`), strip surrounding brackets (`if host.startswith("[") and host.endswith("]"): host = host[1:-1]`) before `validate_hostname(host)`.
   - Add IPv6 round-trip tests across all 7 protocols in `test_exporter.py`, IPv6 outbound tests in `test_singbox_import.py`, and bracketed legacy `ss://` test in `test_config_parser.py`.

4. **`core_rejection_reason()` across all bulk import paths (`importer.py`, `config_parser.py`):**
   - Add `_filter_compatible_nodes(nodes)` in `importer.py` and apply it to: (a) fetched subscription URLs (`importer.py:343`), (b) pasted sing-box JSON (`importer.py:366`), and (c) pasted base64 subscriptions (`importer.py:405`).
   - **Mixed-subscription policy:**
     - Keep every node where `core_rejection_reason(node) is None`; count rejected nodes as `skipped` and retain `first_reason`.
     - If `compatible` is non-empty: import all compatible nodes (1 bad node never breaks a 50-node subscription!), include `"skippedCount": skipped` in the result when `skipped > 0` (also forwarded by `main.py:import_vless_config` when present), and log the skipped count (no URL/credentials).
     - If `nodes` was non-empty but **all** nodes were rejected (`not compatible`): fail the import with `{"success": False, "error": first_reason}` so the user sees the exact actionable reason.
   - Update `config_parser.py:821` (`validate_share_link` for pasted base64 subscriptions): if `sub_nodes = parse_subscription(url)` is non-empty, return `(False, first_reason)` when every node is rejected by `core_rejection_reason()`, and `(True, None)` when at least one node is compatible.

---

#### 1.5 Connection Concurrency & Lifecycle Reliability (`main.py`, `supervisor.py`, `connection_manager.py`)

**Files:** `main.py`, `py_modules/backend/src/supervisor.py`, `py_modules/backend/src/connection_manager.py`, `py_modules/backend/src/kill_switch.py`, `tests/test_supervisor.py`, `tests/test_plugin_lifecycle.py` *(new)*.

1. **Deadlock-free locking architecture (`main.py`):** *(coordinator call)*
   - Add three dedicated, lazily initialized locks on `Plugin` (safe when `Plugin()` is instantiated without `_main()`, and per-instance so tests across separate `asyncio.run()` loops never share a bound lock):
     - `_get_connection_lock(self) -> asyncio.Lock`: serializes all short local connection/firewall/TUN/profile state transitions. **Never held during slow binary downloads.**
     - `_get_binary_lock(self) -> asyncio.Lock`: serializes `_ensure_xray_binary()`, `redownload_xray_binary()`, and `_ensure_singbox_binary()`. **Never acquires `_connection_lock`.**
     - `_get_lan_lock(self) -> asyncio.Lock`: serializes `set_lan_access` + `_start_import_server`.
   - Extract internal helpers `_connect_locked(self)` and `_disconnect_locked(self)` so callers already holding `_connection_lock` never re-enter it:
     - `toggle_connection(enable)` → see item 2 below (handles pre-lock binary ensure & fast-fail guard before acquiring `_connection_lock` for `_connect_locked()` / `_disconnect_locked()`).
     - `set_active_profile(profile_id)` → ensures required binary for the target profile if needed, then acquires `_get_connection_lock()`, checks `was_connected`, updates `profile_store.set_active(profile_id)`, and if `was_connected`, calls `await self._disconnect_locked()` then `await self._connect_locked()`.
     - `remove_profile(profile_id)` and `reset_vless_config()` → acquire `_get_connection_lock()` so neither can race a live connect/disconnect.
     - `handle_resume()` → acquires `_get_connection_lock()`.
     - `deactivate_kill_switch()`, `toggle_kill_switch(enabled)`, and `toggle_tun_mode(enabled)` → all acquire `_get_connection_lock()` so they cannot interleave with supervisor `on_crash`/`restart` or `toggle_connection`. In addition, `deactivate_kill_switch()` ("Unblock") calls `await self._stop_supervisor()` (before/while tearing down the kill switch) so the supervisor cannot silently reconnect after the user explicitly unblocked traffic.
     - Supervisor callbacks (`on_crash`, `restart`, `on_gave_up`) → each acquires `async with self._get_connection_lock():` (note: `wait_for_exit` does **not** hold the lock; `restart` verifies `self._supervisor is current_supervisor` after acquiring the lock so a superseded supervisor cannot overwrite a new connection).

2. **Non-blocking binary download, fast-fail overlapping connect & cancellable disconnect (`main.py`):** *(coordinator call)*
   - Track `self._connect_in_progress: bool` and `self._pending_binary_task: Optional[asyncio.Task]` on `Plugin`.
   - **`toggle_connection(True)`:**
     1. **Fast-fail before taking `_connection_lock`:** If `getattr(self, "_connect_in_progress", False)` or `self._get_connection_lock().locked()`, immediately return `create_error_response(ErrorCode.CONNECTION_ACTIVE, "Connection attempt already in progress.")` so overlapping taps fail fast instead of queueing behind a long connect/download.
     2. **Ensure core binary *outside* `_connection_lock`:** Set `self._connect_in_progress = True` in a `try/finally` block. Inspect stored config to determine `required_core` (`"sing-box"` vs `"xray"`). If a binary download/check is required (`sing-box` missing or `_xray_ensure_task` still running / `xray-core` missing), await it via a cancellable `self._pending_binary_task` (serialized by `_get_binary_lock()`). If `self._pending_binary_task` is cancelled (by Disconnect or `_unload`), reset state cleanly and return without starting any core.
     3. **Acquire `_connection_lock` and run `_connect_locked()`:** Re-read config and state inside the lock (in case settings changed during download). If `connection_state.status == ConnectionStatus.CONNECTED`, return idempotent success. If stale `ConnectionStatus.CONNECTING` is somehow observed *after* acquiring `_connection_lock` with no running core (`not active_core_manager.is_running()`), recover cleanly by proceeding with connect rather than permanently blocking until reboot.
   - **`toggle_connection(False)`:**
     1. Before taking `_connection_lock`, cancel and await any active `self._pending_binary_task` (so clicking Disconnect during a slow sing-box/xray download cancels immediately instead of blocking up to 300 s!).
     2. Acquire `async with self._get_connection_lock():` and run `await self._disconnect_locked()`.

3. **Pure read-only `get_connection_status()` (`main.py:1687-1740`):**
   - Remove the entire `if not active_core_manager.is_running(): ...` crash-handling block (`main.py:1703-1738`) so polling never activates the kill switch, removes routes, or calls `active_core_manager.stop()` (which raced `XraySupervisor` and deleted `manager.config_file` mid-restart). `get_connection_status()` simply returns `get_connection_state().to_dict()`. `XraySupervisor` is the sole crash owner.

4. **Startup boot reconciliation (`connection_manager.py:127-156`, `main.py:216-218`, `kill_switch.py`):**
   - In `load_connection_state_from_settings(settings)`:
     - Reset transient live states (`"connected"`, `"connecting"`) to `ConnectionStatus.DISCONNECTED` and persist `{"status": "disconnected"}` back to `settings` (no core process can survive a backend start).
   - Expose `async def is_chain_hooked(self) -> bool` on `KillSwitch` (public wrapper over `_chain_still_hooked()`).
   - In `main.py:_main()`, after `load_connection_state_from_settings(settings)`:
     - Purge stale config files (`purge_stale_configs()`).
     - Reconcile persisted `BLOCKED`: if `status == ConnectionStatus.BLOCKED` (or `killSwitch.isActive` is `True` in settings) and `not await kill_switch.is_chain_hooked()` (e.g., after a full Steam Deck reboot cleared iptables rules, or after a clean `_unload` which always deactivates the kill switch), reset connection state to `DISCONNECTED` and `killSwitch.isActive = False` in settings. If the firewall chain *is* still hooked (which happens after an unclean backend crash or `SIGKILL`), preserve `BLOCKED` so "Unblock traffic" stays visible.

5. **Deadlock-free unconditional teardown in `_unload()` and `_uninstall()` (`main.py:499-572`):** *(coordinator call)*
   - Execute in strict two-phase order in **both** `_unload()` and `_uninstall()` so neither can deadlock against an in-flight download or HTTP handler:
     - **Phase 1 (BEFORE acquiring `_connection_lock`):**
       1. `await self._stop_supervisor()`
       2. Cancel and await background/download tasks: `_refresh_task`, `_xray_ensure_task`, `_pending_binary_task`
       3. Stop `_import_runner` (`if self._import_runner is not None: await self._import_runner.cleanup(); self._import_runner = None`) — because `_connection_lock` is not yet held and any pending download task was just cancelled, in-flight HTTP handlers like `POST /api/v1/connection` finish cleanly instead of deadlocking `runner.cleanup()`.
     - **Phase 2 (`async with self._get_connection_lock():`):**
       1. Clear system proxy unconditionally (updating `systemProxy["enabled"] = False` in settings).
       2. Remove TUN route and cleanup TUN interface unconditionally (never gated on `status == CONNECTED`).
       3. Stop **both** `xray_manager` and `singbox_manager` defensively (`for core in (xray_manager, singbox_manager): ...`).
       4. Reset `connection_state.set_disconnected()` and persist `"disconnected"` if previously active.
       5. Call `await kill_switch.deactivate()` unconditionally.

6. **Supervisor `restart()` & `on_gave_up()` reliability (`main.py:1245-1314`, `supervisor.py:104-107`):**
   - In `restart()`: if `tun_mode` and `not route_result.get("success")`, log the error, call `await manager.stop()`, leave the kill switch **active** (do not set `CONNECTED` or deactivate kill switch!), and `return False`.
   - In `supervisor.py:104-107`: log caught exceptions from `self._restart()` using exception type only (`print(f"Xray Decky Plugin: supervisor restart attempt {attempt} failed: {type(e).__name__}")`).
   - In `on_gave_up()`: clear system proxy (`await system_proxy_manager.clear_system_proxy()` and clear `systemProxy["enabled"]`), remove TUN route + cleanup interface if `tun_mode`, reset `traffic_stats.reset()`, stop `manager`, and persist `"blocked"` (if kill switch active) or `"error"`.

7. **Dead code & unused RPC removal (`main.py:573-605`, `1553-1576`):**
   - Delete dead lines `main.py:1553-1576` (checked `connection_state.xray_process_id` immediately after `connection_state.set_disconnected()` cleared it to `None`; intentional disconnect never engages the kill switch). Preserve `"blocked"` status only if `kill_switch_pref.get("isActive", False)` was already true.
   - Remove the 4 unused raw settings RPCs (`settings_read`, `settings_commit`, `settings_getSetting`, `settings_setSetting` at `main.py:573-605`), verified zero callers anywhere in `src/`, `defaults/`, `py_modules/`, or `tests/`.

---

### Part 2 — PR 2.2: `perf/wave2-battery-polling-ui-fixes` (Steam Deck Battery, Polling & Critical QAM/Admin Fixes)

#### 2.1 Backend Battery & Event-Loop Performance

**Files:** `py_modules/backend/src/tun_manager.py`, `py_modules/backend/src/stats.py`, `py_modules/backend/src/profile_store.py`, `py_modules/backend/src/net_env.py`, `py_modules/backend/src/update_checker.py`, `main.py`, `tests/test_tun_manager.py`, `tests/test_stats.py`, `tests/test_profile_store.py`, `tests/test_net_env.py`, `tests/test_update_checker.py`, `tests/test_plugin_latency.py`.

1. **Zero-subprocess TUN privilege checks & safe route management (`tun_manager.py`, `main.py:1056-1186`):**
   - Add `_PRIVILEGE_CACHE_TTL = 3600.0` and `_CAP_NET_ADMIN_BIT = 12` to `tun_manager.py`.
   - Replace `_test_tun_creation`, `_test_ip_command`, and `_test_tun_device_access` in `TUNManager.check_privileges(self, force: bool = False, monotonic=time.monotonic)`:
     1. If `not force` and `self.last_check is not None` and `(monotonic() - self.last_check) < _PRIVILEGE_CACHE_TTL`: return cached result (`{"hasPrivileges": self.has_privileges, "method": "cached"}`).
     2. Verify `/dev/net/tun` exists (`os.path.exists("/dev/net/tun")`). If missing: record `has_privileges = False`, `last_check = monotonic()`, return `{"hasPrivileges": False, "error": "TUN device /dev/net/tun not found.", "errorCode": "PRIVILEGES_INSUFFICIENT"}`.
     3. Check effective `CAP_NET_ADMIN`: read `/proc/self/status`, parse `CapEff:` hex mask, test `bool(cap_eff & (1 << 12))` (method `"cap_net_admin"`). If `/proc/self/status` is unreadable (non-Linux dev env), fall back to `os.geteuid() == 0` (method `"root"`). Never fall back to unprivileged `ip link show` or `open("/dev/net/tun")`!
     4. Store `self.has_privileges` and `self.last_check = monotonic()`.
   - In `main.py`:
     - `check_tun_privileges()` calls `await tun_manager.check_privileges(force=True)` and persists `hasPrivileges`, `privilegeCheckAt`, and `privilegeError`.
     - `get_tun_mode_status()` re-checks privileges **only** when `tun_manager.last_check is None` or `tun_pref.get("privilegeCheckAt", 0) < time.time() - 3600` (caching both `True` and `False` — never re-probing every 2 s when `has_privileges` is `False`). Whenever it does check, persist `hasPrivileges` and `privilegeCheckAt` into `tunMode` settings and `commit()` once.
     - `toggle_tun_mode(enabled)` (under `_get_connection_lock()`) calls `await tun_manager.check_privileges(force=True)` when `enabled` is `True` and persists `privilegeCheckAt` alongside `hasPrivileges`.
   - In `tun_manager.py` route management: *(coordinator call on `ip route add`)*
     - Extract helper `_run_ip(self, *args: str, timeout: float = 5.0) -> Tuple[int, bytes, bytes]` using `asyncio.wait_for(proc.communicate(), timeout=timeout)` and `proc.kill(); await proc.wait()` on timeout (used by `_default_route_devices`, `setup_system_route`, `ensure_system_route`, `remove_system_route`).
     - In `setup_system_route()`:
       - Poll `os.path.exists(f"/sys/class/net/{dev}")` (up to 20× @ 0.25 s) instead of spawning 20 `ip link show` subprocesses.
       - **Keep `ip route add default dev <dev> metric 100`** — do **NOT** use `ip route replace`, because NetworkManager assigns metric `100` to wired Ethernet on a docked Steam Deck and IPv4 route replacement keys on `(prefix, tos, metric)`, which would silently delete the physical Ethernet default route!
       - If `ip route add` fails and `"file exists"` appears in `stderr.lower()`, verify via `ip route show default dev <dev>`: treat as `{"success": True}` (setting `self._route_added = True`) **only** when `stdout.strip()` is non-empty (confirming an existing `xray0` default route). If empty (another device holds metric 100, e.g., wired Ethernet), fail loudly with the original error. *(Full metric/IPv6 redesign is deferred to Wave 3.)*
     - In `remove_system_route()`: remove the `if not self._route_added: return {"success": True}` gate (`tun_manager.py:335-336`) so `ip route del default dev xray0` always executes even after a plugin reload where `_route_added` started `False`.
   - **Test updates:** Update `tests/test_tun_manager.py` `_FakeProcess` to implement `communicate()` and `kill()`, update `test_missing_route_is_restored` / `test_restore_failure_reported` to patch `os.path.exists` for `/sys/class/net/xray0` (keeping `["ip", "route", "add", ...]`), and add tests for: `"File exists"` with `xray0` route present → success, `"File exists"` with `xray0` route absent (Ethernet metric 100 collision) → failure, `check_privileges()` (`CapEff` bit 12 on/off, missing `/dev/net/tun`, TTL caching, `force=True`), and `remove_system_route()` with `_route_added == False`.

2. **`TrafficStats` lock, 1.5 s TTL cache & timeout reaping (`py_modules/backend/src/stats.py`):**
   - In `query_totals()`: track `process = None` outside `try`; on `asyncio.TimeoutError` or `asyncio.CancelledError`, kill and await `process.wait()` (ignoring `ProcessLookupError`), re-raising `CancelledError`.
   - In `TrafficStats.__init__(self, cache_ttl: float = 1.5)`: add lazy `_get_lock()`, `_cached_sample`, and `_cached_at` (all cleared in `reset()`).
   - Inside `sample()`: acquire `async with self._get_lock():`; if `_cached_sample is not None` and `(monotonic() - _cached_at) < self._cache_ttl`, return a copy of `_cached_sample` without spawning `xray api statsquery`. Otherwise query once, compute speed delta, update `_last` + cache, and return a copy.
   - **Existing test impact:** `tests/test_stats.py:92` (`test_sample_clamps_counter_reset_and_reset_clears_baseline`) advances `clock["t"] += 1.0`, which falls inside the 1.5 s cache TTL. Update line 92 to `clock["t"] += 2.0` (matching the 2 s QAM poll), add `kill()`/`wait()` to `_FakeProcess`, and add tests for cache hit (< 1.5 s), cache miss (≥ 1.5 s), concurrent `asyncio.gather(sample(), sample())` spawning only 1 subprocess, and timeout reaping.

3. **Non-blocking `_main()` binary self-heal (`main.py:203-228`):**
   - In `_main()`: reconcile connection state, purge stale configs, and start the HTTPS import/admin server **first**, then schedule `self._xray_ensure_task = asyncio.create_task(self._ensure_xray_binary())` (do not block `_main()` on a potential 300 s offline download), and start `_refresh_task`.
   - `_ensure_xray_binary()`, `redownload_xray_binary()`, and `_ensure_singbox_binary()` are serialized under `_get_binary_lock()` (never under `_connection_lock`), and `toggle_connection(True)` awaits any pending `_xray_ensure_task` / missing-binary download outside `_connection_lock` via the cancellable `_pending_binary_task` established in §1.5.2.
   - `_unload()` and `_uninstall()` cancel and await `_xray_ensure_task` in Phase 1 (before acquiring `_connection_lock`).

4. **Batched latency persistence (`profile_store.py`, `main.py:937-938`):**
   - Add `ProfileStore.set_latencies(self, results: Dict[str, Optional[int]]) -> None`: no-op if `results` is empty; call `_load()` once, update matching items with one `int(time.time())` timestamp, and call `_save(data)` once if any profile matched.
   - Make `ProfileStore.set_latency(profile_id, latency_ms)` delegate to `self.set_latencies({profile_id: latency_ms})`.
   - Update `main.py:937-938` to call `profile_store.set_latencies(results)`.
   - Add commit-count assertion (`settings.commits == 1` for N profiles) in `tests/test_profile_store.py`.

5. **SSL context caching, parallel update checks & async offloading (`net_env.py`, `update_checker.py`, `main.py`):**
   - Decorate `net_env.client_ssl_context()` with `@lru_cache(maxsize=1)`. Update `tests/test_net_env.py` to call `net_env.client_ssl_context.cache_clear()` around patched tests (mirroring existing `system_ca_bundle.cache_clear()`).
   - In `update_checker.py`: parallelize `check_core_updates()` via `asyncio.gather` and parallelize all 3 requests (plugin + 2 cores) in `check_updates()` via a single `asyncio.gather(...)` while preserving output order `[plugin, xray-core, sing-box]`.
   - In `main.py`: offload `ensure_cert_key` (`main.py:254`) and `_get_lan_ip` (`main.py:676, 697`) via `await asyncio.to_thread(...)`.

---

#### 2.2 QAM React Fixes & Polling (`src/`)

**Files:** `src/components/StatusDisplay.tsx`, `src/hooks/usePluginPanelState.ts`, `src/types/ui.ts`, `src/index.tsx`, `src/components/layouts/ConfiguredLayout.tsx`, `src/components/AdminPanelBlock.tsx`, `src/components/QRImportBlock.tsx`, `src/components/ConnectionToggle.tsx`, `src/components/ServerPicker.tsx`, `src/services/api.ts`, `src/utils/i18n.ts`.

1. **`StatusDisplay.tsx`:**
   - Call `const isVisible = useQuickAccessVisible();` from `@decky/ui` and gate the stats effect on `if (status !== 'connected' || !isVisible) return;`.
   - Switch `setInterval` to sequential `setTimeout` (`poll()` → schedule next `STATS_POLL_MS` only if `!cancelled`).
   - Remove the `eslint-disable-next-line react-hooks/set-state-in-effect` `setSpeeds(null)` effect: store `{ sessionKey: connectedAt ?? null, down, up, total }` in state and derive `const visibleSpeeds = status === 'connected' && speeds?.sessionKey === (connectedAt ?? null) ? speeds : null;`.
   - Fix `formatUptime` (`StatusDisplay.tsx:103`): change `if (!seconds) return '';` to `if (seconds == null || seconds < 0) return '';` so `uptime === 0` renders `"0s"`.

2. **`usePluginPanelState.ts`, `src/types/ui.ts`, `src/index.tsx`:**
   - Fix StrictMode `isMountedRef` (`usePluginPanelState.ts:97-101`): set `isMountedRef.current = true;` inside the `useEffect` body before returning the cleanup `() => { isMountedRef.current = false; }`.
   - Replace `setInterval` (`usePluginPanelState.ts:151-155`) with sequential `setTimeout` (no overlapping polls if an RPC takes > 2 s).
   - Remove unused `lastUpdatedAt` from `usePluginPanelState.ts` and `PluginPanelState` (`src/types/ui.ts:46`), and shallow-compare previous vs next `ConnectionState`, `OptionsState`, and `VLESSConfig` in state setters so identical 2 s polls trigger zero React re-renders.
   - Guard `applyConfigResult` (`usePluginPanelState.ts:103-107`): add `success?: boolean; error?: string;` to `GetConfigResponse` (`src/services/api.ts:45-48`) and ignore error payloads (`if (result.success === false || typeof result.exists !== 'boolean') return;`) so transient backend errors never flip `configExists` to `false` and kick the user to `SetupLayout`.
   - Add `tunInterface?: string | null` to `OptionsState` (`src/types/ui.ts:31-38`), populate from `tunResult.tunInterface ?? null` in `usePluginPanelState.ts`, and include in shallow comparison.
   - Track `configVersion` (numeric state counter, exposed on `PluginPanelState`) incremented on `vless_config_updated` event, successful `saveConfig`, and successful `resetConfig`. Pass `configVersion` from `src/index.tsx` → `ConfiguredLayout` → `<ServerPicker refreshKey={configVersion} />`.
   - Error & timer safety: wrap `importVLESSConfig(trimmed)` in `saveConfig` with `try/catch` returning `{ success: false, error: t('common.netErr') }`; add `catch` in `src/index.tsx:handleSave`, store the 3 s success timeout in a `useRef`, clear before scheduling, and clear on unmount.

3. **`ConfiguredLayout.tsx`:**
   - Delete `TAB_IDS`, `goPrev`, `goNext`, and the global `window.addEventListener('keydown')` `useEffect` (`ConfiguredLayout.tsx:33, 125-152`) so arrow keys work normally inside dropdowns, popovers, toggles, and Steam QAM navigation; keep the scoped `<Focusable {...{ 'flow-children': 'right' }} style={tabRowStyle}>` tab bar.
   - Pass `refreshKey={configVersion}` to `<ServerPicker />` (`line 195`) and `tunInterface={options.tunInterface}` to `<TUNModeToggle />` (`line 235`).

4. **`AdminPanelBlock.tsx`, `QRImportBlock.tsx`, `src/services/api.ts`:**
   - Update `ImportServerUrlResponse` and `AdminPanelUrlResponse` in `src/services/api.ts` with optional `success?: boolean; error?: string;` and `allowLan?: boolean;` (on both).
   - In both components, validate `if (!res || res.success === false || !res.baseUrl || !res.path)` (and `!res.token` in `AdminPanelBlock`) before calling `setUrlInfo`, setting `error` cleanly instead of throwing `TypeError` on `urlInfo.baseUrl.replace(...)`.
   - Fix `AdminPanelBlock.tsx:33-56` unmount race by tracking `isMountedRef` (reset `true` in `useEffect`, `false` on cleanup) and checking `if (!isMountedRef.current) return;` **after** every `await` in `fetchUrl()` and `handleLanToggle()`.
   - Add `marginSize={4}` to `<QRCodeSVG>` in both `AdminPanelBlock.tsx:140` and `QRImportBlock.tsx:101` (verified supported in `qrcode.react@4.2.0`).
   - In `QRImportBlock.tsx`: compute `const lanAllowed = urlInfo.allowLan !== false;`; hide `<QRCodeSVG>` when `!lanAllowed` and display `t('admin.lanOffNote')` (mirroring `AdminPanelBlock.tsx:124-142`).

5. **`ConnectionToggle.tsx`:**
   - Track `pendingEnable: boolean | null` in state (set to `nextEnabled` before `await onToggle(nextEnabled)`, reset to `null` in `finally`).
   - Update loading description (`ConnectionToggle.tsx:26-28`): `const connecting = pendingEnable ?? status === 'connecting'; return connecting ? t('conn.connecting') : t('conn.disconnecting');`.

6. **`ServerPicker.tsx` & `src/utils/i18n.ts`:**
   - Add `isMountedRef` (reset `true` in `useEffect`, `false` in cleanup) guarding every `setState` after `await` in `load()`, `handleSelect()`, and `handlePing()`.
   - Address PR #101 non-blocking nits: use `setError(t('servers.pingFailed'))` instead of raw English `result.error || ...` (`ServerPicker.tsx:109`), memoize `dropdownOptions` with `useMemo(..., [profiles])` (`ServerPicker.tsx:129-147`), and remove unused `'servers.menuLabel'` from both `en` and `ru` in `src/utils/i18n.ts` (`lines 44, 198`).

---

#### 2.3 Web Admin Panel Critical Fixes & Tests (`defaults/static/admin.js`, `admin.css`, `tests/frontend/`)

**Files:** `defaults/static/admin.js`, `defaults/static/admin.css`, `eslint.config.mjs`, `tests/frontend/admin-panel-boot.test.ts`.

1. **Fix 401 infinite re-polling → 429 lockout (`admin.js:1128-1161`):**
   - Add `polling: false` and `pollGen: 0` to `state`.
   - In `stopPolling()`: `state.polling = false; state.pollGen++; clearTimeout(state.pollTimer); state.pollTimer = null;`.
   - Add a shared `handleUnauthorized(message)` helper: calls `stopPolling()`, sets `state.token = null`, removes `TOKEN_KEY` from `sessionStorage`, calls `showLocked(message)`.
   - In `poll()`: on `res.status === 401`, call `handleUnauthorized(t('lock.expired'))` and return. On `res.status === 429`, call `stopPolling()` and show `toast(res.data.error || t('lock.rateLimited'), true)` (do not hammer the server while locked out). Also handle `401` in `fetchProfiles()` / `fetchStats()` via `handleUnauthorized(t('lock.expired'))`.
   - In `startPolling()`: call `stopPolling()`, set `state.polling = true`, capture `var gen = state.pollGen`, and in `tick()`'s `.then()`: schedule `setTimeout(tick, POLL_INTERVAL_MS)` **only** when `state.polling && gen === state.pollGen && !document.hidden`.

2. **Visibility pause & request timeouts (`admin.js:468-487`, `1144-1161`):**
   - Register `document.addEventListener('visibilitychange', ...)`:
     - When `document.hidden` is `true`: `clearTimeout(state.pollTimer); state.pollTimer = null;` (keep `state.polling = true` so returning to the tab resumes).
     - When `document.hidden` becomes `false` and `state.polling && state.token`: bump `state.pollGen` and run an immediate `tick()`.
   - Add tiered timeouts in `api(path, options)`:
     - Default timeout `POLL_TIMEOUT_MS = 10000` (10 s) for `/api/v1/status`, `/api/v1/stats`, and quick endpoints.
     - Higher timeout (`ACTION_TIMEOUT_MS = 60000`) passed via `options.timeoutMs` for long-running endpoints (`/api/v1/profiles/ping`, `/api/v1/subscription/refresh`, `/api/v1/import`, `/api/v1/updates`, `/api/v1/connection`, `/api/v1/profiles/activate`).
     - Use `AbortSignal.timeout(ms)` when available, falling back to `new AbortController()` + `setTimeout`/`clearTimeout` (clearing the timer in `.then`/`.catch` so no timers leak). Add `AbortController` and `AbortSignal` to `eslint.config.mjs` `defaults/static/**/*.js` globals.

3. **Eliminate invalid nested `<button>` in `renderProfiles()` (`admin.js:740-829`, `admin.css:660-764`):**
   - Replace `<button class="server-row">` with `<div class="server-row">` (carrying `.active` when `profile.id === activeId`).
   - Inside `<div class="server-row">`, render two sibling `<button type="button">` elements:
     1. `<button type="button" class="server-select">` containing `chips`, `main`, and `latencyBadge(profile)`, with `aria-label={t('servers.activate', ...)}` and `aria-current="true"` when `profile.id === activeId`.
     2. `<button type="button" class="server-delete">` (sibling, never nested), with `aria-label={t('servers.remove')}`.
   - Update `defaults/static/admin.css`: `.server-row` remains the styled flex card container; `.server-select` gets `flex: 1; min-width: 0; display: flex; align-items: center; gap: 12px; padding: 12px 14px; background: transparent; border: none; color: inherit; font: inherit; text-align: left; cursor: pointer;` plus `:focus-visible`; `.server-delete` preserves ≥ 44 px hit area and `:focus-visible`.
   - Harden `server-delete` click handler: guard against `state.busy`, disable button during request, route through `withBusy(...)` or add `.catch(() => toast(t('toast.netErr'), true))` and re-enable on error.

4. **`tokenForm` 429/error handling & storage safety (`admin.js`):**
   - Add `'lock.rateLimited'` to **both** `en` and `ru` dictionaries in `admin.js` (using exact 6-space indentation so `admin-panel-contract.test.ts:30` matches it!).
   - In `els.tokenForm` submit handler (`admin.js:1269-1286`): disable the unlock button while in flight, distinguish `429` (`showLocked(res.data.error || t('lock.rateLimited'))`) from `401` (`showLocked(t('lock.rejected'))`), catch network errors (`showLocked(t('toast.netErr'))`), and clear `state.token = null` on any failure.
   - Add `storageGet` / `storageSet` / `storageRemove` helpers wrapped in `try/catch` and use them for all `localStorage` and `sessionStorage` calls in `admin.js`.

5. **New Vitest tests (`tests/frontend/admin-panel-boot.test.ts`):**
   - Add fake-timer tests verifying:
     1. `401` on `/api/v1/status` stops polling completely (advancing 15 s produces zero additional `fetch` calls) and clears `sessionStorage` + in-memory token.
     2. `429` on `tokenForm` submit displays the rate-limit error (not "token rejected") and re-enables the submit button.
     3. `document.visibilitychange` (`hidden = true`) pauses polling across 15 s and resumes immediately when `hidden = false`.
     4. `renderProfiles()` renders zero nested `<button>` elements (`doc.querySelectorAll('button button').length === 0`), sets `aria-current="true"` on the active `.server-select`, and keeps `.server-delete` as a sibling button.
     5. Boot succeeds cleanly when `localStorage` / `sessionStorage` throw `SecurityError`.

---

### Part 3 — PR 2.3: `chore/wave2-scripts-and-bundle` (Shell Scripts Hardening & Frontend Bundle Optimization)

#### 3.1 Shell Scripts Hardening (ShellCheck-clean)

**Files:** `defaults/recover.sh`, `scripts/install-xray-decky.sh`, `scripts/Install-Xray-Decky.desktop`, `scripts/setup-decky-restart.sh`, `scripts/README.md`.

All `.sh` changes must pass `shellcheck *.sh scripts/*.sh defaults/recover.sh` with zero warnings.

1. **`defaults/recover.sh`:**
   - Stop both cores: add `pkill -x sing-box 2>/dev/null || true` right after `pkill -x xray-core 2>/dev/null || true`.
   - Resolve `$TARGET_USER="${SUDO_USER:-deck}"`, `$TARGET_UID="$(id -u "$TARGET_USER" 2>/dev/null || true)"`, and `$TARGET_HOME="$(getent passwd "$TARGET_USER" | cut -d: -f6 || true)"`.
   - **Purge leftover credential config files across both `/tmp` and persistent Decky runtime dirs:** *(coordinator call)*
     - Clean `/tmp/xray-config-*.json`, `/tmp/singbox-config-*.json`, and `/tmp/xray-decky-*/*-config-*.json`.
     - When `TARGET_HOME` is non-empty, also clean `"${TARGET_HOME}/homebrew/data/xray-decky/configs/"*-config-*.json` and `"${TARGET_HOME}/homebrew/data/Xray Decky/configs/"*-config-*.json` (plus `"${DECKY_PLUGIN_RUNTIME_DIR}/configs/"*-config-*.json` if set), all best-effort `rm -f ... 2>/dev/null || true`.
   - When both `TARGET_UID` and `TARGET_HOME` are non-empty, compute `USER_RUNTIME_DIR="/run/user/${TARGET_UID}"` and `USER_DBUS="unix:path=${USER_RUNTIME_DIR}/bus"`:
     - Run `gsettings` via `sudo -u "$TARGET_USER" env "HOME=${TARGET_HOME}" "XDG_RUNTIME_DIR=${USER_RUNTIME_DIR}" "DBUS_SESSION_BUS_ADDRESS=${USER_DBUS}" gsettings set org.gnome.system.proxy mode none 2>/dev/null || true`.
     - Loop `for kw in kwriteconfig6 kwriteconfig5; do` running `"$kw" --file "${TARGET_HOME}/.config/kioslaverc" --group "Proxy Settings" --key ProxyType 0` as `$TARGET_USER` with `HOME`/`XDG_RUNTIME_DIR`/`DBUS_SESSION_BUS_ADDRESS`.
     - If either KDE tool ran and `dbus-send` exists and `"${USER_RUNTIME_DIR}/bus"` is a socket (`-S`), send the KIO reparse signal as `$TARGET_USER` with the same session env (`dbus-send --session --type=signal /KIO/Scheduler org.kde.KIO.Scheduler.reparseSlaveConfiguration "string:"`).

2. **`scripts/install-xray-decky.sh`:** *(coordinator call on staging outside `PLUGINS_DIR`)*
   - Declare global state (`tmpdir=""`, `backup_dir=""`, `install_ok=0`) at top-level scope and register a top-level `cleanup()` with `trap cleanup EXIT` (fixes the `/tmp` leak caused by `local tmpdir` going out of scope before `EXIT`).
   - Resolve `TARGET_USER="${SUDO_USER:-$(id -un)}"` and `TARGET_HOME` via `getent passwd "$TARGET_USER" | cut -d: -f6` (fallback `${HOME}`), setting `PLUGINS_DIR="${TARGET_HOME}/homebrew/plugins"` and using `sudo chown -R "${TARGET_USER}:"` so running via `sudo` still installs to the Steam Deck user's Decky directory with correct ownership.
   - Replace `curl -sSL` with `curl -fsSL --retry 3 --connect-timeout 15 --max-time 180` for both the GitHub API query and ZIP download.
   - **Stage and back up strictly inside global `$tmpdir` (never inside `$PLUGINS_DIR`):**
     - Unzip to `"${tmpdir}/extract"` and validate `"${tmpdir}/extract/${PLUGIN_NAME}"`, `plugin.json`, and `main.py` **before** touching any existing install.
     - Prepare permissions (`chmod +x` on `bin/xray-core` and `recover.sh` if present) inside `"${tmpdir}/extract/${PLUGIN_NAME}"`.
     - If `${PLUGINS_DIR}/${PLUGIN_NAME}` already exists, move it into `"${tmpdir}/backup"` (`backup_dir="${tmpdir}/backup"`).
     - Copy/move `"${tmpdir}/extract/${PLUGIN_NAME}"` into `"${PLUGINS_DIR}/${PLUGIN_NAME}"`, set `sudo chown -R "${TARGET_USER}:" "${PLUGINS_DIR}/${PLUGIN_NAME}"`, and mark `install_ok=1`.
     - In `cleanup()`: if `install_ok == 0` and `backup_dir` exists and `${PLUGINS_DIR}/${PLUGIN_NAME}` is missing/incomplete, restore `backup_dir` back to `${PLUGINS_DIR}/${PLUGIN_NAME}`; then remove `$tmpdir` (falling back to `sudo rm -rf "${tmpdir}"` if root-owned backup files remain). No stray `.new`/`.bak` directory can ever exist inside `PLUGINS_DIR` for Decky Loader to discover.
   - Remove the broken `sudo pacman -S curl unzip` advice (`install-xray-decky.sh:32` and `scripts/README.md:40`) — replace with guidance appropriate for read-only SteamOS (manual release zip install via Decky → Settings → Developer → Install Plugin from URL).

3. **`scripts/Install-Xray-Decky.desktop`:**
   - Replace `curl -sSL ... | bash` with a temp-file download + `bash "$f"` invocation so stdin remains attached to Konsole's TTY for `sudo` password prompts, plus a final `read -rp "Press Enter to close..."` pause so users can read status/errors before the terminal window closes:
     ```ini
     Exec=bash -c 'f=$(mktemp) && trap "rm -f $f" EXIT && if curl -fsSL --retry 3 --connect-timeout 15 --max-time 60 -o "$f" https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh; then bash "$f"; else echo "Failed to download installer." >&2; fi; echo ""; read -rp "Press Enter to close..."'
     ```

4. **`scripts/setup-decky-restart.sh`:**
   - Validate `PLUGIN_DIR` contains no whitespace, newlines, or sudoers metacharacters (`,`, `=`, `:`) before writing rules.
   - Write rules to `TMP_SUDOERS="$(mktemp)"` with `trap 'rm -f "$TMP_SUDOERS"' EXIT`, run `chmod 0440 "$TMP_SUDOERS"`, validate with `sudo visudo -c -f "$TMP_SUDOERS"`, and **only after validation succeeds**, install into `/etc/sudoers.d/zzz-decky-restart` via `sudo install -m 0440 -o root -g root "$TMP_SUDOERS" "$SUDOERS_FILE"`.

---

#### 3.2 Frontend Bundle & Staging Optimization

**Files:** `rollup.config.js`, `scripts/stage-plugin.sh`, `src/components/ui/icons.tsx` *(new)*, `src/index.tsx`, `src/components/layouts/ConfiguredLayout.tsx`, `src/components/ConfigImport.tsx`, `src/components/KillSwitchToggle.tsx`, `src/components/ResetConfigurationButton.tsx`, `src/components/TUNModeToggle.tsx`, `package.json`, `pnpm-lock.yaml`.

1. **Eliminate `dist/*.map` from production builds and packaged plugin (`rollup.config.js`, `scripts/stage-plugin.sh`):**
   - Verified in `node_modules/@decky/rollup/src/index.js`: `deckyPlugin(options)` calls `mergeAndConcat(options, defaultOptions)` with `defaultOptions` *second*, so passing `{ output: { sourcemap: false } }` is overwritten back to `true`.
   - In `rollup.config.js`, mutate the returned config object *after* `deckyPlugin()` when `!process.env.ROLLUP_WATCH`:
     ```js
     import deckyPlugin from '@decky/rollup';

     const config = deckyPlugin({});

     if (!process.env.ROLLUP_WATCH && config.output && !Array.isArray(config.output)) {
       config.output.sourcemap = false;
     }

     export default config;
     ```
     This keeps sourcemaps enabled during `pnpm run watch` while eliminating the 1.6 MB `dist/index.js.map` and dangling `//# sourceMappingURL=index.js.map` in production builds.
   - In `scripts/stage-plugin.sh`, add `find "$DEST/dist" -name '*.map' -delete` right after `cp -r dist "$DEST/"` so even a watch-mode build can never ship `.map` files into `deploy.sh`, `package-local.sh`, or release ZIPs.

2. **Replace `react-icons` (83 MB on disk) with `src/components/ui/icons.tsx` (~2 KB):**
   - Create `src/components/ui/icons.tsx` exporting `IconProps` (`SVGProps<SVGSVGElement> & { size?: number | string }`), `IconComponent` (`FC<IconProps>`, replacing `IconType` in `ConfiguredLayout.tsx`), and 8 clean, original MIT 24×24 geometric SVG components (default `size = '1em'`, `fill="none"`, `stroke="currentColor"`, `strokeWidth={2}`, `aria-hidden="true"`):
     - `NetworkIcon` → replaces `FaNetworkWired` (`src/index.tsx`)
     - `PlugIcon` → replaces `FaPlug` (`src/components/layouts/ConfiguredLayout.tsx`)
     - `InfoCircleIcon` → replaces `FaInfoCircle` (`src/components/layouts/ConfiguredLayout.tsx`)
     - `SlidersIcon` → replaces `FaSlidersH` (`src/components/layouts/ConfiguredLayout.tsx`)
     - `SaveIcon` → replaces `FaSave` (`src/components/ConfigImport.tsx`)
     - `PowerOffIcon` → replaces `FaPowerOff` (`src/components/KillSwitchToggle.tsx`)
     - `UndoIcon` → replaces `FaUndoAlt` (`src/components/ResetConfigurationButton.tsx`)
     - `ShieldIcon` → replaces `FaShieldAlt` (`src/components/TUNModeToggle.tsx`)
   - Remove `"react-icons"` from `package.json` `dependencies` (keeping `"version": "2.3.2"`).
   - Regenerate `pnpm-lock.yaml` using **pnpm 9** (`npx --yes pnpm@9 ...`) and verify `head -n 1 pnpm-lock.yaml` is `lockfileVersion: '9.0'` and zero references to `react-icons` remain in `src/`, `package.json`, or `pnpm-lock.yaml`.

---

## Verification Plan

Every PR is verified via TDD, local checks, GitHub Actions CI (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, and `ShellCheck` on PR 2.3), and an `@opus-rev-2` (`claude-opus-5-5-high`) review before squash-merge to `master`:

1. **PR 2.1 (`fix/wave2-backend-security-stability`):**
   - Backend: `ruff check py_modules/ tests/ main.py conftest.py` and `pytest tests/` (all existing tests updated where contracts tightened + new tests for `cert_utils`, `core_process` / pipe draining / `0o600` configs / boot purge, `import_server` rotating-token auth / pre-auth CSRF & 415 without rate-limit burn / CSP / caps, `admin_api` header-only / pre-auth CSRF & 415 / CSP / name-cap, `importer` curl stdin / chunked-cap / reap / `core_rejection_reason`, `update_checker` chunked read, IPv6 exporter / singbox / ss roundtrips, and `Plugin` connection + binary lock ordering, `deactivate_kill_switch` stopping supervisor, crash-vs-reboot `BLOCKED` reconciliation, and deadlock-free `_unload`).
   - Frontend: `pnpm run lint`, `pnpm run lint:ts`, `pnpm test` (including new `import-page-boot.test.ts` with QR `#token=` and hand-typed token fallback, plus `#token=` tests in `admin-panel-boot.test.ts`), `./scripts/package-local.sh` (verifying `static/import.js` lands in the staged zip).
   - Check `jq -r '.version' package.json` == `2.3.2` and `node scripts/seo-check.mjs --readme`.

2. **PR 2.2 (`perf/wave2-battery-polling-ui-fixes`):**
   - Backend: `ruff check py_modules/ tests/ main.py conftest.py` and `pytest tests/` (including new tests for zero-subprocess `CAP_NET_ADMIN`, `TUNManager` TTL cache, safe `ip route add` `"File exists"` handling, post-reload `remove_system_route`, `TrafficStats` lock / 1.5 s cache / timeout reap, non-blocking `_main()` + cancellable download on disconnect, `ProfileStore.set_latencies` single commit, `client_ssl_context` caching, parallel `update_checker`).
   - Frontend: `pnpm run lint`, `pnpm run lint:ts`, `pnpm test` (including new fake-timer tests in `admin-panel-boot.test.ts` for 401 stop-polling, 429 `tokenForm`, `visibilitychange` pause, no nested `<button>`, and storage error resilience), `./scripts/package-local.sh`.
   - Check `jq -r '.version' package.json` == `2.3.2`.

3. **PR 2.3 (`chore/wave2-scripts-and-bundle`):**
   - Shell scripts: `shellcheck *.sh scripts/*.sh defaults/recover.sh` passes with zero warnings; `bash -n` syntax check on all modified `.sh` scripts.
   - Lockfile & bundle:
     - `head -n 1 pnpm-lock.yaml` is `lockfileVersion: '9.0'`; `rg "react-icons" src/ package.json pnpm-lock.yaml` returns zero matches.
     - `pnpm install --frozen-lockfile` (under pnpm 9), `pnpm run lint`, `pnpm run lint:ts`, `pnpm test`, `./scripts/package-local.sh`.
     - Verify `dist/index.js` is smaller than baseline (`131,491` bytes) and `! unzip -l xray-decky-v2.3.2.zip | grep -q '\.map'`.
     - Verify `jq -r '.version' package.json` == `2.3.2` and `auto-release.yml` cleanly no-ops after merge (`Tag v2.3.2 already exists`).

---

## What's Left to the Builder

The builder has discretion over these implementation details without needing to re-consult the spec:

- Exact module name and internal structure for the shared core-process config/pipe-drain/purge helper (`core_process.py` vs private helpers shared between `xray_manager.py` and `singbox_manager.py`).
- Exact SVG path geometry in `src/components/ui/icons.tsx` (provided all 8 icons are clean, original MIT 24×24 SVGs with `size = '1em'`, `currentColor`, and `aria-hidden="true"`).
- Exact copy of new error/label strings (e.g., `import.html`/`import.js` token-entry prompt, `qr.token` in EN/RU, `lock.rateLimited` EN/RU text in `admin.js`, SteamOS missing-tool message in `install-xray-decky.sh`), provided EN/RU parity tests pass and no internal wave labels appear.
- Exact shallow-equality helper implementation in `usePluginPanelState.ts` and exact fake-timer test scaffolding in `tests/frontend/admin-panel-boot.test.ts` and `tests/frontend/import-page-boot.test.ts`.
- Exact wording of PR titles/descriptions and `CHANGELOG.md` `[Unreleased]` bullets (conventional commit prefixes, no internal wave labels).

---

## Coordinator Calls

Summary of Builder Check resolutions and design calls settled for user review:

1. **Rotating `importToken` (§1.1):** Store a dedicated 128-bit `importToken` separate from `adminToken`, read dynamically via a getter in `create_import_app`, and rotate it immediately after **every successful `POST /import`** and on **`reset_vless_config`** (`profile_store.clear()`). Prevents old setup QR URLs from ever being replayed to re-point traffic or harvest `adminUrl` after a reset.
2. **Pre-auth CSRF & Content-Type rejection (§1.1):** Reject cross-site `Sec-Fetch-Site` (`403`) and invalid `Content-Type` (`415` — required `application/json` on `POST /import` and body-bearing `/api/v1/*` POSTs; explicit non-JSON rejected on body-less `/api/v1/*` POSTs) **before** checking tokens and **without** recording rate-limit failures, preventing malicious webpages from locking out the user's IP.
3. **Deadlock-free lock ordering & cancellable binary downloads (§1.5, §2.1):** Separate `_binary_lock` from `_connection_lock` so slow binary downloads never hold `_connection_lock`; cancel in-flight binary ensure tasks on disconnect/unload; in `_unload()` and `_uninstall()`, stop the supervisor, cancel background tasks, and clean up `_import_runner` **before** acquiring `_connection_lock` for teardown. Overlapping `toggle_connection(True)` calls fail fast (`CONNECTION_ACTIVE`) before taking `_connection_lock`, while stale `CONNECTING` observed inside the lock with no running process recovers cleanly.
4. **Safe `ip route add` preserving wired Ethernet dock routes (§2.1):** Keep `ip route add default dev xray0 metric 100` (never `ip route replace`, which would overwrite NetworkManager's metric-100 Ethernet default route) and treat `"File exists"` as success **only** when `ip route show default dev xray0` confirms `xray0`'s route is present.
5. **Expanded lock coverage & "Unblock" stopping supervisor (§1.5):** Serialize `deactivate_kill_switch`, `toggle_kill_switch`, and `toggle_tun_mode` under `_connection_lock`, and have `deactivate_kill_switch` stop `_supervisor` so auto-restart cannot silently reconnect after the user explicitly unblocked traffic.
6. **Hand-typed `/import` URL fallback (§1.1):** Include a hidden-by-default token-entry form in `import.html` / `import.js` (mirroring `admin.html`'s `tokenForm`) when no `#token=` is supplied, and display the import token clearly in `QRImportBlock.tsx` alongside the URL.
7. **Persistent config directory purge (§1.3, §3.1):** Purge stale `*-config-*.json` files in `$DECKY_PLUGIN_RUNTIME_DIR/configs` (and legacy `/tmp/{xray,singbox}-config-*.json`) both during `Plugin._main()` startup and in `defaults/recover.sh`.
8. **Installer staging strictly outside `PLUGINS_DIR` (§3.1):** Stage extracted releases and temporary backups inside global `$tmpdir` (never `.new`/`.bak` inside `~/homebrew/plugins/` where Decky Loader scans for `plugin.json`), with automatic rollback and root-safe cleanup in the `EXIT` trap.
9. **Crash-only `BLOCKED` reconciliation (§1.5):** Clarified that clean `_unload` always calls `kill_switch.deactivate()`, so the keep-`BLOCKED` boot reconciliation path specifically preserves firewall protection after an unclean backend crash / `SIGKILL`, while clearing stale `BLOCKED` after a full Steam Deck reboot.
10. **CSP, caps, mixed-subscription filter, timeout tiers & dual-layer sourcemap removal (§1.1, §1.4, §2.3, §3.2):** Added `manifest-src 'self'` for `import.html:13` `site.webmanifest`; capped `client_max_size = 2 MiB`, `MAX_PROFILES = 500`, `MAX_SUBSCRIPTION_NAME_LEN = 128`; filtered mixed subscriptions cleanly instead of failing whole lists over 1 bad node; set 10 s poll / 60 s action timeouts in `admin.js`; and disabled production sourcemaps after `deckyPlugin()` in `rollup.config.js` plus stripped `*.map` in `scripts/stage-plugin.sh`.
