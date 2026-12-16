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

if [ -n "$SIGN_ID" ]; then
  codesign --force --options runtime --timestamp --entitlements "Resources/FreefallMeeting.entitlements" --sign "$SIGN_ID" "$APP"
else
  codesign --force --options runtime --entitlements "Resources/FreefallMeeting.entitlements" --sign - "$APP"
fi

codesign --verify --strict "$APP"
plutil -lint "$APP/Contents/Info.plist" >/dev/null
echo "==> built $APP"
