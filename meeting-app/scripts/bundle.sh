#!/bin/sh
# Build FreefallMeeting.app into meeting-app/build/FreefallMeeting.app.
#
#   meeting-app/scripts/bundle.sh
#   FREEFALL_CONFIG=debug meeting-app/scripts/bundle.sh
#   FREEFALL_SIGN_ID="Developer ID Application: ..." meeting-app/scripts/bundle.sh
set -eu
cd "$(dirname "$0")/.."

CONFIG="${FREEFALL_CONFIG:-release}"
SIGN_ID="${FREEFALL_SIGN_ID:-}"
OUT="build"
APP="$OUT/FreefallMeeting.app"

echo "==> swift build -c $CONFIG --product FreefallMeeting"
swift build -c "$CONFIG" --product FreefallMeeting
BIN="$(swift build -c "$CONFIG" --show-bin-path)"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp "$BIN/FreefallMeeting" "$APP/Contents/MacOS/FreefallMeeting"
cp "Resources/Info.plist" "$APP/Contents/Info.plist"
if [ -f "Resources/AppIcon.icns" ]; then
  cp "Resources/AppIcon.icns" "$APP/Contents/Resources/AppIcon.icns"
fi
printf 'APPL????' > "$APP/Contents/PkgInfo"

if [ -z "$SIGN_ID" ] && [ "${FREEFALL_ADHOC:-0}" != "1" ]; then
  # Auto-pick a local Developer ID or Apple Development identity so macOS
  # TCC grants (Screen Recording, Microphone) persist across rebuilds.
  SIGN_ID="$(security find-identity -v -p codesigning 2>/dev/null \
    | awk -F'"' '/Developer ID Application:|Apple Development:/ { print $2; exit }')"
fi

if [ -n "$SIGN_ID" ]; then
  echo "==> signing with identity: $SIGN_ID"
  codesign --force --entitlements "Resources/FreefallMeeting.entitlements" --sign "$SIGN_ID" "$APP"
else
  echo "==> signing ad-hoc (no local Apple Development / Developer ID identity found)"
  codesign --force --entitlements "Resources/FreefallMeeting.entitlements" --sign - "$APP"
fi

codesign --verify --strict "$APP"
plutil -lint "$APP/Contents/Info.plist" >/dev/null
echo "==> built $APP"
