#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Emulator test of the TV app against a real sender on the same host:
#   SENDER_URL=http://192.168.1.172:47800/ CODE=482913 ./test-emulator.sh APK OUT_DIR
# Boots a headless TV AVD (KVM), installs the APK, launches it the way Fire TV's DIAL
# server does (extra com.amazon.extra.DIAL_PARAM), waits, screenshots, then launches
# with an off-LAN URL to check it is refused.
set -euo pipefail
apk=$1; out=$2
sdk=${ANDROID_HOME:-/srv/dev-storage/android-sdk}
export JAVA_HOME=${JAVA_HOME:-$sdk/jdk} ANDROID_AVD_HOME=${ANDROID_AVD_HOME:-$out/avd}
# A console port outside adb's scan range (5554-5585) and a private adb server, so other
# sessions' adb servers on this host never see (or pick) this emulator.
port=${EMULATOR_PORT:-5700}
serial=127.0.0.1:$((port + 1))
export ANDROID_ADB_SERVER_PORT=${ADB_SERVER_PORT:-5040}  # the emulator registers with this server only
adb() { "$sdk/platform-tools/adb" -P "$ANDROID_ADB_SERVER_PORT" "$@"; }
mkdir -p "$out" "$ANDROID_AVD_HOME"
avd=beam-tv-test
if [ ! -d "$ANDROID_AVD_HOME/$avd.avd" ]; then
  echo no | "$sdk/cmdline-tools/latest/bin/avdmanager" create avd -n "$avd" -d tv_1080p \
    -k "system-images;android-36;google_apis;x86_64" >/dev/null
fi
nice "$sdk/emulator/emulator" -avd "$avd" -port $port -no-window -no-audio -no-snapshot -no-boot-anim \
  -gpu "${EMULATOR_GPU:-swiftshader_indirect}" -memory 4096 -cores 4 >"$out/emulator.log" 2>&1 &
emu=$!
trap 'kill $emu 2>/dev/null || true; adb kill-server >/dev/null 2>&1 || true' EXIT
booted=
for _ in $(seq 150); do
  kill -0 $emu 2>/dev/null || { tail -5 "$out/emulator.log"; echo "emulator exited" >&2; exit 1; }
  adb connect "$serial" >/dev/null 2>&1 || true
  [ "$(adb -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" = 1 ] && { booted=1; break; }
  sleep 2
done
[ -n "$booted" ] || { echo "emulator did not boot" >&2; exit 1; }
for _ in $(seq 30); do adb -s "$serial" shell pm path android >/dev/null 2>&1 && break; sleep 2; done
adb -s "$serial" install -r "$apk"
adb -s "$serial" shell am start -W -n org.projectluma.beam.tv/.BeamActivity \
  --es com.amazon.extra.DIAL_PARAM "'u=${SENDER_URL}&c=${CODE}'"
sleep "${WATCH_SECONDS:-25}"
adb -s "$serial" exec-out screencap -p >"$out/playing.png"
adb -s "$serial" shell am start -W -n org.projectluma.beam.tv/.BeamActivity \
  --es url "https://example.com/" --es code 123456
sleep 5
adb -s "$serial" exec-out screencap -p >"$out/refused.png"
adb -s "$serial" logcat -d >"$out/logcat.txt" || true
echo "screenshots in $out"
