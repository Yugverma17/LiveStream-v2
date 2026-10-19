#!/bin/bash
# Deploys one version of the edge code. Central sends this through SSM Run Command (runs
# as root) with four values set above it:
#   AG_VERSION  AG_SHA256  AG_BUNDLE_URL  AG_CONFIG_URL
# The two URLs are signed by central and expire in 15 minutes, so no secret is ever part
# of the command (SSM keeps command text in its history).
#
# Steps: download + verify the package, fetch config from central, install Python
# packages if they changed, switch to the new version, restart, health-check, and roll
# back to the previous version if the control API doesn't come up.
#
# AG_ROOT / AG_SYSTEMCTL / AG_PYTHON / AG_HEALTH_URL / AG_SKIP_PIP exist only for tests.
set -euo pipefail

ROOT="${AG_ROOT:-}"
SYSTEMCTL="${AG_SYSTEMCTL:-systemctl}"
OPT="$ROOT/opt/agrocast"
ETC="$ROOT/etc/agrocast"
UNITS="$ROOT/etc/systemd/system"
PY="${AG_PYTHON:-/opt/agrocast/python}"
HEALTH="${AG_HEALTH_URL:-http://127.0.0.1:5000/health}"
TRIES="${AG_HEALTH_TRIES:-30}"
say() { echo "[deploy $(date +%H:%M:%S)] $*"; }
# Everything also goes to a log on the server, so a deploy that is cut off (time limit)
# can still be read afterwards: control room -> Logs -> deploy-log.
DEPLOY_LOG="$ROOT/var/log/agrocast-deploy.log"
mkdir -p "$(dirname "$DEPLOY_LOG")"
exec > >(tee -a "$DEPLOY_LOG") 2>&1
say "---- deploy of ${AG_VERSION:-?} started"


case "${AG_VERSION:-}" in ""|*[!0-9a-f]*) say "bad version '${AG_VERSION:-}'"; exit 2;; esac
REL="$OPT/releases/$AG_VERSION"
mkdir -p "$OPT/releases" "$ETC" "$UNITS" "$ROOT/var/lib/agrocast"

# ---- 1. code
if [ -f "$REL/edge/VERSION" ]; then
  say "version $AG_VERSION already on this server"
else
  say "downloading $AG_VERSION"
  tmp=$(mktemp -d)
  trap 'rm -rf "$tmp"' EXIT
  curl -fsS --max-time 120 -o "$tmp/edge.tar.gz" "$AG_BUNDLE_URL"
  if ! echo "$AG_SHA256  $tmp/edge.tar.gz" | sha256sum -c --status; then
    say "CHECKSUM MISMATCH - nothing changed"; exit 3
  fi
  mkdir -p "$tmp/x"
  tar -xzf "$tmp/edge.tar.gz" -C "$tmp/x"
  rm -rf "$REL"
  mv "$tmp/x" "$REL"
  chmod -R a+rX "$REL"
fi

# ---- 2. config: API key, publish password, cameras (straight from central, HTTPS)
( umask 077
  curl -fsS --max-time 30 -o "$ETC/config.json.new" "$AG_CONFIG_URL" )
( cd "$REL" && "$PY" -m edge.boot.configure write-config --root "$ROOT" < "$ETC/config.json.new" )
rm -f "$ETC/config.json.new"
ROLE=$(grep '^AGROCAST_ROLE=' "$ETC/edge.env" | cut -d= -f2)
say "role: $ROLE"

# ---- 3. Python packages, only when the requirement lists changed
# /opt/agrocast/python must be a small launcher, not a symlink: called through a symlink,
# Python doesn't see its virtual environment and acts as the system Python (Ubuntu 24.04
# then refuses pip). Images made before this fix have a symlink; turn it into a launcher.
LAUNCHER="$ROOT/opt/agrocast/python"
if [ -L "$LAUNCHER" ]; then
  target=$(readlink "$LAUNCHER")
  printf '#!/bin/sh\nexec %s "$@"\n' "$target" > "$LAUNCHER.new"
  chmod 755 "$LAUNCHER.new"
  mv -f "$LAUNCHER.new" "$LAUNCHER"
  say "python launcher -> $target"
fi
reqs="$REL/edge/requirements-api.txt"
[ "$ROLE" = "ai" ] && reqs="$reqs $REL/edge/requirements-gpu.txt"
# shellcheck disable=SC2086
mark="$OPT/.requirements-$(cat $reqs | sha256sum | cut -c1-16)"
if [ -n "${AG_SKIP_PIP:-}" ] || [ -f "$mark" ]; then
  say "python packages up to date"
else
  say "installing python packages"
  for r in $reqs; do
    say "pip install -r $(basename "$r") (the first time on an AI server this takes a while)"
    "$PY" -m pip install --quiet --prefer-binary --no-input --progress-bar off --timeout 60 -r "$r"
    say "done: $(basename "$r")"
  done
  touch "$mark"
fi

# ---- 4. service definitions
cp "$REL"/edge/boot/systemd/*.service "$UNITS"/
$SYSTEMCTL daemon-reload

# ---- 5. switch version (one small file, replaced atomically)
prev=""
[ -f "$ETC/release.env" ] && prev=$(cut -d= -f2 "$ETC/release.env")
use_release() {
  echo "PYTHONPATH=$1" > "$ETC/release.env.new"
  mv -f "$ETC/release.env.new" "$ETC/release.env"
}
use_release "/opt/agrocast/releases/$AG_VERSION"

restart_all() {
  $SYSTEMCTL enable agrocast-boot mediamtx agrocast-api >/dev/null 2>&1 || true
  $SYSTEMCTL restart agrocast-boot          # renders mediamtx.yml, starts/stops AI workers
  $SYSTEMCTL restart mediamtx agrocast-api
  if [ "$ROLE" = "ai" ]; then $SYSTEMCTL restart 'agrocast-worker@*' || true; fi
}
restart_all

# ---- 6. health check, roll back if it fails
ok=""
for _ in $(seq 1 "$TRIES"); do
  if curl -fsS --max-time 2 -o /dev/null "$HEALTH"; then ok=1; break; fi
  sleep 2
done
if [ -z "$ok" ]; then
  say "HEALTH CHECK FAILED for $AG_VERSION"
  if [ -n "$prev" ] && [ "$prev" != "/opt/agrocast/releases/$AG_VERSION" ]; then
    say "rolling back to $prev"
    use_release "$prev"
    restart_all
  fi
  exit 4
fi

# ---- 7. cameras known to the control API
( cd "$REL" && "$PY" -m edge.boot.configure register-cameras --root "$ROOT" )

# ---- 8. keep the last 3 versions
ls -1t "$OPT/releases" | tail -n +4 | while read -r old; do
  [ "$OPT/releases/$old" != "$REL" ] && rm -rf "${OPT:?}/releases/$old"
done
say "DEPLOYED $AG_VERSION"
