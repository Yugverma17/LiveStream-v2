#!/bin/bash
# Installs (or updates) central on the website machine. Run as root from the unpacked repo:
#
#   On your PC (repo folder):  git archive -o agrocast.tar.gz HEAD
#   Copy it to the website machine (scp, or WinSCP), then on that machine:
#     mkdir -p /tmp/agrocast && tar -xzf agrocast.tar.gz -C /tmp/agrocast
#     sudo bash /tmp/agrocast/central/deploy/install_central.sh
#
# Safe to run again for an update: code is replaced, the database and keys in
# /var/lib/agrocast-central are kept. It does NOT edit the web server; it prints what to add.
set -euo pipefail
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
APP=/opt/agrocast-central
STATE=/var/lib/agrocast-central
say() { echo "== $*"; }

[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
[ -f "$SRC/central/app.py" ] || { echo "run this from the unpacked repository"; exit 1; }
[ "$SRC" != "$APP/livestream" ] || { echo "run it from a freshly unpacked copy (e.g. /tmp/agrocast), not the installed one"; exit 1; }

say "packages"
# Only installs what is missing, never upgrades: on a shared web server, upgrading the
# system Python could affect the other sites.
missing=""
python3 -c "import venv, ensurepip" 2>/dev/null || missing="$missing python3-venv"
command -v curl >/dev/null || missing="$missing curl"
if [ -n "$missing" ]; then
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-upgrade $missing >/dev/null
else
  echo "   python3-venv and curl already present - nothing installed"
fi

say "service user and folders"
id agrocast-central >/dev/null 2>&1 || useradd --system --home "$STATE" --shell /usr/sbin/nologin agrocast-central
mkdir -p "$APP" "$STATE" /etc/agrocast-central
chown agrocast-central "$STATE" && chmod 700 "$STATE"

say "code -> $APP/livestream"
rm -rf "$APP/livestream.new"
cp -a "$SRC" "$APP/livestream.new"
rm -rf "$APP/livestream.new/.venv" "$APP/livestream.new/demo-state"
[ -d "$APP/livestream" ] && rm -rf "$APP/livestream.old" && mv "$APP/livestream" "$APP/livestream.old"
mv "$APP/livestream.new" "$APP/livestream"
chown -R root:root "$APP/livestream" && chmod -R a+rX "$APP/livestream"

say "python packages"
# An Ubuntu upgrade replaces the system Python (22.04 -> 24.04: 3.10 -> 3.12): the venv still points
# at python3 but its packages were installed for the old version ("No module named 'uvicorn'", site
# down from 9 Dec 2026). Rebuild it whenever the venv was made with another Python version.
want=$(python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')
have=$(sed -n 's/^version[_info]* *= *\([0-9]*\.[0-9]*\).*/\1/p' "$APP/venv/pyvenv.cfg" 2>/dev/null | head -1)
if [ -d "$APP/venv" ] && [ "$have" != "$want" ]; then
  echo "   the system Python is now $want (the app's was ${have:-unknown}): rebuilding the app's Python"
  rm -rf "$APP/venv"
fi
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet --upgrade pip
"$APP/venv/bin/pip" install --quiet -r "$APP/livestream/central/requirements.txt"

say "service"
cp "$APP/livestream/central/deploy/agrocast-central.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable agrocast-central >/dev/null
systemctl restart agrocast-central

ok=""
for _ in $(seq 1 20); do
  if curl -fsS -o /dev/null http://127.0.0.1:8000/api/health; then ok=1; break; fi
  sleep 1
done
if [ -z "$ok" ]; then
  echo "central did not start. Last log lines:"; journalctl -u agrocast-central -n 40 --no-pager; exit 1
fi
say "central is running on 127.0.0.1:8000"

echo
echo "Next (first install only):"
echo "  1. Admin login:   cd $APP/livestream && sudo -u agrocast-central AGROCAST_CENTRAL_STATE=$STATE $APP/venv/bin/python -m central create-admin <your-name>"
if command -v apache2 >/dev/null || command -v httpd >/dev/null; then
  echo "  2. Apache: add the lines from $APP/livestream/central/deploy/apache-agrocast.conf inside the"
  echo "     <VirtualHost *:443> of livestreamxk.com, then: a2enmod proxy proxy_http headers && apachectl configtest && systemctl reload apache2"
elif command -v nginx >/dev/null; then
  echo "  2. nginx: add $APP/livestream/central/deploy/nginx-agrocast.conf inside the 443 server block of"
  echo "     livestreamxk.com, then: nginx -t && systemctl reload nginx"
else
  echo "  2. Point the website's HTTPS /api/, /admin/ and /portal/ at http://127.0.0.1:8000"
fi
echo "  3. Open https://livestreamxk.com/admin/"
