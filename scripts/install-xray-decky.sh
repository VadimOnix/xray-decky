#!/usr/bin/env bash
# Install Xray Decky plugin from GitHub releases
# Run from Steam Deck Desktop Mode (double-click .desktop or run in Konsole)

set -euo pipefail

readonly PLUGIN_NAME="xray-decky"
readonly REPO_API="https://api.github.com/repos/VadimOnix/xray-decky/releases/latest"
readonly EXIT_DECKY_MISSING=2
readonly EXIT_DEPS_MISSING=3
readonly EXIT_DOWNLOAD_FAILED=4

if [[ -n "${SUDO_USER:-}" ]]; then
  TARGET_USER="${SUDO_USER}"
  TARGET_HOME="$(getent passwd "${TARGET_USER}" 2>/dev/null | cut -d: -f6 || true)"
  if [[ -z "${TARGET_HOME}" ]]; then
    TARGET_HOME="/home/${TARGET_USER}"
  fi
else
  TARGET_USER="$(id -un)"
  TARGET_HOME="${HOME}"
fi
readonly TARGET_USER
readonly TARGET_HOME
readonly PLUGINS_DIR="${TARGET_HOME}/homebrew/plugins"

# Declare tmpdir globally so the EXIT trap always cleans it up after main() returns.
tmpdir=""

run_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

cleanup() {
  if [[ -n "${tmpdir}" && -d "${tmpdir}" ]]; then
    rm -rf "${tmpdir}" 2>/dev/null || run_root rm -rf "${tmpdir}" 2>/dev/null || true
  fi
}
trap cleanup EXIT

err() {
  echo "Error: $*" >&2
}

check_decky() {
  if [[ ! -d "${PLUGINS_DIR}" ]]; then
    err "Decky Loader plugins directory not found: ${PLUGINS_DIR}"
    err "Please install Decky Loader first: https://decky.xyz"
    exit "${EXIT_DECKY_MISSING}"
  fi
}

check_deps() {
  local missing=()
  command -v curl &>/dev/null || missing+=(curl)
  command -v unzip &>/dev/null || missing+=(unzip)
  if [[ ${#missing[@]} -gt 0 ]]; then
    err "Missing required tools: ${missing[*]}"
    err "Please ensure curl and unzip are available (SteamOS ships both by default)."
    exit "${EXIT_DEPS_MISSING}"
  fi
}

get_latest_zip_url() {
  # Avoid pipefail exit when grep finds no match (e.g. API error/rate limit)
  curl -fsSL --retry 3 --connect-timeout 15 --max-time 60 "${REPO_API}" \
    | grep -E '"browser_download_url".*xray-decky.*\.zip"' \
    | head -1 \
    | sed -n 's/.*"browser_download_url": *"\([^"]*\)".*/\1/p' || true
}

main() {
  echo "Xray Decky Plugin Installer"
  echo "==========================="

  check_deps
  check_decky

  local zip_url
  zip_url="$(get_latest_zip_url)"
  if [[ -z "${zip_url:-}" || "${zip_url}" != https://* ]]; then
    err "Could not find a valid HTTPS release download URL"
    exit "${EXIT_DOWNLOAD_FAILED}"
  fi

  echo "Downloading latest release..."
  tmpdir="$(mktemp -d)"

  if ! curl -fsSL --retry 3 --connect-timeout 15 --max-time 180 -o "${tmpdir}/plugin.zip" "${zip_url}"; then
    err "Download failed"
    exit "${EXIT_DOWNLOAD_FAILED}"
  fi

  echo "Validating archive..."
  mkdir -p "${tmpdir}/extracted"
  if ! unzip -o -q "${tmpdir}/plugin.zip" -d "${tmpdir}/extracted"; then
    err "Failed to extract downloaded archive"
    exit "${EXIT_DOWNLOAD_FAILED}"
  fi

  local staged="${tmpdir}/extracted/${PLUGIN_NAME}"
  if [[ ! -f "${staged}/plugin.json" ]]; then
    err "Downloaded archive is missing ${PLUGIN_NAME}/plugin.json; leaving existing install untouched."
    exit "${EXIT_DOWNLOAD_FAILED}"
  fi

  if [[ -f "${staged}/bin/xray-core" ]]; then
    chmod +x "${staged}/bin/xray-core"
  fi
  if [[ -f "${staged}/recover.sh" ]]; then
    chmod +x "${staged}/recover.sh"
  fi

  local target="${PLUGINS_DIR}/${PLUGIN_NAME}"
  local had_existing=0
  if [[ -e "${target}" ]]; then
    had_existing=1
    # Keep backup strictly inside tmpdir (outside PLUGINS_DIR so Decky never loads it).
    run_root cp -a "${target}" "${tmpdir}/backup"
  fi

  echo "Installing to ${target}..."
  if ! (
    run_root rm -rf "${target:?}" \
      && run_root cp -a "${staged}" "${target}" \
      && run_root chown -R "${TARGET_USER}:" "${target}"
  ); then
    err "Installation failed; restoring previous plugin..."
    if [[ "${had_existing}" -eq 1 && -d "${tmpdir}/backup" ]]; then
      run_root rm -rf "${target:?}" 2>/dev/null || true
      run_root cp -a "${tmpdir}/backup" "${target}" 2>/dev/null || true
    fi
    exit 1
  fi

  echo "Restarting plugin loader..."
  if command -v systemctl &>/dev/null; then
    if [[ "$(id -u)" -eq 0 ]]; then
      systemctl restart plugin_loader 2>/dev/null || echo "  (Restart skipped; you may need to restart Decky Loader manually)"
    else
      sudo -n systemctl restart plugin_loader 2>/dev/null || echo "  (Restart skipped; you may need to restart Decky Loader manually)"
    fi
  fi

  echo ""
  echo "Installation complete!"
  echo "Switch to Gaming Mode and open Quick Access (⋯) to see Xray Decky."
}

main "$@"
