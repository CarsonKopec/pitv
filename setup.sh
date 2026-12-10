#!/bin/bash
# Sets up a Raspberry Pi to run a lobby TV. Run it on the Pi, from this folder:
#
#   sudo bash setup.sh
#
# Then open the dashboard: the Pi shows up under "Nearby Pis". Click Link and type the
# code that appears on this Pi's TV. No password or hub address is needed here.
# Run it again any time to update to newer files; the link is kept.
#
# The hub (dashboard) itself is installed with setup-hub.sh: on a Proxmox container,
# a VM, a PC, or this Pi too.
set -euo pipefail

if [ "$(id -u)" -ne 0 ]; then
  echo "Run it with sudo:  sudo bash setup.sh"
  exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
case "${1:-}" in
  "") ;;
  --join)
    echo "Note: --join isn't needed any more. Pis are linked from the dashboard with a code"
    echo "shown on the TV, so the hub's address is ignored. Carrying on."
    echo ;;
  --hub)
    echo "Note: the hub now has its own installer. To run the dashboard on this Pi as well,"
    echo "also run:  sudo bash setup-hub.sh   Carrying on with this Pi's TV."
    echo ;;
  -h|--help) sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "Unknown option: $1  (just run: sudo bash setup.sh)"; exit 1 ;;
esac

echo "==> Installing cec-ctl (v4l-utils), Pillow, the cryptography library, fonts and mpv (for videos)"
apt-get update -qq
apt-get install -y v4l-utils python3-pil python3-cryptography fonts-dejavu-core
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends mpv \
  || echo "    Couldn't install mpv now: the Pi tries again by itself when it has a video to play."

echo "==> Installing tvctl"
install -d /usr/local/lib/tvctl
install -m 755 "$HERE/tvctl.py" /usr/local/lib/tvctl/tvctl.py
install -m 644 "$HERE/dashboard.html" /usr/local/lib/tvctl/dashboard.html
sed -i 's/\r$//' /usr/local/lib/tvctl/tvctl.py   # in case of Windows line endings
ln -sfn /usr/local/lib/tvctl/tvctl.py /usr/local/bin/tvctl

# Version 2 kept the hub's address and a shared password here; linking replaces both.
if [ -f /etc/tvctl.env ] && grep -q '^TV_HUB=' /etc/tvctl.env; then
  sed -i '/^TV_HUB=/d' /etc/tvctl.env
  echo "    removed the old hub address from /etc/tvctl.env (this Pi needs to be linked once)"
fi
if [ -f /etc/tvctl.password ] && [ ! -f /etc/systemd/system/tvctl-hub.service ]; then
  rm -f /etc/tvctl.password
fi
[ -f /etc/tvctl.env ] || printf '# Settings for tvctl, as KEY=value lines (see: tvctl --help)\n' > /etc/tvctl.env
install -d -m 700 /var/lib/tvctl   # this Pi's private key, its link, and its pictures

echo "==> Boot options"
NEED_REBOOT=0
CMDLINE=/boot/firmware/cmdline.txt
[ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt
[ -f "$CMDLINE.before-tvctl" ] || cp "$CMDLINE" "$CMDLINE.before-tvctl"
add_boot_option() {  # $1: text that means it's already set; $2: what to add
  if grep -qF -- "$1" "$CMDLINE"; then
    echo "    already set: $1"
  else
    sed -i "1 s|\$| $2|" "$CMDLINE"
    echo "    added: $2"
    NEED_REBOOT=1
  fi
}
# Keep HDMI on at 1080p even when the TV was off while the Pi booted.
add_boot_option "video=HDMI-A-1" "video=HDMI-A-1:1920x1080@60D"
# Never blank the screen, and no blinking text cursor over the pictures.
add_boot_option "consoleblank=" "consoleblank=0"
add_boot_option "vt.global_cursor_default=" "vt.global_cursor_default=0"

if [ "$(systemctl get-default)" = "graphical.target" ]; then
  echo "==> Booting to the console instead of the desktop (the desktop would cover the pictures)"
  systemctl set-default multi-user.target
  NEED_REBOOT=1
fi

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "==> Firewall (ufw): letting the hub reach this Pi to link it"
  ufw allow 47812/tcp >/dev/null
  ufw allow 47811/udp >/dev/null
fi

echo "==> Installing the service (it starts at every boot)"
cat > /etc/systemd/system/tvctl.service <<'EOF'
[Unit]
Description=Lobby TV player: follows the hub's schedule and pictures
After=network-online.target
Wants=network-online.target

[Service]
EnvironmentFile=-/etc/tvctl.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 /usr/local/lib/tvctl/tvctl.py player
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable tvctl.service >/dev/null
systemctl restart tvctl.service
if [ -f /etc/systemd/system/tvctl-hub.service ]; then
  echo "    This Pi also runs the hub: restarting it on the new version too"
  echo "    (run  sudo bash setup-hub.sh  once, so the hub runs as its own user)"
  systemctl restart tvctl-hub.service || true
fi

echo
if [ -f /var/lib/tvctl/link.json ]; then
  sleep 3
  tvctl check || echo "The TV keeps trying on its own. See the log with:  journalctl -u tvctl -f"
else
  echo "Done. Now open the dashboard: this Pi shows up under \"Nearby Pis\" as $(hostname)."
  echo "Click Link and type the 6-digit code that appears on this Pi's TV."
  echo "(If it doesn't show up, use \"Add one by IP address\" with: $(hostname -I | awk '{print $1}'))"
fi
echo "Time zone: $(timedatectl show -p Timezone --value 2>/dev/null || cat /etc/timezone)  (the hub should use the same one)"
if [ "$NEED_REBOOT" = 1 ]; then
  echo "Reboot once to finish:  sudo reboot"
fi
