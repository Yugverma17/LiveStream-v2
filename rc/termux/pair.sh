#!/data/data/com.termux/files/usr/bin/bash
# MK15 setup with a pairing code. In Termux:
#
#   curl -fsSL livestreamxk.com/rc.sh | bash
#
# It asks for the 8-digit code from the Agrocast portal (valid 30 minutes, once), then
# installs the gimbal agent, which from then on starts at every power-on, finds its
# server by itself and updates itself.
set -e
CENTRAL="__CENTRAL_URL__"
HOME_DIR="$HOME/.agrocast"

echo "== Agrocast remote setup"
printf "Pairing code from the Agrocast portal (e.g. 1234-5678): "
read -r CODE < /dev/tty
CODE=$(printf '%s' "$CODE" | tr -cd '0-9')
if [ "${#CODE}" != 8 ]; then echo "The code has 8 digits. Run the line again."; exit 1; fi

echo "== Checking the code"
mkdir -p "$HOME_DIR" "$HOME/.termux/boot"
umask 077
if ! curl -fsS --max-time 30 -X POST -H "Content-Type: application/json" \
     -d "{\"code\":\"$CODE\"}" "$CENTRAL/api/pair" -o "$HOME_DIR/agent.json.new"; then
  rm -f "$HOME_DIR/agent.json.new"
  echo "That code didn't work (wrong, already used, or older than 30 minutes)."
  echo "Get a new one in the portal and run the line again."
  exit 1
fi
mv -f "$HOME_DIR/agent.json.new" "$HOME_DIR/agent.json"
umask 022

echo "== Installing packages (a few minutes the first time)"
pkg install -y python curl tar coreutils >/dev/null 2>&1 || pkg install -y python curl tar coreutils
pip install --quiet requests

echo "== Removing the old gimbal script, if this remote had it"
rm -f "$HOME/.termux/boot/start-gimbal.sh"
pkill -f gimbal_control.py 2>/dev/null || true
# a remote set up before: stop its loop and agent, so two never drive the gimbal at once
pkill -f start-agent.sh 2>/dev/null || true
pkill -f "python -m gimbal_agent" 2>/dev/null || true

echo "== Installing the start-at-power-on script"
curl -fsSL -o "$HOME/.termux/boot/start-agent.sh" "$CENTRAL/api/agent/start-agent.sh"
chmod +x "$HOME/.termux/boot/start-agent.sh"

echo "== Starting"
nohup "$HOME/.termux/boot/start-agent.sh" > "$HOME_DIR/agent.log" 2>&1 &
echo
echo "Done. This remote now starts by itself at every power-on."
echo "Check the 'remote' light in the Agrocast portal. Log: ~/.agrocast/agent.log"
