#!/bin/bash
# Prepares a server to become the GOLDEN IMAGE (AMI) that every client server starts from.
# Run once per kind, as root, on a fresh instance, then create an AMI from it:
#
#   live:  Ubuntu 24.04 LTS (t3.medium)                       sudo bash build-image.sh live
#   ai:    "Deep Learning OSS Nvidia Driver AMI GPU PyTorch
#           (Ubuntu 22.04)" (g4dn.xlarge)                       sudo bash build-image.sh ai
#
# The image holds the slow-changing parts only: system packages, mediamtx, Python,
# a service user and the service definitions. Agrocast's own code is NOT baked in;
# central deploys it (and updates it later) through SSM with one click.
set -euo pipefail
ROLE="${1:-}"
[ "$ROLE" = "live" ] || [ "$ROLE" = "ai" ] || { echo "usage: build-image.sh live|ai"; exit 1; }

MEDIAMTX_VERSION="v1.9.3"
# v1.9.3 ships no checksum file, so its SHA-256 is pinned here (file size 15346792 bytes,
# matching the size GitHub lists for the release asset). A different file is refused.
MEDIAMTX_SHA256="0b885dbfa4ef9c14cd00191c57d90d804255ff50403a28b85ceee7988c535b60"
say() { echo "== $*"; }

say "system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq curl tar coreutils python3 python3-venv python3-pip ffmpeg >/dev/null

say "SSM agent (how central reaches this server: no SSH, no .pem)"
if ! systemctl list-unit-files | grep -q amazon-ssm-agent; then
  snap install amazon-ssm-agent --classic
fi
systemctl enable --now snap.amazon-ssm-agent.amazon-ssm-agent.service 2>/dev/null \
  || systemctl enable --now amazon-ssm-agent

say "mediamtx $MEDIAMTX_VERSION (checksum verified)"
tmp=$(mktemp -d)
base="https://github.com/bluenviron/mediamtx/releases/download/$MEDIAMTX_VERSION"
file="mediamtx_${MEDIAMTX_VERSION}_linux_amd64.tar.gz"
curl -fsSL -o "$tmp/$file" "$base/$file"
echo "$MEDIAMTX_SHA256  $tmp/$file" | sha256sum -c - || { echo "mediamtx download does not match the pinned checksum"; exit 1; }
tar -xzf "$tmp/$file" -C "$tmp" mediamtx
install -m 755 "$tmp/mediamtx" /usr/local/bin/mediamtx
rm -rf "$tmp"

say "service user and folders"
id agrocast >/dev/null 2>&1 || useradd --system --home /var/lib/agrocast --shell /usr/sbin/nologin agrocast
mkdir -p /opt/agrocast/releases /etc/agrocast /var/lib/agrocast
chown agrocast:agrocast /var/lib/agrocast
chmod 755 /etc/agrocast

say "Python for Agrocast"
if [ "$ROLE" = "ai" ]; then
  # the Deep Learning AMI's PyTorch environment (CUDA-ready), as the original GPU server used
  PY=$(ls /opt/pytorch/bin/python 2>/dev/null || true)
  [ -n "$PY" ] || { echo "no /opt/pytorch: start from the Deep Learning AMI with PyTorch"; exit 1; }
  usermod -aG video agrocast || true
else
  python3 -m venv /opt/agrocast/venv
  PY=/opt/agrocast/venv/bin/python
fi
# a launcher, not a symlink: through a symlink Python wouldn't find its virtual environment
printf '#!/bin/sh\nexec %s "$@"\n' "$PY" > /opt/agrocast/python
chmod 755 /opt/agrocast/python
"$PY" -m pip install --quiet --upgrade pip

say "service definitions (they wait until the first deploy)"
here=$(cd "$(dirname "$0")" && pwd)
cp "$here"/systemd/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable agrocast-boot mediamtx agrocast-api

say "clean up before imaging"
rm -f /etc/agrocast/edge.env /etc/agrocast/release.env /etc/agrocast/mediamtx.yml
apt-get clean
say "Done. Stop this instance and create an image (AMI) from it: see docs/SETUP.md"
