# Wave 1: CI Modernization, Dependency Cleanup & Open PR Triage — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Establish a fast, consolidated Node 22 / Python 3.11 CI baseline, clean up and batch-update root and `/site` dependencies on pnpm 9 to clear the Dependabot backlog, and triage open contributor PRs #101 and #107.

**Architecture:** Deliver Wave 1 in three sequential stages on `master`: (1) PR 1 (`chore/wave1-ci-workflows`) updates only `.github/` workflows/Dependabot config plus the approved spec/plan so CI infrastructure lands cleanly with zero lockfile churn; (2) PR 2 (`chore/wave1-deps-cleanup`) removes unused packages, aligns Node 22 `engines`/docs, updates root + `/site` dependencies with pnpm 9, adapts `vitest.config.ts` to `environment: 'node'`, and closes verified superseded/removed Dependabot PRs after merge; (3) update and squash-merge reviewed PR #101 against the new CI, and post self-contained split guidance on PR #107 while leaving it open. Every Wave 1 PR is reviewed by `@opus-rev` (`claude-opus-5-5-high`) before merge.

**Tech Stack:** GitHub Actions (`actions/checkout@v7`, `actions/setup-node@v7`, `actions/setup-python@v7`, `pnpm/action-setup@v6`), Node.js 22 LTS, pnpm 9 (`lockfileVersion: '9.0'`), Python 3.11 + `requirements-dev.txt`, Vitest 5, jsdom 30–31, Astro 7, ShellCheck, `gh` CLI.

**Spec:** `docs/superpowers/specs/2026-12-11-wave1-ci-and-prs-design.md`

## Global Constraints

