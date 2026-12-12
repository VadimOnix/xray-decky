# Wave 3: Core Updates & Downloader Hardening, TUN Privacy / `fwmark` Kill Switch / Safe `x-hwid`, Site & Docs Hygiene — Design

**Date:** 2026-12-12
**Status:** Approved
**Wave:** 3 of 3 (Core binary updates & downloader hardening, IPv6/DNS leak closure, `fwmark` Kill Switch redesign, safe `x-hwid` for Issue #93, Astro marketing site overhaul, and docs/legal/changelog hygiene; Wave 1 landed CI/deps/PR #101; Wave 2 landed backend security, polling/battery optimizations, QAM/admin UI fixes, hardened scripts, and bundle cleanup)
**Baseline:** `master` at `0613d06` (`package.json` `"version": "2.3.2"`, CI green: `340` backend tests in `tests/`, `75` frontend tests across 5 files in `tests/frontend/`)

---

## Intent & Why

After Waves 1 and 2 closed the LAN auth, stability, polling/battery, UI, and shell-script gaps on `master` (`0613d06`), three major engineering areas remain before cutting `v2.4.0`:

1. **Core downloaders silently fail to upgrade, install non-atomically, and fail open on bad pins — while Xray-core's TUN default name changed after `v26.3.27`:**
   - `xray_downloader.py:267` and `singbox_downloader.py:225` check only `binary_present(binary_path)` (and `geo_files_present`), never comparing the cached binary's version against `xray_version.json` / `singbox_version.json`. Existing `v2.3.2` users (who shipped `xray-core v26.3.27` and cached `sing-box v1.11.15`) stay pinned on old cores forever in `DECKY_PLUGIN_RUNTIME_DIR/bin/` across plugin updates.
   - Both downloaders overwrite the target binary in place (`xray_downloader.py:150`, `singbox_downloader.py:125`) instead of staging and using `os.replace()`, causing `ETXTBSY` when a core is running or leaving partial files on interruption.
   - Both downloaders fall back to `FALLBACK_XRAY_VERSION` (`"v26.1.23"`) / `FALLBACK_SINGBOX_VERSION` (`"v1.11.15"`) with `expected_sha = None` when `*_version.json` is missing or unreadable (`xray_downloader.py:182-193`, `singbox_downloader.py:153-163`), silently downloading and executing unverified binaries as `root`.
   - `_download_file()` in both modules omits `--proto =https --proto-redir =https`, `--connect-timeout 15`, and `--cacert` (`system_ca_bundle()`), and drops `curl` stderr (`xray_downloader.py:115-127`, `singbox_downloader.py:88-99`).
   - `xray_downloader.py:145-147` treats `geoip.dat`/`geosite.dat` as optional during extraction while `ensure_xray_binary()` (`line 267`) requires both — an archive missing geo files triggers an infinite re-download loop.
   - Upstream core updates are ready (`XTLS/Xray-core v26.9.9` → `v26.11.9` with Chrome 155+ default uTLS fingerprint; `SagerNet/sing-box v1.14.1` → `v1.14.9`), AND inspecting upstream `XTLS/Xray-core` `infra/conf/tun.go:69-74` at `v26.9.9` and `v26.11.9` uncovered a **P0 regression** hidden from `xray run -test` (never released in `v2.3.2` since `v2.3.2` shipped `v26.3.27`, which defaulted an empty name to `"xray0"`): `v26.9.9` and `v26.11.9` allocate a random interface name (`utun10`..`utun1024`) via `GetAvailableTunName()` unless `"settings": {"name": "xray0"}` is explicitly set! In addition, `XTLS/Xray-core` `infra/conf/xray.go:421-422` deprecates `freedom.settings.domainStrategy` (`xray_manager.py:250`) in favor of `streamSettings.sockopt.domainStrategy`.

2. **TUN privacy leaks (IPv6, DNS, Ethernet metric collision), root-bypassable reactive Kill Switch, and Issue #93 (`x-hwid`):**
   - **IPv6 leaks in TUN mode:** `tun_manager.py` only installs an IPv4 default route (`setup_system_route()`, `lines 227-235`); on any dual-stack Wi-Fi/Ethernet network, outbound IPv6 traffic bypasses `xray0` completely and leaks the user's real IPv6 address (and IPv6 DNS queries to `fe80::1` / `fd00::1`).
   - **Wired Ethernet metric collision:** `TUNManager.ROUTE_METRIC = 100` (`tun_manager.py:47`) collides with NetworkManager's default metric `100` for wired Ethernet on docked Steam Decks (returning `EEXIST` in `setup_system_route()`).
   - **DNS leaks & private-CIDR loops in TUN mode:** `xray_manager.py:248-252` and `singbox_manager.py:141` leave `direct` outbound unbound to the physical interface (private CIDRs outside the local `/24` loop back into `xray0`). Worse, home-router DNS (`192.168.x.1:53`) matches the connected `/24` route on `wlan0`/`eth0` (beating `default dev xray0` via Longest Prefix Match), and off-subnet private DNS (`10.0.0.53:53`) matches `geoip:private` / `ip_is_private -> direct`, leaking plaintext DNS directly to the router/ISP.
   - **Kill Switch root bypass, crash leak window, and LAN lockout:** `kill_switch.py:106` matches `--uid-owner 0`, which permits *every* root process on SteamOS (including `systemd-resolved`, Decky, and system services) to bypass the Kill Switch; `XRAY_KILLSWITCH` is only installed *reactively* after `on_crash()` fires (leaving a crash leak window while the core dies); `XRAY_KILLSWITCH` blocks LAN replies from the embedded HTTPS admin server (`:8765`), preventing a phone on LAN from clicking **Unblock traffic**; `kill_switch.py:118-138` tears down IPv4 if `ip6tables` fails on IPv6-disabled kernels; `kill_switch.py:208` resets `self.is_active = False` *before* checking `still_hooked`; and `_run()` (`lines 85-99`) omits `clean_subprocess_env()` and subprocess timeouts.
   - **Issue #93 (`x-hwid`):** Commercial/Remnawave/AllVPN subscription panels reject subscription fetches lacking an `x-hwid` header ("application is not supported"). Solving this safely requires a random pseudonymous per-install ID (migrating valid existing `#93` workaround IDs without burning another provider device slot, never reading real machine/hardware IDs), HTTPS-only transmission, opt-out/regenerate controls with a device-slot warning, stdin-only `curl` header passing (never `argv`), and strict same-origin redirect enforcement so `x-hwid` is never leaked to third-party redirect targets.

3. **Oversized marketing site repository footprint (22.6 MB dead assets), client-side changelog, accessibility/RTL/i18n gaps, and stale legal/docs:**
   - `site/public/assets/` holds 33 files (~23 MB), of which 31 files (~22.6 MB) plus macOS-only `site/optimize-images.sh` are completely unreferenced (only `hero-banner-800w.png` and `icon-gradient-512.png` are used).
   - `site/src/pages/changelog.astro` fetches `CHANGELOG.md` from `raw.githubusercontent.com` at runtime via `site/public/scripts/changelog.js` (`innerHTML`), leaving crawlers and no-JS/blocked-region visitors with `"Loading the changelog"`, even though `.github/workflows/pages.yml:6` already triggers rebuilds on `CHANGELOG.md` changes.
   - `site/public/styles/main.css` and `site/public/scripts/{demo,donate}.js` bypass Vite minification/hashing; `.reveal` hides all below-the-fold sections without JS; countups render `0` in SSR HTML; `demo.js` overwrites localized strings with hardcoded English and ignores `visibilitychange`; `/fa/` RTL reverses the physical Steam Deck mockup inside `.demo-stage`; `Base.astro` lacks a favicon, skip link, `og:site_name`, proper `og:locale` (`en_US`/`ru_RU`/`zh_CN`/`fa_IR`/`es_ES`) + `og:locale:alternate`; `JsonLd.astro` uses `license: 'MIT'` instead of a URL; `LangSwitcher.astro` emits `lang="zh"` instead of `zh-CN`, hardcodes English `aria-label`, and marks `/` as `aria-current="page"` on `changelog.html`; and all 5 `site/src/i18n/*.ts` dicts contain stale facts (`6` protocols, `199` backend tests, missing `socks://`, `backend/out/`, obsolete `INSTALLATION.md` sudoers refs, `defaults/recover.sh` repo path, unused `donate.*Header` keys).
   - `THIRD_PARTY_NOTICES.md` inaccurately claims `xray-core` is never bundled (release ZIPs bundle unmodified `xray-core` MPL-2.0 while `sing-box` GPL-3.0-or-later is strictly on-demand) and is not shipped inside packaged plugin ZIPs (`scripts/stage-plugin.sh`). All 5 `README*.md` files list stale `Node.js v16.14+` / `Python 3.x` and non-localized GitHub Pages links; `SECURITY.md`, `CONTRIBUTING.md`, `docs/DEVELOPMENT.md`, `INSTALLATION.md`, `pyproject.toml`, `AGENTS.md`, `.claude/skills/site-astro/SKILL.md`, `.github/ISSUE_TEMPLATE/bug_report.md`, and `CHANGELOG.md` (duplicate `### Changed` and `### Fixed` sections under `## [Unreleased]`) have drifted from the actual codebase.

Wave 3 resolves all three areas across three clean, sequential, TDD-backed PRs while stopping before the `package.json` version bump so the maintainer can smoke-test the new cores, `fwmark` Kill Switch, and TUN IPv6/DNS fixes on real Steam Deck hardware before cutting `v2.4.0`.

---

## Goals, Non-Goals & Anti-Goals

### Goals

- **PR 3.1 (`chore/wave3-cores-and-downloaders`):** Harden `xray_downloader.py` and `singbox_downloader.py` (sidecar `.version` stamps + binary `version` probe drift detection, same-filesystem atomic staging + `os.replace`, fail-closed pin/SHA-256 enforcement with zero unverified fallbacks, hardened HTTPS-only `curl` with `--cacert` and stderr reporting, required `geoip.dat`/`geosite.dat` archive validation, per-core upgrade-failure fallback policy in `main.py`, and `bin/xray-core.version` sidecar generation in `release.yml`); update pinned `xray-core` to `v26.11.9` (including explicit `tun.settings.name = "xray0"` and migrating `freedom.settings.domainStrategy` → `streamSettings.sockopt.domainStrategy`) and `sing-box` to `v1.14.9`; verify every generated config against the real `v26.11.9` and `v1.14.9` binaries.
- **PR 3.2 (`feat/wave3-tun-privacy-killswitch-hwid`):** Close TUN IPv6 leaks fail-closed with instant IPv4 failover (`XRAY_TUN_IPV6_BLOCK` ending in `REJECT --reject-with icmp6-adm-prohibited` and permitting `ff02::/16`), resolve Ethernet metric collisions (`ROUTE_METRIC = 50`), close TUN DNS leaks via two-layer defense (OS `nat/OUTPUT` `XRAY_TUN_DNS` for same-subnet private DNS + in-core port-53 routing and `direct` physical interface binding + marked bootstrap DNS preventing loops), redesign Kill Switch onto shared `PROXY_FWMARK` (`0x5852`) with non-DNS LAN/Remote-Play/mDNS preservation (keeping `:8765` Web Admin Panel reachable for Unblock), proactive arming in TUN mode with clean `armed` vs `isActive` (blocking) UI state separation, fail-closed server switching (`keep_armed`), unconditional boot-time cleanup of stale TUN chains + `XRAY_KILLSWITCH` reconciliation, fix `kill_switch.py` legacy+nft IPv6-disabled/deactivation/timeout bugs, skip unmarked `curl --interface` bypass while armed and surface clear `BLOCKED` errors on management traffic, mirror all new firewall chains in `defaults/recover.sh`, and implement safe random pseudonymous HTTPS-only `x-hwid` (Issue #93) with one-time `#93` workaround migration, cross-origin redirect protection, stdin-only `curl` header passing, backend RPCs, Admin API endpoints, and localized EN/RU Admin Panel controls with a Regenerate device-limit confirmation.
- **PR 3.3 (`chore/wave3-site-docs-and-notices`):** Delete 31 unused site assets (~22.6 MB) and `site/optimize-images.sh`, convert `changelog.astro` to build-time static rendering via Vite `?raw` import of `CHANGELOG.md`, bundle site CSS/JS via Vite with `prefetch: true`, fix all identified RTL/a11y/progressive-enhancement/OG/JSON-LD/i18n issues across all 5 locales while keeping `seo-check.mjs --site` green, ship an accurate `THIRD_PARTY_NOTICES.md` inside packaged plugin ZIPs (verified in CI and packaging tests), update all 5 `README*.md` files identically (`seo-check.mjs --readme` green), refresh stale docs (`SECURITY.md`, `CONTRIBUTING.md`, `docs/DEVELOPMENT.md`, `INSTALLATION.md`, `pyproject.toml`, `AGENTS.md`, `.claude/skills/site-astro/SKILL.md`, `bug_report.md`), and consolidate duplicate sections under `## [Unreleased]` in `CHANGELOG.md`.
- **Disciplined delivery:** Every PR branches from latest merged `master`, follows TDD, passes all CI jobs (`Frontend`, `Backend`, `Site`, `Validate Plugin Structure`, `ShellCheck`), completes an independent `@opus-rev-4` (`claude-opus-5-5-high`) review before squash-merge, and keeps `package.json` `"version"` at `"2.3.2"`.

### Non-Goals

- **Cutting a release / bumping `package.json` `.version`:** Explicitly deferred by user decision (Option 1) until after hardware smoke-testing on a real Steam Deck.
- **Full IPv6-over-TUN proxying:** Many user VLESS/Hysteria2 servers are IPv4-only; fail-closed IPv6 rejection prevents leaks cleanly with instant IPv4 failover without breaking IPv4-only proxies.
- **Resolving router-local `*.lan` DNS names while TUN is active:** Redirecting private DNS to `1.1.1.1:53` through the encrypted tunnel intentionally trades away router-local `*.lan` DNS resolution to guarantee zero ISP DNS leaks (mDNS `.local` on UDP 5353 continues working normally).
- **Major `main.py` decomposition or `print()` → `decky.logger` migration:** Out of scope for Wave 3.
- **Adding `x-hwid` UI to the Steam Deck QAM panel:** The QAM stays minimal for gaming; `x-hwid` works out-of-the-box (enabled by default) and its opt-out toggle + Regenerate button live in the Web Admin Panel (with typed backend RPC wrappers in `src/services/api.ts`).
- **Translating `changelog.html` into non-EN locales:** Stays EN-only (`hasVariants={false}`), matching `scripts/seo-check.mjs:118`.

### Anti-Goals (Failure Conditions Even If Technically Green)

- **Accidental release trigger:** Modifying `package.json` `.version` from `"2.3.2"` (would trigger `.github/workflows/auto-release.yml` prematurely before hardware testing).
- **Random TUN interface name regression in Xray `v26.11.9`:** Leaving `"settings": {"name": "xray0"}` off Xray's `tun` inbound (causes `v26.11.9` to create `utun10..1024`, making `tun_manager.py` time out waiting for `/sys/class/net/xray0`).
- **Executing an unverified root binary:** Falling back to a hardcoded version or skipping SHA-256 verification when `*_version.json` is missing, malformed, or omits `sha256`.
- **Running legacy `sing-box` `< 1.12` against typed-DNS configs:** Silently starting a cached `v1.11.x` `sing-box` binary when offline/blocked instead of failing with a clear `"sing-box update required"` error.
- **Cross-filesystem `os.replace()` failure (`EXDEV`):** Staging downloaded binaries in `/tmp` (tmpfs) instead of inside `target_dir` before calling `os.replace()`.
- **DNS resolution loop, IPv6 SYN hangs, or leftover TUN chains after crash:** Routing private DNS IPs (`192.168.1.1:53`) raw through the remote proxy server, letting the proxy core's own server-hostname lookup hit `systemd-resolved` without `PROXY_FWMARK`, silently `DROP`ping IPv6 (causing multi-second SYN hangs on dual-stack games), or leaving `XRAY_TUN_DNS`/`XRAY_TUN_IPV6_BLOCK` active after a backend `SIGKILL` restart.
- **Leak on failed server switch while armed, false `"Blocked"` UI alarms, or orphaned Kill Switch chains:** Rolling back `XRAY_KILLSWITCH` when `set_active_profile(keep_armed=True)` fails to reconnect, reporting `killSwitch.isActive = True` while `status == "connected"`, forgetting to disarm `XRAY_KILLSWITCH` on intentional Disconnect, or failing to detect an orphaned `XRAY_KILLSWITCH` chain in `_main()`.
- **Locking the user out of `/admin` or breaking local LAN play while armed:** Dropping LAN replies from the embedded HTTPS admin panel, mDNS (`224.0.0.0/4`), or Steam Remote Play broadcast discovery (`255.255.255.255/32`) — OR conversely permitting `100.64.0.0/10` (CGNAT ISP uplinks).
- **Leaking `x-hwid`, sending it over plaintext HTTP, or fingerprinting hardware:** Reading `/etc/machine-id` / MAC / DMI serials, logging the HWID value, sending `x-hwid` over `http://`, passing `x-hwid` in `curl` `argv`, or forwarding `x-hwid` across cross-origin redirects.
- **Breaking Astro build or SEO invariants:** Using `readFileSync(new URL('../../../CHANGELOG.md', import.meta.url))` in `changelog.astro` (breaks under Vite bundling), weakening `scripts/seo-check.mjs`, omitting `"VPN"` / `"proxy"` / `"Steam Deck"` (two words), introducing Decky Plugin Store install instructions, drifting donation addresses, or editing `README.md` without updating all four mirror translations in the same commit.
- **Leaking internal wave jargon:** Including "Wave 3" or similar internal labels in public PR titles/descriptions, commits, `CHANGELOG.md`, or user-facing docs.

---

## Constraints

- **Runtime targets:** Node.js `>=22.22.2` (pnpm 9 in CI, `lockfileVersion: '9.0'`), Python `3.11+` (`requirements-dev.txt` pinned), SteamOS immutable root filesystem (`systemd-resolved` + NetworkManager, KDE Plasma 6, `iptables`/`ip6tables` — legacy OR `iptables-nft` backend — with `xt_mark`, `ip6t_REJECT`, and `iptable_nat` when available).
- **Local VM pnpm mismatch:** Global `pnpm` on the VM is `12.21.0`, while CI uses pnpm 9 (`lockfileVersion: '9.0'`). Neither root `package.json` nor `site/package.json` needs dependency changes in Wave 3 — do not touch lockfiles; if any pnpm command runs locally, use pnpm 9 (`npx --yes pnpm@9 ...`).
- **Decky Loader & PyInstaller sandbox quirks:**
  - Plugin runs with `"flags": ["root"]` (`plugin.json:4`), inheriting PyInstaller `LD_LIBRARY_PATH`, `LD_PRELOAD`, `SSL_CERT_FILE`, `SSL_CERT_DIR`, `CURL_CA_BUNDLE`, `REQUESTS_CA_BUNDLE`, `OPENSSL_CONF`. All external commands (`curl`, `iptables`, `ip6tables`, `xray-core version`, `sing-box version`) must use `net_env.clean_subprocess_env()`.
  - `Plugin` has no `__init__` and tests instantiate `Plugin()` without `_main()`; never assume `_main()` ran.
  - `defaults/static/` ships unbundled as `<plugin>/static/` (`scripts/stage-plugin.sh:57-58`) and is governed by `tests/frontend/admin-panel-contract.test.ts` (every `getElementById` must match `admin.html`, every `data-i18n*` key must exist in both `en` and `ru` with exact 6-space indentation `/^ {6}'([^']+)':/gm`, zero `innerHTML`/`outerHTML`/`insertAdjacentHTML`/`document.write`) and ESLint (`eslint.config.mjs`).
- **Ruff & ESLint rules:** Ruff rule set is pinned in `pyproject.toml` (`select = ["E4","E7","E9","F"]`; `main.py` ignores `E402`). Do not widen it.
- **Astro site URL/SEO contract (`.claude/skills/site-astro/SKILL.md`):**
  - `build.format: 'preserve'`, `compressHTML: false` (keeps `<head>` greppable), `base: '/xray-decky'`, `site: 'https://vadimonix.github.io'`.
  - `.github/workflows/pages.yml:6` watches `['site/**', 'package.json', 'CHANGELOG.md', '.github/workflows/pages.yml']`.
  - `scripts/seo-check.mjs --readme` and `--site` run in CI; `astro check` enforces `site/src/i18n/types.ts` `Dict` completeness across all 5 locales.
- **Upstream core constraints verified against Go source:**
  - `XTLS/Xray-core v26.11.9`: `infra/conf/tun.go:69-74` generates a random `utun10..1024` name when `tun.settings.name` is empty; `infra/conf/xray.go:421-422` deprecates `freedom.settings.domainStrategy` in favor of `streamSettings.sockopt.domainStrategy`; `infra/conf/transport_sockopt.go` supports `mark`, `interface`, and `domainStrategy` on `SocketConfig`; `infra/conf/dns.go:29` supports per-server `tag` and `skipFallback`; `proxy/dns/dns.go` only hijacks `A`/`AAAA` queries on `dns` outbound by default; **note** `xray run -test` ignores unknown JSON keys (unlike `sing-box check`), so runtime `sockopt.mark` / DNS behavior requires on-device verification before `v2.4.0`.
  - `SagerNet/sing-box v1.14.9`: `option/dns.go:34-35, 134-136` **removed** legacy DNS server formats in 1.14.0 — DNS servers MUST use typed objects (`"type": "udp"`, `"server": ...`, inheriting `DialerOptions` with `bind_interface`, `routing_mark`, `detour`); `option/rule_action.go` supports `{"action": "hijack-dns"}`; `option/route.go` uses `default_domain_resolver`; `v1.14.x` dynamically links only unversioned libc/pthread and lazily loads `libcronet.so` (extracting only `sing-box` stays valid).

---

## Approaches Considered

### 1. Release Timing After Wave 3 (User Decision)

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **Option 1: Keep `package.json` at `"2.3.2"` throughout Wave 3** | Merge PRs 3.1, 3.2, and 3.3 cleanly into `master` with consolidated `[Unreleased]` notes; `auto-release.yml` stays a clean no-op until maintainer runs the on-device Steam Deck smoke-test checklist, then cuts `v2.4.0` via `scripts/prepare-release.sh 2.4.0`. | Zero risk of publishing an untested `v2.4.0` or pre-release tag affecting users before hardware verification of kernel routing/firewall changes. | **Chosen (user decision)** |
| **Option 2: Cut `v2.4.0-rc.1` pre-release at end of Wave 3** | Bump `package.json` to `"2.4.0-rc.1"` on `master`. | Triggers GitHub Release + pre-release workflow before local hardware validation. | **Rejected (user decision)** |
| **Option 3: Cut `v2.4.0` immediately at end of Wave 3** | Bump `package.json` to `"2.4.0"` on `master`. | Ships invasive core + iptables/routing changes straight to `/releases/latest` and `install-xray-decky.sh` without real-Deck testing. | **Rejected (user decision)** |

### 2. IPv6 Handling in TUN Mode (User Decision + Builder Check)

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **Option A: Fail-closed `ip6tables` `REJECT` of non-local IPv6 (`XRAY_TUN_IPV6_BLOCK`)** | While IPv4 TUN is active, permit `lo`, `fwmark 0x5852`, and non-DNS link-local/ULA/multicast (`fe80::/10`, `fc00::/7`, `ff02::/16`), and reject IPv6 port 53/853 and global IPv6 traffic with `REJECT --reject-with icmp6-adm-prohibited` (falling back to `DROP` if `ip6t_REJECT` is unavailable). | Closes IPv6 IP and IPv6 DNS leaks completely with zero packets leaving the wire; gives instant IPv4 failover for games/apps without Happy Eyeballs (no multi-second SYN hangs); preserves DHCPv6/NDP/mDNS (`ff02::/16`); works with 100% of IPv4-only proxy servers while still allowing IPv6 proxy servers via `fwmark 0x5852`; gracefully skipped on IPv6-disabled kernels (legacy & nft). | **Chosen (user + coordinator decision)** |
| **Option B: Silent `DROP` of non-local IPv6** | End `XRAY_TUN_IPV6_BLOCK` with `-j DROP`. | Because port-53 queries still return AAAA records through the proxy, dual-stack games without Happy Eyeballs stall waiting for IPv6 SYN timeouts. | **Rejected (Builder Check #50 Q3)** |
| **Option C: Dual-stack IPv6 TUN routing** | Assign an IPv6 ULA subnet to `xray0` and route `::/0` through the proxy. | Breaks connectivity whenever the remote proxy server lacks IPv6 egress or rejects IPv6 targets. | **Rejected (user decision)** |

### 3. TUN DNS Leak Closure Strategy

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **Option A: Two-layer defense — OS `nat/OUTPUT` DNAT for private DNS + in-core port-53 rules + marked bootstrap DNS** | `tun_manager.py` installs `XRAY_TUN_DNS` (`iptables -t nat OUTPUT`) skipping `lo` and `fwmark 0x5852` and DNATing RFC1918/CGNAT port 53 to `1.1.1.1:53` (rerouting even same-subnet `192.168.x.1:53` into `xray0`); cores forward public port-53 transparently via `proxy` (preserving A/AAAA/SRV/TXT/HTTPS/DNSSEC), hijack any fallback private-IP port-53 via `dns-out`/`hijack-dns`, and resolve their own server hostname via marked physical bootstrap DNS (`system_bootstrap_dns()`). | Closes BOTH same-subnet router DNS (which otherwise bypasses `default dev xray0` via `/24` LPM) AND off-subnet private DNS; never sends private IPs raw to a remote VPS; preserves non-A/AAAA DNS records; zero DNS loop even with Kill Switch proactively armed. Trade-off: router-local `*.lan` hostnames do not resolve while TUN is active (acceptable privacy trade-off; mDNS `.local` works). | **Chosen** |
| **Option B: In-core `port: 53 -> proxy` rule only** | Add only a routing rule inside Xray/sing-box ahead of `geoip:private -> direct`. | Fails in two fatal ways: (1) home-router DNS on the same `/24` (`192.168.1.1:53`) never enters `xray0` because `/24` beats `0.0.0.0/0` in Linux LPM; (2) private DNS IPs that do enter `xray0` (`10.0.0.53:53`) get sent raw to the remote VPS where they fail. | **Rejected** |
| **Option C: `resolvectl` per-link DNS override only** | Point `systemd-resolved` at a TUN gateway DNS IP. | Only affects apps using `systemd-resolved` stub; apps/games reading `/etc/resolv.conf` directly or querying router/ISP DNS bypass it. | **Rejected** |

### 4. Kill Switch LAN Preservation & Proactive Arming Semantics

| Option | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **Option A: `fwmark` (`0x5852`) + non-DNS LAN/Remote-Play/mDNS permit + proactive TUN arming with `armed` vs `isActive` split** | Replace `--uid-owner 0` with `-m mark --mark 0x5852`; drop unmarked UDP/TCP 53 & TCP 853 before permitting RFC1918, link-local, `224.0.0.0/4` (mDNS), `255.255.255.255/32` (Steam Remote Play `:27036`), and IPv6 `fe80::/10`, `fc00::/7`, `ff02::/16` (keeping CGNAT `100.64.0.0/10` strictly blocked); proactively engage `XRAY_KILLSWITCH` on TUN connect while reporting `status="connected"`, `killSwitch.isActive=False`, `killSwitch.armed=True` (transitioning to `status="blocked"`, `isActive=True` only on crash/failed armed switch/unclean recovery). | Eliminates root-process bypass AND crash leak window; keeps phone access to `/admin` (`:8765`, regardless of fallback port `8765..8775`), SSH, mDNS, and Steam Remote Play working while connected or blocked; zero DNS/internet leak; zero false `"Blocked"` alarms in existing QAM/Admin UI. | **Chosen (coordinator decision)** |
| **Option B: Restrict LAN permit strictly to `--sport 8765`** | Allow only TCP replies from the admin server port. | Proactively arming Kill Switch in TUN mode would immediately break developer SSH, Steam Remote Play/Moonlight, and LAN gaming — contradicting `geoip:private -> direct` — and creates port-drift edge cases if port fallback picks `8766..8775`. | **Rejected** |

---

## Detailed Design

### Execution Order

```
PR 3.1 (chore/wave3-cores-and-downloaders)
  └─► TDD + real binary verification (xray v26.11.9, sing-box v1.14.9) ─► CI green ─► @opus-rev-4 review ─► squash-merge
        └─► PR 3.2 (feat/wave3-tun-privacy-killswitch-hwid)
              └─► TDD + real binary config verification ─► CI + ShellCheck green ─► @opus-rev-4 review ─► squash-merge
                    └─► PR 3.3 (chore/wave3-site-docs-and-notices)
                          └─► astro check + build + seo-check (--readme & --site) + CI green ─► @opus-rev-4 review ─► squash-merge
                                └─► Maintainer runs Pre-v2.4.0 On-Device Steam Deck Smoke-Test Checklist ─► scripts/prepare-release.sh 2.4.0
```

Each PR branches from the latest merged `master`, updates `CHANGELOG.md` under `## [Unreleased]` with concise user-facing bullets (zero internal "Wave" labels), and keeps `package.json` `"version"` at `"2.3.2"`.

---

### Part 1 — PR 3.1: `chore/wave3-cores-and-downloaders` (Core Downloader Hardening & Verified Core Updates)

**Files:** `py_modules/backend/src/xray_version.json`, `py_modules/backend/src/singbox_version.json`, `py_modules/backend/src/xray_downloader.py`, `py_modules/backend/src/singbox_downloader.py`, `py_modules/backend/src/xray_manager.py`, `py_modules/backend/src/update_checker.py`, `main.py`, `.github/workflows/release.yml`, `tests/test_xray_downloader.py`, `tests/test_singbox_downloader.py`, `tests/test_xray_config.py`, `tests/test_update_checker.py`, `tests/test_plugin_lifecycle.py`, `CHANGELOG.md`.

#### 1.1 Pinned Core Updates (`xray_version.json`, `singbox_version.json`, `xray_manager.py`)

1. **`py_modules/backend/src/xray_version.json`:**
   - Bump `"version"` from `"v26.9.9"` to **`"v26.11.9"`**.
   - Set `"sha256"` to **`"b651f7e1d9966ee2c1b1ee1bf8b52c72771824d3065dce96bbc8bcc19ed95f82"`** (verified against both GitHub release asset digest for `XTLS/Xray-core` `v26.11.9` `Xray-linux-64.zip` [16,754,078 bytes, published `2026-11-09T05:31:16Z`] and official `Xray-linux-64.zip.dgst` `SHA2-256`).
   - Update `_comment` to reflect fail-closed checksum enforcement (remove `"when null verification is skipped"`).

2. **`py_modules/backend/src/singbox_version.json`:**
   - Bump `"version"` from `"v1.14.1"` to **`"v1.14.9"`**.
   - Set `"sha256"` to **`"24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33"`** (verified against GitHub release asset digest for `SagerNet/sing-box` `v1.14.9` `sing-box-1.14.9-linux-amd64.tar.gz` [32,066,841 bytes, published `2026-12-11T00:53:01Z`]; builder independently re-verifies with `sha256sum` during real-binary testing).
   - Update `_comment` (and `singbox_downloader.py:6` docstring) to drop stale `"to keep the store package small"` wording (replace with `"to keep the release archive small"`, and note fail-closed `sha256` requirement).

3. **`py_modules/backend/src/xray_manager.py` compatibility fixes for `v26.11.9`:**
   - **P0 TUN interface name fix (`xray_manager.py:346-352`):** Explicitly set `"settings": {"name": "xray0"}` on the `tun` inbound:
     ```python
     config["inbounds"].append(
         {
             "protocol": "tun",
             "settings": {"name": "xray0"},
             "sniffing": sniffing,
             "tag": "tun",
         }
     )
     ```
     Verified in upstream `XTLS/Xray-core` `infra/conf/tun.go:69-74` at `v26.9.9` and `v26.11.9`: omitting `settings.name` causes `GetAvailableTunName()` to allocate a random `utun10`..`utun1024` interface instead of `"xray0"`, breaking `tun_manager.py` and `kill_switch.py`.
   - **`direct` (`freedom`) outbound migration (`xray_manager.py:248-252`):** Replace deprecated `settings.domainStrategy` (`infra/conf/xray.go:421-422`) with `streamSettings.sockopt.domainStrategy`:
     ```python
     direct_outbound = {
         "protocol": "freedom",
         "settings": {},
         "streamSettings": {"sockopt": {"domainStrategy": "UseIP"}},
         "tag": "direct",
     }
     ```
   - Update `tests/test_xray_config.py` to assert `tun["settings"]["name"] == "xray0"` and `direct_outbound["streamSettings"]["sockopt"]["domainStrategy"] == "UseIP"` (and `"domainStrategy" not in direct_outbound["settings"]`).

#### 1.2 Runtime Downloader Hardening (`xray_downloader.py`, `singbox_downloader.py`, `update_checker.py`, `main.py`, `release.yml`)

Apply identical hardening guarantees across both `xray_downloader.py` and `singbox_downloader.py`:

1. **Fail-closed pin validation (no unverified root binary downloads):**
   - Remove `FALLBACK_XRAY_VERSION` and `FALLBACK_SINGBOX_VERSION` from the download path completely.
   - Add `_is_valid_sha256(value: Any) -> bool` checking `isinstance(value, str)` and `re.fullmatch(r"[0-9a-f]{64}", value.strip().lower())`.
   - `pinned_version() -> Optional[str]`: returns the stripped non-empty `"version"` string from `*_version.json`, or `None` if missing/corrupt. Keep `pinned_repo() -> str` returning the repo or default constant, and `pinned_sha256() -> Optional[str]` returning the validated lowercase 64-hex string or `None`.
   - Update `update_checker.py:_core_specs()` (`lines 126-140`) to skip a core cleanly if `pinned_version()` returns `None` (mirroring `plugin_version()` at `update_checker.py:33-41, 178-180`).
   - Update `download_xray(target_dir: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None)` and `download_singbox(target_dir: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None)`:
     - When `version is None`: load pin once; require non-empty `pin.get("version")` AND valid 64-hex `pin.get("sha256")`. If missing/corrupt/invalid, fail closed immediately **before** spawning `curl`, returning `{"success": False, "error": ..., "errorCode": "PIN_INVALID"}`.
     - When `version is not None`: require a valid 64-hex `expected_sha256` (or if `version == pin.get("version")` and `expected_sha256 is None`, accept the pin's `sha256`). If still missing/invalid, return `{"success": False, "error": ..., "errorCode": "PIN_INVALID"}`. Never allow an unverified download.

2. **Version-drift detection (sidecar `.version` stamp + binary probe fallback) & per-core upgrade-failure policy:** *(coordinator call #5)*
   - Define `VERSION_STAMP_NAME = "xray-core.version"` (in `xray_downloader.py`) and `"sing-box.version"` (in `singbox_downloader.py`), stored directly alongside the binary (`binary_path.parent / VERSION_STAMP_NAME`).
   - Define `MIN_COMPATIBLE_SINGBOX_VERSION = (1, 12, 0)` in `singbox_downloader.py` (minimum version supporting PR 3.2's typed DNS and `default_domain_resolver` schema; `v2.3.2` users may have `v1.11.15` cached).
   - Add `installed_version(binary_path: Path) -> Optional[str]`:
     1. If `not binary_present(binary_path)`: return `None`.
     2. Read `binary_path.parent / VERSION_STAMP_NAME` if it exists; if it contains a non-empty normalized tag (e.g., `"v26.11.9"`), return it immediately (zero subprocess cost on steady-state startups).
     3. If the sidecar is absent (existing pre-upgrade user or freshly bundled binary without sidecar): run `[str(binary_path), "version"]` with `timeout=5`, `env=clean_subprocess_env()`, `capture_output=True`, `text=True`:
        - For `xray-core`: parse `r"Xray\s+(\d+(?:\.\d+)+)"` → normalize with leading `"v"`.
        - For `sing-box`: parse `r"sing-box\s+version\s+(\d+(?:\.\d+)+)"` → normalize with leading `"v"`.
        - If parsed successfully, best-effort atomically write the sidecar (ignoring `OSError` if the directory is read-only) and return the normalized tag; on any subprocess/parse error return `None`.
   - Update `ensure_xray_binary(binary_path: Path, version: Optional[str] = None, expected_sha256: Optional[str] = None)` and `ensure_singbox_binary(...)`:
     - Determine `desired_version = version or pinned_version()`. If `desired_version is None`, fail closed with `PIN_INVALID`.
     - Treat as `alreadyPresent: True` **only** when `binary_present(binary_path)` is `True`, (for Xray) `geo_files_present(binary_path.parent)` is `True`, AND `installed_version(binary_path) == desired_version`.
     - Otherwise call `download_xray(binary_path.parent, ...)` / `download_singbox(binary_path.parent, ...)`.
   - **Bundled vs persistent selection & per-core upgrade-failure policy (`main.py:153-179, 474-577, 1715-1812`, `.github/workflows/release.yml:90-103`):**
     - In `.github/workflows/release.yml` (right after `chmod +x bin/xray-core`): write `printf '%s\n' "$XRAY_VERSION" > bin/xray-core.version` so fresh release ZIPs ship with a matching sidecar.
     - In `main.py:_resolve_xray_path(plugin_dir)` and `_resolve_singbox_path(plugin_dir)`: check `[plugin_dir / "bin" / name, _persistent_xray_dir(plugin_dir) / name]`:
       1. First, return any candidate whose `installed_version(candidate) == pinned_version()` (and for Xray, `geo_files_present(candidate.parent)`).
       2. Otherwise, return the first existing executable candidate (so an offline user with an older bundled/cached binary keeps a valid path instead of pointing at a nonexistent file!).
       3. If no candidate exists yet, return `_persistent_xray_dir(plugin_dir) / name`.
     - In `main.py:_ensure_xray_binary()` / `_ensure_singbox_binary()`: if `ensure_*_binary(binary_path)` fails with `TARGET_DIR_ERROR` while `binary_path.parent != _persistent_xray_dir(PLUGIN_DIR)`, retry once into `_persistent_xray_dir(PLUGIN_DIR) / BINARY_NAME`.
     - **Per-core behavior when upgrade download fails (offline or `BLOCKED`):**
       - **`xray-core`:** Because atomic staging never corrupts the existing binary, if an older executable `xray-core` (with geo files) already exists at `xray_manager.xray_binary_path`, log a warning and **allow connecting on the existing binary**, retrying the upgrade on the next boot/connect (matches `main.py:1795-1799`).
       - **`sing-box`:** Add `is_compatible_singbox(binary_path: Path) -> bool` checking `binary_present(binary_path)` and `parse_version(installed_version(binary_path)) >= MIN_COMPATIBLE_SINGBOX_VERSION` (`(1, 12, 0)`). If `_ensure_singbox_binary()` fails and `not is_compatible_singbox(Path(singbox_manager.binary_path))` (e.g., binary is absent OR is a cached `v1.11.15` binary that cannot parse typed DNS / `default_domain_resolver`), **refuse to start it** and return a clear actionable error (`"sing-box update required (connect to internet or unblock kill switch and try again)"`, `ErrorCode.PROCESS_FAILED`) instead of letting `sing-box` crash with a cryptic schema error! If an already-compatible `>= v1.12.0` binary exists while offline, log a warning and allow connecting while retrying on next connect.

3. **Same-filesystem atomic installation (`os.replace`, prevents `ETXTBSY` and partial writes):**
   - Download the archive into a temp directory (`tmp_dir`), verify SHA-256 against `expected_sha` **before** opening the archive.
   - Create a staging directory **inside `target_dir`**: `stage_dir = Path(tempfile.mkdtemp(prefix=".xray-stage-", dir=str(target_dir)))` (guarantees same filesystem as `target_dir`, preventing `EXDEV`).
   - Extract all required files into `stage_dir` (validating required members first).
   - Set permissions inside `stage_dir`: `os.chmod(stage_dir / BINARY_NAME, 0o755)` (and `0o644` for `geoip.dat`, `geosite.dat`, and `VERSION_STAMP_NAME`).
   - Write `f"{resolved_version}\n"` into `stage_dir / VERSION_STAMP_NAME`.
   - Atomically move staged files into `target_dir` via `os.replace(stage_dir / name, target_dir / name)`, moving `VERSION_STAMP_NAME` **last** so an interrupted install still triggers a clean retry next time and never leaves an existing running binary truncated or hit with `ETXTBSY`.
   - Always clean up `stage_dir` and `tmp_dir` in `finally` blocks (`shutil.rmtree(..., ignore_errors=True)`).

4. **Required geo-files consistency (`xray_downloader.py:130-152`):**
   - In `xray_downloader._extract(zip_path, stage_dir)`: require `ARCHIVE_BINARY_NAME` (`"xray"`) **and** every member in `GEO_FILES` (`"geoip.dat"`, `"geosite.dat"`) to exist in `zf.namelist()`. If any is missing, raise `RuntimeError(f"Required files missing from archive: {missing}")` → `download_xray()` returns `errorCode: "ARCHIVE_INVALID"` without modifying `target_dir`.

5. **Download transport hardening (`xray_downloader.py:115-127`, `singbox_downloader.py:88-99`):**
   - Harden `_download_file(url: str, dest: Path) -> Tuple[bool, str]`:
     - Flags: `["curl", "-fsSL", "--proto", "=https", "--proto-redir", "=https", "--connect-timeout", "15", "--max-time", str(_DOWNLOAD_TIMEOUT), "--retry", "2"]`, plus `["--cacert", bundle]` when `system_ca_bundle()` returns a path, followed by `["-o", str(dest), url]`.
     - Run with `env=clean_subprocess_env()`, `timeout=_DOWNLOAD_TIMEOUT + 15`, `capture_output=True`, `text=True`.
     - On non-zero exit / timeout / missing file: return `(False, detail)` with a concise, single-line sanitized summary of `result.stderr` (clamped to 240 chars) or timeout/exception type, included in `DOWNLOAD_FAILED`'s `"error"` field.

---

### Part 2 — PR 3.2: `feat/wave3-tun-privacy-killswitch-hwid` (TUN Privacy, `fwmark` Kill Switch Redesign & Safe `x-hwid`)

**Files:** `py_modules/backend/src/net_env.py`, `py_modules/backend/src/tun_manager.py`, `py_modules/backend/src/kill_switch.py`, `py_modules/backend/src/xray_manager.py`, `py_modules/backend/src/singbox_manager.py`, `py_modules/backend/src/importer.py`, `py_modules/backend/src/import_server.py`, `py_modules/backend/src/profile_store.py`, `py_modules/backend/src/admin_api.py`, `main.py`, `defaults/recover.sh`, `defaults/static/admin.html`, `defaults/static/admin.js`, `defaults/static/admin.css`, `src/services/api.ts`, `tests/test_tun_manager.py`, `tests/test_kill_switch.py`, `tests/test_xray_config.py`, `tests/test_singbox_manager.py`, `tests/test_importer.py`, `tests/test_admin_api.py`, `tests/test_plugin_lifecycle.py`, `tests/frontend/admin-panel-boot.test.ts`, `CHANGELOG.md`.

#### 2.1 Shared Network Constants, Bootstrap DNS & Firewall Subprocess Helper (`net_env.py`)

Add lightweight shared primitives to `py_modules/backend/src/net_env.py` (avoids circular imports across `tun_manager`, `kill_switch`, `xray_manager`, `singbox_manager`):

1. **Shared constants:**
   - `PROXY_FWMARK = 0x5852` (`22610` decimal — ASCII `"XR"`).
   - `PROXY_FWMARK_HEX = f"{PROXY_FWMARK:#x}"` (`"0x5852"`).
   - `TUN_INTERFACE = "xray0"`.
   - `TUN_DNS_TARGET = "1.1.1.1"` (and secondary `"8.8.8.8"`).
   - `LAN_IPV4_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "224.0.0.0/4", "255.255.255.255/32")` *(RFC1918, link-local, mDNS multicast, and Steam Remote Play `:27036` broadcast — intentionally excludes CGNAT `100.64.0.0/10` ISP uplinks)*. *(coordinator call #7)*
   - `PRIVATE_DNS_IPV4_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")` *(RFC1918 + CGNAT for `XRAY_TUN_DNS` DNAT)*.
   - `LAN_IPV6_CIDRS = ("fe80::/10", "fc00::/7", "ff02::/16")` *(link-local, ULA, and link-local multicast for NDP, DHCPv6 `ff02::1:2`, and IPv6 mDNS)*. *(coordinator call #3)*

2. **Bootstrap physical DNS discovery (`system_bootstrap_dns(paths=...) -> List[str]`):**
   - Reads `/run/systemd/resolve/resolv.conf` first (real DHCP/upstream nameservers on SteamOS when `/etc/resolv.conf` points at `127.0.0.53`), falling back to `/etc/resolv.conf`.
   - Parses `nameserver <ip>` lines; skips scoped link-local `%<zone>` addresses, loopback (`127.0.0.0/8`, `::1`), unspecified (`0.0.0.0`, `::`), and invalid IPs; deduplicates preserving order with IPv4 addresses first.
   - Falls back to `["1.1.1.1", "8.8.8.8"]` when no usable non-loopback resolver is found.
   - Also expose `is_ip_literal(host: Optional[str]) -> bool` using `ipaddress.ip_address(host.strip("[]"))`.

3. **Shared `run_iptables` & legacy/nft unavailability detection:** *(coordinator call #6)*
   - `run_iptables(cmd, args, timeout=10.0) -> Tuple[int, str]`: spawns `asyncio.create_subprocess_exec(cmd, "-w", "5", *args, stdout=PIPE, stderr=PIPE, env=clean_subprocess_env())`, awaits `asyncio.wait_for(proc.communicate(), timeout=timeout)`, and kills + awaits `proc.wait()` on `TimeoutError`/`CancelledError` (re-raising `CancelledError`). Returns `(127, ...)` on `FileNotFoundError`.
   - `ipv6_available() -> bool`: `return os.path.exists("/proc/sys/net/ipv6")`.
   - `is_iptables_unavailable(rc: int, err: str) -> bool`: handles **both** legacy `iptables`/`ip6tables` AND `iptables-nft` cleanly — returns `True` when `rc == 127` (binary absent), `rc == 3` (legacy table/module absent), OR (`rc == 1` and lowercased `err` matches known kernel/table unavailability messages: `"table does not exist"`, `"can't initialize"`, `"protocol not supported"`, `"address family not supported"`, `"operation not supported"`, `"no chain/target/match"`, `"could not load"`, `"extension"`).

#### 2.2 TUN Route Metric, Fail-Closed IPv6 Rejection & OS DNS Redirect (`tun_manager.py`, `defaults/recover.sh`)

1. **Ethernet-safe route metric (`tun_manager.py:47`):**
   - Change `TUNManager.ROUTE_METRIC = 50` (outranks both docked wired Ethernet metric `100` and Wi-Fi metric `600`).
   - Keep `ip route add default dev xray0 metric 50` (never `ip route replace`). On `"file exists"`, keep the `ip route show default dev xray0` guard for idempotency. Update `get_tunnel_bypass_interface()` docstring (`line 192`).

2. **Dedicated TUN IPv6 fail-closed chain (`TUN_IPV6_CHAIN = "XRAY_TUN_IPV6_BLOCK"` in `ip6tables` `filter/OUTPUT`):** *(coordinator calls #3, #6)*
   - Installed by `setup_system_route()` immediately after the IPv4 default route is in place (and verified/repaired by `ensure_system_route()` after suspend/resume).
   - Rules inside `XRAY_TUN_IPV6_BLOCK`, in exact order:
     1. `["-A", TUN_IPV6_CHAIN, "-o", "lo", "-j", "RETURN"]`
     2. `["-A", TUN_IPV6_CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"]` *(permits IPv6 proxy servers & marked bootstrap)*
     3. `["-A", TUN_IPV6_CHAIN, "-p", "udp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"]` *(instant failover off IPv6 router DNS `fe80::1`/`fd00::1` onto tunneled IPv4 DNS)*
     4. `["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "53", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"]`
     5. `["-A", TUN_IPV6_CHAIN, "-p", "tcp", "--dport", "853", "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"]` *(blocks IPv6 DoT leaks to LAN/router)*
     6. `["-A", TUN_IPV6_CHAIN, "-d", "fe80::/10", "-j", "RETURN"]`
     7. `["-A", TUN_IPV6_CHAIN, "-d", "fc00::/7", "-j", "RETURN"]`
     8. `["-A", TUN_IPV6_CHAIN, "-d", "ff02::/16", "-j", "RETURN"]` *(permits link-local multicast: NDP, DHCPv6 `ff02::1:2`, IPv6 mDNS)*
     9. `["-A", TUN_IPV6_CHAIN, "-j", "REJECT", "--reject-with", "icmp6-adm-prohibited"]` *(fail-closed with instant IPv4 failover — zero packets emitted on the wire, no multi-second SYN hangs for games without Happy Eyeballs!)*
   - **`ip6t_REJECT` fallback:** If `ip6tables` fails on a `-j REJECT` rule (minimal kernel lacking `ip6t_REJECT`), cleanly fall back to `-j DROP` for rules 3–5 and 9 so IPv6 blocking still succeeds fail-closed.
   - **Important netfilter detail:** Allowed rules use **`-j RETURN`** (never `-j ACCEPT`) so packets return to `OUTPUT` and still traverse `XRAY_KILLSWITCH` (and any user firewall rules) regardless of hook insertion order. Because `setup_system_route()` inserts `XRAY_TUN_IPV6_BLOCK` at `OUTPUT 1` (and `ensure_ipv6_block_first()` keeps it at `OUTPUT 1` if Kill Switch is toggled ON live while connected), dual-stack apps always get instant `REJECT` failover while TUN is connected!
   - **Graceful skip on IPv6-disabled kernels (legacy & nft):** If `not ipv6_available()` (`/proc/sys/net/ipv6` absent), skip with zero subprocesses. If `ip6tables` fails with `is_iptables_unavailable(rc, err)` (covering `rc=127`, legacy `rc=3`, and `iptables-nft` `rc=1` missing-table/module errors), log a notice and skip cleanly without failing IPv4 TUN. On other unexpected errors when IPv6 IS active, roll back the partial IPv6 chain + IPv4 route and fail `setup_system_route()`.

3. **Dedicated TUN IPv4 private-DNS redirect chain (`TUN_DNS_CHAIN = "XRAY_TUN_DNS"` in `iptables -t nat OUTPUT`):**
   - Solves the Linux Longest Prefix Match bypass where `systemd-resolved` or an app queries the home router (`192.168.x.1:53`), which would otherwise match the `/24` connected route on `wlan0`/`eth0` and leak plaintext DNS without ever entering `xray0`.
   - Rules inside `XRAY_TUN_DNS` (`-t nat`), in exact order:
     1. `["-t", "nat", "-A", TUN_DNS_CHAIN, "-o", "lo", "-j", "RETURN"]` *(keeps `127.0.0.53` stub reachable)*
     2. `["-t", "nat", "-A", TUN_DNS_CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "RETURN"]` *(keeps proxy core's own bootstrap DNS to `192.168.x.1:53` untouched — zero loop!)*
     3. For each `cidr` in `PRIVATE_DNS_IPV4_CIDRS` (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `100.64.0.0/10`):
        - `["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", cidr, "-p", "udp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"]`
        - `["-t", "nat", "-A", TUN_DNS_CHAIN, "-d", cidr, "-p", "tcp", "--dport", "53", "-j", "DNAT", "--to-destination", f"{TUN_DNS_TARGET}:53"]`
   - Hooked into `nat/OUTPUT` at position 1. Linux `ip_route_me_harder()` reroutes DNATed packets (`1.1.1.1:53`) straight into `default dev xray0 metric 50`, and conntrack translates replies back to the router's original IP.
   - Graceful skip if `iptables -t nat` fails with `is_iptables_unavailable(rc, err)` (missing `iptable_nat` module — log warning and continue; in-core DNS hijack + `XRAY_KILLSWITCH` port-53 DROP provide defense-in-depth).
   - **Documented trade-off:** Router-local `*.lan` hostnames do not resolve while TUN DNS redirection is active (intentional privacy guarantee; mDNS `.local` on UDP 5353 is unaffected). *(coordinator call #7)*

4. **Idempotent cleanup in `tun_manager.remove_system_route()`, `main.py:_main()`, and `defaults/recover.sh`:** *(coordinator call #4)*
   - `remove_system_route()` unconditionally removes (a) `ip6tables` `XRAY_TUN_IPV6_BLOCK` jumps + flush + delete, (b) `iptables -t nat` `XRAY_TUN_DNS` jumps + flush + delete, and (c) IPv4 routes/legacy rules (`ip route del default dev xray0`, etc.).
   - `main.py:_main()` unconditionally calls `await tun_manager.remove_system_route()` on startup (safe because no core is running at boot — guarantees stale `XRAY_TUN_DNS`, `XRAY_TUN_IPV6_BLOCK`, and `xray0` routes left by a prior `SIGKILL` are cleaned immediately instead of DNATing DNS in plaintext to `1.1.1.1` over the bare uplink!).
   - `defaults/recover.sh` removes `XRAY_KILLSWITCH` (`iptables` + `ip6tables`), `XRAY_TUN_IPV6_BLOCK` (`ip6tables`), and `XRAY_TUN_DNS` (`iptables -t nat`) before cleaning routes and stopping cores (must pass `shellcheck`).

#### 2.3 Core Config Updates: `fwmark`, `direct` Binding, TUN DNS & Bootstrap DNS (`xray_manager.py`, `singbox_manager.py`)

Both cores mark their proxy outbound and bootstrap DNS with `PROXY_FWMARK` (`0x5852` / `22610`), bind `direct` to `outbound_interface` in TUN mode (without `fwmark` — least privilege), and intercept port-53 traffic entering TUN ahead of private-IP bypass rules without breaking non-A/AAAA DNS records or causing bootstrap loops:

1. **Xray (`py_modules/backend/src/xray_manager.py`):**
   - **`proxy` outbound (`tag: "proxy"`):**
     - `sockopt: Dict[str, Any] = {"mark": PROXY_FWMARK}` (always set, in both TUN and non-TUN mode).
     - When `tun_mode and outbound_interface`: `sockopt["interface"] = outbound_interface`.
     - When `not is_ip_literal(address)` (domain proxy server) or `tun_mode`: `sockopt["domainStrategy"] = "UseIP"` so Xray resolves `address` via its internal `"dns"` config (which uses marked `"bootstrap"` outbound) rather than unmarked OS `systemd-resolved`.
   - **`direct` outbound (`tag: "direct"`):**
     - `direct_sockopt = {"domainStrategy": "UseIP"}` (from PR 3.1).
     - When `tun_mode and outbound_interface`: `direct_sockopt["interface"] = outbound_interface` (prevents non-local RFC1918 CIDRs from looping into `xray0`; intentionally omits `"mark"`).
   - **`bootstrap` outbound (`tag: "bootstrap"`) & `"dns"` section (emitted whenever `tun_mode` OR `not is_ip_literal(address)`):**
     - `bootstrap_sockopt = {"mark": PROXY_FWMARK}` + (`{"interface": outbound_interface}` when `tun_mode and outbound_interface`).
     - `bootstrap_outbound = {"protocol": "freedom", "settings": {}, "streamSettings": {"sockopt": bootstrap_sockopt}, "tag": "bootstrap"}`.
     - `dns_servers`:
       - If `not is_ip_literal(address)`: for each `bs_ip` in `system_bootstrap_dns()[:2]`, append `{"address": bs_ip, "domains": [f"full:{address}"], "skipFallback": True, "tag": "dns-direct"}` (`skipFallback: True` guarantees the proxy server's own domain can NEVER fall through to `dns-proxy` and loop!).
       - Append remote tunnel resolvers: `{"address": TUN_DNS_TARGET, "tag": "dns-proxy"}` and `{"address": "8.8.8.8", "tag": "dns-proxy"}`.
     - `config["dns"] = {"servers": dns_servers}`.
   - **TUN `dns-out` outbound (when `tun_mode=True`):**
     - Append `{"protocol": "dns", "tag": "dns-out"}` to `outbounds` (fallback resolver for any private-IP port-53 packet that reaches `xray0` if `nat/OUTPUT` wasn't available).
   - **Routing rules order (`config["routing"]["rules"]`):**
     1. `{"type": "field", "inboundTag": ["api"], "outboundTag": "api"}`
     2. *(when `"dns"` emitted)* `{"type": "field", "inboundTag": ["dns-direct"], "outboundTag": "bootstrap"}`
     3. *(when `"dns"` emitted)* `{"type": "field", "inboundTag": ["dns-proxy"], "outboundTag": "proxy"}`
     4. *(when `tun_mode`)* `{"type": "field", "inboundTag": ["tun"], "port": 53, "ip": ["geoip:private"], "outboundTag": "dns-out"}` *(ahead of `geoip:private -> direct`! Prevents private-IP DNS leaks and avoids sending private IPs raw to remote VPS)*
     5. *(when `tun_mode`)* `{"type": "field", "inboundTag": ["tun"], "port": 53, "outboundTag": "proxy"}` *(forwards all public-IP port-53 queries — including every `nat/OUTPUT`-DNATed query to `1.1.1.1:53` — transparently via `proxy`, preserving A, AAAA, SRV, TXT, HTTPS, DNSSEC)*
     6. `{"type": "field", "ip": ["geoip:private"], "outboundTag": "direct"}`
     7. *(when `tun_mode`)* `{"type": "field", "inboundTag": ["tun"], "outboundTag": "proxy"}`
     8. `{"type": "field", "inboundTag": ["socks", "http"], "outboundTag": "proxy"}`

2. **sing-box (`py_modules/backend/src/singbox_manager.py`):**
   - **`proxy` outbound (`tag: "proxy"`):**
     - Always set `proxy["routing_mark"] = PROXY_FWMARK` (`22610`).
     - When `tun_mode and outbound_interface`: `proxy["bind_interface"] = outbound_interface`.
   - **`direct` outbound (`tag: "direct"`):**
     - `direct = {"type": "direct", "tag": "direct"}`; when `tun_mode and outbound_interface`: `direct["bind_interface"] = outbound_interface` (no `routing_mark`).
   - **`dns` section & `route.default_domain_resolver` (sing-box `v1.14.9` typed DNS schema — emitted whenever `tun_mode` OR `not is_ip_literal(address)`):**
     - `bootstrap_ip = system_bootstrap_dns()[0]` (verified IP literal).
     - `dns_direct = {"type": "udp", "tag": "dns-direct", "server": bootstrap_ip, "routing_mark": PROXY_FWMARK}` (+ `"bind_interface": outbound_interface` when `tun_mode and outbound_interface`).
     - `dns_servers = [dns_direct]`; when `tun_mode`: also add `dns_remote = {"type": "udp", "tag": "dns-remote", "server": TUN_DNS_TARGET, "detour": "proxy"}`.
     - `config["dns"] = {"servers": dns_servers, "final": "dns-remote" if tun_mode else "dns-direct"}`.
     - `config["route"]["default_domain_resolver"] = "dns-direct"` (resolves proxy server domain via `dns-direct` with `routing_mark` + `bind_interface` — zero loop, works under Kill Switch!).
   - **`route.rules` order:**
     1. *(when `tun_mode`)* `{"inbound": ["tun-in"], "port": 53, "ip_is_private": True, "action": "hijack-dns"}` *(ahead of `ip_is_private -> direct`! Fallback for private-IP DNS entering `xray0`)*
     2. *(when `tun_mode`)* `{"inbound": ["tun-in"], "port": 53, "outbound": "proxy"}` *(transparent encrypted forwarding for public-IP & `nat/OUTPUT`-DNATed DNS queries)*
     3. `{"ip_is_private": True, "outbound": "direct"}`
     - `config["route"]["final"] = "proxy"`.

#### 2.4 Kill Switch `fwmark` Redesign, Proactive TUN Arming & Bug Fixes (`kill_switch.py`, `main.py`, `admin_api.py`)

1. **`py_modules/backend/src/kill_switch.py`:**
   - Remove `self.allow_uid` and `--uid-owner` completely; import `PROXY_FWMARK_HEX`, `TUN_INTERFACE`, `LAN_IPV4_CIDRS`, `LAN_IPV6_CIDRS`, `ipv6_available`, `is_iptables_unavailable`, `run_iptables` from `.net_env`.
   - **`_run(cmd, args)`:** Delegate to `run_iptables(cmd, args, timeout=10.0)` (uses `clean_subprocess_env()` + bounded timeout with kill/reap).
   - **`_chain_rules(cmd: str)`:** *(coordinator calls #3, #7)*
     - Common prefix (both IPv4 & IPv6):
       1. `["-A", CHAIN, "-o", "lo", "-j", "ACCEPT"]`
       2. `["-A", CHAIN, "-o", TUN_INTERFACE, "-j", "ACCEPT"]`
       3. `["-A", CHAIN, "-m", "mark", "--mark", PROXY_FWMARK_HEX, "-j", "ACCEPT"]`
       4. `["-A", CHAIN, "-p", "udp", "--dport", "53", "-j", "DROP"]` *(prevents LAN router DNS leak)*
       5. `["-A", CHAIN, "-p", "tcp", "--dport", "53", "-j", "DROP"]`
       6. `["-A", CHAIN, "-p", "tcp", "--dport", "853", "-j", "DROP"]`
     - IPv4 (`_IPV4`):
       7–12. For each `cidr` in `LAN_IPV4_CIDRS` (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, `169.254.0.0/16`, `224.0.0.0/4`, `255.255.255.255/32`): `["-A", CHAIN, "-d", cidr, "-j", "ACCEPT"]` *(preserves LAN access to `:8765` Web Admin Panel for Unblock, SSH, mDNS, and Steam Remote Play `:27036`, while keeping `100.64.0.0/10` CGNAT ISP uplinks strictly blocked!)*
       13. `["-A", CHAIN, "-j", "DROP"]`
     - IPv6 (`_IPV6`):
       7–9. For each `cidr` in `LAN_IPV6_CIDRS` (`fe80::/10`, `fc00::/7`, `ff02::/16`): `["-A", CHAIN, "-d", cidr, "-j", "ACCEPT"]` *(preserves LAN IPv6 admin, NDP, DHCPv6, IPv6 mDNS)*
       10. `["-A", CHAIN, "-j", "DROP"]`
   - **IPv6-disabled kernel handling (legacy & nft, `_apply_family(cmd, required)`):** *(coordinator call #6)*
     - When `not required` (`_IPV6`): if `not ipv6_available()` (`/proc/sys/net/ipv6` absent), return `None` immediately (zero subprocesses); if `_run` fails with `is_iptables_unavailable(rc, err)` (covering `rc=127`, legacy `rc=3`, and `iptables-nft` `rc=1` missing-table/module errors), return `None` cleanly without tearing down IPv4!
   - **Idempotent `activate(xray_process_id)` verification:**
     - When `self.is_active` is already `True`, verify `await self._chain_still_hooked()`. If still hooked, update `self.xray_process_id = xray_process_id` and return `{"success": True, "message": "Kill switch already active"}` without tearing down the chain (zero gap during proactive → crash transition). If externally unhooked, re-apply cleanly.
   - **Fix `deactivate()` state corruption bug (`kill_switch.py:208-223`):**
     - Only set `self.is_active = False`, `self.activated_at = None`, `self.xray_process_id = None` when `not still_hooked`. When `still_hooked` is `True`, preserve `self.is_active = True` and return `{"success": False, "error": ..., "errorCode": "IPTABLES_FAILED"}`.

2. **Proactive TUN arming, fail-closed server switching & management-traffic semantics (`main.py`, `admin_api.py`, `importer.py`):** *(coordinator calls #1, #2, #4)*
   - **UI/API contract separation (prevents false `"Blocked"` warnings in `KillSwitchToggle.tsx:92` and `admin.js:754`):**
     - `kill_switch.is_active` (on `KillSwitch` object): `True` whenever `XRAY_KILLSWITCH` is installed in the kernel (either proactively armed during `CONNECTED` OR blocking during `BLOCKED`).
     - `settings["killSwitch"]["isActive"]`, `get_kill_switch_status()["isActive"]`, and `/api/v1/status["killSwitch"]["isActive"]`: `True` **ONLY** when actively **blocking** (`connection_state.status == ConnectionStatus.BLOCKED` or persisted `killSwitch.isActive` during a non-connected block). Never `True` during a healthy `CONNECTED` session!
     - Additive field `"armed": bool` on `get_kill_switch_status()` and `/api/v1/status["killSwitch"]`: `True` when `kill_switch.is_active and connection_state.status == ConnectionStatus.CONNECTED` (100% backwards-compatible with existing QAM & Admin Panel).
   - **Plugin management traffic under `fwmark` Kill Switch:** *(coordinator call #2)*
     - **While `BLOCKED`:** Fail-closed ("plugin offline except LAN") is intentional. Guard outbound management operations (`test_profiles_latency`, `refresh_subscription`, `check_updates`, and binary downloads during `toggle_connection`/`set_active_profile`) when `connection_state.status == ConnectionStatus.BLOCKED` (or when a download fails while `BLOCKED`) to surface a clear, actionable message telling the user to unblock the Kill Switch first (`"Kill switch is blocking traffic. Unblock traffic before ..."`, `ErrorCode.CONNECTION_ACTIVE` / `NETWORK_ERROR`).
     - **While `CONNECTED` & armed:** Pass `allow_interface_bypass = not kill_switch.is_active` into `import_link()` / `refresh_subscription()` / `fetch_subscription()` (and wire `is_kill_switch_armed=lambda: kill_switch.is_active` into `create_import_app()`), so `importer.py` skips the unmarked `curl --interface <wlan0>` attempt (avoiding a wasted 8 s timeout while `http://127.0.0.1:10809` already reaches the internet through the fwmarked tunnel over `lo`).
   - **Lifecycle transitions in `main.py` (all under `_get_connection_lock()`):**
     1. **`_connect_locked(self, keep_armed: bool = False)`:** *(coordinator call #1)*
        - Record `was_blocked = (connection_state.status == ConnectionStatus.BLOCKED) or bool(kill_switch_pref.get("isActive", False))`.
        - Compute `fail_closed = was_blocked or keep_armed`.
        - Determine `proactive_ks = bool(tun_mode and kill_switch_pref.get("enabled", False))`.
        - After TUN privilege check + `outbound_if` resolution and **before** `manager.start()`: if `proactive_ks`, call `ks_res = await kill_switch.activate(0)`. If `not ks_res.get("success")`: fail closed (`ErrorCode.IPTABLES_FAILED`), do not start core.
        - On **any** connect failure (`outbound_if` missing, `manager.start()` failure, or `tun_manager.setup_system_route()` failure):
          - If `fail_closed` (reconnecting from `BLOCKED` OR switching servers via `set_active_profile(keep_armed=True)`): keep `XRAY_KILLSWITCH` engaged, call `connection_state.set_blocked()`, persist `killSwitch["isActive"] = True` and `connectionState = {"status": "blocked"}`! **Never** call `kill_switch.deactivate()`!
          - Else if `proactive_ks`: roll back `await kill_switch.deactivate()` so a failed initial connect from `DISCONNECTED` does not strand the user offline.
        - On connect success:
          - Set `connection_state.set_connected(process_id, config_file, config)`.
          - Clear `kill_switch_pref["isActive"] = False` in settings.
          - If `proactive_ks`: keep `XRAY_KILLSWITCH` armed (`kill_switch.xray_process_id = process_id`); do **not** call `kill_switch.deactivate()`. (Note: `setup_system_route()` ran after `kill_switch.activate()`, so `XRAY_TUN_IPV6_BLOCK` sits at `ip6tables OUTPUT 1` ahead of `XRAY_KILLSWITCH`, giving instant IPv6 `REJECT` failover.)
          - Else if `was_blocked` or `kill_switch.is_active`: call `await kill_switch.deactivate()`.
     2. **`_disconnect_locked(self, keep_armed: bool = False)`:**
        - Stop supervisor, clear system proxy, remove TUN route + cleanup interface, stop core.
        - If `not keep_armed` and not `kill_switch_pref.get("isActive", False)` and `kill_switch.is_active`: call `await kill_switch.deactivate()` so intentional Disconnect cleanly removes the proactively armed chain and restores normal networking.
     3. **`set_active_profile(profile_id)` (zero-gap fail-closed server switch):** *(coordinator call #1)*
        - Inside `_get_connection_lock()`: when `was_connected`, compute `keep_armed = bool(tun_pref.get("enabled", False) and kill_switch_pref.get("enabled", False) and kill_switch.is_active)`, call `await self._disconnect_locked(keep_armed=keep_armed)`, then `result = await self._connect_locked(keep_armed=keep_armed)`. If reconnect fails, `_connect_locked(keep_armed=True)` stays fail-closed in `BLOCKED` with zero leak window!
     4. **Supervisor `on_crash()` and `restart()`:**
        - `on_crash()`: calls `await kill_switch.activate(pid)` (already armed in TUN mode → zero-gap idempotent verify; engages fresh in non-TUN mode), sets `killSwitch["isActive"] = True`, `connection_state.set_blocked()`, persists `"blocked"`.
        - `restart()`: on success, clears `killSwitch["isActive"] = False`; if `tun_mode and kill_switch_pref.get("enabled", False)`, keeps `XRAY_KILLSWITCH` armed (updates `kill_switch.xray_process_id`); otherwise deactivates `kill_switch`.
     5. **`toggle_kill_switch(enabled)` while `CONNECTED` in TUN mode:**
        - Enabling while `CONNECTED` in TUN mode: immediately calls `await kill_switch.activate(connection_state.xray_process_id or 0)` (returning `IPTABLES_FAILED` without flipping `enabled` if iptables fails), then calls `await tun_manager.ensure_ipv6_block_first()` so `XRAY_TUN_IPV6_BLOCK` stays at `ip6tables OUTPUT 1` ahead of `XRAY_KILLSWITCH` for instant IPv6 failover.
        - Disabling while `CONNECTED` or `BLOCKED`: if `kill_switch_pref.get("isActive", False)` OR `kill_switch.is_active`: stops supervisor/core only if not `CONNECTED`, calls `await kill_switch.deactivate()`, clears `isActive` (and resets `BLOCKED` → `DISCONNECTED`).
     6. **Unconditional `_main()` boot cleanup & reconciliation (`main.py:252-278`):** *(coordinator call #4)*
        - Always call `await tun_manager.remove_system_route()` at boot (safe because no core is running at boot — removes any stale `XRAY_TUN_DNS`, `XRAY_TUN_IPV6_BLOCK`, and `xray0` routes left behind by a prior `SIGKILL`).
        - Always call `hooked = await kill_switch.is_chain_hooked()` at boot (not gated on persisted `BLOCKED`!):
          - If `hooked`: set `connection_state.set_blocked()`, `kill_switch.is_active = True`, persist `connectionState = {"status": "blocked"}` and `killSwitch["isActive"] = True` (guarantees Unblock button is visible even after a `SIGKILL` while proactively armed).
          - If `not hooked` and persisted state had `BLOCKED` or `isActive == True`: reset to `DISCONNECTED` and `isActive = False` (post-reboot cleanup).

#### 2.5 Safe `x-hwid` Header for Subscriptions — Issue #93 (`importer.py`, `profile_store.py`, `main.py`, `admin_api.py`, `admin.{html,js,css}`, `src/services/api.ts`)

1. **Pseudonymous random HWID persistence + one-time `#93` workaround migration (`importer.py`, `profile_store.py`):** *(coordinator call #8)*
   - Expose read-only property `settings` on `ProfileStore` (`return self._settings`).
   - Store under `settings["subscriptionHwid"]`: `{"enabled": True, "hwid": "<32-char lowercase hex>"}`.
   - Strict regex `_HWID_RE = re.compile(r"^[a-f0-9]{32}$")`.
   - **One-time migration helper `_read_legacy_workaround_hwid(candidates=...) -> Optional[str]`:**
     - Runs **only** when `settings.getSetting("subscriptionHwid", None)` is not yet initialized (never re-read after `regenerate_hwid()`).
     - Resolves the Deck user's home directory via `DECKY_USER_HOME` (environment variable or `decky.DECKY_USER_HOME` when importable), falling back to `pwd.getpwnam(DECKY_USER).pw_dir` if `DECKY_USER` is set, else `Path.home()` (for non-root/tests) — because the plugin runs as `root` (`"flags": ["root"]`), where `~` / `Path.home()` resolves to `/root` while the `#93` workaround file lives at `/home/deck/.config/xray-decky/hwid` — and checks `<resolved_home>/.config/xray-decky/hwid`: verifies via `os.lstat()` that the path is a regular non-symlink file (`stat.S_ISREG(st.st_mode)` and not `S_ISLNK`), `st.st_size <= 64`, and its stripped UTF-8 contents match `_HWID_RE`. If valid, imports that exact 32-hex ID into `SettingsManager` so users who applied the Issue #93 workaround don't consume a second provider device slot!
   - Helpers in `importer.py`:
     - `ensure_hwid_settings(settings) -> Dict[str, Any]`: normalizes non-dict values, defaults `enabled` to `True` (strict `isinstance(..., bool)`), imports legacy workaround ID on first init if valid or generates `secrets.token_hex(16)`, commits only when changed. **NEVER** reads `/etc/machine-id`, MAC addresses, DMI, or hardware serials; **NEVER** prints or logs the HWID value.
     - `get_active_hwid(settings) -> Optional[str]`: returns `cfg["hwid"]` if `cfg["enabled"]` else `None`.
     - `set_hwid_enabled(settings, enabled: bool) -> Dict[str, Any]`: updates `enabled`, commits, returns `{"enabled": bool, "hwid": str}`.
     - `regenerate_hwid(settings) -> Dict[str, Any]`: generates a fresh `secrets.token_hex(16)` guaranteed `!= previous`, commits, returns `{"enabled": bool, "hwid": str}`.

2. **HTTPS-only, cross-origin redirect safety & stdin-only `curl` header (`importer.py`):** *(coordinator call #8)*
   - Helper `_url_origin(url: str) -> Optional[Tuple[str, str, int]]`: splits via `urllib.parse.urlsplit(url)`; requires `scheme in ("http", "https")` and non-empty `hostname`; returns `(scheme.lower(), hostname.lower(), parsed.port or (443 if scheme == "https" else 80))`.
   - Helper `_should_send_hwid(current_url: str, initial_origin: Optional[Tuple[str, str, int]], hwid: Optional[str]) -> bool`: returns `True` **only** when:
     1. `hwid` is a string matching `_HWID_RE`,
     2. `initial_origin is not None` and `initial_origin[0] == "https"` (**HTTPS-only** — never sent over plaintext `http://`!), AND
     3. `_url_origin(current_url) == initial_origin` (rejects cross-origin redirects, port changes, and `https` → `http` downgrades!).
   - Constants `_MAX_REDIRECTS = 5`, `_REDIRECT_STATUSES = (301, 302, 303, 307, 308)`.
   - **`_fetch_via_aiohttp(url, timeout, proxy=None, hwid=None)`:**
     - Manual redirect loop (`for _ in range(_MAX_REDIRECTS + 1):`) calling `session.get(current_url, headers=headers, proxy=proxy, allow_redirects=False)` with a single `ClientTimeout(total=timeout)`:
       - Build `headers = {"User-Agent": _USER_AGENT}`; attach `headers["x-hwid"] = hwid` **only** when `_should_send_hwid(current_url, initial_origin, hwid)` is `True`.
       - On redirect status with `Location`: resolve via `urllib.parse.urljoin(current_url, location)`, validate `http`/`https` scheme and no `\r`/`\n`/`\x00`, and continue loop.
       - On `200`: read capped body + parse `Subscription-Userinfo`. Otherwise return `SubscriptionResponse(None, None)`.
   - **`_fetch_via_curl(url, timeout, interface=None, hwid=None)`:**
     - Remove `-L` and `--max-redirs` from `curl` `argv` (`curl -L` forwards custom headers across cross-origin redirects). Keep `--proto =http,https` and `--proto-redir =http,https` as defense-in-depth.
     - Follow up to `_MAX_REDIRECTS` hops in Python with a shared `deadline = time.monotonic() + timeout`:
       - Build stdin `--config -` payload: `url = "<escaped_url>"\n`, plus `header = "x-hwid: <hwid>"\n` **only** when `_should_send_hwid(current_url, initial_origin, hwid)` is `True` (strictly via stdin — **never** in `argv` / `/proc/<pid>/cmdline`).
       - Parse `(status, headers, body) = _split_curl_output(raw)`. On redirect status with `location`: resolve `next_url`, validate `http`/`https` and no control chars, and loop (automatically dropping `header = "x-hwid: ..."` if origin changed or downgraded to `http`).
   - **`fetch_subscription(url, timeout=FETCH_TIMEOUT, hwid=None, allow_interface_bypass=True)` & `import_link(store, link, *, allow_interface_bypass=True)`:**
     - `fetch_subscription()` forwards `hwid=hwid` to all attempts and skips the unmarked `curl --interface` attempt when `not allow_interface_bypass`.
     - `import_link(store, link, ...)` reads `hwid = get_active_hwid(store.settings)` and passes it to `fetch_subscription(...)` — automatically covering QAM paste, QR `/import`, Admin `/api/v1/import`, manual refresh, and scheduled auto-refresh.

3. **Backend RPCs, Admin API & Admin Panel UI (`main.py`, `admin_api.py`, `src/services/api.ts`, `defaults/static/admin.{html,js,css}`):** *(coordinator call #8)*
   - **Backend RPCs (`main.py`):**
     - `get_hwid_status(self)` → `create_success_response(ensure_hwid_settings(settings))`.
     - `toggle_hwid(self, enabled: bool)` → `create_success_response(set_hwid_enabled(settings, bool(enabled)))`.
     - `regenerate_hwid(self)` → `create_success_response(regenerate_hwid(settings))`.
     - Wire `"get_kill_switch_status": self.get_kill_switch_status`, `"toggle_hwid": self.toggle_hwid`, and `"regenerate_hwid": self.regenerate_hwid` into `register_admin_routes()` handlers in `main.py:_start_import_server()`.
   - **Admin API (`admin_api.py`):**
     - In `GET /api/v1/status`: include `"hwid": ensure_hwid_settings(settings)` and `"killSwitch": {"enabled": ..., "isActive": ..., "armed": ...}` (reading live `armed` from `handlers["get_kill_switch_status"]` when registered, defaulting `False` for minimal test harnesses).
     - `POST /api/v1/hwid` (`require_json=True`, expects `{"enabled": bool}` → `400` on invalid body) → calls `handlers["toggle_hwid"](body["enabled"])`.
     - `POST /api/v1/hwid/regenerate` (`allow_empty_body=True`) → calls `handlers["regenerate_hwid"]()`.
     - Update `tests/test_admin_api.py:_make_handlers()` and add endpoint tests.
   - **Frontend API wrappers (`src/services/api.ts`):**
     - Add optional `armed?: boolean` on `KillSwitchStatusResponse`, plus typed `HwidStatusResponse` and `callable` wrappers `getHwidStatus`, `toggleHwid`, `regenerateHwid`.
   - **Web Admin Panel (`defaults/static/admin.html`, `admin.js`, `admin.css`):**
     - Add an `.option-row` inside the Options card (`admin.html:182-223`) with `<input id="hwid-toggle" type="checkbox" role="switch" data-i18n-aria="options.hwid" />`, plus a compact `.option-subrow` showing `<code id="hwid-value" class="mono"></code>` (populated strictly via `textContent`) and `<button id="hwid-regen-btn" type="button" class="btn btn-ghost btn-small" data-i18n="options.hwidRegen">Regenerate</button>`.
     - Before calling `POST /api/v1/hwid/regenerate`, prompt via `window.confirm(t('options.hwidRegenConfirm'))` warning that regenerating may count as a new device on providers with device limits (`"Generate a new subscription ID? This may count as a new device on providers with device limits."` + Russian translation).
     - Add matching EN & RU i18n keys (`options.hwid`, `options.hwidDesc`, `options.hwidRegen`, `options.hwidRegenConfirm`, `toast.hwidRegen`, `toast.hwidRegenFail`) with exact 6-space indentation in `admin.js` so `tests/frontend/admin-panel-contract.test.ts` passes, plus jsdom tests in `tests/frontend/admin-panel-boot.test.ts`.

---

### Part 3 — PR 3.3: `chore/wave3-site-docs-and-notices` (Marketing Site Overhaul, Docs & Legal Hygiene)

**Files:** `site/astro.config.mjs`, `site/public/assets/**` (delete 31 unused files), `site/optimize-images.sh` (delete), `site/public/scripts/**` (delete), `site/public/styles/**` (delete), `site/src/styles/main.css` *(moved)*, `site/src/scripts/demo.ts` *(moved)*, `site/src/scripts/donate.ts` *(moved)*, `site/src/lib/changelog.ts` *(new)*, `site/src/layouts/Base.astro`, `site/src/components/Landing.astro`, `site/src/components/Guide.astro`, `site/src/components/JsonLd.astro`, `site/src/components/LangSwitcher.astro`, `site/src/pages/changelog.astro`, `site/src/i18n/locales.ts`, `site/src/i18n/types.ts`, `site/src/i18n/{en,ru,zh,fa,es}.ts`, `THIRD_PARTY_NOTICES.md`, `scripts/stage-plugin.sh`, `.github/workflows/ci.yml`, `tests/test_scripts_and_packaging.py`, `README.md`, `README.ru.md`, `README.zh-CN.md`, `README.fa.md`, `README.es.md`, `SECURITY.md`, `CONTRIBUTING.md`, `docs/DEVELOPMENT.md`, `INSTALLATION.md`, `pyproject.toml`, `AGENTS.md`, `.claude/skills/site-astro/SKILL.md`, `.github/ISSUE_TEMPLATE/bug_report.md`, `CHANGELOG.md`.

#### 3.1 Marketing Site Asset Cleanup, Static Changelog & Vite Bundling (`site/`)

1. **Delete 31 unused image files (~22.6 MB) + `site/optimize-images.sh`:**
   - Keep **only** `site/public/assets/hero-banner-800w.png` (README×5 banner + `seo-check.mjs:36` + `og:image`) and `site/public/assets/icon-gradient-512.png` (`plugin.json:9` + site favicon).
   - Delete `site/public/assets/hero-banner.png`, `hero-banner-{400,800,1200}w.{avif,webp}` (7 files), the entire `site/public/assets/features/` directory (24 files), and obsolete `site/optimize-images.sh`.

2. **Build-time static Changelog (`site/src/lib/changelog.ts`, `site/src/pages/changelog.astro`):** *(Builder Check correction)*
   - Create `site/src/lib/changelog.ts` porting the Keep-a-Changelog parser + safe HTML-escaping inline Markdown renderer (`escapeHtml`, `renderInline`, `parseChangelog`, `categoryClass`) from `site/public/scripts/changelog.js`.
   - In `site/src/pages/changelog.astro`:
     - Import `CHANGELOG.md` statically via Vite's `?raw` suffix:
       ```ts
       import changelogRaw from '../../../CHANGELOG.md?raw';
       ```
       *(Do **not** use `readFileSync(new URL('../../../CHANGELOG.md', import.meta.url))` — under Astro's Vite build, `import.meta.url` points into the bundled output chunk and Vite rewrites `new URL(literal, import.meta.url)` as an emitted asset.)*
     - Render `.cl-timeline` entries statically inside `<main id="main-content" class="cl-wrap">`.
     - Remove `#cl-loading`, `#cl-error`, and the `<script>` tag; remove dead `.cl-loading` / `@keyframes cl-dots` / `.cl-error` rules from `main.css`.
     - Delete `site/public/scripts/changelog.js`.
     - Preserve `"VPN & proxy client for Steam Deck"` positioning in `changelog.astro`'s meta description: `'Xray Decky changelog — every release of the open-source VPN & proxy client for Steam Deck.'`.
     - Note: `.github/workflows/pages.yml:6` already triggers rebuilds on pushes touching `CHANGELOG.md`, so the static page stays automatically in sync with `master`.

3. **Vite-bundled CSS & JS + `prefetch: true` (`site/astro.config.mjs`, `site/src/styles/`, `site/src/scripts/`):**
   - Move `site/public/styles/main.css` → `site/src/styles/main.css` and import it in `site/src/layouts/Base.astro` frontmatter (`import '../styles/main.css';`), removing `<link rel="stylesheet" href={withBase('styles/main.css')} />`.
   - Delete dead CSS selectors `.badge-alpha` (`main.css:125-129`) and `.proto-chip-soon` (`main.css:393`).
   - Move `site/public/scripts/demo.js` → `site/src/scripts/demo.ts` and `site/public/scripts/donate.js` → `site/src/scripts/donate.ts`; import both from a Vite-bundled `<script>` block in `Landing.astro` (removing `<script is:inline src=...>` tags and removing the empty `site/public/styles/` and `site/public/scripts/` directories).
   - Add `prefetch: true` in `site/astro.config.mjs` (keeping `build.format: 'preserve'`, `compressHTML: false`, and the exact sitemap `serialize()` hook intact).

#### 3.2 Site RTL, A11y, Progressive Enhancement, i18n, OG & JSON-LD Fixes (`site/src/`)

1. **Favicon & Open Graph metadata (`Base.astro`, `site/src/i18n/locales.ts`, `JsonLd.astro`):**
   - Add `<link rel="icon" type="image/png" href={withBase('assets/icon-gradient-512.png')} />` in `Base.astro` `<head>`.
   - Add `ogLocales: Record<Locale, string>` in `site/src/i18n/locales.ts`: `{ en: 'en_US', ru: 'ru_RU', zh: 'zh_CN', fa: 'fa_IR', es: 'es_ES' }`.
   - In `Base.astro`: emit `<meta property="og:site_name" content="Xray Decky" />`, `<meta property="og:locale" content={ogLocales[locale]} />`, and (when `hasVariants`) per-line `<meta property="og:locale:alternate" content={ogLocales[other]} />` for each of the other 4 locales.
   - In `JsonLd.astro:59`: change `license: 'MIT'` → `license: 'https://opensource.org/licenses/MIT'`.

2. **Accessibility & semantic HTML (`Base.astro`, `Landing.astro`, `Guide.astro`, `changelog.astro`, `LangSwitcher.astro`, `main.css`):**
   - **Skip-to-content link:** Add `<a class="skip-link" href="#main-content">{t.nav.skipToContent}</a>` as the first element inside `<body>` in `Base.astro` (translated in all 5 locales), add `id="main-content"` to `<main>` in `Landing.astro`, `Guide.astro`, and `changelog.astro`, and style `.skip-link` cleanly in `main.css`.
   - **`:focus-visible`:** Add clear keyboard focus outlines (`:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; border-radius: 3px; }`) in `main.css`.
   - **`Landing.astro:61` `aria-label` role fix:** Convert `<div class="hero-demo" id="demo" ...>` to `<figure class="hero-demo" id="demo" data-state="idle" aria-label={t.hero.demoAriaLabel}>` with `<div class="demo-stage" aria-hidden="true">...</div>` and `<figcaption class="demo-caption">{t.hero.demoCaption}</figcaption>` (resetting `margin: 0` on `.hero-demo` in `main.css`).
   - **`LangSwitcher.astro`:**
     - Pass `ariaLabel={t.nav.langAriaLabel}` from `Base.astro` (translated in all 5 locales, replacing hardcoded `"Language"`).
     - Use `lang={hreflangCodes[loc]}` (fixes `zh` → `zh-CN`).
     - Set `aria-current={hasVariants && loc === locale ? 'page' : undefined}` (prevents marking `/` as current page when viewing EN-only `changelog.html`).

3. **RTL, progressive enhancement & localized `demo.ts` (`Base.astro`, `Landing.astro`, `demo.ts`, `main.css`, `types.ts`, all 5 `i18n/*.ts`):**
   - **`/fa/` RTL fix:** Add `.demo-stage { direction: ltr; }` in `main.css` so the Steam Deck + phone hardware mockup keeps physical left/right geometry under `<html dir="rtl">` while `.demo-caption` remains RTL.
   - **No-JS visibility & SSR countups:**
     - Add `<script is:inline>document.documentElement.classList.add('js');</script>` in `Base.astro` `<head>`.
     - Scope hidden reveal state to `.js .reveal { opacity: 0; transform: translateY(22px); ... }` and `.js .reveal.is-in { opacity: 1; transform: none; }` (and update `@media (prefers-reduced-motion: reduce)` accordingly) so visitors/crawlers without JS see all content immediately.
     - In `Landing.astro:50`, render `<b data-countup={stat.countup}>{stat.countup}</b>` instead of `0`.
   - **Pause on hidden tab & localize `demo.ts` + `Landing.astro` `"Kill switch"`:**
     - Extend `Dict['hero']['demo']` (`types.ts` + all 5 `{en,ru,zh,fa,es}.ts` dicts) with `killSwitch`, `connectingStatus`, `connectingPill`, `connectingSub`, `connectedStatus`, `connectedPill`, `connectedSub`.
     - Replace hardcoded `Kill switch` (`Landing.astro:102`) with `{t.hero.demo.killSwitch}`, attach `data-demo-i18n={JSON.stringify(t.hero.demo)}` on `#demo`, and read those localized strings inside `demo.ts` instead of overwriting with hardcoded English.
     - In `demo.ts`, combine `inView` (from `IntersectionObserver`) with `!document.hidden` via `document.addEventListener('visibilitychange', ...)` so timers pause immediately when the tab is hidden and resume cleanly when visible.

4. **Stale facts & dead keys cleanup across all 5 `site/src/i18n/{en,ru,zh,fa,es}.ts` dicts + `types.ts`:**
   - `hero.stats[0].countup`: `6` → **`7`** (all 7 protocols: VLESS, VMess, Trojan, Shadowsocks, SOCKS5, Hysteria2, TUIC).
   - `hero.stats[1].countup` & `features[7].html`: replace stale `199` backend tests with the exact passing `pytest tests/` count verified on the branch at PR 3.3 time (already `340` on `0613d06`, ~`380+` after PRs 3.1 + 3.2; update all 5 dicts identically, including Farsi numerals in `fa.ts:96`).
   - `features[0].html` & `guide.prereqHtml[2]`: include `<code>socks://</code>` alongside the other 6 URI schemes in all 5 dicts.
   - `faq[1].html` ("TUN mode not working"): remove obsolete `INSTALLATION.md` sudoers instructions across all 5 dicts; explain that the plugin requests root privileges via Decky Loader automatically and to check Decky Loader / restart `plugin_loader` if privileges report missing.
   - `faq[2].html` ("Kill switch is blocking traffic") & `guide.troubleshootingHtml`: replace repo source path `defaults/recover.sh` with the actual on-device path `~/homebrew/plugins/xray-decky/recover.sh` (`sudo bash ~/homebrew/plugins/xray-decky/recover.sh`) across all 5 dicts.
   - `faq[4].html` ("xray-core binary missing"): replace deleted `backend/out/` path with the actual runtime/plugin bin paths (`~/homebrew/data/xray-decky/bin/` or `~/homebrew/plugins/xray-decky/bin/` alongside `geoip.dat` & `geosite.dat`) across all 5 dicts.
   - Remove unused `donate.assetHeader`, `donate.networkHeader`, `donate.addressHeader` keys from `site/src/i18n/types.ts:132-134` and all 5 `{en,ru,zh,fa,es}.ts` dicts (`Donate.astro` renders a `<ul>`, never a table).

#### 3.3 Legal Notices, Packaging, README×5, Docs & Changelog Hygiene

1. **`THIRD_PARTY_NOTICES.md`, `scripts/stage-plugin.sh`, `.github/workflows/ci.yml`, `tests/test_scripts_and_packaging.py`:**
   - Update `THIRD_PARTY_NOTICES.md` to accurately distinguish:
     - **Xray-core (`XTLS/Xray-core`, MPL-2.0):** Official, unmodified release binary (`bin/xray-core`, `geoip.dat`, `geosite.dat`) is **bundled** in published GitHub Release ZIPs (`.github/workflows/release.yml`) and re-downloaded on demand from upstream GitHub Releases if missing or outdated (`py_modules/backend/src/xray_version.json`). Not modified; upstream source available at `https://github.com/XTLS/Xray-core`.
     - **sing-box (`SagerNet/sing-box`, GPL-3.0-or-later):** **Not** bundled in this repository or in release ZIPs; downloaded on demand at runtime from upstream GitHub Releases into `DECKY_PLUGIN_RUNTIME_DIR/bin/` only when a user connects to a Hysteria2 or TUIC profile (`py_modules/backend/src/singbox_version.json`). Executed as a separate subprocess; unmodified upstream source at `https://github.com/SagerNet/sing-box`.
   - In `scripts/stage-plugin.sh:41`: change `cp package.json plugin.json main.py LICENSE "$DEST/"` → `cp package.json plugin.json main.py LICENSE THIRD_PARTY_NOTICES.md "$DEST/"`.
   - In `.github/workflows/ci.yml:60-65`: add `THIRD_PARTY_NOTICES.md` to the required zip entries check.
   - In `tests/test_scripts_and_packaging.py:36-41`: assert `(dest / "THIRD_PARTY_NOTICES.md").is_file()`.

2. **README×5 synchronized updates (`README.md`, `README.ru.md`, `README.zh-CN.md`, `README.fa.md`, `README.es.md`):**
   - Update **all five** files in the same commit with identical section counts and structure (`node scripts/seo-check.mjs --readme` must pass):
     - Prerequisites: `Node.js v16.14+` → `Node.js 22.22.2+`, `Python 3.x` → `Python 3.11+`.
     - Localized GitHub Pages documentation link:
       - `README.md` → `https://vadimonix.github.io/xray-decky/`
       - `README.ru.md` → `https://vadimonix.github.io/xray-decky/ru/`
       - `README.zh-CN.md` → `https://vadimonix.github.io/xray-decky/zh/`
       - `README.fa.md` → `https://vadimonix.github.io/xray-decky/fa/`
       - `README.es.md` → `https://vadimonix.github.io/xray-decky/es/`
     - Add links to `CHANGELOG.md`, `SECURITY.md`, and `THIRD_PARTY_NOTICES.md` in the License / Resources section of all 5 READMEs without altering `## ` heading counts, H1 keywords, switcher row, hero banner, or donation addresses.

3. **Documentation & metadata refresh:**
   - **`CONTRIBUTING.md`:** Fix broken anchor `README.md#xray-core-binary-missing` (`line 71`) → `README.md#setup`; replace nonexistent `./deploy-sync.sh` (`lines 144, 226`) with `./deploy.sh` / `pnpm run deploy`; remove obsolete `Optional: TUN mode development` (`lines 15, 164-166`).
   - **`docs/DEVELOPMENT.md`:** Replace nonexistent `./deploy-sync.sh` (`lines 100, 167`) with `./deploy.sh` (`pnpm run deploy`).
   - **`INSTALLATION.md`:** Rewrite concisely to match current behavior — explain the two supported install channels (installer script / `.desktop`, release zip via Decky Developer URL; never Decky Plugin Store), clarify that `plugin.json` sets `"flags": ["root"]` so TUN mode requires **no manual `/etc/sudoers.d/decky-tun` setup**, document how TUN privileges (`CAP_NET_ADMIN` + `/dev/net/tun`), automatic routing (`xray0`, metric 50, IPv6/DNS protection — noting that router-local `*.lan` DNS names do not resolve while TUN DNS redirect is active), and `sudo bash ~/homebrew/plugins/xray-decky/recover.sh` work.
   - **`SECURITY.md`:** Refresh drifted references (`admin_api.py`, `import_server.py`, `cert_utils.py`, `main.py`) and update posture to reflect Wave 2 & Wave 3 controls: authenticated rotating `X-Import-Token` (`#token=`) on `POST /import` (replacing the obsolete `"Intentionally open endpoint"` claim at `lines 53-57`), header-only `X-Admin-Token` (`#token=`) on `/api/v1/*` (removing `?token=`), pre-auth `Sec-Fetch-Site` + JSON checks, strict CSP/security headers, atomic `0600` TLS keys with SANs + 30-day renewal, `0700`/`0600` runtime configs with boot purge, fail-closed SHA-256 + version-pinned core downloads (removing `"store package"` wording at `lines 74-75`), `fwmark` (`0x5852`) Kill Switch + TUN IPv6/DNS leak closure, and safe pseudonymous HTTPS-only `x-hwid` with same-origin redirect enforcement.
   - **`pyproject.toml`:** Update `version` (`"2.3.2"` with comment that `package.json` is the canonical release version) and update `description` to `"VPN & proxy client for Steam Deck — Decky Loader plugin for VLESS (REALITY), VMess, Trojan, Shadowsocks, SOCKS5, Hysteria2 and TUIC"`. Keep `[tool.ruff.lint]` pinned (`select = ["E4", "E7", "E9", "F"]`).
   - **`AGENTS.md`:** Remove nonexistent `cryptography` from `Active Technologies` (`line 106`).
   - **`.claude/skills/site-astro/SKILL.md`:** Remove the stale `optimize-images.sh` bullet at `line 50`. *(Builder Check correction)*
   - **`.github/ISSUE_TEMPLATE/bug_report.md`:** Refresh stale version examples (`0.3.0-alpha.1` → `2.3.2`, `Stable 3.5` → `Stable 3.6`).
   - **`CHANGELOG.md`:** Consolidate the duplicate `### Changed` (`lines 36, 131`) and `### Fixed` (`lines 43, 177`) subsections under `## [Unreleased]` into one clean Keep a Changelog `[Unreleased]` block (`### Added`, `### Changed`, `### Security`, `### Fixed`), incorporating Wave 3 user-facing bullets with no internal "Wave" labels. Keep `package.json` `.version` at `"2.3.2"`.

---

## Verification Plan

Every PR runs TDD, local verification, full GitHub Actions CI, and an independent `@opus-rev-4` review before squash-merge to `master`:

1. **PR 3.1 (`chore/wave3-cores-and-downloaders`):**
   - Backend unit tests & lint: `ruff check py_modules/ tests/ main.py conftest.py` and `pytest tests/` (including new tests for sidecar `.version` stamp match/mismatch, binary `version` probe fallback, read-only dir fallback to persistent dir, per-core upgrade-failure policy [older `xray-core` offline fallback vs refusing pre-`1.12` `sing-box` with clear `"sing-box update required"` error], atomic `os.replace` inside `target_dir` without `ETXTBSY`, fail-closed `PIN_INVALID` on missing/corrupt JSON or missing/malformed `sha256`, hardened `curl` flags `--proto =https --proto-redir =https --connect-timeout 15 --cacert` + stderr error detail, required `geoip.dat`/`geosite.dat` archive validation, `update_checker` handling `None` pin, `xray_manager` `tun.settings.name == "xray0"` and `direct` `streamSettings.sockopt.domainStrategy == "UseIP"`).
   - **Real-binary verification (mandatory before PR open):** Download official `XTLS/Xray-core v26.11.9` (`Xray-linux-64.zip`) and `SagerNet/sing-box v1.14.9` (`sing-box-1.14.9-linux-amd64.tar.gz`) into a temporary scratch dir outside the repo, independently verify `sha256sum` matches `xray_version.json` / `singbox_version.json`, and run:
     - `xray run -test -c <cfg>` (with `geoip.dat`/`geosite.dat` next to binary) across all generated Xray configs (VLESS REALITY/TLS/WS/gRPC/HTTPUpgrade/XHTTP/mKCP, VMess, Trojan, Shadowsocks AEAD/2022, SOCKS, normal + TUN) — confirming exit `0` and **zero deprecation warnings**. *(Note: `xray run -test` does not reject unknown JSON keys; runtime mark/DNS behavior is additionally validated in the Pre-v2.4.0 Steam Deck checklist below.)*
     - `sing-box check -c <cfg>` across all generated sing-box configs (Hysteria2 plain/insecure/salamander, TUIC plain/bbr/native/ALPN, normal + TUN) — confirming exit `0` and zero deprecation warnings.
   - Confirm `jq -r '.version' package.json` == `2.3.2`.

2. **PR 3.2 (`feat/wave3-tun-privacy-killswitch-hwid`):**
   - Backend unit tests & lint: `ruff check py_modules/ tests/ main.py conftest.py` and `pytest tests/` covering:
     - `tun_manager`: `ROUTE_METRIC == 50`, `XRAY_TUN_IPV6_BLOCK` rule order (`-j RETURN` on `lo` / `mark` / `fe80::/10` / `fc00::/7` / `ff02::/16`, `REJECT --reject-with icmp6-adm-prohibited` on port 53/853 and final rule with `DROP` fallback), IPv6-disabled graceful skip (`/proc/sys/net/ipv6` absent, `rc=127`, legacy `rc=3`, `iptables-nft` `rc=1` missing-table stderr), `XRAY_TUN_DNS` (`nat/OUTPUT` skips `lo` and `fwmark 0x5852`, DNATs RFC1918/CGNAT UDP+TCP 53 → `1.1.1.1:53`, skips cleanly on `is_iptables_unavailable`), unconditional teardown of both chains.
     - `xray_manager` & `singbox_manager`: `PROXY_FWMARK` (`0x5852`) on `proxy` & bootstrap, `direct` bound to `outbound_interface` without `fwmark`, TUN port-53 rules ahead of private-IP bypass (`dns-out`/`hijack-dns` for private port 53 + raw `proxy` for public port 53), bootstrap DNS for domain servers (`skipFallback: True` in Xray; typed `type: "udp"` + `default_domain_resolver` in sing-box).
     - **Real-binary verification (mandatory):** Re-run `xray run -test` (`v26.11.9`) and `sing-box check` (`v1.14.9`) on all PR 3.2 generated configs (domain-address + IP-address, normal + TUN mode) confirming exit `0` and zero warnings.
     - `kill_switch` & `test_plugin_lifecycle`: `-m mark --mark 0x5852` (no `--uid-owner`), port 53/853 DROP before LAN CIDRs (`RFC1918` + `169.254/16` + `224/4` + `255.255.255.255/32`, excluding `100.64/10`; IPv6 `fe80::/10`, `fc00::/7`, `ff02::/16`), legacy + nft IPv6-disabled skip, `deactivate()` preserving `is_active = True` when `still_hooked`, `clean_subprocess_env()` + timeout reaping, proactive TUN arming (`status == "connected"`, `isActive == False`, `armed == True`), initial-connect failure rollback vs already-`BLOCKED` fail-closed, **failed `set_active_profile(keep_armed=True)` reconnect staying fail-closed in `BLOCKED`**, intentional Disconnect disarm, live `toggle_kill_switch` while connected (keeping `XRAY_TUN_IPV6_BLOCK` first), `BLOCKED` management-op actionable errors, skipping unmarked `curl --interface` bypass while armed, and unconditional `_main()` `remove_system_route()` + `is_chain_hooked()` recovery after `SIGKILL`.
     - `importer`, `admin_api`, `test_admin_api`: `x-hwid` generation (`^[a-f0-9]{32}$`), one-time migration of valid non-symlink `<DECKY_USER_HOME>/.config/xray-decky/hwid` (resolving `DECKY_USER_HOME` → `pwd.getpwnam(DECKY_USER).pw_dir` → `Path.home()`, rejecting symlinks/oversize/malformed files, never re-importing after regenerate), persistence, toggle off/on, regenerate changes value, **never sent over `http://`**, same-origin `https://` redirect retains `x-hwid`, cross-origin redirect and `https`→`http` downgrade strip `x-hwid` in BOTH `aiohttp` and `curl`, `curl` passes `x-hwid` strictly via stdin (`--config -`, never in `argv`), HWID never appears in logs, `/api/v1/hwid` and `/api/v1/hwid/regenerate` auth/CSRF/415/behavior.
   - Frontend tests, lint & ShellCheck: `pnpm run lint`, `pnpm run lint:ts`, `pnpm test` (including `admin-panel-contract.test.ts` EN/RU parity + DOM IDs + zero `innerHTML`, and new `admin-panel-boot.test.ts` tests for HWID toggle, Regenerate confirm cancel/accept), `shellcheck *.sh scripts/*.sh defaults/recover.sh`.
   - Confirm `jq -r '.version' package.json` == `2.3.2`.

3. **PR 3.3 (`chore/wave3-site-docs-and-notices`):**
   - Site verification:
     - `ls site/public/assets/` shows **only** `hero-banner-800w.png` and `icon-gradient-512.png`; `site/optimize-images.sh`, `site/public/scripts/`, and `site/public/styles/` do not exist.
     - Under pnpm 9 in `site/`: `pnpm run check` (Astro TypeScript check across all 5 locale dicts), `pnpm build`.
     - Verify `site/dist/changelog.html` contains statically rendered release entries (`v2.3.2`, etc.) and zero `<script src="...changelog.js">` or `"Loading the changelog"`.
     - Verify `site/dist/index.html` and `site/dist/fa/index.html` contain favicon, skip link, bundled `_astro/` CSS/JS, `og:site_name`, `og:locale` (`en_US` / `fa_IR`), `og:locale:alternate`, `https://opensource.org/licenses/MIT` in JSON-LD, `lang="zh-CN"` in switcher, and non-zero SSR countups (`7`, exact test count).
     - `node scripts/seo-check.mjs --site` passes with zero failures.
   - Docs & packaging verification:
     - `node scripts/seo-check.mjs --readme` passes with zero failures.
     - `pytest tests/test_scripts_and_packaging.py` and `./scripts/package-local.sh` confirm `THIRD_PARTY_NOTICES.md` is present in the staged plugin ZIP and zero `.map` files exist.
     - `shellcheck *.sh scripts/*.sh defaults/recover.sh`.
     - Verify `CHANGELOG.md` has a single `### Added`, `### Changed`, `### Security`, `### Fixed` under `## [Unreleased]` with no internal "Wave" labels.
     - Confirm `jq -r '.version' package.json` == `2.3.2` and `auto-release.yml` cleanly no-ops on merge.

4. **Pre-`v2.4.0` On-Device Steam Deck Smoke-Test Checklist (Maintainer, before bumping `package.json`):** *(coordinator call #6)*
   Run on real Steam Deck hardware (deployed via `pnpm run deploy`) after PRs 3.1–3.3 merge to `master`:
   - [ ] **`systemd-resolved` + DNS leak check:** Connect in TUN mode (+ Kill Switch armed) on Wi-Fi and docked Ethernet; verify `dig example.com` resolves normally (confirming `systemd-resolved` does not pin per-link sockets via `SO_BINDTODEVICE` in a way that breaks `XRAY_TUN_DNS` DNAT) and run `sudo tcpdump -ni wlan0 'port 53'` while browsing/gaming — confirm **zero** unencrypted non-bootstrap DNS packets leave `wlan0`.
   - [ ] **`fwmark` Kill Switch packet counters & crash behavior:** Run `sudo iptables -vL XRAY_KILLSWITCH` while connected in TUN mode — confirm `-m mark --mark 0x5852` packet/byte counters increment steadily as traffic flows (proving `xray-core v26.11.9` and `sing-box v1.14.9` actually apply `SO_MARK`, since `xray run -test` ignores unknown JSON keys). Then `sudo kill -9 $(pidof xray-core)` — verify non-tunnel internet drops immediately while phone access to `https://<deck-ip>:8765/admin` stays reachable and **Unblock traffic** restores connectivity cleanly.
   - [ ] **Dual-stack IPv6 instant failover & `iptables` backend:** On a dual-stack network (or with IPv6 enabled), confirm `curl -6 -v https://ifconfig.co` fails **immediately** (`EACCES`/`ENETUNREACH` via `icmp6-adm-prohibited`, no multi-second hang), `curl https://ifconfig.co` returns the proxy IPv4, and note `iptables --version` (legacy vs `nf_tables`).
   - [ ] **Live core tunnels, server switch & recovery:** Verify live tunnels on both `xray-core v26.11.9` (VLESS REALITY + TUN + interface named `xray0`, metric `50`) and `sing-box v1.14.9` (Hysteria2/TUIC + TUN), verify server switching while armed, verify Steam Remote Play / LAN SSH while armed, and verify `sudo bash ~/homebrew/plugins/xray-decky/recover.sh` removes all three chains (`XRAY_KILLSWITCH`, `XRAY_TUN_IPV6_BLOCK`, `XRAY_TUN_DNS`) cleanly.

---

## What's Left to the Builder

The builder has discretion over these implementation details without needing to re-consult the spec:

- Whether to share downloader helpers (curl wrapper, atomic staging, SHA-256 validator) in a small private helper module or keep them parallel inside `xray_downloader.py` and `singbox_downloader.py`.
- Exact helper placement for `run_iptables` / `is_iptables_unavailable` / `system_bootstrap_dns` (`net_env.py` vs a dedicated `firewall.py` / `net_constants.py` module imported by `tun_manager.py`, `kill_switch.py`, `xray_manager.py`, and `singbox_manager.py`).
- Exact display formatting of the pseudonymous HWID in the Admin Panel Options card (full 32-hex with CSS truncation vs `abcd1234…ef56` preview, strictly via `textContent`) and exact EN/RU prose of new labels/toasts (provided `admin-panel-contract.test.ts` passes and the Regenerate confirmation clearly warns about provider device limits).
- Exact TypeScript vs JS file extension for Vite-bundled `site/src/scripts/demo.{ts,js}` and `donate.{ts,js}` (provided `astro check` and `astro build` pass cleanly with zero warnings).
- Exact natural-language translations in `ru.ts`, `zh.ts`, `fa.ts`, `es.ts` and `README.{ru,zh-CN,fa,es}.md` for the new/updated strings (following the existing terminology glossary in `README*.md` and preserving all SEO invariants).
- Exact wording of PR titles, PR bodies, and `CHANGELOG.md` `[Unreleased]` bullets (conventional commit prefixes, zero internal "Wave" labels).

---

## Coordinator Calls

Summary of Builder Check (#50) resolutions and coordinator calls settled for user approval:

1. **Fail-closed server switch while armed (§2.4.2):** Pass `keep_armed: bool` into `_connect_locked()` (`fail_closed = was_blocked or keep_armed`) so a failed reconnect during `set_active_profile(keep_armed=True)` keeps `XRAY_KILLSWITCH` engaged and transitions to `BLOCKED` instead of rolling it back.
2. **Plugin management traffic under `fwmark` Kill Switch (§2.4.2, §2.5.2):** While `BLOCKED`, fail-closed ("offline except LAN") is intentional — surface actionable errors telling the user to unblock before downloading cores, pinging, or refreshing subscriptions. While connected and armed, skip the unmarked `curl --interface` bypass attempt in `importer.py` so fetches go directly through the fwmarked tunnel (`127.0.0.1:10809`) without wasting an 8 s timeout.
3. **Instant IPv6 failover with `REJECT` + `ff02::/16` (§2.2.2):** End `XRAY_TUN_IPV6_BLOCK` (and its port 53/853 rules) with `-j REJECT --reject-with icmp6-adm-prohibited` (falling back to `DROP` if `ip6t_REJECT` is absent) for instant IPv4 failover without SYN hangs, and permit link-local multicast `ff02::/16` (DHCPv6, NDP, IPv6 mDNS) alongside `lo`, `fe80::/10`, `fc00::/7`, and `PROXY_FWMARK`.
4. **Boot-time cleanup of stale TUN chains (§2.2.4, §2.4.2):** Unconditionally call `await tun_manager.remove_system_route()` in `Plugin._main()` at boot alongside unconditional `kill_switch.is_chain_hooked()` reconciliation, so a prior `SIGKILL` never leaves `XRAY_TUN_DNS` or `XRAY_TUN_IPV6_BLOCK` behind.
5. **Per-core upgrade-failure policy (§1.2.2):** `xray-core` allows offline fallback to an existing older executable binary with a warning and retries later (release ZIPs bundle `v26.11.9` directly); `sing-box` refuses to start any pre-`1.12` (legacy `v1.11.x`) binary against typed-DNS configs with a clear `"sing-box update required (connect to internet or unblock kill switch)"` error.
6. **Legacy + `iptables-nft` unavailability handling & on-device smoke-test checklist (§2.1.3, §2.2, §2.4, Verification Plan):** Check `/proc/sys/net/ipv6` first and detect missing kernel tables/modules across both legacy (`rc=3`) and `iptables-nft` (`rc=1` + stderr match) via `is_iptables_unavailable()`; add an explicit Pre-`v2.4.0` On-Device Steam Deck Smoke-Test Checklist verifying `systemd-resolved` + `tcpdump` DNS capture, `iptables -vL XRAY_KILLSWITCH` `fwmark` counters, dual-stack IPv6 instant failover, and live `v26.11.9`/`v1.14.9` tunnels.
7. **LAN Remote Play/mDNS in Kill Switch & `*.lan` trade-off (§2.1.1, §2.2.3, §2.4.1):** Permit non-routable `224.0.0.0/4` (mDNS) and `255.255.255.255/32` (Steam Remote Play `:27036`) alongside RFC1918 and `169.254.0.0/16` in `XRAY_KILLSWITCH`, keeping `100.64.0.0/10` CGNAT blocked; document that router-local `*.lan` hostnames do not resolve while TUN DNS redirect is active.
8. **`x-hwid` one-time migration, HTTPS-only & Regenerate warning (§2.5):** On first init only, resolve the Deck user's home via `DECKY_USER_HOME` (env / `decky.DECKY_USER_HOME`) → `pwd.getpwnam(DECKY_USER).pw_dir` → `Path.home()` (avoiding `/root` under `"flags": ["root"]`) and import a valid non-symlink `<=64`-byte `<user_home>/.config/xray-decky/hwid` (`^[a-f0-9]{32}$`) so `#93` workaround users don't burn a second provider device slot; transmit `x-hwid` strictly over `https://` (never `http://`); confirm before Regenerate with a device-limit warning in the Admin Panel.
9. **Spec corrections applied (§3.1.2, §3.3.3, Verification Plan):** Load `CHANGELOG.md` in `changelog.astro` via Vite `?raw` import (`import changelogRaw from '../../../CHANGELOG.md?raw'`) instead of `readFileSync(new URL(..., import.meta.url))`; include `.claude/skills/site-astro/SKILL.md:50` cleanup in PR 3.3; note `xray run -test` ignores unknown keys and rely on the on-device checklist for `fwmark`/DNS verification.
