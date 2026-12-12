# Installation Guide — Xray Decky

## Installing the Plugin

**Prerequisites:** Steam Deck (or SteamOS device) with [Decky Loader](https://wiki.deckbrew.xyz/) installed.

Xray Decky is **not** published in the Decky Plugin Store. Use either of the two supported install channels:

1. **Installer script (recommended):**
   - **One-click `.desktop` launcher (Desktop Mode):** Download [Install-Xray-Decky.desktop](https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/Install-Xray-Decky.desktop), enable **Properties → Permissions → Is executable**, and double-click it.
   - **Konsole:**
     ```bash
     curl -sSL https://raw.githubusercontent.com/VadimOnix/xray-decky/master/scripts/install-xray-decky.sh | bash
     ```
2. **Release ZIP via Decky Loader:**
   - Copy the `.zip` asset URL from the [latest GitHub release](https://github.com/VadimOnix/xray-decky/releases/latest).
   - Open **Decky → Settings → Developer → Install Plugin from URL** and paste the URL.

## TUN Mode Privileges & Routing

TUN mode creates a virtual network interface (`xray0`) so **all** system traffic — including games in Gaming Mode that ignore SOCKS settings — routes through your encrypted tunnel.

- **No manual sudoers setup required:** `plugin.json` declares `"flags": ["root"]`, so Decky Loader runs the backend with `CAP_NET_ADMIN` automatically. You do **not** need to create `/etc/sudoers.d/decky-tun` or run `setcap`.
- **Automatic privilege check:** The plugin verifies `/dev/net/tun` and `CAP_NET_ADMIN` directly via `/proc/self/status` without spawning subprocesses.
- **Automatic routing & leak protection:**
  - Adds `default dev xray0 metric 50` (outranking both docked Ethernet `metric 100` and Wi-Fi `metric 600`) without overwriting existing routes, and re-applies it automatically after sleep/resume.
  - Installs a fail-closed IPv6 TUN block (`XRAY_TUN_IPV6_BLOCK`) so global IPv6 and IPv6 DNS never bypass the IPv4 tunnel (gracefully skipped on IPv6-disabled kernels).
  - Redirects private-subnet UDP/TCP port-53 queries (`XRAY_TUN_DNS`) into the tunnel so home-router DNS does not leak outside `xray0`. *(Note: router-local hostnames such as `*.lan` do not resolve while TUN DNS redirect is active.)*

## Troubleshooting & Recovery

### "Insufficient privileges" for TUN mode

1. Restart Decky Loader so the plugin reloads with its `"root"` flag:
   ```bash
   sudo systemctl restart plugin_loader
   ```
2. Confirm `/dev/net/tun` exists (`ls -l /dev/net/tun`) and re-toggle **TUN mode** in the Quick Access Menu.

### Checking TUN state on the Deck

With the plugin connected in TUN mode, you can verify the interface and routes from Konsole or SSH:

```bash
ip link show xray0
ip route show default
```

### Emergency network recovery

If connectivity is ever interrupted after an unclean exit or kill-switch activation, run the recovery script shipped with the plugin:

```bash
sudo bash ~/homebrew/plugins/xray-decky/recover.sh
```

It unconditionally removes `XRAY_KILLSWITCH`, `XRAY_TUN_IPV6_BLOCK`, `XRAY_TUN_DNS`, stale `xray0` routes, running proxy cores, and desktop system-proxy settings.

### Cleaning up legacy v1 sudoers files

If you created `/etc/sudoers.d/decky-tun` for an older v1 release, it is no longer needed and can be removed safely:

```bash
sudo rm -f /etc/sudoers.d/decky-tun
```