- **Node.js 22 LTS & Python 3.11:** All JS/TS workflows target Node 22 (matching the local VM's `v22.23.5`, existing `pages.yml` `node-version: 22`, and `@types/node` 22); backend CI stays on Python 3.11 (SteamOS runtime alignment) with pinned `requirements-dev.txt`.
- **pnpm 9 lockfile format (critical VM mismatch):** Both `pnpm-lock.yaml` and `site/pnpm-lock.yaml` use `lockfileVersion: '9.0'`, and all workflows pin `pnpm/action-setup@v6` with `version: 9`. The local VM has **pnpm 12.21.0** on `PATH` (`/opt/nvm/current/bin/pnpm`) alongside `corepack 0.36.0` and `npx`. PR 2 **must** run pnpm 9 (e.g., `npx --yes pnpm@9 ...` or `corepack`) when updating manifests/lockfiles and verify `head -n 1 pnpm-lock.yaml site/pnpm-lock.yaml` remains `lockfileVersion: '9.0'`.
  - **Do NOT add `"packageManager": "pnpm@9..."` to `package.json` or `site/package.json`** while workflows pass `with: version: 9` to `pnpm/action-setup@v6`, because `pnpm/action-setup` aborts with `ERR_PNPM_MULTIPLE_VERSIONS` when both are specified.
- **No branch protection on `master` (verified):** `gh api repos/VadimOnix/xray-decky/branches/master/protection` returns 404 (`Branch not protected`) and repo rulesets are empty, so consolidating/renaming CI jobs will not break required status checks.
- **Auto-release trigger on `package.json`:** `.github/workflows/auto-release.yml` triggers on any push to `master` touching `package.json`. When PR 2 merges, `auto-release.yml` will run and cleanly no-op (`Tag v2.3.2 already exists`) **only** if `package.json` `.version` remains `"2.3.2"`. Do **not** bump `package.json` `.version` or edit `CHANGELOG.md` in Wave 1.
- **Workflow provenance on fork PRs:** GitHub Actions reads workflow YAML from a PR's head branch. PR #101 (`olegnsv/xray-decky:fix/qam-ping-controls`, verified `maintainer_can_modify: true`) currently sits on a pre-Wave-1 `master` commit containing the broken `store-build` job; its branch must be updated from `master` after PR 1 + PR 2 merge so the new consolidated CI runs on it.
- **Repository conventions:** Squash-merge PRs to `master` (`squashMergeAllowed: true`, `deleteBranchOnMerge: true`), conventional commit titles, ruff rule set pinned in `pyproject.toml` (`select = ["E4","E7","E9","F"]`), and SEO invariants enforced by `scripts/seo-check.mjs`.
- **Public comment hygiene:** Never include internal "Wave 1/2/3" labels or maintainer timeline promises in public GitHub comments (Dependabot closures or PR #107 review).

## Review Focus

1. **pnpm 9 vs local pnpm 12 lockfile drift:** Running bare `pnpm` on the VM (pnpm 12.21.0) rewrites `lockfileVersion` or resolution metadata and breaks CI's `pnpm install --frozen-lockfile` under `pnpm/action-setup@v6` (`version: 9`) → pinned by explicit `lockfileVersion: '9.0'` and pnpm-9 `--frozen-lockfile` verification in Tasks 8 and 9.
2. **`ERR_PNPM_MULTIPLE_VERSIONS` in CI:** Adding `"packageManager"` to `package.json` or `site/package.json` conflicts with `pnpm/action-setup@v6` `with: version: 9` and fails every JS workflow immediately → pinned by explicit `jq 'has("packageManager")'` guard in Tasks 7 and 9.
3. **Accidental release trigger on `master`:** Any change to `package.json` `.version` away from `"2.3.2"` fires `.github/workflows/auto-release.yml` to push a tag and publish a broken release → pinned by explicit `jq -r '.version'` check in Tasks 7 and 9 and post-merge `auto-release.yml` log check in Task 9.
4. **Site SEO invariant or workflow trigger breakage:** Upgrading Astro/`site/` deps or splitting `site` into `ci.yml` can break `scripts/seo-check.mjs --site`, and omitting `package.json`/`CHANGELOG.md` from `pages.yml` leaves `JsonLd.astro` `softwareVersion` stale on releases → pinned by `Site` CI job in Task 2, `pages.yml` path check in Task 4, live PR 1 CI in Task 6, and `seo-check --site` in Task 9.
5. **Fork PR #101 stale workflow YAML & premature Dependabot closure:** Merging or checking PR #101 before updating its branch from post-PR-2 `master` runs the deleted `store-build` job; closing Dependabot PRs before verifying merged lockfiles risks dropping needed fixes → pinned by lockfile-version audit gate in Task 10 and branch-update + new-CI-job verification in Task 11.

---

## File Structure

```text
PR 1 (chore/wave1-ci-workflows):
  docs/superpowers/specs/2026-12-11-wave1-ci-and-prs-design.md   # Status -> Approved
  docs/superpowers/plans/2026-12-11-wave1-ci-and-prs.md          # This implementation plan
  .github/workflows/ci.yml                                       # 4 parallel Node 22/Py 3.11 jobs; drop store-build
  .github/workflows/release.yml                                  # Node 22, frozen lockfile, tag check, curl+sha256, geosite.dat
  .github/workflows/pages.yml                                    # Expanded push paths, cancel-in-progress: false, persist-credentials: false
  .github/workflows/shellcheck.yml                               # Add defaults/recover.sh, native shellcheck CLI, persist-credentials: false
  .github/dependabot.yml                                         # 4 ecosystems, 3-day cooldown, minor/patch groups (ruff/pytest ungrouped)
  (.github/workflows/auto-release.yml intentionally untouched)

PR 2 (chore/wave1-deps-cleanup, branched from post-PR-1 master):
  package.json                                                   # Remove unused deps, add Node 22 engines, bump root deps (keep version 2.3.2)
  pnpm-lock.yaml                                                 # Regenerated with pnpm 9 (lockfileVersion: '9.0')
  site/package.json                                              # Bump Astro 7.x + compatible site devDeps
  site/pnpm-lock.yaml                                            # Regenerated with pnpm 9 (lockfileVersion: '9.0')
  vitest.config.ts                                               # environment: 'node' + updated comment
  tests/frontend/*.test.ts                                       # Only if Vitest 5 / jsdom 30–31 surfaces compat fixes
  AGENTS.md                                                      # Node.js 18+ -> Node.js 22+ (line 16)
  CONTRIBUTING.md                                                # Node.js 18+ -> Node.js 22+ (line 24)

Post-PR-2 GitHub Actions (no local repo commits):
  Dependabot PRs #90, #94–#100, #102, #104–#106, #108, #109      # Audit merged lockfiles; close verified superseded/removed PRs
  PR #101 (olegnsv/fix/qam-ping-controls)                        # Update branch from master, verify new CI green, squash-merge
  PR #107 (3252a8/feature/upstream-steam-direct-autoconnect)     # Post self-contained review & split guidance; leave open
```

---

## Part 1 — PR 1: `chore/wave1-ci-workflows` (`.github/` + docs only)

### Task 1: Create PR 1 Branch and Commit Approved Spec & Plan

**Files:**
- Modify: `docs/superpowers/specs/2026-12-11-wave1-ci-and-prs-design.md:4`
- Create: `docs/superpowers/plans/2026-12-11-wave1-ci-and-prs.md`

**Interfaces:**
- Consumes: Clean `master` synced with `origin/master` and approved Wave 1 design spec.
- Produces: Branch `chore/wave1-ci-workflows` with spec (`Status: Approved`) and plan committed as commit 1.

- [ ] **Step 1: Verify clean `master` and create `chore/wave1-ci-workflows`**

Run: `git fetch origin && git status && git checkout -b chore/wave1-ci-workflows`
Expected: Switched to new branch `chore/wave1-ci-workflows` based on `origin/master`.

- [ ] **Step 2: Mark spec approved and save this plan**

Update `docs/superpowers/specs/2026-12-11-wave1-ci-and-prs-design.md` line 4 from `**Status:** Ready for User Approval (Builder Check passed)` to `**Status:** Approved`. Save this plan to `docs/superpowers/plans/2026-12-11-wave1-ci-and-prs.md`.

- [ ] **Step 3: Self-review plan against spec and commit docs**

Verify every requirement in Spec Parts 1–3 maps to a task and all 5 Review Focus items have pinned checks. Then commit:

```bash
git add docs/superpowers/specs/2026-12-11-wave1-ci-and-prs-design.md docs/superpowers/plans/2026-12-11-wave1-ci-and-prs.md
git commit -m "docs(superpowers): add Wave 1 CI and PR triage spec and plan"
```

Expected: Clean commit on `chore/wave1-ci-workflows` touching only the two `docs/superpowers/` files.

---

### Task 2: Consolidate `.github/workflows/ci.yml`

**Files:**
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Consumes: Root `package.json` scripts (`lint:eslint`, `lint:prettier`, `lint:ts`, `test`), `scripts/package-local.sh`, `requirements-dev.txt`, `site/package.json` scripts (`check`, `build`), `site/pnpm-lock.yaml`, `scripts/seo-check.mjs`.
- Produces: 4 parallel CI jobs (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`) replacing the 10 legacy jobs (including removed `store-build`).

- [ ] **Step 1: Rewrite `.github/workflows/ci.yml` with the 4 consolidated parallel jobs**

Retain top-level `name: CI`, `on` (`push`/`pull_request` on `[ master ]`), `concurrency` (`group: ci-${{ github.workflow }}-${{ github.ref }}`, `cancel-in-progress: ${{ github.event_name == 'pull_request' }}`), and `permissions: contents: read`. Define 4 parallel jobs (no `needs:` chain), each using `actions/checkout@v7` with `persist-credentials: false`:

1. `frontend` (`name: Frontend`): `pnpm/action-setup@v6` (`version: 9`), `actions/setup-node@v7` (`node-version: '22'`, `cache: 'pnpm'`), `pnpm install --frozen-lockfile`, `pnpm run lint:eslint`, `pnpm run lint:prettier`, `pnpm run lint:ts`, `pnpm test`, `./scripts/package-local.sh`, and the verbatim `Verify package contents` script checking zip presence, `test ! -d backend`, `LISTING=$(unzip -l "$ZIP")`, no `${NAME}/backend/`, and all 10 required zip entries (`dist/index.js`, `main.py`, `package.json`, `plugin.json`, `LICENSE`, `recover.sh`, `py_modules/backend/__init__.py`, `py_modules/backend/src/__init__.py`, `py_modules/backend/src/xray_version.json`, `static/admin.html`).
2. `backend` (`name: Backend`): `actions/setup-python@v7` (`python-version: '3.11'`, `cache: 'pip'`, `cache-dependency-path: requirements-dev.txt`), `pip install -r requirements-dev.txt`, `ruff check py_modules/ tests/ main.py conftest.py`, `pytest tests/`.
3. `site` (`name: Site`): `pnpm/action-setup@v6` (`version: 9`), `actions/setup-node@v7` (`node-version: '22'`, `cache: 'pnpm'`, `cache-dependency-path: site/pnpm-lock.yaml`), `pnpm install --frozen-lockfile` (`working-directory: site`), `pnpm run check` (`working-directory: site`), `pnpm build` (`working-directory: site`), `node scripts/seo-check.mjs --site` (repo root).
4. `validate-plugin-structure` (`name: Validate Plugin Structure`): `actions/checkout@v7` with `fetch-tags: true` and `persist-credentials: false`, keeping all 4 existing check steps unchanged.

Remove `store-build` completely.

- [ ] **Step 2: Validate `.github/workflows/ci.yml` structure and YAML syntax**

Run:
```bash
ruby -ryaml -e 'y = YAML.load_file(".github/workflows/ci.yml"); jobs = y["jobs"].keys; abort("bad jobs: #{jobs}") unless jobs == %w[frontend backend site validate-plugin-structure]; puts "ci.yml OK: #{jobs.join(", ")}"'
```
Expected: `ci.yml OK: frontend, backend, site, validate-plugin-structure` with exit 0.

---

### Task 3: Harden `.github/workflows/release.yml`

**Files:**
- Modify: `.github/workflows/release.yml`

**Interfaces:**
- Consumes: `py_modules/backend/src/xray_version.json`, `package.json`, `scripts/stage-plugin.sh`.
- Produces: Hardened Node 22 release workflow with least-privilege permissions, tag-vs-manifest verification, retrying `curl` download, mandatory SHA-256 verification, and `bin/geosite.dat` packaging guard.

- [ ] **Step 1: Update `.github/workflows/release.yml` per Spec §1.2**

Apply all changes while keeping `on:`, `env:`, pre-checkout `refs/tags/v*` guard, `Compose release notes header`, and `Upload release` (`softprops/action-gh-release@v3`) intact:
- Add top-level `permissions: { contents: read }`; keep job-level `permissions: { contents: write }` on `release`.
- Add `with: { persist-credentials: false }` to `actions/checkout@v7`.
- Add step right after checkout: compare `TAG_VERSION="${GITHUB_REF#refs/tags/v}"` against `PKG_VERSION="$(jq -r '.version' package.json)"`, failing with `::error::Tag v${TAG_VERSION} does not match package.json version ${PKG_VERSION}` and `exit 1` when `[ -z "$TAG_VERSION" ] || [ "$TAG_VERSION" != "$PKG_VERSION" ]`.
- Upgrade `actions/setup-node@v7` `node-version` from `"18"` to `"22"`.
- Change `pnpm install` to `pnpm install --frozen-lockfile`.
- In `Download xray-core (pinned release)`: replace `wget -q` with `curl -fsSL --retry 3 --connect-timeout 15 --max-time 120 "https://github.com/${XRAY_REPO}/releases/download/${XRAY_VERSION}/${XRAY_ASSET}" -o /tmp/xray.zip`; fail with `::error::xray_version.json must pin a non-empty sha256` and `exit 1` if `[ -z "$XRAY_SHA256" ]`, then unconditionally run `echo "${XRAY_SHA256}  /tmp/xray.zip" | sha256sum -c -`.
- In `Package plugin`: add `test -f "$PLUGIN_DIR/bin/geosite.dat" || (echo "::error::$PLUGIN_DIR/bin/geosite.dat missing after staging" && exit 1)` immediately after the `bin/geoip.dat` check.

- [ ] **Step 2: Validate `.github/workflows/release.yml` syntax and required guards**

Run:
```bash
ruby -ryaml -e 'y = YAML.load_file(".github/workflows/release.yml"); abort unless y.dig("permissions", "contents") == "read" && y.dig("jobs", "release", "permissions", "contents") == "write"; puts "release.yml OK"'
for pat in 'node-version:.*"22"' 'pnpm install --frozen-lockfile' 'curl -fsSL --retry 3 --connect-timeout 15 --max-time 120' 'must pin a non-empty sha256' 'geosite\.dat missing' 'does not match package\.json' 'persist-credentials: false'; do
  grep -Eq "$pat" .github/workflows/release.yml || { echo "missing: $pat"; exit 1; }
done
```
Expected: `release.yml OK` and exit 0.

---

### Task 4: Harden `.github/workflows/pages.yml` and `.github/workflows/shellcheck.yml`

**Files:**
- Modify: `.github/workflows/pages.yml`
- Modify: `.github/workflows/shellcheck.yml`

**Interfaces:**
- Consumes: `site/**`, `package.json`, `CHANGELOG.md`, `*.sh`, `scripts/*.sh`, `defaults/recover.sh`.
- Produces: Non-cancelling Pages workflow triggered on version/changelog updates, and native-CLI ShellCheck workflow covering `defaults/recover.sh`.

- [ ] **Step 1: Update `.github/workflows/pages.yml` per Spec §1.3**

- Expand `on.push.paths` to `['site/**', 'package.json', 'CHANGELOG.md', '.github/workflows/pages.yml']`.
- Set `concurrency.cancel-in-progress: false`.
- Add `with: { persist-credentials: false }` to `actions/checkout@v7` in `build`.

- [ ] **Step 2: Update `.github/workflows/shellcheck.yml` per Spec §1.4**

- Add `"defaults/recover.sh"` to both `on.push.paths` and `on.pull_request.paths`.
- Add `with: { persist-credentials: false }` to `actions/checkout@v7`.
- Replace `uses: ludeeus/action-shellcheck@master` (and its `with:` block) with `run: shellcheck *.sh scripts/*.sh defaults/recover.sh`.

- [ ] **Step 3: Validate YAML syntax and run ShellCheck locally**

Run:
```bash
ruby -ryaml -e '
  p = YAML.load_file(".github/workflows/pages.yml")
  p_on = p["on"] || p[true]
  abort unless p.dig("concurrency", "cancel-in-progress") == false
  abort unless p_on.dig("push", "paths") == ["site/**", "package.json", "CHANGELOG.md", ".github/workflows/pages.yml"]
  s = YAML.load_file(".github/workflows/shellcheck.yml")
  s_on = s["on"] || s[true]
  abort unless s_on.dig("push", "paths").include?("defaults/recover.sh")
  abort unless s_on.dig("pull_request", "paths").include?("defaults/recover.sh")
  puts "pages.yml + shellcheck.yml OK"
'
shellcheck *.sh scripts/*.sh defaults/recover.sh
```
Expected: `pages.yml + shellcheck.yml OK` and `shellcheck` exits 0 with no warnings.

---

### Task 5: Expand `.github/dependabot.yml` to 4 Ecosystems with Cooldown & Grouping

**Files:**
- Modify: `.github/dependabot.yml`

**Interfaces:**
- Consumes: Root `package.json`/`pnpm-lock.yaml`, `site/package.json`/`site/pnpm-lock.yaml`, `requirements-dev.txt`, `.github/workflows/*.yml`.
- Produces: Valid Dependabot v2 config covering `npm` (`/`), `npm` (`/site`), `pip` (`/`), and `github-actions` (`/`), all weekly, `target-branch: master`, `open-pull-requests-limit: 5`, `cooldown: { default-days: 3 }`.

- [ ] **Step 1: Rewrite `.github/dependabot.yml` per Spec §1.6**

Configure 4 `updates:` entries:
1. `npm` at `/`: groups `dev-minor-patch` (`dependency-type: "development"`, `update-types: ["minor", "patch"]`) and `prod-minor-patch` (`dependency-type: "production"`, `update-types: ["minor", "patch"]`).
2. `npm` at `/site`: group `site-minor-patch` (`patterns: ["*"]`, `update-types: ["minor", "patch"]`).
3. `pip` at `/`: group `python-minor-patch` (`patterns: ["*"]`, `exclude-patterns: ["ruff", "pytest"]`, `update-types: ["minor", "patch"]`) — keeps `ruff` and `pytest` ungrouped per `requirements-dev.txt:9-11`.
4. `github-actions` at `/`: group `actions-minor-patch` (`patterns: ["*"]`, `update-types: ["minor", "patch"]`).

- [ ] **Step 2: Validate `.github/dependabot.yml` schema and keys**

Run:
```bash
ruby -ryaml -e '
  d = YAML.load_file(".github/dependabot.yml")
  abort unless d["version"] == 2 && d["updates"].size == 4
  d["updates"].each do |u|
    abort("bad cooldown") unless u.dig("cooldown", "default-days") == 3
    abort("bad limit") unless u["open-pull-requests-limit"] == 5
    abort("bad branch") unless u["target-branch"] == "master"
    abort("bad schedule") unless u.dig("schedule", "interval") == "weekly"
  end
  pip = d["updates"].find { |u| u["package-ecosystem"] == "pip" }
  abort("bad pip exclude") unless pip.dig("groups", "python-minor-patch", "exclude-patterns") == %w[ruff pytest]
  puts "dependabot.yml OK"
'
```
Expected: `dependabot.yml OK` with exit 0.

---

### Task 6: Verify, Push, Open PR 1, Confirm Live CI Green & Opus Review

**Files:**
- Verify only: `.github/workflows/{ci,release,pages,shellcheck}.yml`, `.github/dependabot.yml`, `docs/superpowers/{specs,plans}/2026-12-11-wave1-ci-and-prs*.md`

**Interfaces:**
- Consumes: Outputs of Tasks 1–5.
- Produces: Open PR 1 with green live GitHub Actions (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, `Check shell scripts`) and `@opus-rev` approval, then squash-merged to `master` when coordinator approves.

- [ ] **Step 1: Run full local verification suite for PR 1**

Run:
```bash
ruby -ryaml -e 'Dir[".github/dependabot.yml", ".github/workflows/*.yml"].each { |f| YAML.load_file(f); puts "YAML OK: #{f}" }'
shellcheck *.sh scripts/*.sh defaults/recover.sh
node scripts/seo-check.mjs --readme
git diff --stat origin/master
```
Expected: All 6 YAML files parse cleanly, `shellcheck` exits 0, `seo-check.mjs --readme` prints `All SEO checks passed.`, and ONLY `.github/` and `docs/superpowers/` appear in `git diff --stat origin/master` (zero changes to `package.json`, lockfiles, `src/`, `py_modules/`, `scripts/`, `defaults/`, or `CHANGELOG.md`).

- [ ] **Step 2: Commit `.github/` changes and push branch**

```bash
git add .github/workflows/ci.yml .github/workflows/release.yml .github/workflows/pages.yml .github/workflows/shellcheck.yml .github/dependabot.yml
git commit -m "ci: consolidate workflows on Node 22, add site checks, harden shellcheck/release/dependabot"
git push -u origin chore/wave1-ci-workflows
```
Expected: Push succeeds to `origin/chore/wave1-ci-workflows`.

- [ ] **Step 3: Open PR 1 and wait for real GitHub Actions CI**

```bash
gh pr create -R VadimOnix/xray-decky --base master --head chore/wave1-ci-workflows \
  --title "ci: consolidate workflows on Node 22, drop store-build, add site & dependabot checks" \
  --body "<summary of CI, release, pages, shellcheck, and dependabot changes>"
gh pr checks <PR1_NUM> -R VadimOnix/xray-decky --watch
```
Expected: All 5 checks (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, `Check shell scripts`) report `pass`. If any check fails, inspect `gh run view <RUN_ID> -R VadimOnix/xray-decky --log-failed`, fix, push, and re-verify green.

- [ ] **Step 4: Hand off to `@opus-rev` for review, resolve any Critical/Important findings, and squash-merge after coordinator approval**

Post PR 1 number/URL, `BASE_SHA` (`origin/master`), `HEAD_SHA`, diff summary, and CI output to `@opus-rev`. Once `@opus-rev` returns `Ready to merge: Yes` and coordinator directs merge:
```bash
gh pr merge <PR1_NUM> -R VadimOnix/xray-decky --squash --delete-branch
```
Then verify post-merge `CI` and `Deploy GitHub Pages` (`pages.yml`) on `master` pass green.

---

## Part 2 — PR 2: `chore/wave1-deps-cleanup` (after PR 1 merges to `master`)

### Task 7: Remove Unused Root Packages, Set Node 22 `engines`, Align Prerequisite Docs

**Files:**
- Modify: `package.json`
- Modify: `AGENTS.md:16`
- Modify: `CONTRIBUTING.md:24`

**Interfaces:**
- Consumes: Post-PR-1 `master` with consolidated Node 22 CI.
- Produces: Clean root `package.json` without the 5 unused/misconfigured packages, with `"engines"` matching the chosen `jsdom` major, unchanged `"version": "2.3.2"`, no `"packageManager"` field, and updated Node.js 22+ docs.

- [ ] **Step 1: Branch from updated `master`**

Run: `git checkout master && git pull origin master && git checkout -b chore/wave1-deps-cleanup`
Expected: Clean branch from post-PR-1 `master`.

- [ ] **Step 2: Edit root `package.json` manifests & docs**

In `package.json`:
- Remove from `dependencies`: `decky-frontend-lib`, `tslib`.
- Remove from `devDependencies`: `@rollup/rollup-linux-x64-musl`, `@types/webpack`, `@types/react-dom` (keep `"react-dom"` in `pnpm.peerDependencyRules.ignoreMissing`; fallback: keep and bump `@types/react-dom` to latest `19.2.x` only if `pnpm run lint:ts` fails in Task 8).
- Add `"engines": { "node": ">=22" }` when targeting `jsdom ^30.x` (recommended), or `"engines": { "node": ">=22.22.2" }` if upgrading to `jsdom ^31.x`.
- Keep `"version": "2.3.2"` unchanged; do **not** add `"packageManager"`.

In `AGENTS.md:16` and `CONTRIBUTING.md:24`: update `Node.js 18+` → `Node.js 22+`.

- [ ] **Step 3: Verify manifest guards (Review Focus #2 & #3)**

Run:
```bash
jq -e '.version == "2.3.2" and (has("packageManager") | not) and (.engines.node | startswith(">=22"))' package.json
jq -e '(.dependencies | has("decky-frontend-lib") | not) and (.dependencies | has("tslib") | not) and (.devDependencies | has("@rollup/rollup-linux-x64-musl") | not) and (.devDependencies | has("@types/webpack") | not)' package.json
grep -n 'Node.js 22+' AGENTS.md CONTRIBUTING.md
```
Expected: Both `jq` commands print `true` (exit 0) and `grep` matches `AGENTS.md:16` and `CONTRIBUTING.md:24`.

---

### Task 8: Batch-Update Root & `/site` Dependencies with pnpm 9 and Adapt Vitest 5 / jsdom

**Files:**
- Modify: `package.json`, `pnpm-lock.yaml`
- Modify: `site/package.json`, `site/pnpm-lock.yaml`
- Modify: `vitest.config.ts:10-16`
- Modify (only if needed by Vitest 5 / jsdom 30–31): `tests/frontend/*.test.ts`

**Interfaces:**
- Consumes: Cleaned `package.json` from Task 7, pnpm 9 via `npx --yes pnpm@9` (never global pnpm 12).
- Produces: Updated root + `/site` `package.json` and `pnpm-lock.yaml` in `lockfileVersion: '9.0'`, Vitest 5 running under `environment: 'node'` with all frontend tests passing.

- [ ] **Step 1: Verify pnpm 9 invocation (Review Focus #1)**

Run: `npx --yes pnpm@9 --version`
Expected: Prints `9.x.y` (never `12.x`).

- [ ] **Step 2: Update root dependencies within Wave 1 version guardrails using pnpm 9**

Update root `package.json` and regenerate `pnpm-lock.yaml` with `npx --yes pnpm@9`:
- `vitest` → latest `^5.x` (≥ `5.0.3`, superseding #90 and #95).
- `jsdom` + `@types/jsdom` → latest `^30.x` (recommended, superseding #96; if `^31.x`, ensure Task 7 `engines.node` is `>=22.22.2`).
- `@eslint/js` and `eslint` → latest `^9.39.x` (≥ `9.39.5`, superseding #97; stay on ESLint 9).
- Keep within current major lines: `@types/node` (`^22.x`, NOT 24), `typescript` (`^5.9.x`, NOT 6), `rollup` (`^4.x`), `@decky/*`, `qrcode.react`, `react-icons`.
- Refresh transitive lockfile entries cleanly (`npx --yes pnpm@9 update` / install) to resolve `source-map-js` ≥ `1.2.2` (#100), `fast-uri` ≥ `3.1.9` (#106), and drop/update `terser` (#109). Follow the Spec §2.2 override policy: no speculative `pnpm.overrides` for non-security transitives; minimal documented override only if a confirmed security-advisory transitive cannot resolve within parent ranges.

- [ ] **Step 3: Update `/site` dependencies with pnpm 9**

In `site/`: update `astro` to latest `^7.x` (≥ `7.4.7`, superseding #108) plus compatible `@astrojs/check`, `@astrojs/sitemap`, and `typescript` (`^5.9.x`, NOT 6), and run `npx --yes pnpm@9 install` / `update` in `site/` so `devalue` ≥ `5.9.4` (#94), `vite` ≥ `8.3.4` (#102), `undici` ≥ `8.12.3` (#104), and `fast-uri` ≥ `3.1.9` (#105) resolve cleanly in `site/pnpm-lock.yaml`. Do **not** add `"packageManager"` to `site/package.json`.

- [ ] **Step 4: Update `vitest.config.ts` to `environment: 'node'` and fix any test/type incompatibilities**

In `vitest.config.ts`, change `environment: 'jsdom'` to `environment: 'node'` and update its header comment to note that pure-logic suites run in Node while `admin-panel-boot.test.ts` constructs `new JSDOM(...)` directly. Run `npx --yes pnpm@9 run lint:ts` and `npx --yes pnpm@9 test`; fix any Vitest 5 / `@types/jsdom` compatibility errors in `tests/frontend/*.test.ts` without weakening assertions. (If `lint:ts` fails solely due to missing `@types/react-dom`, apply the Spec §2.1 fallback: restore `@types/react-dom` at latest `19.2.x` ≥ `19.2.7`.)

- [ ] **Step 5: Verify lockfile format (Review Focus #1)**

Run: `head -n 1 pnpm-lock.yaml site/pnpm-lock.yaml`
Expected: Both files start with `lockfileVersion: '9.0'`.

---

### Task 9: Full Local Verification, PR 2 Creation, Live CI, Opus Review & Merge

**Files:**
- Verify all files modified in Tasks 7–8.

**Interfaces:**
- Consumes: Completed PR 2 changes from Tasks 7–8.
- Produces: Squash-merged PR 2 on `master` with green `CI`, green `Deploy GitHub Pages`, and a clean `Auto Release` no-op (`Tag v2.3.2 already exists`).

- [ ] **Step 1: Run complete local verification suite on Node 22 with pnpm 9 (Review Focus #1–#4)**

Run:
```bash
head -n 1 pnpm-lock.yaml site/pnpm-lock.yaml
jq -e '.version == "2.3.2" and (has("packageManager") | not)' package.json
jq -e 'has("packageManager") | not' site/package.json
npx --yes pnpm@9 install --frozen-lockfile
npx --yes pnpm@9 run lint
npx --yes pnpm@9 run lint:ts
npx --yes pnpm@9 test
./scripts/package-local.sh
(cd site && npx --yes pnpm@9 install --frozen-lockfile && npx --yes pnpm@9 run check && npx --yes pnpm@9 build)
node scripts/seo-check.mjs --readme && node scripts/seo-check.mjs --site
ruff check py_modules/ tests/ main.py conftest.py && pytest tests/
```
Remove generated `xray-decky-v2.3.2.zip` before committing so the working tree stays clean.
Expected: Every command exits 0; both lockfiles are `lockfileVersion: '9.0'`; `CHANGELOG.md` is unmodified.

- [ ] **Step 2: Commit, push, open PR 2, and verify GitHub Actions CI green**

```bash
git add package.json pnpm-lock.yaml site/package.json site/pnpm-lock.yaml vitest.config.ts AGENTS.md CONTRIBUTING.md tests/frontend/
git commit -m "chore(deps): drop unused packages, align Node 22, batch-update root and site deps"
git push -u origin chore/wave1-deps-cleanup
gh pr create -R VadimOnix/xray-decky --base master --head chore/wave1-deps-cleanup \
  --title "chore(deps): drop unused packages, align Node 22, batch-update root & site deps" \
  --body "<summary + dependency resolution table for all 14 Dependabot PRs>"
gh pr checks <PR2_NUM> -R VadimOnix/xray-decky --watch
```
Expected: All 4 `CI` jobs (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`) pass green.

- [ ] **Step 3: Opus review, squash-merge PR 2, and verify `master` post-merge workflows (Review Focus #3)**

Hand off PR 2 to `@opus-rev`. After `Ready to merge: Yes` and coordinator approval:
```bash
gh pr merge <PR2_NUM> -R VadimOnix/xray-decky --squash --delete-branch
gh run list -R VadimOnix/xray-decky --branch master --limit 5
```
Expected: `CI` passes green, `Deploy GitHub Pages` passes green, and `Auto Release` completes cleanly with `Tag v2.3.2 already exists — no release to make.`.

---

### Task 10: Audit Merged Lockfiles & Close Superseded Dependabot PRs

**Files:**
- Read-only verification: `pnpm-lock.yaml`, `site/pnpm-lock.yaml` on merged `master`
- GitHub PR writes: Dependabot PRs `#90, #94, #95, #96, #97, #98, #99, #100, #102, #104, #105, #106, #108, #109`

**Interfaces:**
- Consumes: Merged PR 2 number and green `master` CI from Task 9.
- Produces: Every Dependabot PR verified superseded or removed in merged `master` closed with a clean link to PR 2.

- [ ] **Step 1: Audit all 14 Dependabot PR targets against merged `master` lockfiles (Review Focus #5)**

Pull updated `master` and verify each package version/absence in `pnpm-lock.yaml` and `site/pnpm-lock.yaml`:
- Root: `vitest` ≥ `5.0.3` (`#90`, `#95`), `jsdom` ≥ `30.1.2` + `@types/jsdom` ≥ `30.0.0` (`#96`), `@eslint/js` ≥ `9.39.5` (`#97`), `@types/react-dom` removed or ≥ `19.2.7` (`#98`), `@rollup/rollup-linux-x64-musl` removed (`#99`), `source-map-js` ≥ `1.2.2` (`#100`), `fast-uri` ≥ `3.1.9` or absent (`#106`), `terser` ≥ `5.51.4` or absent (`#109`).
- Site: `devalue` ≥ `5.9.4` (`#94`), `vite` ≥ `8.3.4` (`#102`), `undici` ≥ `8.12.3` (`#104`), `fast-uri` ≥ `3.1.9` (`#105`), `astro` ≥ `7.4.7` (`#108`).

- [ ] **Step 2: Close each verified superseded/removed Dependabot PR**

For each PR verified above (leaving open any non-security lockfile-only PR not cleanly superseded):
```bash
gh pr close <NUM> -R VadimOnix/xray-decky \
  --comment "Superseded by #<PR2_NUM> (dependency cleanup and batch update on Node 22)."
```
(For removed packages `#98`/`#99`, state `"Removed unused dependency in #<PR2_NUM>."` — zero internal wave jargon.)

Expected: `gh pr list -R VadimOnix/xray-decky --state open --author app/dependabot` shows 0 open PRs (or only explicitly documented unresolvable non-security lockfile-only exceptions).

---

## Part 3 — Contributor PRs (#101 and #107)

### Task 11: Update, Verify CI & Merge PR #101 (`olegnsv` — QAM Ping Controls)

**Files:**
- GitHub PR #101 (`olegnsv/xray-decky:fix/qam-ping-controls`, 7 files; Opus review already passed on head `61a620c`)

**Interfaces:**
- Consumes: Post-PR-2 `master` containing consolidated Node 22 CI and updated dependencies.
- Produces: PR #101 updated with `master`, passing all 4 new CI jobs, and squash-merged into `master`.

- [ ] **Step 1: Update PR #101's branch from `master` (Review Focus #5)**

Run:
```bash
gh api -X PUT repos/VadimOnix/xray-decky/pulls/101/update-branch
```
Expected: HTTP 202; PR #101 head now includes the new `.github/workflows/ci.yml` from `master`. If any merge conflict occurs (e.g., `tests/frontend/i18n.test.ts`), resolve cleanly on the PR branch.

- [ ] **Step 2: Approve fork workflow run if `action_required` and verify all 4 new CI jobs pass**

Run:
```bash
gh run list -R VadimOnix/xray-decky --event pull_request --limit 5 --json databaseId,workflowName,status,conclusion,headBranch
# If status is action_required:
# gh api -X POST repos/VadimOnix/xray-decky/actions/runs/<RUN_ID>/approve
gh pr checks 101 -R VadimOnix/xray-decky --watch
```
Expected: `Frontend`, `Backend`, `Site`, and `Validate Plugin Structure` all report `pass` (and old `Store Build (Decky CLI)` does NOT run). If any regression surfaces, push a clean fixup commit (or follow Spec §3.1 fallback).

- [ ] **Step 3: Squash-merge PR #101 and confirm `master` CI passes**

```bash
gh pr merge 101 -R VadimOnix/xray-decky --squash
gh run list -R VadimOnix/xray-decky --branch master --limit 3
```
Expected: PR #101 merged; `CI` on `master` passes green.

---

### Task 12: Post Constructive Split-Guidance Review Comment on PR #107 (`3252a8`)

**Files:**
- GitHub PR #107 (`3252a8/xray-decky:feature/upstream-steam-direct-autoconnect`; Opus review completed: `Ready to merge: No`)

**Interfaces:**
- Consumes: Verified Opus review findings captured in Spec §3.2.
- Produces: One self-contained, constructive review comment on PR #107; PR #107 left open and unmerged.

- [ ] **Step 1: Draft and verify the public review comment against Spec §3.2 rules**

Confirm the comment:
- Thanks `@3252a8` and acknowledges all verified strengths (SteamOS 3.9.5 testing, `asyncio.Lock`, armed flag, start/route/unload cleanup, `0600` `NamedTemporaryFile`, `sockopt` `domainStrategy`, binary self-heal, authenticated admin endpoint, `DECKY_PROXY_HOSTS` precedence, exposing the IPv6 TUN gap).
- Explains every Critical and Important issue cleanly (mixed scope incl. Node 24/TS 6/lockfiles + core bumps against `xray_version.json` policy; 5 s infinite `ERROR` retry storm; shared `sniffing["routeOnly"] = True` dict mutation across all inbounds; non-opt-in 5 s `ip` subprocess storm; interface-change full reconnect leak window + supervisor `restart()` outside `_connection_lock`; unconditional IPv6 route hard-failing IPv4 TUN without tests; non-opt-in `~/Desktop` writes + plain-HTTP loopback listener exposing unauthenticated `POST /import` & runner leak; `steamcommunity.com` direct without opt-out).
- Provides the 5-PR self-contained split guide (1. Small reliability & hygiene, 2. Opt-in Autoconnect, 3. Focused IPv6 TUN capture with explicit fail-closed/best-effort policy & unit tests, 4. Opt-in Steam Direct without shared sniffing mutation and with optional `steamcommunity.com`, 5. Optional strictly opt-in Desktop shortcut without unauthenticated plain-HTTP `/import`).
- Contains **zero** internal "Wave 1/2/3" labels and **zero** maintainer timeline promises.

- [ ] **Step 2: Post comment on PR #107 and verify PR stays open**

```bash
gh pr comment 107 -R VadimOnix/xray-decky --body "<verified comment>"
gh pr view 107 -R VadimOnix/xray-decky --json state,comments --jq '{state, lastCommentAuthor: .comments[-1].author.login}'
```
Expected: Comment posted; `state` remains `"OPEN"`.
