#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Inside the builder container, after sync.sh: add Luma's pieces for the RCS
# instance image to /src. Idempotent.
set -euo pipefail
cd /src
# Waydroid-ATV's Android 16 patch set (vendor/extra/waydroid-patches/base-patches-36), as its
# `apply-waydroid-patches` does: bionic, build/soong (Android.mk denylist, VNDK ABI), libhardware,
# linkerconfig and others. The applier skips patches that are already in a project's history.
TERM=${TERM:-dumb} bash vendor/extra/waydroid-patches/apply-patches.sh 2>&1 | grep -E "Applying|Already applied|Conflicts|ALERT|INFO" || true
# base-patches-36/build/soong/0002 drops "external/" from the Android.mk denylist (ffmpeg and friends).
if grep -qx '	"external/",' build/soong/ui/build/androidmk_denylist.go; then echo "waydroid patches not applied"; exit 1; fi
# Hardware KeyMint through luma-keymint-broker in place of software KeyMint.
rm -rf vendor/luma/keymint && mkdir -p vendor/luma
cp -a /luma/src/luma-android-keymint-hal vendor/luma/keymint
mk=device/waydroid/waydroid/device.mk
grep -q 'keymint-service.luma' "$mk" || python3 - "$mk" <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
old = "    android.hardware.security.keymint-service\n"
assert s.count(old) == 1, "device.mk KeyMint block changed upstream"
s = s.replace(old, "    android.hardware.security.keymint-service.luma\n")
s += "\n# Luma: vendor sepolicy for the hardware KeyMint HAL\nBOARD_VENDOR_SEPOLICY_DIRS += vendor/luma/keymint/sepolicy\n"
p.write_text(s)
PY
# The external camera provider HIDL service is 32-bit only (compile_multilib: "32"), so it can't
# exist on an arm64-only product. The RCS instance has no camera use.
sed -i '/^    android.hardware.camera.provider@2.7-external-service \\$/d' "$mk"
! grep -q 'camera.provider@2.7-external-service \\$' "$mk"
# No borrowed identity: the upstream device.mk sets BUILD_FINGERPRINT to Google devices'
# fingerprints ("Fingerprint spoof for GApps"). The image keeps its own build fingerprint.
python3 - "$mk" <<'PY'
import re, sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
s2 = re.sub(r'(?m)^BUILD_FINGERPRINT := google/.*$', '# Luma: no borrowed fingerprint (upstream sets a Google device fingerprint here)', s)
p.write_text(s2)
PY
! grep -q '^BUILD_FINGERPRINT := google/' "$mk"
# ffmpeg adds neon/mpegvideo.c only when the 32-bit ARM combo sets ARCH_ARM_HAVE_NEON, which an
# arm64-only product never has, while the aarch64 config still calls ff_mpv_common_init_neon.
python3 - external/ffmpeg/libavcodec/Android.mk <<'PY'
import sys, pathlib
p = pathlib.Path(sys.argv[1]); s = p.read_text()
old, new = "ifneq ($(ARCH_ARM_HAVE_NEON),)\n", "ifneq ($(ARCH_ARM_HAVE_NEON)$(filter arm64,$(TARGET_ARCH)),)\n"
if new not in s:
    assert s.count(old) == 2, "ffmpeg libavcodec/Android.mk NEON blocks changed upstream"
    p.write_text(s.replace(old, new))
PY
# KeyMint's SetHalInfo needs ro.vendor.build.security_patch in YYYY-MM-DD form; the board leaves it
# empty. The vendor image is built from this tree, so it carries the platform patch level.
bc=device/waydroid/waydroid/BoardConfig.mk
grep -q '^VENDOR_SECURITY_PATCH :=' "$bc" || printf '\n# Luma: vendor is built from this tree\nVENDOR_SECURITY_PATCH := $(PLATFORM_SECURITY_PATCH)\n' >> "$bc"
echo INTEGRATE-OK
