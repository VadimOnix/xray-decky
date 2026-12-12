# Third-Party Notices

Xray Decky does not modify any third-party proxy core source code. It executes
official, unmodified upstream release binaries as separate subprocesses (see
`py_modules/backend/src/xray_downloader.py`,
`py_modules/backend/src/singbox_downloader.py`,
`py_modules/backend/src/xray_version.json`, and
`py_modules/backend/src/singbox_version.json` for exact pinned versions,
SHA-256 digests, and download sources):

## Xray-core

- Project: [XTLS/Xray-core](https://github.com/XTLS/Xray-core)
- License: [Mozilla Public License 2.0](https://github.com/XTLS/Xray-core/blob/main/LICENSE) (MPL-2.0)
- Distribution: official, unmodified upstream release binary (`bin/xray-core`,
  `geoip.dat`, `geosite.dat`) is **bundled** in published GitHub Release ZIPs
  (`.github/workflows/release.yml`) and re-downloaded on demand from official
  GitHub Releases if missing or outdated (`py_modules/backend/src/xray_version.json`).
  Not modified; upstream source is available at
  <https://github.com/XTLS/Xray-core>.

## sing-box

- Project: [SagerNet/sing-box](https://github.com/SagerNet/sing-box)
- License: [GNU General Public License v3.0](https://github.com/SagerNet/sing-box/blob/main/LICENSE) (GPL-3.0-or-later)
- Distribution: **not** bundled in this repository or in published release
  ZIPs; downloaded on demand at runtime from official GitHub Releases into
  `DECKY_PLUGIN_RUNTIME_DIR/bin/` only when a user connects to a Hysteria2 or
  TUIC profile (`py_modules/backend/src/singbox_version.json`). Executed as a
  separate subprocess; unmodified upstream source is available at
  <https://github.com/SagerNet/sing-box>.

Xray Decky itself is licensed under the MIT License — see `LICENSE`.
