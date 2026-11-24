#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Inside the builder container, after sync.sh: add Luma's pieces for the RCS
# instance image to /src. Idempotent.
set -euo pipefail
cd /src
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
echo INTEGRATE-OK
