#!/bin/bash
# One-step build + deploy for the macOS build: rebuilds the self-contained
# app (jukebox_macos.spec), reinstalls it to /Applications, rebuilds the
# DMG installer, and copies that DMG into the Desktop delivery folder.
# Run this after any change to app.py/desktop_macos.py/config.py or
# anything under static/ -- a plain file copy isn't enough once the change
# needs to reach the compiled app; see jukebox_macos.spec's own header
# comment for why this exists as a separate bundle from the source tree.
#
# Usage: ./build_macos.sh
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

APP_NAME="Notorious BPM.app"
VOL_NAME="Notorious B.P.M."
DMG_NAME="Notorious BPM.dmg"
DELIVERY_DIR="$HOME/Desktop/Notorious B.P.M."

echo "== Building app bundle with PyInstaller =="
rm -rf dist-macos-new build-macos-new
mkdir -p dist-macos  # git-ignored, so absent in a fresh clone -- the copy steps below need it
/usr/bin/python3 -m PyInstaller jukebox_macos.spec --distpath dist-macos-new --workpath build-macos-new --noconfirm

echo "== Signing =="
# Why this step exists: PyInstaller leaves the app ad-hoc signed, and an ad-hoc
# signature's identity is a hash of the binary -- different on every build. macOS
# files "this app may read your Desktop/Documents/external drives" grants against
# that identity, so every rebuild looked like a brand-new app and every library
# on a protected folder went unreadable until the grant was clicked again.
# Two ways out, best first:
#   1. A real signing identity ($SIGN_IDENTITY, or the "Notorious BPM Local
#      Signing" certificate that ./setup_signing.sh creates once): the identity
#      then is the certificate, constant across builds.
#   2. No certificate: stay ad-hoc but pin the signature's designated
#      requirement to the bundle identifier, so the identity stops depending on
#      the binary's contents.
BUNDLE_ID="local.ivan.notorious-bpm"
IDENTITY="${SIGN_IDENTITY:-}"
# (find-identity's output is captured first: piped straight into grep -q
# under pipefail, a match can still read as failure -- SIGPIPE.)
if [ -z "$IDENTITY" ] && grep -q "Notorious BPM Local Signing" <<<"$(security find-identity -p codesigning 2>/dev/null || true)"; then
  IDENTITY="Notorious BPM Local Signing"
fi
if [ -n "$IDENTITY" ]; then
  echo "Signing with identity: $IDENTITY"
  codesign --force --deep --sign "$IDENTITY" "dist-macos-new/$APP_NAME"
else
  echo "No signing identity found -- ad-hoc signing with a pinned requirement (run ./setup_signing.sh for a certificate)."
  codesign --force --sign - --requirements "=designated => identifier \"$BUNDLE_ID\"" "dist-macos-new/$APP_NAME"
fi
codesign --verify --deep --strict "dist-macos-new/$APP_NAME"
codesign -d -r- "dist-macos-new/$APP_NAME" 2>&1 | grep designated

# On GitHub's build machines (CI is set there) there's no installed copy to
# replace or relaunch -- only the bundle and the DMG are wanted.
IN_CI="${CI:-}"
if [ -z "$IN_CI" ]; then
echo "== Installing to /Applications =="
pkill -9 -f "Notorious BPM" 2>/dev/null || true
sleep 1
PIDS=$(lsof -ti:5151 2>/dev/null || true)
if [ -n "$PIDS" ]; then kill -9 $PIDS; fi
sleep 1
rm -rf "/Applications/$APP_NAME"
cp -R "dist-macos-new/$APP_NAME" "/Applications/$APP_NAME"
fi

echo "== Updating repo reference copy =="
rm -rf "dist-macos/$APP_NAME"
cp -R "dist-macos-new/$APP_NAME" "dist-macos/$APP_NAME"
rm -rf dist-macos-new build-macos-new

echo "== Building DMG installer =="
rm -f "dist-macos/$DMG_NAME"
cp "LICENSE" "dist-macos/LICENSE.txt"
DMG_ARGS=(
  --volname "$VOL_NAME"
  --volicon "assets/AppIcon.icns"
  --background "assets/dmg_background.png"
  --window-pos 200 120
  --window-size 660 420
  --icon-size 110
  --icon "$APP_NAME" 180 225
  --hide-extension "$APP_NAME"
  --app-drop-link 480 225
  --add-file "LICENSE.txt" "dist-macos/LICENSE.txt" 330 340
  --no-internet-enable
  "dist-macos/$DMG_NAME"
  "dist-macos/$APP_NAME"
)
if ! create-dmg "${DMG_ARGS[@]}"; then
  # create-dmg lays the window out by scripting Finder, which a build
  # machine with no logged-in desktop (GitHub's) may not allow. There, build
  # it again without that step: same files and background, default layout.
  [ -n "$IN_CI" ] || exit 1
  echo "create-dmg's Finder layout step failed (no desktop session) -- building the DMG without it"
  rm -f "dist-macos/$DMG_NAME" dist-macos/rw.*.dmg
  create-dmg --skip-jenkins "${DMG_ARGS[@]}"
fi

if [ -z "$IN_CI" ]; then
echo "== Copying DMG to delivery folder =="
if [ -d "$DELIVERY_DIR/OSX" ]; then
  cp "dist-macos/$DMG_NAME" "$DELIVERY_DIR/OSX/$DMG_NAME"
fi

echo "== Relaunching app =="
open "/Applications/$APP_NAME"
sleep 3
# Not fatal: right after a rebuild the app may be waiting on macOS's folder-access
# dialog (no server yet), and the build itself has already succeeded by this point.
curl -s -o /dev/null -w "app responding: %{http_code}\n" http://127.0.0.1:5151/api/facets || echo "app not responding yet (waiting on a macOS permission dialog? click Allow)"

fi

echo "== Done =="
echo "App:      /Applications/$APP_NAME"
echo "DMG:      $(pwd)/dist-macos/$DMG_NAME"
if [ -d "$DELIVERY_DIR/OSX" ]; then
  echo "Delivery: $DELIVERY_DIR/OSX/$DMG_NAME"
fi
