#!/data/data/com.termux/files/usr/bin/bash
# One-time setup of a new MK15 remote. The admin control room shows the exact line:
#
#   curl -fsSL https://livestreamxk.com/api/agent/install.sh | bash -s -- <client> <camera_id> <device_token>
#
# Needs Termux and Termux:Boot installed from GitHub or F-Droid (NOT the Play Store build),
# and Termux opened once.
set -e

CLIENT="$1"; CAMERA="${2:-cam_drone}"; TOKEN="$3"
CENTRAL="__CENTRAL_URL__"             # filled in by central when it serves this file
if [ -z "$CLIENT" ] || [ -z "$TOKEN" ]; then
  echo "usage: install.sh <client> <camera_id> <device_token>"; exit 1
fi

echo "== Installing packages =="
pkg install -y python curl tar coreutils termux-api >/dev/null 2>&1 || pkg install -y python curl tar coreutils
pip install --quiet requests

echo "== Writing settings =="
mkdir -p "$HOME/.agrocast" "$HOME/.termux/boot"
cat > "$HOME/.agrocast/agent.json" <<EOF
{"central_url": "$CENTRAL", "client": "$CLIENT", "camera_id": "$CAMERA", "device_token": "$TOKEN"}
EOF
chmod 600 "$HOME/.agrocast/agent.json"

echo "== Installing the boot script =="
curl -fsSL -o "$HOME/.termux/boot/start-agent.sh" "$CENTRAL/api/agent/start-agent.sh"
chmod +x "$HOME/.termux/boot/start-agent.sh"

echo "== Starting (it will also start by itself at every power-on) =="
nohup "$HOME/.termux/boot/start-agent.sh" > "$HOME/.agrocast/agent.log" 2>&1 &
echo "Done. Log: ~/.agrocast/agent.log"
