#!/usr/bin/env bash
# Build + sign the VIDEOFORGE android app without gradle (arm64 toolchain).
set -euo pipefail

SDK="${ANDROID_HOME:-$HOME/android-sdk}"
BT="$SDK/build-tools/34.0.0"
PLATFORM="$SDK/platforms/android-34/android.jar"
TOOLS="$HOME/android-tools/prefix"
AAPT="$TOOLS/usr/lib/android-sdk/build-tools/debian/aapt"
ZIPALIGN="$TOOLS/usr/lib/android-sdk/build-tools/debian/zipalign"
ROOT="$(cd "$(dirname "$0")" && pwd)"
BUILD="$ROOT/build"
DIST="$ROOT/dist"
OUTDIR="${VF_OUT_DIR:-$DIST}"
KS="$ROOT/keystore.jks"
KS_PASS="videoforge"

export LD_LIBRARY_PATH="$TOOLS/usr/lib/aarch64-linux-gnu/android:$TOOLS/usr/lib/aarch64-linux-gnu:$TOOLS/usr/lib"

rm -rf "$BUILD"
mkdir -p "$BUILD/gen" "$BUILD/classes" "$BUILD/dex" "$DIST" "$OUTDIR"

# 1. compile + link resources, package the manifest (aapt v1)
"$AAPT" package -f -m \
  -J "$BUILD/gen" \
  -M "$ROOT/AndroidManifest.xml" \
  -S "$ROOT/res" \
  -I "$PLATFORM" \
  -F "$BUILD/app-unsigned.apk"

# 2. compile java (optional build-time URL override for tunnel builds)
mkdir -p "$BUILD/src/com/kakudev/videoforge"
python3 - "$ROOT/src/com/kakudev/videoforge/MainActivity.java" \
          "$BUILD/src/com/kakudev/videoforge/MainActivity.java" \
          "${VF_DEFAULT_URL:-}" "${VF_FALLBACK_URL:-}" <<'EOF'
import re, sys
src, dst, default, fallback = sys.argv[1:5]
text = open(src).read()
for name, value in (("DEFAULT_URL", default), ("FALLBACK_URL", fallback)):
    if value:
        text = re.sub(
            r'private static final String %s = "[^"]*";' % name,
            lambda m: 'private static final String %s = "%s";' % (name, value),
            text,
        )
open(dst, "w").write(text)
EOF
javac -source 17 -target 17 -Xlint:-options \
  -classpath "$PLATFORM" \
  -d "$BUILD/classes" \
  "$BUILD/gen/com/kakudev/videoforge/R.java" \
  "$BUILD/src/com/kakudev/videoforge/MainActivity.java"

# 3. dex (d8 is a pure java tool)
java -cp "$BT/lib/d8.jar" com.android.tools.r8.D8 \
  --lib "$PLATFORM" --min-api 24 --output "$BUILD/dex" \
  $(find "$BUILD/classes" -name '*.class')

# 4. package dex into the apk
python3 - "$BUILD/app-unsigned.apk" "$BUILD/dex/classes.dex" <<'EOF'
import sys, zipfile
apk, dex = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, "a", zipfile.ZIP_DEFLATED) as z:
    z.write(dex, "classes.dex")
EOF

# 5. align
"$ZIPALIGN" -f 4 "$BUILD/app-unsigned.apk" "$BUILD/app-aligned.apk"

# 6. keystore (once)
if [ ! -f "$KS" ]; then
  keytool -genkeypair -keystore "$KS" -alias videoforge \
    -keyalg RSA -keysize 2048 -validity 10000 \
    -storepass "$KS_PASS" -keypass "$KS_PASS" \
    -dname "CN=Kaku Dev, O=VIDEOFORGE, C=US" >/dev/null 2>&1
fi

# 7. sign
APK="$OUTDIR/VIDEOFORGE-1.0.apk"
java -jar "$BT/lib/apksigner.jar" sign \
  --ks "$KS" --ks-key-alias videoforge \
  --ks-pass "pass:$KS_PASS" --key-pass "pass:$KS_PASS" \
  --out "$APK" \
  "$BUILD/app-aligned.apk"

# 8. verify
java -jar "$BT/lib/apksigner.jar" verify --print-certs "$APK" | head -3
"$AAPT" dump badging "$APK" | grep -E "^(package|application-label|launchable-activity|sdkVersion|targetSdkVersion)"
ls -la "$APK"
