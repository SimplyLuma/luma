#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Inside the builder container: build the arm64 RCS instance system and vendor
# images. Run through luma-heavy on the host (run-build.sh).
set -euo pipefail
cd /src
bash /luma/scripts/android/android16/integrate.sh
export USE_CCACHE=1 CCACHE_DIR=/ccache CCACHE_EXEC=/usr/bin/ccache
ccache -M "${CCACHE_MAX:-80G}" >/dev/null
# Play services and Google Messages are fetched on the device (ADR-056 section 7), never bundled.
export ANDROID_USE_GAPPS=false
# Release keys: Lineage's common.mk includes vendor/lineage-priv/keys/keys.mk. run-build.sh mounts the
# Luma keys read-only at vendor/lineage-priv/luma-keys-ro; this links them into luma-keys, where the
# build looks for platform, shared, media and the rest beside releasekey. sepolicy's keys.conf maps
# @RELEASE to testkey in that directory, which for a release-signed build is releasekey. No keys
# mounted: test-keys, and the user variant is refused below.
rm -rf vendor/lineage-priv/keys vendor/lineage-priv/luma-keys
if [ -f vendor/lineage-priv/luma-keys-ro/releasekey.pk8 ]; then
  mkdir -p vendor/lineage-priv/keys vendor/lineage-priv/luma-keys
  for f in vendor/lineage-priv/luma-keys-ro/*; do ln -s "../luma-keys-ro/${f##*/}" vendor/lineage-priv/luma-keys/; done
  ln -sf releasekey.pk8 vendor/lineage-priv/luma-keys/testkey.pk8
  ln -sf releasekey.x509.pem vendor/lineage-priv/luma-keys/testkey.x509.pem
  printf 'PRODUCT_DEFAULT_DEV_CERTIFICATE := vendor/lineage-priv/luma-keys/releasekey\nPRODUCT_EXTRA_RECOVERY_KEYS :=\n' > vendor/lineage-priv/keys/keys.mk
fi
set +u
source build/envsetup.sh
lunch "${LUMA_LUNCH:-lineage_waydroid_arm64_only-bp4a-user}"
set -u
fp=$(get_build_var BUILD_FINGERPRINT)
echo "PRODUCT=$(get_build_var TARGET_PRODUCT) ARCH=$(get_build_var TARGET_ARCH) RELEASE=$(get_build_var TARGET_RELEASE)"
echo "FINGERPRINT=$fp"
case "$fp" in google/*) echo "borrowed fingerprint"; exit 1;; esac
variant=$(get_build_var TARGET_BUILD_VARIANT)
cert=$(get_build_var DEFAULT_SYSTEM_DEV_CERTIFICATE)
echo "VARIANT=$variant CERT=$cert"
if [ "$variant" = user ] && [ "$cert" != vendor/lineage-priv/luma-keys/releasekey ]; then echo "user build without release keys"; exit 1; fi
if [ "${1:-}" = preflight ]; then echo PREFLIGHT-OK; exit 0; fi
# Mesa's meson cross build wraps `ld.lld` from PATH; its compile step puts only /usr/bin, /bin and /sbin
# ahead of the build's PATH guard, which refuses ld.lld. Link the tree's
# own lld, which matches the compiler; distro lld is older and lacks zstd debug sections.
# LLVM_PREBUILTS_VERSION is a Soong makevar, not visible to get_build_var before the build.
clangver=${LLVM_PREBUILTS_VERSION:-$(sed -n 's/^\s*ClangDefaultVersion\s*=\s*"\(clang-[^"]*\)"/\1/p' build/soong/cc/config/global.go)}
lld="$PWD/prebuilts/clang/host/linux-x86/$clangver/bin/ld.lld"
[ -x "$lld" ] || { echo "no prebuilt ld.lld at $lld"; exit 1; }
ln -sf "$lld" /usr/bin/ld.lld
bash /luma/scripts/android/android16/mesa-host-tools.sh "$PWD/external/mesa3d" /out/mesa-host-tools
# acls <dir> strip|strip-dir|check: remove or count POSIX ACL xattrs (strip-dir: that folder only).
acls() { python3 - "$1" "$2" <<'PY'
import os, sys
root, mode = sys.argv[1], sys.argv[2]
n = 0
walk = [(root, [], [])] if mode == "strip-dir" else os.walk(root)
for d, dirs, files in walk:
    for p in [d] + [os.path.join(d, f) for f in files]:
        for a in ("system.posix_acl_access", "system.posix_acl_default"):
            try:
                if mode.startswith("strip"): os.removexattr(p, a, follow_symlinks=False)
                else: os.getxattr(p, a, follow_symlinks=False)
                n += 1
            except OSError: pass
print(f"posix ACLs {mode}: {n} under {root}")
sys.exit(1 if mode == "check" and n else 0)
PY
}
# The project folder carries default ACLs (other::---). Anything created under out/ inherits them, and
# mkfs.erofs packs them: build_image.py stages the system image in a mkdtemp folder under out/soong/.temp.
# Inside Android the ACL wins over fs_config modes, so non-root services cannot exec. Drop the default
# ACLs where build outputs and temp folders are created, and check the finished image itself.
mkdir -p out/target/product out/soong/.temp
acls out strip-dir
acls out/soong strip-dir
acls out/soong/.temp strip
acls out/target/product strip
umask 022
m -j"${JOBS:-12}" systemimage vendorimage
acls "$ANDROID_PRODUCT_OUT" check || { echo "staged files still carry POSIX ACLs"; exit 1; }
out=$ANDROID_PRODUCT_OUT
# get_build_var does not report BUILD_FINGERPRINT; check what the image really carries.
if grep -h 'build.fingerprint=' "$out"/system/build.prop "$out"/vendor/build.prop | grep -q '=google/'; then
  echo "borrowed fingerprint in build.prop"; exit 1
fi
grep -h 'build.fingerprint=' "$out"/system/build.prop "$out"/vendor/build.prop
if [ "$variant" = user ]; then
  grep -Eq '^ro(\.system)?\.build\.tags=release-keys$' "$out"/system/build.prop || { echo "user build not tagged release-keys"; exit 1; }
fi
mkdir -p /out
for i in system vendor; do
  if [ "$(head -c4 "$out/$i.img" | od -An -tx4 | tr -d ' ')" = ed26ff3a ]; then simg2img "$out/$i.img" "/out/$i.img"; else cp "$out/$i.img" /out/; fi
done
x=out/acl-check
rm -rf "$x"
fsck.erofs --extract="$x" --xattrs /out/system.img >/dev/null
acls "$x" check || { rm -rf "$x"; echo "system.img carries POSIX ACLs"; exit 1; }
rm -rf "$x"
(cd /out && sha256sum system.img vendor.img > SHA256SUMS)
printf 'BASE=LineageOS 23.2 9776e518 + Waydroid-ATV dd850b3d (pinned, proprietary projects excluded)\nLUNCH=%s\nKEYMINT=android.hardware.security.keymint-service.luma\nSIGNED=%s\n' "${LUMA_LUNCH:-lineage_waydroid_arm64_only-bp4a-user}" "$cert" > /out/BUILD-INFO
echo BUILD-OK
