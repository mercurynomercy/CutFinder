#!/bin/bash
# Build CutFinder.app — the native SwiftUI app (macos/, XcodeGen) plus the
# Python engine payload.
#
# On launch the app syncs the bundled payload (backend source + model-download
# scripts) into a writable per-user location,
# provisions the Python env / models and runs the engine as a child process.
# Nothing is written inside the bundle, so it signs and updates cleanly.
# Drag the result to /Applications.
#
# Usage:  ./scripts/build-app.sh   (or `make app`)
# Output: dist/CutFinder.app  (and dist/CutFinder.dmg if hdiutil ok)
#
# Optional signing / notarization (auto-detected, never required for a dev build):
#   - Signs with hardened runtime + entitlements if a "Developer ID Application"
#     identity is present in the keychain.
#   - Notarizes the .dmg if signed AND $CUTFINDER_NOTARY_PROFILE names a stored
#     `notarytool` keychain profile (see `xcrun notarytool store-credentials`).

set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VERSION="$(git -C "$ROOT" describe --tags --always 2>/dev/null || echo "0.1.0")"
APP="dist/CutFinder.app"
CONTENTS="$APP/Contents"
RES="$CONTENTS/Resources"
PAYLOAD="$RES/payload"

echo "▶ Building CutFinder.app  (version $VERSION)"
rm -rf "$APP"

# ── 0. Build the native app (Release; no repo-backend dev path baked in). ──
echo "▶ Building native app…"
( cd macos && xcodegen generate >/dev/null \
  && xcodebuild -project CutFinder.xcodeproj -scheme CutFinder -configuration Release \
       -derivedDataPath build build -quiet )
mkdir -p dist
cp -R macos/build/Build/Products/Release/CutFinder.app "$APP"
mkdir -p "$PAYLOAD/backend"

# ── 1. Assemble the runtime payload (backend source + scripts). ────────────
echo "▶ Assembling payload…"
# Backend: source + dependency manifests (no .venv / caches / local DBs).
rsync -a \
  --exclude '.venv' --exclude '__pycache__' --exclude '*.pyc' \
  --exclude '.pytest_cache' --exclude '.mypy_cache' --exclude '.ruff_cache' \
  --exclude 'tests' \
  backend/ "$PAYLOAD/backend/"
# Model-download scripts the Swift Provisioner runs at first launch
# (it looks for them under <runtime>/packaging/).
mkdir -p "$PAYLOAD/packaging"
cp scripts/download_whisper.py scripts/download_demucs.py "$PAYLOAD/packaging/"

# ── 2. Version string (icon + Info.plist come from the Xcode project). ──
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString ${VERSION#v}" "$CONTENTS/Info.plist" || true

# ── 3. Code signing (guarded — Developer ID Application identity). ─────────
# The only Mach-O in the bundle is Contents/MacOS/CutFinder, so signing the
# .app signs everything that needs it — no nested/--deep signing required.
# venv + models live in Application Support (outside the bundle, unsigned).
ENTITLEMENTS="macos/CutFinder/Resources/CutFinder.entitlements"
SIGNED=0
IDENTITY="$(security find-identity -p codesigning -v 2>/dev/null \
  | grep "Developer ID Application" | head -1 | sed -E 's/.*"(.+)".*/\1/' || true)"
if [ -n "$IDENTITY" ]; then
  echo "▶ Signing with hardened runtime: $IDENTITY"
  codesign --force --options runtime --entitlements "$ENTITLEMENTS" \
    --sign "$IDENTITY" "$APP"
  codesign --verify --strict --verbose=2 "$APP" || true
  SIGNED=1
else
  # The payload was added after Xcode's ad-hoc signature — re-seal it.
  echo "  (no \"Developer ID Application\" identity — ad-hoc signing for local use)"
  codesign --force --options runtime --entitlements "$ENTITLEMENTS" --sign - "$APP"
fi

# ── 4. .dmg for distribution. ─────────────────────────────────────────────
echo "▶ Creating .dmg…"
DMG="dist/CutFinder.dmg"
DMG_OK=0
rm -f "$DMG"
STAGE="dist/_dmg"; rm -rf "$STAGE"; mkdir -p "$STAGE"
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
if hdiutil create -volname "CutFinder" -srcfolder "$STAGE" -ov -quiet -format UDZO "$DMG"; then
  DMG_OK=1
  echo "  → $DMG"
else
  echo "  (dmg step skipped)"
fi
rm -rf "$STAGE"

# ── 5. Notarization (guarded — needs a signed app + stored credentials). ──
# Submit the DMG, then staple the ticket onto both the app and the DMG.
if [ "$SIGNED" -eq 1 ] && [ "$DMG_OK" -eq 1 ] && [ -n "${CUTFINDER_NOTARY_PROFILE:-}" ]; then
  echo "▶ Notarizing (profile: $CUTFINDER_NOTARY_PROFILE)…"
  if xcrun notarytool submit "$DMG" --keychain-profile "$CUTFINDER_NOTARY_PROFILE" --wait; then
    xcrun stapler staple "$APP" || echo "  (stapling the .app failed)"
    xcrun stapler staple "$DMG" || echo "  (stapling the .dmg failed)"
  else
    echo "  (notarization submission failed — distribute manually after fixing)"
  fi
else
  echo "  (notarization skipped — needs a signed app + \$CUTFINDER_NOTARY_PROFILE)"
fi

echo ""
echo "✅ Built $APP"
echo "   Drag it to /Applications (or open $DMG)."
echo "   Note: an OpenAI-compatible server (e.g. OMLX, LM Studio, Ollama) must be installed separately (it serves the AI models)."
