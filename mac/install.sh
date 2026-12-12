#!/usr/bin/env bash
# Installs Waterline so nobody has to start it:
#   1. a login item: macOS holds http://127.0.0.1:8800 and starts the page server (ui.py --launchd) the
#      moment a browser or the app opens it; the server quits by itself once nothing has been open for
#      10 minutes and no run is going. It never runs anything on a timer.
#   2. Waterline.app in Applications: the same page in a window of its own.
# Run it again after moving this folder or updating the app. mac/uninstall.sh takes both away.
# Nothing installed changes until the new app has built; if a later step fails, the old setup is put back.
#   mac/install.sh                 install (or update) both
#   mac/install.sh --build-to DIR  only build Waterline.app into DIR (for testing)
set -euo pipefail
DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
LABEL="com.aievadebench.waterline"
BUNDLE_ID="com.aievadebench.waterline"
PORT=8800
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PY="$DIR/venv/bin/python"
DOMAIN="gui/$(id -u)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

say() { printf '%s\n' "$*"; }
die() { printf 'Waterline install stopped: %s\n' "$*" >&2; exit 1; }

[ "$(uname)" = "Darwin" ] || die "this is for macOS."
[ -x "$PY" ] || die "no Python at $PY. Run ./setup.sh first."
command -v swiftc >/dev/null || die "the Swift compiler is missing. Install Apple's command line tools: xcode-select --install"

is_ours() {   # $1: an app bundle; true if it's a Waterline.app this script built
  [ "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$1/Contents/Info.plist" 2>/dev/null || true)" = "$BUNDLE_ID" ]
}

build_app() {   # $1: folder to put Waterline.app.new in
  local dest="$1" app="$WORK/Waterline.app"
  mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
  # the bench folder as a Swift string literal
  "$PY" - "$DIR" > "$WORK/Config.swift" <<'PYCODE'
import sys
path = sys.argv[1]
lit = "".join("\\" + c if c in '"\\' else (c if ord(c) >= 32 else "\\u{%x}" % ord(c)) for c in path)
print(f'let PROJECT_DIR = "{lit}"')
PYCODE
  swiftc -O -swift-version 5 -o "$app/Contents/MacOS/Waterline" "$DIR/mac/Waterline.swift" "$WORK/Config.swift" \
    -framework Cocoa -framework WebKit -framework UniformTypeIdentifiers
  swift "$DIR/mac/icon.swift" "$WORK/icon.png" >/dev/null
  mkdir -p "$WORK/Waterline.iconset"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$WORK/icon.png" --out "$WORK/Waterline.iconset/icon_${s}x${s}.png" >/dev/null
    sips -z $((s * 2)) $((s * 2)) "$WORK/icon.png" --out "$WORK/Waterline.iconset/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$WORK/Waterline.iconset" -o "$app/Contents/Resources/Waterline.icns"
  cat > "$app/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key><string>Waterline</string>
  <key>CFBundleDisplayName</key><string>Waterline</string>
  <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
  <key>CFBundleExecutable</key><string>Waterline</string>
  <key>CFBundleIconFile</key><string>Waterline</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>12.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.developer-tools</string>
  <key>NSPrincipalClass</key><string>NSApplication</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSHumanReadableCopyright</key><string>The AI Evade Bench page, served from this Mac only.</string>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict>
</plist>
EOF
  codesign --force --sign - "$app" >/dev/null 2>&1
  mkdir -p "$dest"
  rm -rf "$dest/Waterline.app.new"
  mv "$app" "$dest/Waterline.app.new"
}

if [ "${1:-}" = "--build-to" ]; then
  [ -n "${2:-}" ] || die "--build-to needs a folder."
  if [ -e "$2/Waterline.app" ]; then is_ours "$2/Waterline.app" || die "$2/Waterline.app is some other app."; fi
  build_app "$2"
  rm -rf "$2/Waterline.app"
  mv "$2/Waterline.app.new" "$2/Waterline.app"
  say "Built $2/Waterline.app"
  exit 0
fi

run_going() {
  curl -s -m 8 "http://127.0.0.1:$PORT/api/state" 2>/dev/null |
    "$PY" -c 'import sys,json; sys.exit(0 if json.load(sys.stdin).get("busy") else 1)' 2>/dev/null
}
run_going && die "a run is going on the page. Run this again when it finishes."

APPS="/Applications"
[ -w "$APPS" ] || { APPS="$HOME/Applications"; mkdir -p "$APPS"; }
if [ -e "$APPS/Waterline.app" ]; then
  is_ours "$APPS/Waterline.app" || die "$APPS/Waterline.app is some other app, so nothing was changed."
fi

