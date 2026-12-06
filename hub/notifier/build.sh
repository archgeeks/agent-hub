#!/bin/sh
# 构建数智中台通知程序到 ~/.agents/hub/AgentHubNotifier.app（可删可重建），并向系统登记。
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${HUB_HOME:-$HOME/.agents/hub}/AgentHubNotifier.app"
TMP="$(mktemp -d)"
rm -rf "$OUT"
mkdir -p "$OUT/Contents/MacOS" "$OUT/Contents/Resources"
swiftc -O -o "$OUT/Contents/MacOS/AgentHubNotifier" "$HERE/main.swift"
cat > "$OUT/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleIdentifier</key><string>com.agents.studio-hub.notifier</string>
  <key>CFBundleName</key><string>数智中台</string>
  <key>CFBundleDisplayName</key><string>数智中台</string>
  <key>CFBundleExecutable</key><string>AgentHubNotifier</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>LSUIElement</key><true/>
  <key>NSUserNotificationAlertStyle</key><string>alert</string>
</dict></plist>
EOF
if [ -f "$HERE/icon-1024.png" ]; then
  cp "$HERE/icon-1024.png" "$TMP/icon.png"
else
  "$OUT/Contents/MacOS/AgentHubNotifier" icon "$TMP/icon.png"
fi
mkdir -p "$TMP/AppIcon.iconset"
for s in 16 32 64 128 256 512; do
  sips -z $s $s "$TMP/icon.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}.png" >/dev/null
  d=$((s * 2)); sips -z $d $d "$TMP/icon.png" --out "$TMP/AppIcon.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$TMP/AppIcon.iconset" -o "$OUT/Contents/Resources/AppIcon.icns"
codesign --force --deep -s - "$OUT" 2>/dev/null
/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$OUT"
rm -rf "$TMP"
echo "$OUT"
