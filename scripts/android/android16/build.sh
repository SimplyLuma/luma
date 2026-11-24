#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Inside the builder container: build the arm64 RCS instance system and vendor
# images. Run through luma-heavy on the host (run-build.sh).
set -euo pipefail
cd /src
bash /luma/scripts/android/android16/integrate.sh
export USE_CCACHE=1 CCACHE_DIR=/ccache CCACHE_EXEC=/usr/bin/ccache
ccache -M 80G >/dev/null
# Play services and Google Messages are fetched on the device (ADR-056 section 7), never bundled.
export ANDROID_USE_GAPPS=false
set +u
source build/envsetup.sh
lunch "${LUMA_LUNCH:-lineage_waydroid_arm64_only-bp4a-userdebug}"
set -u
fp=$(get_build_var BUILD_FINGERPRINT)
echo "PRODUCT=$(get_build_var TARGET_PRODUCT) ARCH=$(get_build_var TARGET_ARCH) RELEASE=$(get_build_var TARGET_RELEASE)"
echo "FINGERPRINT=$fp"
case "$fp" in google/*) echo "borrowed fingerprint"; exit 1;; esac
if [ "${1:-}" = preflight ]; then echo PREFLIGHT-OK; exit 0; fi
m -j"${JOBS:-12}" systemimage vendorimage
out=$ANDROID_PRODUCT_OUT
# get_build_var does not report BUILD_FINGERPRINT; check what the image really carries.
if grep -h 'build.fingerprint=' "$out"/system/build.prop "$out"/vendor/build.prop | grep -q '=google/'; then
  echo "borrowed fingerprint in build.prop"; exit 1
fi
grep -h 'build.fingerprint=' "$out"/system/build.prop "$out"/vendor/build.prop
mkdir -p /out
for i in system vendor; do
  if file "$out/$i.img" | grep -q 'Android sparse'; then simg2img "$out/$i.img" "/out/$i.img"; else cp "$out/$i.img" /out/; fi
done
(cd /out && sha256sum system.img vendor.img > SHA256SUMS)
printf 'BASE=LineageOS 23.2 9776e518 + Waydroid-ATV dd850b3d (pinned, proprietary projects excluded)\nLUNCH=%s\nKEYMINT=android.hardware.security.keymint-service.luma\n' "${LUMA_LUNCH:-lineage_waydroid_arm64_only-bp4a-userdebug}" > /out/BUILD-INFO
echo BUILD-OK
