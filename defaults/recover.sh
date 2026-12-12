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
TUN_IPV6_CHAIN="XRAY_TUN_IPV6_BLOCK"
TUN_DNS_CHAIN="XRAY_TUN_DNS"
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

# 1. Remove the kill switch chain (IPv4 + IPv6) and TUN privacy/DNS chains.
#    Unhook every reference from OUTPUT first, then flush and delete each chain.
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

if command -v ip6tables >/dev/null 2>&1; then
  while ip6tables -w 5 -C OUTPUT -j "$TUN_IPV6_CHAIN" 2>/dev/null; do
    ip6tables -w 5 -D OUTPUT -j "$TUN_IPV6_CHAIN" 2>/dev/null || break
  done
  ip6tables -w 5 -F "$TUN_IPV6_CHAIN" 2>/dev/null || true
  ip6tables -w 5 -X "$TUN_IPV6_CHAIN" 2>/dev/null || true
  echo "  [ip6tables] TUN IPv6 block chain removed (if it existed)"
fi

if command -v iptables >/dev/null 2>&1; then
  while iptables -w 5 -t nat -C OUTPUT -j "$TUN_DNS_CHAIN" 2>/dev/null; do
    iptables -w 5 -t nat -D OUTPUT -j "$TUN_DNS_CHAIN" 2>/dev/null || break
  done
  iptables -w 5 -t nat -F "$TUN_DNS_CHAIN" 2>/dev/null || true
  iptables -w 5 -t nat -X "$TUN_DNS_CHAIN" 2>/dev/null || true
  echo "  [iptables/nat] TUN DNS redirect chain removed (if it existed)"
fi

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
rm -f /tmp/xray-decky-0/*-config-*.json 2>/dev/null || true
if [ -n "$TARGET_UID" ] && [ -d "/tmp/xray-decky-$TARGET_UID" ]; then
  rm -f "/tmp/xray-decky-$TARGET_UID/"*-config-*.json 2>/dev/null || true
fi
for cfg_dir in \
  "$TARGET_HOME/homebrew/data/xray-decky/configs" \
  "$TARGET_HOME/homebrew/data/Xray Decky/configs" \
  "${DECKY_PLUGIN_RUNTIME_DIR:+${DECKY_PLUGIN_RUNTIME_DIR}/configs}"; do
  if [ -n "$cfg_dir" ] && [ -d "$cfg_dir" ]; then
    rm -f "$cfg_dir/"*-config-*.json 2>/dev/null || true
  fi
done
echo "  proxy core processes and temp configs cleaned up"

# 4. Turn the desktop session's system proxy off (GNOME/GTK + KDE Plasma 5/6).
#    Pass HOME plus the desktop user's D-Bus session env under sudo (env_reset).
USER_ENV=("HOME=$TARGET_HOME")
HAS_DBUS=0
if [ -n "$TARGET_UID" ] && [ -S "/run/user/$TARGET_UID/bus" ]; then
  USER_ENV+=(
    "XDG_RUNTIME_DIR=/run/user/$TARGET_UID"
    "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$TARGET_UID/bus"
  )
  HAS_DBUS=1
fi

if id "$TARGET_USER" >/dev/null 2>&1; then
  if command -v gsettings >/dev/null 2>&1; then
    sudo -u "$TARGET_USER" env "${USER_ENV[@]}" \
      gsettings set org.gnome.system.proxy mode none 2>/dev/null || true
  fi

  for kw in kwriteconfig6 kwriteconfig5; do
    if command -v "$kw" >/dev/null 2>&1; then
      sudo -u "$TARGET_USER" env "${USER_ENV[@]}" \
        "$kw" --file "$TARGET_HOME/.config/kioslaverc" \
        --group "Proxy Settings" --key ProxyType 0 2>/dev/null || true
      break
    fi
  done

  if [ "$HAS_DBUS" -eq 1 ] && command -v dbus-send >/dev/null 2>&1; then
    sudo -u "$TARGET_USER" env "${USER_ENV[@]}" \
      dbus-send --session --type=signal /KIO/Scheduler \
      org.kde.KIO.Scheduler.reparseSlaveConfiguration "string:" 2>/dev/null || true
  fi
fi
echo "  system proxy disabled"

echo "Done. If connectivity is still broken, reboot the Deck."
