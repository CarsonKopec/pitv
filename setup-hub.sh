#!/bin/bash
# Installs the Lobby TVs hub (the dashboard every Pi links to) on Debian or Ubuntu:
# a Proxmox LXC container, a VM, a spare PC, or a Pi. Run it from this folder:
#
#   sudo bash setup-hub.sh                       (as root in a container, plain "bash setup-hub.sh")
#   sudo bash setup-hub.sh --port 80             another port for the dashboard (default 8080)
#   sudo bash setup-hub.sh --timezone America/Chicago
#
# Run it again any time to update to newer files (press Enter to keep the password).
# For a non-interactive install, set TV_PASSWORD (and TV_TIMEZONE) in the environment.
set -euo pipefail

usage() { sed -n '2,10p' "$0" | sed 's/^# \{0,1\}//'; exit 1; }

PORT=8080
TZ_WANTED="${TV_TIMEZONE:-}"
while [ $# -gt 0 ]; do
  case "$1" in
    --port) [ -n "${2:-}" ] || usage; PORT="$2"; shift 2 ;;
    --timezone) [ -n "${2:-}" ] || usage; TZ_WANTED="$2"; shift 2 ;;
    -h|--help) usage ;;
    *) echo "Unknown option: $1"; usage ;;
  esac
done
case "$PORT" in ''|*[!0-9]*) echo "--port needs a number"; exit 1 ;; esac
[ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || { echo "--port needs a number from 1 to 65535"; exit 1; }

if [ "$(id -u)" -ne 0 ]; then
  echo "Run it as root:  sudo bash setup-hub.sh"
  exit 1
fi
if [ ! -d /run/systemd/system ]; then
  echo "This needs systemd (a normal Debian/Ubuntu install or container template has it)."
  exit 1
fi

HERE="$(cd "$(dirname "$0")" && pwd)"
for f in tvctl.py dashboard.html; do
  [ -f "$HERE/$f" ] || { echo "Can't find $f next to this script. Copy the whole pi-tv folder and run it from there."; exit 1; }
done

DATA=/var/lib/tvctl-hub
LIB=/usr/local/lib/tvctl
WHERE="$(systemd-detect-virt 2>/dev/null || true)"

echo "==> Installing Python, its cryptography library, and ffmpeg (which converts videos for the TVs)"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y python3 python3-cryptography tzdata
apt-get install -y --no-install-recommends ffmpeg \
  || echo "    Couldn't install ffmpeg: pictures work, but videos need it (apt install ffmpeg)."
python3 - <<'EOF' || { echo "Python 3.8 or newer with the cryptography library is needed."; exit 1; }
import sys
from cryptography.hazmat.primitives.asymmetric import ed25519, x25519
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
sys.exit(sys.version_info < (3, 8))
EOF

echo "==> Time zone"
# The TVs' schedules are wall-clock times, and "Turn on now" runs until the next change,
# so the hub has to agree with the Pis about what time it is where the TVs are.
CURRENT_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
[ -n "$CURRENT_TZ" ] || CURRENT_TZ="$( (cat /etc/timezone || readlink /etc/localtime | sed 's|.*/zoneinfo/||') 2>/dev/null || true)"
if [ -z "$TZ_WANTED" ] && [ -t 0 ] && { [ -z "$CURRENT_TZ" ] || [[ "$CURRENT_TZ" =~ ^(Etc/)?(UTC|UCT|Universal|Zulu|GMT)$ ]]; }; then
  echo "    This machine is on $CURRENT_TZ time (containers usually start that way)."
  echo "    Type the time zone where the TVs are, like America/Chicago or Europe/London,"
  read -rp "    or press Enter to keep $CURRENT_TZ: " TZ_WANTED
fi
if [ -n "$TZ_WANTED" ] && [ "$TZ_WANTED" != "$CURRENT_TZ" ]; then
  [ -f "/usr/share/zoneinfo/$TZ_WANTED" ] || { echo "Unknown time zone: $TZ_WANTED (try: timedatectl list-timezones)"; exit 1; }
  if ! timedatectl set-timezone "$TZ_WANTED" 2>/dev/null; then
    ln -sf "/usr/share/zoneinfo/$TZ_WANTED" /etc/localtime   # containers without timedated
    echo "$TZ_WANTED" > /etc/timezone
  fi
  CURRENT_TZ="$TZ_WANTED"
fi
echo "    $CURRENT_TZ, now $(date '+%a %H:%M')"

echo "==> Installing the hub in $LIB"
install -d "$LIB"
install -m 755 "$HERE/tvctl.py" "$LIB/tvctl.py"
install -m 644 "$HERE/dashboard.html" "$LIB/dashboard.html"
sed -i 's/\r$//' "$LIB/tvctl.py"   # in case of Windows line endings
ln -sfn "$LIB/tvctl.py" /usr/local/bin/tvctl

echo "==> A system user for the hub (it doesn't run as root)"
if ! id lobbytv >/dev/null 2>&1; then
  useradd --system --home-dir "$DATA" --no-create-home --shell /usr/sbin/nologin lobbytv
fi
install -d -m 700 -o lobbytv -g lobbytv "$DATA"
chown -R lobbytv:lobbytv "$DATA"   # a version 2 hub kept its files here as root

echo "==> Dashboard password"
PWFILE="$DATA/password"
OLD_PW=""
if [ -f "$PWFILE" ]; then
  OLD_PW="$(cat "$PWFILE")"
elif [ -f /etc/tvctl.password ]; then
  OLD_PW="$(cat /etc/tvctl.password)"   # where version 2 kept it
fi
if [ -n "${TV_PASSWORD:-}" ]; then
  PW="$TV_PASSWORD"
elif [ -n "$OLD_PW" ]; then
  read -rsp "    Password (press Enter to keep the current one): " PW; echo
  PW="${PW:-$OLD_PW}"
else
  echo "    This is what people type to open the dashboard. The Pis don't use it:"
  echo "    each one is linked with a code shown on its TV."
  while true; do
    read -rsp "    Choose a password for the dashboard: " PW; echo
    read -rsp "    Type it again: " PW2; echo
    [ -n "$PW" ] && [ "$PW" = "$PW2" ] && break
    echo "    They didn't match (or it was empty). Try again."
  done
fi
[ -n "$PW" ] || { echo "A password is needed."; exit 1; }
( umask 077; printf '%s' "$PW" > "$PWFILE" )
chown lobbytv:lobbytv "$PWFILE"
chmod 600 "$PWFILE"
if [ -f /etc/tvctl.password ] && [ ! -f /etc/systemd/system/tvctl.service ]; then
  rm -f /etc/tvctl.password   # version 2's shared password: nothing uses it now
fi

echo "==> The tvctl-hub service (starts at every boot)"
CAPS=""
[ "$PORT" -lt 1024 ] && CAPS="AmbientCapabilities=CAP_NET_BIND_SERVICE"
# No mount-namespace sandboxing (ProtectSystem and friends): it fails in unprivileged containers.
cat > /etc/systemd/system/tvctl-hub.service <<EOF
[Unit]
Description=Lobby TV hub: the dashboard for all the TVs
After=network-online.target
Wants=network-online.target

[Service]
User=lobbytv
Group=lobbytv
Environment=TV_HUB_DATA=$DATA
Environment=PYTHONUNBUFFERED=1
ExecStart=/usr/bin/python3 $LIB/tvctl.py hub $PORT
UMask=0077
NoNewPrivileges=yes
$CAPS
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

echo "==> The update helper (installs updates you start from the dashboard)"
# The hub runs as lobbytv and can't change its own program. When you click Update on the
# dashboard, it downloads and checks the release, then leaves a request in its data folder;
# this installs it as root, restarts the hub, and goes back if the new version doesn't start.
cat > /etc/systemd/system/tvctl-hub-update.service <<EOF
[Unit]
Description=Lobby TV hub: install an update asked for from the dashboard

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 $LIB/tvctl.py hub-update --data $DATA --port $PORT
TimeoutStartSec=900
EOF
cat > /etc/systemd/system/tvctl-hub-update.path <<EOF
[Unit]
Description=Lobby TV hub: wait for update requests from the dashboard

[Path]
PathExists=$DATA/update-request.json

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now tvctl-hub-update.path >/dev/null
systemctl enable tvctl-hub.service >/dev/null
systemctl restart tvctl-hub.service
if [ -f /etc/systemd/system/tvctl.service ]; then
  echo "    This machine also runs a TV: restarting it on the new version too"
  systemctl restart tvctl.service || true
fi

echo "==> Checking that it answers"
UP=0
for _ in $(seq 1 20); do
  sleep 1
  if python3 -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$PORT/favicon.ico', timeout=3)" 2>/dev/null; then
    UP=1; break
  fi
done
if [ "$UP" != 1 ]; then
  echo "The hub didn't answer on port $PORT. The end of its log:"
  journalctl -u tvctl-hub.service -n 20 --no-pager || true
  echo "If another program uses port $PORT, run this again with --port and another number."
  exit 1
fi
echo "    It answers."

if command -v ufw >/dev/null && ufw status 2>/dev/null | grep -q "Status: active"; then
  echo "==> Firewall (ufw): opening the dashboard and the Pis' announcements"
  ufw allow "$PORT/tcp" >/dev/null
  ufw allow 47810/udp >/dev/null
fi

IPS="$(hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^[0-9]+\.' | grep -v '^127\.' || true)"
echo
echo "Done. The hub is running and starts by itself at every boot."
echo
if [ -n "$IPS" ]; then
  for ip in $IPS; do echo "Dashboard:   http://$ip:$PORT"; done
else
  echo "Dashboard:   http://THIS-MACHINE'S-IP:$PORT   (see: ip -4 addr)"
fi
echo
echo "Next, on each Pi:  sudo bash setup.sh"
echo "It shows up on the dashboard under Nearby Pis. Click Link and type the code from its TV."
echo
if [ "$WHERE" = lxc ]; then
  echo "Tip: give this container a fixed address (a DHCP reservation in your router, or a static"
  echo "IP in Proxmox under the container's Network settings) so the dashboard link never changes."
  echo "The container has to be on the same network (bridge/VLAN) as the Pis to see them by itself;"
  echo "otherwise use \"Add one by IP address\" on the dashboard."
else
  echo "Tip: give this machine a fixed address (a DHCP reservation in your router) so the"
  echo "dashboard link never changes. The Pis find the hub again by themselves if it moves."
fi
echo "Log:         journalctl -u tvctl-hub -f"
