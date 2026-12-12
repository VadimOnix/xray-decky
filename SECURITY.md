# Security Policy

## Supported Versions

We release patches for security vulnerabilities for the latest release (trunk-based development on `master`).

| Version | Supported          |
| ------- | ------------------ |
| Latest  | :white_check_mark: |
| < Latest| :x:                |

## Reporting a Vulnerability

If you discover a security vulnerability in this project, please report it responsibly:

1. **Do not** open a public GitHub issue for security vulnerabilities.
2. Email the maintainers or create a [private security advisory](https://github.com/VadimOnix/xray-decky/security/advisories/new) on GitHub.
3. Include a clear description of the vulnerability, steps to reproduce, and potential impact.
4. Allow reasonable time for a fix before any public disclosure.

We appreciate your effort to report vulnerabilities responsibly and will acknowledge your contribution once the issue is resolved.

## LAN Admin & Import Server Security Posture

The plugin embeds an aiohttp HTTPS server (QR import page `/import` + `/admin` panel + `/api/v1/*`) on a configurable port (default 8765, `py_modules/backend/src/import_server.py`, `py_modules/backend/src/admin_api.py`).

- **Transport:** the server only starts once a self-signed TLS certificate is generated (`py_modules/backend/src/cert_utils.py`, OpenSSL with scrubbed subprocess environment, `localhost`/`127.0.0.1` SANs, atomic `0600` private key creation with startup permission repair, and automatic renewal within 30 days of expiry) and serves HTTPS with TLS 1.2+ only (`main.py`). There is no plaintext HTTP fallback.
- **Admin authentication (`/api/v1/*`):** every `/api/v1/*` endpoint requires a random per-install admin token (`ensure_admin_token` in `admin_api.py`) presented **only** in the `X-Admin-Token` HTTP header (never query strings) and verified with constant-time comparison (`secrets.compare_digest`). QR and bootstrap URLs carry the token in the `#token=` fragment, which browsers never transmit in HTTP requests or `Referer` headers and which `admin.js` immediately strips from `location.hash`.
- **Authenticated QR import (`POST /import`):** protected by a dedicated, rotating `X-Import-Token` (`ensure_import_token` / `rotate_import_token` in `admin_api.py`) encoded in the `#token=` fragment of the setup QR code and shown in the Quick Access Menu for manual entry. The token rotates immediately after every successful import and on configuration reset, enforces a 2 MiB request body limit, and never returns the admin token once any profile exists.
- **Pre-auth CSRF, Content-Type & rate limiting:** mutating endpoints reject cross-site requests (`Sec-Fetch-Site` / `Origin`) and non-JSON Content-Types (`415`) before token verification. Both `/import` and `/api/v1/*` share an in-memory per-IP brute-force rate limiter (`RateLimiter` in `admin_api.py`: 15 failed attempts in 60 s triggers a 60 s lockout).
- **Security headers & credential hygiene:** every response sets strict `Content-Security-Policy` (`script-src 'self'`, `frame-ancestors 'none'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store` on HTML and API responses. Status and profile-list endpoints redact secrets via `config_summary`; full share links are served only on explicit `GET /api/v1/export` and cleared from JS memory when collapsed. Generated proxy runtime configs live in a private `0700` directory with `0600` permissions and are purged on boot.
- **Bind scope:** an **Allow LAN access** preference controls whether the server binds `0.0.0.0` (LAN, needed for QR pairing from a phone — the default) or `127.0.0.1` (Deck-only), toggleable from the QAM (`lan_access_enabled` / `admin_bind_host` in `admin_api.py`).

## Why the Plugin Requests `root` & Network Isolation

`plugin.json` sets `"flags": ["root"]` because core functionality requires privileged system operations:

- **TUN routing & leak closure (`py_modules/backend/src/tun_manager.py`):** manages the `xray0` interface and `default dev xray0 metric 50` route, installs the fail-closed IPv6 leak block (`XRAY_TUN_IPV6_BLOCK`), and redirects private-subnet port-53 DNS (`XRAY_TUN_DNS`) into the tunnel.
- **`fwmark` Kill Switch (`py_modules/backend/src/kill_switch.py`):** proactively arms on TUN connect and reacts to crashes using a shared `SO_MARK` / `fwmark` (`0x5852`) across both `xray-core` and `sing-box` instead of `--uid-owner 0`, permitting non-DNS LAN/link-local/mDNS/Steam Remote Play traffic while blocking CGNAT (`100.64.0.0/10`) and public internet. Boot reconciliation unconditionally cleans leftover TUN chains and detects any still-hooked kill-switch chain.
- **Desktop system proxy (`py_modules/backend/src/system_proxy.py`):** updates GNOME/KDE session proxy settings cleanly on connect/disconnect.
- **Emergency recovery:** `recover.sh` (shipped in the plugin root from `defaults/recover.sh`) reverses all firewall chains (`XRAY_KILLSWITCH`, `XRAY_TUN_IPV6_BLOCK`, `XRAY_TUN_DNS`), stale routes, proxy processes, and system proxy settings unconditionally.

## Runtime Binary Download Policy

Published GitHub Release ZIPs bundle the official, unmodified `xray-core` release binary (`bin/xray-core`, `geoip.dat`, `geosite.dat`); `sing-box` is downloaded on demand into the Decky-managed runtime directory only when a Hysteria2 or TUIC profile is used. Both downloaders (`py_modules/backend/src/xray_downloader.py`, `py_modules/backend/src/singbox_downloader.py`) read pinned versions and SHA-256 checksums from `xray_version.json` / `singbox_version.json`, fail closed on missing or malformed pins/digests, enforce HTTPS-only transfers (`--proto =https --proto-redir =https`, system CA bundle), and install atomically via same-filesystem staging and `os.replace()`.

## Subscription Fetch & `x-hwid` Privacy

Subscription URLs are passed to `curl` via stdin (`--config -`, never command-line arguments) with `--proto =http,https` and `--proto-redir =http,https`. For commercial subscription panels that expect a device identifier, the plugin generates a random, pseudonymous 32-hex per-install `x-hwid` (`secrets.token_hex(16)`) — never derived from `/etc/machine-id` or hardware serials — enabled by default with an opt-out toggle and Regenerate action in the Web Admin Panel. `x-hwid` is sent strictly over `https://`, stripped on cross-origin redirects or HTTPS→HTTP downgrades, passed to `curl` only via stdin, and never logged.
