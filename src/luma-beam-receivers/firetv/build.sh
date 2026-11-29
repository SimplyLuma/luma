#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Builds the Luma Beam Fire TV / Android TV APK with the Android SDK's own tools
# (aapt2, javac, d8, zipalign, apksigner); no Gradle and no third-party libraries.
#   ANDROID_HOME=~/Library/Android/sdk JAVA_HOME=... ./build.sh [OUT_DIR]
# Signs with a local debug key unless BEAM_KEYSTORE (+ BEAM_KEYSTORE_PASS, BEAM_KEY_ALIAS)
# names the release key.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$(mkdir -p "${1:-$here/build}" && cd "${1:-$here/build}" && pwd)
sdk=${ANDROID_HOME:-${ANDROID_SDK_ROOT:-$HOME/Library/Android/sdk}}
build_tools=${BUILD_TOOLS:-$(ls -d "$sdk"/build-tools/* | sort -V | tail -1)}
platform=${ANDROID_PLATFORM:-$sdk/platforms/android-35}
[ -n "${JAVA_HOME:-}" ] && export PATH="$JAVA_HOME/bin:$PATH"  # d8 and apksigner run java
javac=${JAVA_HOME:+$JAVA_HOME/bin/}javac
keytool=${JAVA_HOME:+$JAVA_HOME/bin/}keytool
for tool in "$build_tools/aapt2" "$build_tools/d8" "$build_tools/zipalign" "$build_tools/apksigner" "$platform/android.jar"; do
  [ -e "$tool" ] || { echo "missing: $tool" >&2; exit 1; }
done
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# The receiver page's modules are served by the sender; the app bundles only its start page.
"$build_tools/aapt2" compile --dir "$here/res" -o "$work/res.zip"
"$build_tools/aapt2" link -o "$work/base.apk" -I "$platform/android.jar" --manifest "$here/AndroidManifest.xml" \
  -A "$here/assets" --java "$work/gen" "$work/res.zip"
mkdir -p "$work/classes"
"$javac" -source 11 -target 11 -Xlint:-options -encoding UTF-8 -d "$work/classes" -classpath "$platform/android.jar" \
  $(find "$here/src" "$work/gen" -name '*.java')
"$build_tools/d8" --min-api 25 --lib "$platform/android.jar" --output "$work" $(find "$work/classes" -name '*.class')
(cd "$work" && cp base.apk unsigned.apk && zip -q unsigned.apk classes.dex)
"$build_tools/zipalign" -f -p 4 "$work/unsigned.apk" "$work/aligned.apk"

keystore=${BEAM_KEYSTORE:-$out/debug.keystore}
if [ -z "${BEAM_KEYSTORE:-}" ] && [ ! -f "$keystore" ]; then
  "$keytool" -genkeypair -keystore "$keystore" -storepass android -keypass android -alias debug \
    -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Luma Beam debug" >/dev/null 2>&1
fi
"$build_tools/apksigner" sign --ks "$keystore" --ks-pass "pass:${BEAM_KEYSTORE_PASS:-android}" \
  --ks-key-alias "${BEAM_KEY_ALIAS:-debug}" --out "$out/luma-beam-tv.apk" "$work/aligned.apk"
"$build_tools/apksigner" verify "$out/luma-beam-tv.apk"
echo "$out/luma-beam-tv.apk"
