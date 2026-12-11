# Wave 1: CI Modernization, Dependency Cleanup & Open PR Triage — Design

**Date:** 2026-12-11
**Status:** Approved
**Wave:** 1 of 3 (CI, dependencies & contributor PR triage; Waves 2 and 3 are separate specs)

---

## Intent & Why

The repository's CI pipeline and PR queue are currently stalled by three compounding problems:

1. **Broken & noisy CI on Node 18:** `.github/workflows/ci.yml` still runs on EOL Node 18 and executes an obsolete `store-build` (`Store Build (Decky CLI)`) job even though the Decky Plugin Store declined the plugin over GPL core licensing (see `AGENTS.md`). The upstream Decky CLI builder switched internally to pnpm 12 (`12.14`–`12.26`), causing every recent PR to fail with `ERR_PNPM_IGNORED_BUILDS` (PR #108, on `esbuild@0.28.1`) or `ERR_PNPM_MINIMUM_RELEASE_AGE_VIOLATION` (PR #109, 7 packages) while running an unverified `curl`-downloaded binary under `sudo`. Meanwhile, frontend CI fans out into 7 separate jobs that each re-run `pnpm install` without `--frozen-lockfile`, `site/` is never tested on PRs at all, `shellcheck.yml` pins a floating third-party `@master` action and skips `defaults/recover.sh`, and `release.yml` still builds on Node 18 and silently skips checksum verification if `sha256` is empty.
2. **14 blocked Dependabot PRs & stale dev manifests:** Dependabot PRs #90, #94–#100, #102, #104–#106, #108, and #109 are piled up because `vitest` 5 (#95) fails on Node 18 (`rolldown` requires `node:util` `styleText`), `jsdom` 30 (#96) fails under Node 18 + Vitest 3 (`ERR_REQUIRE_ESM`), and #104–#106/#108/#109 all fail on `store-build`. Root `package.json` also carries unused/misconfigured packages (`decky-frontend-lib`, `@rollup/rollup-linux-x64-musl`, `tslib`, `@types/webpack`, and unused `@types/react-dom`), and `/site` + `pip` are missing from `.github/dependabot.yml`.
3. **Unreviewed contributor PRs:** PR #101 (`olegnsv`, focused QAM ping controls) has no CI run yet and awaits merge against the new CI; PR #107 (`3252a8`, 37 files) bundles unrelated concerns (Node 24 / TS 6 / lockfiles, core binary bumps, autoconnect, IPv6 routing, Steam Direct routing, and an unrequested desktop shortcut installer + HTTP listener) and needs structured, self-contained feedback on how to split.

Wave 1 establishes a fast, trustworthy Node 22 CI baseline, clears the dependency backlog cleanly in one verified batch, and resolves both contributor PRs — giving Waves 2 and 3 green CI and a clean `master` to build on.

---

## Goals, Non-Goals & Anti-Goals

### Goals

- **Green, consolidated Node 22 CI:** Replace 10 fragmented/broken jobs in `ci.yml` with 4 parallel, frozen-lockfile jobs (`frontend`, `backend`, `site`, `validate-plugin-structure`), harden `release.yml`, `pages.yml`, and `shellcheck.yml`, and add cooldown + grouping + `/site` + `pip` coverage to `dependabot.yml`.
- **Clean dependency baseline:** Remove unused/misconfigured packages from root `package.json`, declare Node 22 `engines` aligned with the chosen `jsdom` version, batch-update root and `/site` packages in pnpm 9 lockfile format, fix any Vitest 5 / jsdom 30–31 test incompatibilities, and close every Dependabot PR verified superseded or removed in the merged lockfiles.
- **Triage contributor PRs #101 and #107:** Both reviewed by `@opus-reviewer` (`claude-opus-5-5-high`); update and merge PR #101 against the new CI, and post self-contained, constructive split guidance on PR #107.
- **Disciplined delivery:** Every Wave 1 PR receives a Claude Opus (`claude-opus-5-5-high`) review before merge, following the repo's squash-merge convention on `master`.

### Non-Goals (Deferred to Waves 2 & 3)

- **Wave 2 (Security, Battery/Polling, Scripts & Bundle):** Backend security (`POST /import` auth/CSRF, security headers, `#token=`, `0o600` configs, `PIPE` drain, `asyncio.Lock`), battery/polling fixes (2s `ip tuntap` storm, `StatusDisplay` background stats, `admin.js` 401 loop), shell script fixes (`defaults/recover.sh`, `scripts/install-xray-decky.sh`, `scripts/setup-decky-restart.sh`), `react-icons` replacement, removing `dist/*.map`.
- **Wave 3 (Cores, Networking & Release):** Core binary bumps (`xray-core v26.11.9`, `sing-box v1.14.9`) + downloader version checks, IPv6/DNS/Kill Switch `fwmark` redesign, `x-hwid` (#93), site 22.6 MB dead assets cleanup & static `changelog.astro`, `THIRD_PARTY_NOTICES.md` update + `v2.4.0` release.
- **No version bump or release in Wave 1:** `package.json` `"version"` stays `"2.3.2"` throughout Wave 1.

### Anti-Goals (Failure Conditions Even If Technically Green)

- **Breaking `pnpm 9` `--frozen-lockfile`:** Regenerating `pnpm-lock.yaml` or `site/pnpm-lock.yaml` with local pnpm 12 (`lockfileVersion` drift or pnpm 12 resolution quirks) so CI fails or diverges.
- **Accidental release trigger:** Changing `package.json` `.version` in Wave 1, which would fire `.github/workflows/auto-release.yml` and publish a premature tag/release.
- **Merging PR #107 as a monolith** or closing it abruptly without constructive review and split guidance.
- **Closing Dependabot PRs before PR 2 merges** and `master` CI is verified green.
- **Unnecessary major toolchain jumps in Wave 1:** Jumping to Node 24, ESLint 10, TypeScript 6, or `@types/node` 24 when the chosen baseline is Node 22 LTS.

---

## Constraints

- **Node.js 22 LTS & Python 3.11:** All JS/TS workflows target Node 22 (matching the local VM's `v22.23.5`, existing `pages.yml` `node-version: 22`, and `@types/node` 22); backend CI stays on Python 3.11 (SteamOS runtime alignment) with pinned `requirements-dev.txt`.
- **pnpm 9 lockfile format (critical VM mismatch):** Both `pnpm-lock.yaml` and `site/pnpm-lock.yaml` use `lockfileVersion: '9.0'`, and all workflows pin `pnpm/action-setup@v6` with `version: 9`. The local VM has **pnpm 12.21.0** on `PATH` (`/opt/nvm/current/bin/pnpm`) alongside `corepack 0.36.0` and `npx`. PR 2 **must** run pnpm 9 (e.g., `npx --yes pnpm@9 ...` or `corepack`) when updating manifests/lockfiles and verify `head -n 1 pnpm-lock.yaml site/pnpm-lock.yaml` remains `lockfileVersion: '9.0'`.
  - **Do NOT add `"packageManager": "pnpm@9..."` to `package.json` or `site/package.json`** while workflows pass `with: version: 9` to `pnpm/action-setup@v6`, because `pnpm/action-setup` aborts with `ERR_PNPM_MULTIPLE_VERSIONS` when both are specified.
- **No branch protection on `master` (verified):** `gh api repos/VadimOnix/xray-decky/branches/master/protection` returns 404 (`Branch not protected`) and repo rulesets are empty, so consolidating/renaming CI jobs will not break required status checks.
- **Auto-release trigger on `package.json`:** `.github/workflows/auto-release.yml` triggers on any push to `master` touching `package.json`. When PR 2 merges, `auto-release.yml` will run and cleanly no-op (`Tag v2.3.2 already exists`) **only** if `package.json` `.version` remains `"2.3.2"`.
- **Workflow provenance on fork PRs:** GitHub Actions reads workflow YAML from a PR's head branch. PR #101 (`olegnsv/xray-decky:fix/qam-ping-controls`, verified `maintainer_can_modify: true`) currently sits on a pre-Wave-1 `master` commit containing the broken `store-build` job; its branch must be updated from `master` after PR 1 + PR 2 merge so the new consolidated CI runs on it.
- **Repository conventions:** Squash-merge PRs to `master` (`squashMergeAllowed: true`, `deleteBranchOnMerge: true`), conventional commit titles, ruff rule set pinned in `pyproject.toml` (`select = ["E4","E7","E9","F"]`), and SEO invariants enforced by `scripts/seo-check.mjs`.

---

## Approaches Considered

Three execution approaches were evaluated before writing this design. **The user selected Approach 1.**

| Approach | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **1. Two clean PRs on Node 22 LTS** | PR 1 updates `.github/` only (zero lockfile churn). PR 2 removes unused packages and batch-updates root + `/site` deps on Node 22 / pnpm 9, superseding open Dependabot PRs. Then triage contributor PRs #101 and #107 against green CI. | Clean separation between CI infrastructure and dependency diffs; avoids N rebase/conflict cycles across 14 Dependabot PRs; matches local VM Node 22.23.5, `pages.yml` Node 22, and `@types/node` 22. | **Chosen (user decision)** |
| **2. CI PR + individual Dependabot merges** | Land PR 1, then `@dependabot rebase` and merge ~12 Dependabot PRs sequentially. | Slow; removing unused packages from root `package.json` invalidates `pnpm-lock.yaml` across all open root Dependabot PRs anyway; `#95` (`vitest` 5) and `#96` (`jsdom` 30) need coordinated test-config updates together. | Rejected |
| **3. Two PRs jumping straight to Node 24 LTS** | Same two-PR structure as Approach 1, but targeting Node 24 in CI and `@types/node` 24. | Mismatches the local VM (`v22.23.5`), existing `pages.yml` (`node-version: 22`), and `@types/node` 22; adds unrelated runtime migration risk to Wave 1. | Rejected |

### User-Approved Process Rules

- Wave 1 is executed autonomously end-to-end: open PRs, run `@opus-reviewer` (`claude-opus-5-5-high`) on every MR, merge green PRs, close superseded Dependabot PRs, merge PR #101 after review/CI, and post review feedback on PR #107.

---

## Detailed Design

### Execution Order

```
PR 1 (chore/wave1-ci-workflows, .github/ only)
  └─► Opus review ─► CI green ─► squash-merge to master
        └─► PR 2 (chore/wave1-deps-cleanup, deps + vitest/docs)
              └─► Opus review ─► CI green ─► squash-merge to master
                    ├─► Close verified superseded/removed Dependabot PRs (#90, #94–#100, #102, #104–#106, #108, #109)
                    ├─► PR #101 (Opus review passed): update branch from master ─► CI green ─► squash-merge
                    └─► PR #107 (Opus review: NO): post self-contained split-guidance comment (leave open, do NOT merge)
```

---

### Part 1 — PR 1: `chore/wave1-ci-workflows` (`.github/` only)

PR 1 touches **only** files under `.github/` (zero changes to `package.json`, lockfiles, `src/`, `py_modules/`, `scripts/`, `defaults/`, or `CHANGELOG.md`).

#### 1.1 `.github/workflows/ci.yml`

Keep top-level `on:` (`push` / `pull_request` on `[ master ]`), `concurrency:` (`group: ci-${{ github.workflow }}-${{ github.ref }}`, `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`), and `permissions: contents: read`.

Replace all 10 existing jobs with **4 parallel jobs** (no `needs:` chain), adding `persist-credentials: false` to every `actions/checkout@v7` step:

1. **`frontend` (`name: Frontend`)** — replaces `prepare-frontend`, `lint-frontend-eslint`, `lint-frontend-prettier`, `lint-frontend-ts`, `test-frontend`, `build-frontend`, `package-plugin`:
   - `actions/checkout@v7` with `persist-credentials: false`
   - `pnpm/action-setup@v6` with `version: 9`
   - `actions/setup-node@v7` with `node-version: '22'`, `cache: 'pnpm'`
   - `pnpm install --frozen-lockfile`
   - `pnpm run lint:eslint`
   - `pnpm run lint:prettier`
   - `pnpm run lint:ts`
   - `pnpm test`
   - `./scripts/package-local.sh` (runs `pnpm run build`, stages via `scripts/stage-plugin.sh`, and creates `${PLUGIN_NAME}-v${PLUGIN_VERSION}.zip`; no separate redundant `pnpm run build` step needed)
   - `Verify package contents`: retain the existing script verbatim (checks zip exists, `test ! -d backend`, captures `LISTING=$(unzip -l "$ZIP")` once to avoid `pipefail`/SIGPIPE, rejects `${NAME}/backend/`, and asserts all 10 required entries: `dist/index.js`, `main.py`, `package.json`, `plugin.json`, `LICENSE`, `recover.sh`, `py_modules/backend/__init__.py`, `py_modules/backend/src/__init__.py`, `py_modules/backend/src/xray_version.json`, `static/admin.html`).
2. **`backend` (`name: Backend`)** — replaces `lint-backend` and `test-backend`:
   - `actions/checkout@v7` with `persist-credentials: false`
   - `actions/setup-python@v7` with `python-version: '3.11'`, `cache: 'pip'`, `cache-dependency-path: requirements-dev.txt`
   - `pip install -r requirements-dev.txt`
   - `ruff check py_modules/ tests/ main.py conftest.py`
   - `pytest tests/`
3. **`site` (`name: Site`)** — new PR & `master` validation job:
   - `actions/checkout@v7` with `persist-credentials: false`
   - `pnpm/action-setup@v6` with `version: 9`
   - `actions/setup-node@v7` with `node-version: '22'`, `cache: 'pnpm'`, `cache-dependency-path: site/pnpm-lock.yaml`
   - `pnpm install --frozen-lockfile` (`working-directory: site`)
   - `pnpm run check` (`working-directory: site`)
   - `pnpm build` (`working-directory: site`)
   - `node scripts/seo-check.mjs --site` (repo root)
   - Runs unconditionally on PRs and pushes to `master` so edits to `package.json`, `scripts/seo-check.mjs`, or `site/**` are always gated before merge.
4. **`validate-plugin-structure` (`name: Validate Plugin Structure`)** — kept:
   - Add `persist-credentials: false` alongside `fetch-tags: true` on `actions/checkout@v7`.
   - Keep all existing checks unchanged: mandatory files (`plugin.json`, `package.json`, `LICENSE`, `main.py`), `node scripts/seo-check.mjs --readme`, JSON + semver + `xray_version.json`/`singbox_version.json` field validation, and `CHANGELOG.md` `[<version>]` guard.
5. **Removed:** `store-build` (`Store Build (Decky CLI)`).

#### 1.2 `.github/workflows/release.yml`

- Add top-level `permissions: contents: read`; keep job-level `permissions: contents: write` on `release`.
- Keep the pre-checkout `refs/tags/v*` ref guard.
- Add `persist-credentials: false` to `actions/checkout@v7` (release upload uses `GITHUB_TOKEN` via `softprops/action-gh-release@v3`, not `git push`).
- **After checkout**, add a tag-vs-manifest version check:
  - `TAG_VERSION="${GITHUB_REF#refs/tags/v}"` and `PKG_VERSION="$(jq -r '.version' package.json)"`
  - Fail with `::error::Tag v${TAG_VERSION} does not match package.json version ${PKG_VERSION}` and `exit 1` if unequal.
- Upgrade `actions/setup-node@v7` `node-version` from `"18"` to `"22"`.
- Change `pnpm install` to `pnpm install --frozen-lockfile` in `Build plugin`.
- In `Download xray-core (pinned release)`:
  - Replace `wget -q` with `curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 "https://github.com/${XRAY_REPO}/releases/download/${XRAY_VERSION}/${XRAY_ASSET}" -o /tmp/xray.zip`.
  - **Require non-empty `XRAY_SHA256`:** fail (`::error::xray_version.json must pin a non-empty sha256` + `exit 1`) if `[ -z "$XRAY_SHA256" ]`, then verify with `echo "${XRAY_SHA256}  /tmp/xray.zip" | sha256sum -c -`. (Verified: `py_modules/backend/src/xray_version.json` currently pins a valid 64-hex `sha256`.)
- In `Package plugin`: add `test -f "$PLUGIN_DIR/bin/geosite.dat" || (echo "::error::$PLUGIN_DIR/bin/geosite.dat missing after staging" && exit 1)` right alongside the existing `bin/xray-core` and `bin/geoip.dat` checks.

#### 1.3 `.github/workflows/pages.yml`

- Expand `on.push.paths` from `['site/**', '.github/workflows/pages.yml']` to `['site/**', 'package.json', 'CHANGELOG.md', '.github/workflows/pages.yml']` so releasing a new version updates `JsonLd.astro`'s `softwareVersion` (which imports `../../../package.json`) and keeps the changelog trigger aligned.
- Change `concurrency.cancel-in-progress` from `true` to `false` (GitHub recommendation so an in-progress Pages deployment is never aborted mid-publish).
- Add `persist-credentials: false` to `actions/checkout@v7` (author call, matching workflow hardening across `.github/workflows/`).

#### 1.4 `.github/workflows/shellcheck.yml`

- Add `"defaults/recover.sh"` to both `on.push.paths` and `on.pull_request.paths` (keeping `"scripts/**"`, `"*.sh"`, `".github/workflows/shellcheck.yml"`).
- Add `persist-credentials: false` to `actions/checkout@v7`.
- Replace `ludeeus/action-shellcheck@master` with Ubuntu's preinstalled `shellcheck` CLI directly:
  ```yaml
  - name: Run ShellCheck
    run: shellcheck *.sh scripts/*.sh defaults/recover.sh
  ```
  (Verified script inventory: `deploy.sh`, `package-and-deploy.sh`, `scripts/install-xray-decky.sh`, `scripts/package-local.sh`, `scripts/prepare-release.sh`, `scripts/setup-decky-restart.sh`, `scripts/stage-plugin.sh`, `defaults/recover.sh`. Note: `site/optimize-images.sh` is a macOS `sips` one-off helper slated for site asset cleanup in Wave 3 and intentionally outside the plugin script trigger paths.)

#### 1.5 `.github/workflows/auto-release.yml`

- **Intentionally untouched.** It pushes git tags using `GITHUB_TOKEN`, so it requires `contents: write`, `actions: write`, and persisted checkout credentials.

#### 1.6 `.github/dependabot.yml`

Configure 4 ecosystems (`npm` `/`, `npm` `/site`, `pip` `/`, `github-actions` `/`), all on `schedule: { interval: "weekly" }`, `target-branch: master`, `open-pull-requests-limit: 5`, and `cooldown: { default-days: 3 }`:

- **`npm` at `/`:**
  - `groups`:
    - `dev-minor-patch`: `dependency-type: "development"`, `update-types: ["minor", "patch"]`
    - `prod-minor-patch`: `dependency-type: "production"`, `update-types: ["minor", "patch"]`
  - Major bumps stay individual PRs so breaking changes (e.g., `vitest`, `jsdom`, `eslint`) are reviewed in isolation.
- **`npm` at `/site`:**
  - `groups`:
    - `site-minor-patch`: `patterns: ["*"]`, `update-types: ["minor", "patch"]` (all `/site` entries are `devDependencies`).
- **`pip` at `/`:**
  - Covers `requirements-dev.txt` (`aiohttp`, `pytest`, `pytest-asyncio`, `ruff`).
  - Respects `requirements-dev.txt:9-11` ("Bump these on purpose, in a commit that also fixes any new findings"): keep `ruff` and `pytest` **ungrouped** (`exclude-patterns: ["ruff", "pytest"]`) so `0.x` minor `ruff` updates (which introduce new lint rules) and `pytest` bumps land in dedicated PRs rather than failing a grouped update PR.
  - `groups`:
    - `python-minor-patch`: `patterns: ["*"]`, `exclude-patterns: ["ruff", "pytest"]`, `update-types: ["minor", "patch"]`
- **`github-actions` at `/`:**
  - `groups`:
    - `actions-minor-patch`: `patterns: ["*"]`, `update-types: ["minor", "patch"]`

*(Author/coordinator call on exact group names, grouping prod/dev minor+patch separately while keeping majors ungrouped, and keeping `ruff`/`pytest` ungrouped per `requirements-dev.txt`.)*

---

### Part 2 — PR 2: `chore/wave1-deps-cleanup` (after PR 1 merges to `master`)

Branch from updated `master` (containing PR 1). Do **not** touch `package.json` `.version` (`"2.3.2"`) or `CHANGELOG.md`.

#### 2.1 Root `package.json` Cleanup & Engines

- **Remove 4 confirmed unused/misconfigured packages:**
  1. `decky-frontend-lib` (`^3.25.0`, `dependencies`) — superseded by `@decky/ui` + `@decky/api`; zero imports.
  2. `@rollup/rollup-linux-x64-musl` (`^4.59.0`, `devDependencies`) — Rollup manages platform native binaries via `optionalDependencies`; direct pin caused spurious PR #99.
  3. `tslib` (`^2.7.0`, `dependencies`) — unused (`importHelpers` is off in `tsconfig.json`); `@rollup/plugin-typescript@11.1.6` marks `tslib` as an optional peer (`peerDependenciesMeta.tslib.optional: true`). Verified during Builder Check that removing `tslib` still builds cleanly (remains transitively where needed).
  4. `@types/webpack` (`^5.28.5`, `devDependencies`) — Rollup project, zero webpack usage; removing it drops transitive `webpack` and `terser-webpack-plugin` (which triggered PR #109).
- **Drop 5th verified-unused package — `@types/react-dom` (`19.2.3`, `devDependencies`)** *(author call, verified)*:
  - Zero references to `react-dom` or `ReactDOM` in `src/` or `tests/`, and zero packages in `pnpm-lock.yaml` depend on `@types/react-dom`.
  - Keep `"react-dom"` inside `pnpm.peerDependencyRules.ignoreMissing` (still needed for React packages declaring `react-dom` peer dep).
  - *Fallback:* If `pnpm run lint:ts` unexpectedly fails after removal due to a transitive `@decky/ui` `.d.ts` reference, keep `@types/react-dom` and bump it to latest `19.2.x` (superseding PR #98).
- **Align `"engines"` with the chosen `jsdom` major** *(coordinator call)*:
  - Recommended: upgrade to `jsdom ^30.x` (matching Dependabot PR #96's `30.1.2` + `@types/jsdom ^30.x`) and set `"engines": { "node": ">=22" }`.
  - Alternative: if upgrading to `jsdom ^31.x` (whose `engines.node` requires `^22.22.2 || ^24.15.0 || >=26`), tighten root `package.json` to `"engines": { "node": ">=22.22.2" }` so the declared engine floor never understates an installed dependency's minimum Node requirement.
- **Align prerequisite docs** *(author call)*: Update `Node.js 18+` → `Node.js 22+` in `AGENTS.md` (line 18) and `CONTRIBUTING.md` (line 24).

#### 2.2 Batch Dependency Updates (Superseding Open Dependabot PRs)

Run all manifest/lockfile operations with **pnpm 9** (`npx --yes pnpm@9 ...`, verified `9.x`, never the VM's global `pnpm 12.21.0`) so both `pnpm-lock.yaml` and `site/pnpm-lock.yaml` preserve `lockfileVersion: '9.0'`.

Version guardrails (keep Node 22 LTS alignment; avoid unrelated major churn):
- **Keep within current major lines:** `@types/node` (`^22.x`, NOT 24), `eslint` & `@eslint/js` (`^9.x`, NOT 10), `typescript` (`^5.9.x`, NOT 6 — Wave 1 scope guardrail to avoid unrelated TS 6 migration churn), `rollup` (`^4.x`), `@decky/*`, `qrcode.react`, `react-icons` (replaced in Wave 2).
- **Target resolutions across all 14 open Dependabot PRs:**

| Dependabot PR | Scope | Dependabot Target | Wave 1 PR 2 Resolution |
| --- | --- | --- | --- |
| `#90` | root | `vitest` `3.2.6` → `4.1.11` | Superseded by `vitest` `^5.x` |
| `#95` | root | `vitest` `3.2.6` → `5.0.3` | Upgrade `vitest` to latest `^5.x` (≥ `5.0.3`) |
| `#96` | root | `jsdom` `25.0.1` → `30.1.2`, `@types/jsdom` `21.1.7` → `30.0.0` | Upgrade `jsdom` + `@types/jsdom` to `^30.x` (recommended, with `engines >=22`) or `^31.x` (with `engines >=22.22.2`) |
| `#97` | root | `@eslint/js` `9.39.3` → `9.39.5` | Upgrade `@eslint/js` (and `eslint`) to latest `^9.39.x` (≥ `9.39.5`) |
| `#98` | root | `@types/react-dom` `19.2.3` → `19.2.7` | Removed (unused); or bumped ≥ `19.2.7` if fallback triggered |
| `#99` | root | `@rollup/rollup-linux-x64-musl` `4.59.0` → `4.64.5` | Removed (misconfigured direct dep) |
| `#100` | root lock | `source-map-js` `1.2.1` → `1.2.2` | Transitive resolution ≥ `1.2.2` |
| `#106` | root lock | `fast-uri` `3.1.0` → `3.1.9` | Transitive resolution ≥ `3.1.9` (or dropped if no longer transitive) |
| `#109` | root lock | `terser` `5.46.0` → `5.51.4` | Dropped with `@types/webpack` or resolved ≥ `5.51.4` if still transitive |
| `#94` | `/site` lock | `devalue` `5.9.0` → `5.9.4` | Transitive resolution ≥ `5.9.4` in `site/pnpm-lock.yaml` |
| `#102` | `/site` lock | `vite` `8.2.1` → `8.3.4` | Transitive resolution ≥ `8.3.4` in `site/pnpm-lock.yaml` |
| `#104` | `/site` lock | `undici` `8.10.0` → `8.12.3` | Transitive resolution ≥ `8.12.3` in `site/pnpm-lock.yaml` |
| `#105` | `/site` lock | `fast-uri` `3.1.5` → `3.1.9` | Transitive resolution ≥ `3.1.9` in `site/pnpm-lock.yaml` |
| `#108` | `/site` | `astro` `7.1.1` → `7.4.7` | Upgrade `astro` to latest `^7.x` (≥ `7.4.7`) + compatible `@astrojs/check`, `@astrojs/sitemap`, `typescript` `^5.9.x` |

- **Policy for lockfile-only / transitive Dependabot PRs (`#100, #106, #109, #94, #102, #104, #105`)** *(coordinator call)*:
  1. Prefer clean pnpm 9 resolution (`npx --yes pnpm@9 update` / refreshing transitive subtrees) plus dropping removed direct dependencies (`@types/webpack` drops `webpack`/`terser-webpack-plugin`/`terser`).
  2. Only if a **confirmed security-advisory** transitive package still cannot resolve to the patched version within existing parent ranges, allow a minimal, documented `pnpm.overrides` entry (verified clean under pnpm 9).
  3. Do **not** add speculative `pnpm.overrides` for non-security transitive bumps; if a non-security transitive cannot reach its target cleanly via normal pnpm 9 resolution, leave that specific Dependabot PR open instead.

#### 2.3 Vitest 5 + jsdom 30/31 Compatibility

- Verified current state of `tests/frontend/`: 3 of 4 suites (`admin-panel-boot.test.ts`, `admin-panel-contract.test.ts`, `i18n.test.ts`) already start with `// @vitest-environment node`, with `admin-panel-boot.test.ts` constructing `new JSDOM(...)` directly in Node. The 4th (`validation.test.ts`) is pure URL-validation logic with zero DOM access, yet inherited `environment: 'jsdom'` from `vitest.config.ts`.
- Change `vitest.config.ts` `test.environment` from `'jsdom'` to `'node'` (and update its header comment accordingly) so Vitest does not spin up a runner-level jsdom environment for pure Node tests while `admin-panel-boot.test.ts` continues booting the real `defaults/static/admin.html` + `admin.js` directly in `new JSDOM(...)`.
- Fix any test or type issues surfaced by Vitest 5 / jsdom 30–31 (e.g., `i18n.test.ts` global stubbing or `@types/jsdom` type signatures in `admin-panel-boot.test.ts`) without weakening assertions.

#### 2.4 Closing Superseded Dependabot PRs

- **Gate:** Only after PR 2 is squash-merged to `master` AND `master` CI passes.
- Inspect the merged `pnpm-lock.yaml` and `site/pnpm-lock.yaml` against the 14 Dependabot PRs (`#90, #94, #95, #96, #97, #98, #99, #100, #102, #104, #105, #106, #108, #109`).
- Close **every PR verified superseded or removed** in the merged lockfiles with a concise, self-contained comment linking PR 2 (e.g., `Superseded by #<PR2> (dependency cleanup and batch update on Node 22).` — no internal wave jargon in public comments). Leave open any non-security lockfile-only PR that could not be superseded without forcing a speculative `pnpm.overrides`.

---

### Part 3 — Contributor MRs (#101 and #107)

Both PRs are processed **after PR 1 and PR 2 merge to `master`** and both have completed `@opus-reviewer` (`claude-opus-5-5-high`) code reviews.

#### 3.1 PR #101 (`olegnsv` — `fix/qam-ping-controls`: QAM Ping Controls)

- **Verified scope (7 files, +280 / -48):** `CHANGELOG.md`, `main.py`, `src/components/ServerPicker.tsx`, `src/services/api.ts`, `src/utils/i18n.ts`, `tests/frontend/i18n.test.ts`, `tests/test_plugin_latency.py`. Zero file overlap with PR 1 or PR 2 (unless PR 2 had to touch `i18n.test.ts`, in which case resolve trivially).
- **Opus review result (completed on head `61a620c`):** **Ready to merge: YES once CI is green on the updated branch.** Zero Critical or Important findings; 6 minor nits only (none blocking). Local verification passed: `pytest` (265), `ruff`, `vitest` (57), `lint`, `lint:ts`, `build`.
- **Workflow:**
  1. Update PR #101's branch from `master` (`gh api -X PUT repos/VadimOnix/xray-decky/pulls/101/update-branch`, verified `maintainer_can_modify: true`) so PR #101 runs the **new** consolidated Node 22 CI rather than the old broken `store-build` workflow.
  2. Approve any pending fork workflow run if GitHub sets `action_required`.
  3. If any post-update CI or regression issue appears, resolve it (prefer pushing a clean fixup commit to PR #101's branch; fallback: follow-up PR if fork push is blocked by token scope and the issue is non-blocking, otherwise hold merge and request changes).
  4. Squash-merge PR #101 once all 4 CI jobs pass green.

#### 3.2 PR #107 (`3252a8` — `feature/upstream-steam-direct-autoconnect`: Autoconnect + Steam Direct + Bumps)

- **Verified scope (37 files, +2,953 / -3,067 across 6 commits):** mixes toolchain/lockfile overhaul (Node 24, TS 6, `vitest` 5.1, `jsdom` 31, `pnpm.overrides`, `pytest` 9, `ruff` 0.17), core binary bumps (`xray-core` `26.11.9`, `sing-box` `1.14.4`), opt-in autoconnect + maintenance loop + `asyncio.Lock`, IPv6 TUN route changes, opt-in Steam Direct split-routing, automatic desktop shortcut installer + plain-HTTP loopback listener, and frontend refactors.
- **Opus review result (completed on head `7654e92`):** **Ready to merge: NO.**
- **Public comment rules (coordinator decision):** Keep the GitHub review comment **self-contained** — do **not** mention internal "Wave 1/2/3" labels and do **not** make maintainer timeline commitments or promise that maintainers will take over parts of the PR.
- **Action:**
  - **Do NOT merge PR #107.** Leave PR #107 **open** *(author call — respectful OSS practice; let the contributor split or close)*.
  - Post a constructive, appreciative review comment grounded in `@opus-reviewer`'s verified findings:
    - **Verified strengths:** real SteamOS 3.9.5 hardware verification; `asyncio.Lock` serializing toggle/resume/maintenance; armed flag respecting manual disconnect; reliability fixes (stopping core on start failure, removing TUN route on failure, failing supervisor restart when route cannot be restored, stopping core on unload, binary self-heal); `NamedTemporaryFile` (`0600` instead of world-readable `/tmp`, still cleaned up by `stop()` — an improvement); `freedom` `domainStrategy` moved to `sockopt`; authenticated/validated admin endpoint; `DECKY_PROXY_HOSTS` pinned to proxy ahead of Steam Direct rules; exposing a real IPv6 TUN privacy gap on `master`.
    - **Concrete bugs & risks (Critical & Important):**
      - *Critical — Scope:* combines unrelated toolchain/Node 24/TS 6/lockfile changes, core binary bumps (against `xray_version.json`'s own-PR policy), autoconnect, Steam Direct, IPv6 routing, and a desktop shortcut/HTTP listener in one PR.
      - *Critical — Autoconnect retry storm:* `main.py` leaves `_auto_connect_armed = True` on `ERROR`, retrying every 5 s indefinitely (spawning xray, creating TUN, re-downloading core) with no backoff or cap.
      - *Critical — Shared `sniffing["routeOnly"] = True` mutation:* `xray_manager.py` mutates the `sniffing` dict shared across `socks`, `http`, and `tun` inbounds, causing all proxied TUN traffic to dial locally resolved IPs and breaking poisoned-DNS environments.
      - *Important — Non-opt-in 5 s `ip` polling:* `_maintain_connection()` runs every 5 s for all users, spawning 3–4 `ip` processes per tick (~2–3k/h) while connected in TUN.
      - *Important — Interface change & locking races:* interface change triggers full disconnect/reconnect (leak window without kill switch, thrashing on flapping links), and supervisor `restart()` runs outside `self._connection_lock` while calling `manager.stop()` and regenerating configs.
      - *Important — Unconditional IPv6 route:* `tun_manager.py` hard-fails the entire IPv4 tunnel if IPv6 route preference fails, with no tests.
      - *Important — Desktop shortcut & HTTP listener:* auto-writes `~/Desktop/xray-decky.desktop` and `~/.local/share/applications/xray-decky.desktop` on every startup without opt-in (a deleted icon comes back), and the new plain-HTTP loopback listener also exposes unauthenticated `POST /import` while leaving the HTTPS runner leaking if `desktop_site.start()` fails.
      - *Important — `steamcommunity.com` direct:* `steam_routing.py` sends `steamcommunity.com` direct even though it is blocked in some target regions (should be separable).
    - **Self-contained split guide:** Drop the toolchain and core-version bumps, and split into focused PRs:
      1. **Small reliability & hygiene PR** — start/route cleanup fixes, `0600` `NamedTemporaryFile` configs, `sockopt` `domainStrategy`, binary self-heal, `#token=` fragment.
      2. **Opt-in Autoconnect PR** — opt-in loop only when autoconnect/TUN is active, event-driven or ≥30–60 s polling without `ip` process storms, retry backoff/cap, supervisor `restart()` serialized under `asyncio.Lock`, interface debounce.
      3. **IPv6 TUN capture PR** — invited as its own focused PR with an explicit fail-closed (`ip6tables`) or best-effort policy and unit tests.
      4. **Opt-in Steam Direct PR** — drop the shared `sniffing["routeOnly"]` mutation and make `steamcommunity.com` separable/optional.
      5. **Optional Desktop shortcut PR** — strictly opt-in (no automatic `~/Desktop` writes) and without exposing unauthenticated `/import` on a plain-HTTP listener.

---

## Verification Plan

Pre-verified baseline on `master` (confirmed by `@opus-reviewer` during Builder Check): `pnpm install --frozen-lockfile` succeeds; `site` `check` / `build` / `seo-check --site` and `--readme` pass; `shellcheck *.sh scripts/*.sh defaults/recover.sh` passes cleanly; removing `tslib` still builds cleanly.

Every PR is verified locally (where runnable), via GitHub Actions CI, and via `@opus-reviewer` (`claude-opus-5-5-high`) before merge:

1. **PR 1 (`chore/wave1-ci-workflows`):**
   - YAML syntax validation on all 5 edited files under `.github/` (`python3 -c "import yaml; ..."`).
   - Diff check: `git diff --name-only origin/master` lists ONLY `.github/workflows/{ci,release,pages,shellcheck}.yml` and `.github/dependabot.yml`.
   - GitHub Actions on PR 1: all 4 `CI` jobs (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`) AND `ShellCheck` pass green.
   - Opus MR review passes with zero unresolved Critical/Important items.
   - Post-merge on `master`: `CI` and `Deploy GitHub Pages` (`pages.yml`) pass green.
2. **PR 2 (`chore/wave1-deps-cleanup`):**
   - Verify `head -n 1 pnpm-lock.yaml site/pnpm-lock.yaml` is `lockfileVersion: '9.0'`, `jq -r '.version' package.json` is still `2.3.2`, and `engines.node` matches the installed `jsdom` floor (`>=22` for `jsdom ^30.x` or `>=22.22.2` for `jsdom ^31.x`).
   - Local verification on Node 22 using pnpm 9:
     - `pnpm install --frozen-lockfile` (root and `site/`)
     - `pnpm run lint` (`lint:eslint` + `lint:prettier`), `pnpm run lint:ts`, `pnpm test`, `./scripts/package-local.sh`
     - `(cd site && pnpm run check && pnpm build)`
     - `node scripts/seo-check.mjs --readme && node scripts/seo-check.mjs --site`
     - `ruff check py_modules/ tests/ main.py conftest.py && pytest tests/`
   - Audit each of the 14 Dependabot PRs against the merged lockfiles; close every verified superseded/removed PR with a link to PR 2 (leave any non-security unresolvable transitive PR open rather than adding speculative overrides).
   - GitHub Actions on PR 2: all 4 `CI` jobs pass green.
   - Opus MR review passes with zero unresolved Critical/Important items.
   - Post-merge on `master`: `CI` green, `Deploy GitHub Pages` green, and `Auto Release` runs and cleanly no-ops (`Tag v2.3.2 already exists`).
3. **PR #101:**
   - Opus review already completed (`Yes`, zero Critical/Important items).
   - Branch updated from `master`; all 4 new `CI` jobs pass green on PR #101.
   - Post-merge on `master`: `CI` passes green.
4. **PR #107:**
   - Opus review already completed (`No`); self-contained constructive review comment posted on GitHub (no internal wave labels or timeline promises); PR #107 remains unmerged and open.

---

## What's Left to the Builder

The builder has discretion over these implementation details without needing to re-consult the spec:

- Exact step display names, YAML comments, and formatting inside `.github/workflows/*.yml` and `.github/dependabot.yml`.
- Exact mechanism to invoke pnpm 9 locally on the VM (`npx --yes pnpm@9`, `corepack`, or a temporary pnpm 9 binary outside the repo), provided the committed lockfiles are genuine pnpm 9 (`lockfileVersion: '9.0'`) and pass `pnpm install --frozen-lockfile` in CI.
- Exact latest patch/minor versions chosen within the specified semver guardrails (e.g., `vitest` `5.x`, `jsdom` `30.x` recommended or `31.x` with `engines.node >=22.22.2`, `astro` `7.x`, `eslint` `9.39.x`, `typescript` `5.9.x`, `@types/node` `22.x`).
- Whether to remove now-redundant `// @vitest-environment node` file pragmas in `tests/frontend/*.test.ts` after changing `vitest.config.ts` to `environment: 'node'`, or leave them in place.
- Exact wording of PR descriptions, Dependabot close comments, and the PR #107 review comment (incorporating `@opus-reviewer`'s verified findings and respecting the no-internal-labels rule).

---

## Coordinator Calls

Summary of design calls settled during Builder Check for quick user review:

1. **Transitive / lockfile-only Dependabot PRs (§2.2, §2.4):** Prefer clean pnpm 9 resolution and removal of unused deps (`@types/webpack` drops `terser`). Only allow a minimal, documented `pnpm.overrides` if a confirmed security-advisory transitive cannot resolve within existing ranges; otherwise leave non-security unresolvable items open rather than forcing overrides, and close every PR verified superseded or removed.
2. **`pip` grouping in `.github/dependabot.yml` (§1.6):** Keep `ruff` and `pytest` ungrouped (`exclude-patterns: ["ruff", "pytest"]`) per `requirements-dev.txt:9-11` so `0.x` minor ruff upgrades and major pytest upgrades never get bundled into noisy failing PRs.
3. **Node `engines` & `jsdom` alignment (§2.1, §2.2):** Recommend `jsdom ^30.x` with `"engines": { "node": ">=22" }`; if upgrading to `jsdom ^31.x`, tighten `"engines": { "node": ">=22.22.2" }` so the manifest never understates dependency requirements.
4. **Drop unused `@types/react-dom` (§2.1):** Verified zero references in `src/`/`tests/`/`pnpm-lock.yaml`; drop alongside the 4 confirmed unused packages while keeping `"react-dom"` in `pnpm.peerDependencyRules.ignoreMissing` (fallback: keep & bump `19.2.x` only if `lint:ts` fails). Also align `AGENTS.md` and `CONTRIBUTING.md` from `Node.js 18+` to `Node.js 22+`.
5. **PR #107 public review comment (§3.2):** Leave PR #107 open and keep the public comment self-contained — no internal "Wave 1/2/3" labels and no maintainer timeline promises; explicitly invite IPv6 TUN capture as its own focused PR with failure policy and unit tests.
6. **Workflow hardening (§1.3, §1.4):** Add `persist-credentials: false` consistently on `pages.yml` and `shellcheck.yml` read-only checkouts as well (leaving `auto-release.yml` untouched since it pushes tags).
