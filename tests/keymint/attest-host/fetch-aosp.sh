#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# AOSP system/keymint (kmr-wire, Apache-2.0) at the pinned commit, beside this crate.
set -eu
rev=fda4e68d32f8dfc103e0283b4bfc41503ecfb19f
[ -d aosp-keymint ] || git clone -q https://android.googlesource.com/platform/system/keymint aosp-keymint
git -C aosp-keymint fetch -q --depth 1 origin "$rev" 2>/dev/null || true
git -C aosp-keymint checkout -q "$rev"
