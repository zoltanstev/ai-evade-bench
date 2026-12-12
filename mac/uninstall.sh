#!/usr/bin/env bash
# Takes away what mac/install.sh added: the login item that starts Waterline on demand, and
# Waterline.app. The bench, its samples and its results are not touched; ./run.sh ui still works.
set -uo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
LABEL="com.aievadebench.waterline"
BUNDLE_ID="com.aievadebench.waterline"
PORT=8800
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"
PY="$DIR/venv/bin/python"

# a run in progress would be stopped: leave it be
if launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -q 'state = running' &&
   curl -s -m 5 "http://127.0.0.1:$PORT/api/state" 2>/dev/null |
   "$PY" -c 'import sys,json; sys.exit(0 if json.load(sys.stdin).get("busy") else 1)' 2>/dev/null; then
  echo "A run is going on the page. Run this again when it finishes." >&2
  exit 1
fi

removed=()
if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
  launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
  for _ in $(seq 1 20); do                  # bootout returns before the job is fully gone
    launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
    sleep 0.5
  done
  if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
    echo "macOS didn't unload the login item, so its file was kept. Log out and in, then run this again." >&2
    exit 1
  fi
  removed+=("the login item")
fi
if [ -f "$PLIST" ]; then
  rm -f "$PLIST"
  [[ " ${removed[*]-} " == *"login item"* ]] || removed+=("the login item")
fi
for d in /Applications "$HOME/Applications"; do
  app="$d/Waterline.app"
  [ -e "$app" ] || continue
  id="$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Contents/Info.plist" 2>/dev/null || true)"
  if [ "$id" = "$BUNDLE_ID" ]; then
    rm -rf "$app" && removed+=("$app")
  else
    echo "Left $app alone: it's some other app."
  fi
done

if [ ${#removed[@]} -eq 0 ]; then
  echo "Nothing to take away: Waterline wasn't installed."
else
  printf 'Removed: %s\n' "$(IFS=,; echo "${removed[*]}" | sed 's/,/, /g')"
  echo "Waterline still opens with ./run.sh ui or Open Waterline.command; mac/install.sh puts it back."
fi
