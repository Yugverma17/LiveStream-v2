#!/data/data/com.termux/files/usr/bin/bash
# Runs at every power-on (Termux:Boot) and keeps the gimbal agent alive and up to date.
#
# Each loop: ask central for the latest agent version; if it differs from what's
# installed, download it, CHECK ITS SHA-256, unpack it next to the current copy and swap
# atomically. Then run the agent. If the agent exits (update, crash), loop again.
# Any failure (no network, bad download, wrong checksum) keeps the last good install.

termux-wake-lock 2>/dev/null          # stop Android killing us for power saving

HOME_DIR="$HOME/.agrocast"
AGENT_DIR="$HOME_DIR/agent"
CONFIG="$HOME_DIR/agent.json"
CENTRAL=$(python -c "import json,sys;print(json.load(open(sys.argv[1])).get('central_url',''))" "$CONFIG" 2>/dev/null)
CLIENT=$(python -c "import json,sys;print(json.load(open(sys.argv[1])).get('client',''))" "$CONFIG" 2>/dev/null)

installed_version() { cat "$AGENT_DIR/gimbal_agent/VERSION" 2>/dev/null || echo none; }

try_update() {
  [ -z "$CENTRAL" ] && return
  # this client's version (a client can have its own, edited in the admin room)
  manifest=$(curl -sf --max-time 10 "$CENTRAL/api/agent/manifest?client=$CLIENT") || return
  version=$(echo "$manifest" | python -c "import sys,json;print(json.load(sys.stdin)['version'])") || return
  sha=$(echo "$manifest" | python -c "import sys,json;print(json.load(sys.stdin)['sha256'])") || return
  case "$version" in ""|*[!0-9a-f]*) echo "[start-agent] bad version in manifest"; return;; esac
  [ "$version" = "$(installed_version)" ] && return

  echo "[start-agent] updating $(installed_version) -> $version"
  tmp="$HOME_DIR/agent-$version.tar.gz"
  # by version, so a publish between the two requests can't mix up file and checksum
  curl -sf --max-time 60 -o "$tmp" "$CENTRAL/api/agent/package/$version.tar.gz" || { rm -f "$tmp"; return; }
  echo "$sha  $tmp" | sha256sum -c --status || { echo "[start-agent] CHECKSUM MISMATCH - keeping current version"; rm -f "$tmp"; return; }

  rm -rf "$AGENT_DIR.new" && mkdir -p "$AGENT_DIR.new"
  tar -xzf "$tmp" -C "$AGENT_DIR.new" && rm -f "$tmp" || { rm -rf "$AGENT_DIR.new" "$tmp"; return; }
  rm -rf "$AGENT_DIR.old"
  [ -d "$AGENT_DIR" ] && mv "$AGENT_DIR" "$AGENT_DIR.old"
  mv "$AGENT_DIR.new" "$AGENT_DIR"
  echo "[start-agent] now running $version"
}

if [ "$1" = "--update-only" ]; then try_update; exit 0; fi    # used by the tests

while true; do
  try_update
  if [ -d "$AGENT_DIR/gimbal_agent" ]; then
    (cd "$AGENT_DIR" && AGROCAST_AGENT_CONFIG="$CONFIG" python -m gimbal_agent)
  else
    echo "[start-agent] no agent installed yet - retrying"
  fi
  sleep 3
done
