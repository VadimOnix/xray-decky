#!/bin/bash
# xray-decky network recovery script.
#
# Restores connectivity if the plugin ever dies without cleaning up
# (kill switch chain left in the firewall, stale TUN route, system proxy
# still pointing at a dead proxy core). Safe to run repeatedly; every step
# is best-effort and idempotent.
#
# Usage (Desktop Mode terminal on the Steam Deck):
#   sudo bash recover.sh

set -u

CHAIN="XRAY_KILLSWITCH"
TUN_IF="xray0"

if [ "$(id -u)" -ne 0 ]; then
  echo "Please run as root: sudo bash $0" >&2
  exit 1
fi

TARGET_USER="${SUDO_USER:-deck}"
TARGET_UID="$(id -u "$TARGET_USER" 2>/dev/null || echo "")"
TARGET_HOME="$(getent passwd "$TARGET_USER" 2>/dev/null | cut -d: -f6 || echo "")"
if [ -z "$TARGET_HOME" ]; then
  TARGET_HOME="/home/$TARGET_USER"
fi

echo "== xray-decky network recovery =="

# 1. Remove the kill switch chain (IPv4 + IPv6). Unhook every reference
#    from OUTPUT first, then flush and delete the chain itself.
for fw in iptables ip6tables; do
  if command -v "$fw" >/dev/null 2>&1; then
    while "$fw" -w 5 -C OUTPUT -j "$CHAIN" 2>/dev/null; do
      "$fw" -w 5 -D OUTPUT -j "$CHAIN" 2>/dev/null || break
    done
    "$fw" -w 5 -F "$CHAIN" 2>/dev/null || true
    "$fw" -w 5 -X "$CHAIN" 2>/dev/null || true
    echo "  [$fw] kill switch chain removed (if it existed)"
  fi
done

# 2. Remove TUN routing (current default-route scheme + legacy fwmark rules).
ip route del default dev "$TUN_IF" 2>/dev/null || true
ip rule del fwmark 0x206 table 100 2>/dev/null || true
ip route del default table 100 2>/dev/null || true
ip link del "$TUN_IF" 2>/dev/null || true
echo "  routes and $TUN_IF cleaned up"

# 3. Stop any leftover proxy core processes and remove generated temp configs.
pkill -x xray-core 2>/dev/null || true
pkill -x sing-box 2>/dev/null || true
rm -f /tmp/xray-config-*.json /tmp/singbox-config-*.json 2>/dev/null || true
rm -f /tmp/xray-decky-0/*.json 2>/dev/null || true
if [ -n "$TARGET_UID" ] && [ -d "/tmp/xray-decky-$TARGET_UID" ]; then
  rm -f "/tmp/xray-decky-$TARGET_UID/"*.json 2>/dev/null || true
fi
if [ -d "$TARGET_HOME/homebrew/data/xray-decky/configs" ]; then
  rm -f "$TARGET_HOME/homebrew/data/xray-decky/configs/"*.json 2>/dev/null || true
fi
echo "  proxy core processes and temp configs cleaned up"

# 4. Turn the desktop session's system proxy off (GNOME/GTK + KDE Plasma 5/6).
#    Pass the desktop user's D-Bus session environment when running under sudo.
BUS_ENV=()
if [ -n "$TARGET_UID" ] && [ -S "/run/user/$TARGET_UID/bus" ]; then
  BUS_ENV=(
    "XDG_RUNTIME_DIR=/run/user/$TARGET_UID"
    "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$TARGET_UID/bus"
  )
fi

if id "$TARGET_USER" >/dev/null 2>&1; then
  if command -v gsettings >/dev/null 2>&1; then
    if [ "${#BUS_ENV[@]}" -gt 0 ]; then
      sudo -u "$TARGET_USER" env "${BUS_ENV[@]}" \
        gsettings set org.gnome.system.proxy mode none 2>/dev/null || true
    else
      sudo -u "$TARGET_USER" \
        gsettings set org.gnome.system.proxy mode none 2>/dev/null || true
    fi
  fi

  for kw in kwriteconfig6 kwriteconfig5; do
    if command -v "$kw" >/dev/null 2>&1; then
      sudo -u "$TARGET_USER" "$kw" --file "$TARGET_HOME/.config/kioslaverc" \
        --group "Proxy Settings" --key ProxyType 0 2>/dev/null || true
      break
    fi
  done

  if [ "${#BUS_ENV[@]}" -gt 0 ] && command -v dbus-send >/dev/null 2>&1; then
    sudo -u "$TARGET_USER" env "${BUS_ENV[@]}" \
      dbus-send --type=signal /KIO/Scheduler \
      org.kde.KIO.Scheduler.reparseSlaveConfiguration "string:" 2>/dev/null || true
  fi
fi
echo "  system proxy disabled"

echo "Done. If connectivity is still broken, reboot the Deck."