# --- 1. build everything aside: nothing installed has changed yet
say "Building Waterline.app..."
build_app "$APPS"
xml() { "$PY" -c 'import sys,html; print(html.escape(sys.argv[1]))' "$1"; }
cat > "$WORK/new.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml "$PY")</string>
    <string>$(xml "$DIR/ui.py")</string>
    <string>--launchd</string>
  </array>
  <key>WorkingDirectory</key><string>$(xml "$DIR")</string>
  <key>Sockets</key>
  <dict>
    <key>Listener</key>
    <dict>
      <key>SockNodeName</key><string>127.0.0.1</string>
      <key>SockServiceName</key><string>$PORT</string>
      <key>SockFamily</key><string>IPv4</string>
      <key>SockType</key><string>stream</string>
    </dict>
  </dict>
  <key>EnvironmentVariables</key><dict><key>LANG</key><string>en_US.UTF-8</string></dict>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>/dev/null</string>
  <key>ExitTimeOut</key><integer>45</integer>
  <key>ProcessType</key><string>Interactive</string>
  <key>AssociatedBundleIdentifiers</key><string>$BUNDLE_ID</string>
</dict>
</plist>
EOF
plutil -lint "$WORK/new.plist" >/dev/null

# --- 2. swap in; from here a failure puts the old setup back
WAS_LOADED=0
launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 && WAS_LOADED=1
HAD_PLIST=0
[ -f "$PLIST" ] && { cp "$PLIST" "$WORK/old.plist"; HAD_PLIST=1; }
HAD_APP=0
restore() {
  launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  if [ $HAD_PLIST = 1 ]; then
    cp "$WORK/old.plist" "$PLIST"
    [ $WAS_LOADED = 1 ] && launchctl bootstrap "$DOMAIN" "$PLIST" >/dev/null 2>&1 || true
  else
    rm -f "$PLIST"
  fi
  if [ $HAD_APP = 1 ] && [ -e "$APPS/Waterline.app.old" ]; then
    rm -rf "$APPS/Waterline.app"
    mv "$APPS/Waterline.app.old" "$APPS/Waterline.app"
  fi
  rm -rf "$APPS/Waterline.app.new"
}
fail() { restore; die "$* The previous setup was put back."; }
unload() {
  launchctl bootout "$DOMAIN/$LABEL" >/dev/null 2>&1 || true
  for _ in $(seq 1 20); do launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || return 0; sleep 0.5; done
  return 1
}

run_going && { rm -rf "$APPS/Waterline.app.new"; die "a run started on the page meanwhile. Run this again when it finishes."; }
[ $WAS_LOADED = 1 ] && { unload || fail "macOS didn't let go of the old login item."; }

# the port must be free for macOS to hold it. A Waterline from this folder left running by the app or by
# ./run.sh ui (idle: no run is going, checked above) is asked to stop; anything else is left alone.
holder="$(lsof -nP -tiTCP:$PORT -sTCP:LISTEN 2>/dev/null | head -1 || true)"
if [ -n "$holder" ] && ps -o command= -p "$holder" 2>/dev/null | grep -qF "$DIR/ui.py"; then
  kill -INT "$holder" 2>/dev/null || true
  for _ in $(seq 1 40); do lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1 || break; sleep 0.5; done
fi
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  fail "another program is using port $PORT."
fi

say "Installing the login item and the app..."
mkdir -p "$HOME/Library/LaunchAgents"
cp "$WORK/new.plist" "$PLIST"
if [ -e "$APPS/Waterline.app" ]; then
  rm -rf "$APPS/Waterline.app.old"
  mv "$APPS/Waterline.app" "$APPS/Waterline.app.old"
  HAD_APP=1
fi
mv "$APPS/Waterline.app.new" "$APPS/Waterline.app"
launchctl enable "$DOMAIN/$LABEL" 2>/dev/null || true
launchctl bootstrap "$DOMAIN" "$PLIST" || fail "macOS refused the login item."

# --- 3. check: the first visit starts it and it answers as this folder's Waterline
ROOT_ID="$("$PY" -c 'import hashlib,sys; print(hashlib.sha256(sys.argv[1].encode()).hexdigest()[:16])' "$DIR")"
if ! curl -s -m 20 "http://127.0.0.1:$PORT/api/ping" | grep -q "\"root\": \"$ROOT_ID\""; then
  fail "the new login item didn't answer on port $PORT; run ./run.sh ui to see why."
fi
rm -rf "$APPS/Waterline.app.old"

say ""
say "Waterline is installed."
say "  App:      Waterline in $APPS (also in Launchpad and Spotlight; drag it to the Dock to keep it there)"
say "  Browser:  http://127.0.0.1:$PORT/  (bookmark it; it opens any time, nothing to start first)"
say "It starts when you open it, and quits by itself once nothing has been open for 10 minutes and no run is going."
say "Take it away again with mac/uninstall.sh"
