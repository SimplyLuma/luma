#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Verify and package the K3 reatoll kernel modules on native Fedora 44
# AArch64. Packaging does not recompile the kernel or modules. The payload is
# the installed-1.23-equivalent K3 baseline with only the validated s5k3m5
# module from 3829a35b3219c33ecbb6de45d76da51fa71e57b0 replaced. The unchanged running Image.gz comes
# from 7858e675021109dc71d185721594d425f5417ec3; its SHA-256 and MD5 are pinned below. The script
# verifies the build tree's .config and Image.gz digests, then verifies the complete
# 806-module manifest and critical module pins before and after rpmbuild.
# This script never accesses a phone, flashes boot, or installs the package.
set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${OUTPUT_DIR:-$repo_root/build/mobile/reatoll/kernel-modules-luma-reatoll}
kernel_tree=
module_tree=
kver=7.2.15-luma1-reatoll+
image_source_head=7858e675021109dc71d185721594d425f5417ec3
module_source_head=3829a35b3219c33ecbb6de45d76da51fa71e57b0
expected_config_sha256=d9965d7836334d86de06ff6f7e1a0558068ce6c04e34da81454791f477063e01
expected_image_sha256=223babc65100d79af3423713a24eb5657651b5a3013c77fc56fadd7c9772c759
expected_image_md5=f905010abd38acb285df265ed59b6411
manifest_sha256=add71adeb2e727e0e8d9ea8675e36136c7c50352311f9caaf2496a5a8ccdeb7b
spec_sha256=d320ff50820bb5bf6219b58533622098a78c925fb16a0ea48f6c3e90d594f0b1
manifest=$repo_root/packaging/rpm/kernel-modules-luma-reatoll-1.24.modules.sha256
spec_file=$repo_root/packaging/rpm/kernel-modules-luma-reatoll.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}
usage() {
  printf 'usage: %s --kernel NATIVE_REBUILD_BUILD_TREE --tree MODULES_INSTALL_DIR\n' "$0"
  printf 'environment: OUTPUT_DIR=/path/to/new/output (default: repo build tree)\n'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --kernel)
      [ "$#" -ge 2 ] || die '--kernel needs a path'
      kernel_tree=$2
      shift 2
      ;;
    --tree)
      [ "$#" -ge 2 ] || die '--tree needs a path'
      module_tree=$2
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      usage >&2
      die "unknown argument: $1"
      ;;
  esac
done
[ -n "$kernel_tree" ] && [ -n "$module_tree" ] || {
  usage >&2
  die '--kernel and --tree are required'
}

[ "$(uname -s)" = Linux ] || die 'kernel module packaging requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'kernel module packaging requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'kernel module packaging requires Fedora 44'
for command in awk cpio diff find mktemp rpm rpm2cpio rpmbuild sha256sum sort tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for input in "$manifest" "$spec_file"; do
  [ -f "$input" ] || die "missing source input: $input"
done
[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"
kernel_tree=$(CDPATH= cd -- "$kernel_tree" && pwd)
module_tree=$(CDPATH= cd -- "$module_tree" && pwd)
install -d -m 0700 "$output_dir"

check_sha256() {
  printf '%s  %s\n' "$1" "$2" | sha256sum --check --status ||
    die "SHA-256 mismatch: $2"
}

# The supplied build tree is the provenance anchor: its .config and Image.gz
# digests are pinned, and the Image.gz is the kernel payload of the v24 boot
# image currently flashed on the phone. This proves the packaged modules come
# from the exact kernel lineage the phone runs; it is not a recompile claim.
[ -f "$kernel_tree/.config" ] || die 'build tree .config is missing'
[ -f "$kernel_tree/arch/arm64/boot/Image.gz" ] || die 'build tree Image.gz is missing'
[ -f "$kernel_tree/vmlinux" ] || die 'build tree vmlinux is missing'
check_sha256 "$expected_config_sha256" "$kernel_tree/.config"
check_sha256 "$expected_image_sha256" "$kernel_tree/arch/arm64/boot/Image.gz"
image_md5=$(md5sum "$kernel_tree/arch/arm64/boot/Image.gz" | awk '{print $1}')
[ "$image_md5" = "$expected_image_md5" ] ||
  die "Image.gz md5 is $image_md5, expected $expected_image_md5"
check_sha256 "$manifest_sha256" "$manifest"
check_sha256 "$spec_sha256" "$spec_file"

if [ -d "$module_tree/usr/lib/modules/$kver" ]; then
  module_dir=$module_tree/usr/lib/modules/$kver
elif [ -d "$module_tree/lib/modules/$kver" ]; then
  module_dir=$module_tree/lib/modules/$kver
elif [ -d "$module_tree/kernel" ] && [ -f "$module_tree/modules.dep" ]; then
  module_dir=$module_tree
else
  die "cannot find the $kver modules_install tree under $module_tree"
fi
[ -f "$module_dir/modules.dep" ] || die 'modules.dep is missing'

# The manifest is a complete allow-list for the supplied native-rebuild
# payload: 806 entries, no missing modules, no extra modules, and every
# compressed module hash must match. The modules were built in the verified
# build tree above; these checks verify the payload, not a fresh compile.
[ "$(wc -l < "$manifest")" -eq 806 ] || die 'module manifest must contain exactly 806 rows'
(
  cd "$module_dir"
  sha256sum --check --strict --quiet "$manifest"
)
(
  cd "$module_dir"
  find kernel -type f -name '*.ko.zst' -print | LC_ALL=C sort
) > "$output_dir/actual-modules.sorted"
awk '{print $2}' "$manifest" | LC_ALL=C sort > "$output_dir/expected-modules.sorted"
diff -u "$output_dir/expected-modules.sorted" "$output_dir/actual-modules.sorted" ||
  die 'module payload differs from the manifest file list'
[ "$(wc -l < "$output_dir/actual-modules.sorted")" -eq 806 ] ||
  die 'module payload must contain exactly 806 compressed modules'

# Allow exactly 806 compressed modules and the 14 known modules_install
# indexes. This rejects every other payload file, including unexpected files
# below kernel/ that a modules-only manifest would not detect.
{
  awk '{print $2}' "$manifest"
  cat <<'PAYLOAD_INDEXES'
modules.alias
modules.alias.bin
modules.builtin
modules.builtin.alias.bin
modules.builtin.bin
modules.builtin.modinfo
modules.dep
modules.dep.bin
modules.devname
modules.order
modules.softdep
modules.symbols
modules.symbols.bin
modules.weakdep
PAYLOAD_INDEXES
} | LC_ALL=C sort > "$output_dir/expected-payload-files.sorted"
(
  cd "$module_dir"
  find . -type f -printf '%P\n' | LC_ALL=C sort
) > "$output_dir/actual-payload-files.sorted"
diff -u "$output_dir/expected-payload-files.sorted" \
  "$output_dir/actual-payload-files.sorted" ||
  die 'module tree has missing or extra payload files'
[ "$(wc -l < "$output_dir/actual-payload-files.sorted")" -eq 820 ] ||
  die 'module tree must contain exactly 820 allowed payload files'

# Critical camera, fingerprint, fastrpc, call-audio and USB-serial pins are
# called out separately so a manifest regeneration cannot silently drop them.
while read -r expected_hash module_path; do
  [ -n "$expected_hash" ] || continue
  actual_line=$(grep -F "  $module_path" "$manifest" || true)
  [ "$actual_line" = "$expected_hash  $module_path" ] ||
    die "critical module pin mismatch: $module_path"
done <<'PINS'
8d7334a2914ee73a56038c83dbbfeab46d474e1a09450a9f9e3fc3c6df88b396 kernel/drivers/media/i2c/s5k3m5.ko.zst
efc8b02aeb6830719a8e68d3b69deab1e25696caffe33b675cd0bde8e05d631d kernel/drivers/misc/fastrpc.ko.zst
a03af4bd0bacd4a1059f11c548f0e6349ccf6622c59d69b2caca87c81f3f2f1f kernel/drivers/misc/goodix_fp_tee.ko.zst
e6c1d3720a5ef7bb7c771351429680b52dde6fd806a8b559775b4bfa44df2eb3 kernel/drivers/usb/gadget/legacy/g_serial.ko.zst
9bb31c38b39103f0cb9b260ec1109e154fc7333b978e4708fd9b6ca3b3699407 kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst
3212d7068ec50a1da66fb8f688ad7a7507d04b18e357f47fa0aeda3fd9e364bd kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst
2fd0141af18c205f5f9563bd9491f1b3e7452b26d182655ec81fdc44f3ec6c25 kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst
PINS
if grep -Fq '  kernel/drivers/media/i2c/s5k3m5sx.ko.zst' "$manifest"; then
  die 'never-deployed s5k3m5sx camera module path is present'
fi

# Assemble only the package payload. modules_install's build/source
# symlinks are host pointers, not package content; every other symlink is
# rejected. No kernel image or boot artifact may enter this RPM.
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
staging=$output_dir/staging
install -d -m 0700 "$staging/usr/lib/modules"
cp -a "$module_dir" "$staging/usr/lib/modules/$kver"
rm -f "$staging/usr/lib/modules/$kver/build" "$staging/usr/lib/modules/$kver/source"
link=$(find "$staging" -type l -print -quit)
[ -z "$link" ] || die "unexpected symlink in package staging: $link"
for forbidden in vmlinuz initramfs.img aboot.img; do
  [ ! -e "$staging/usr/lib/modules/$kver/$forbidden" ] ||
    die "forbidden boot artifact in module tree: $forbidden"
done
tar --sort=name --owner=0 --group=0 --numeric-owner \
  -C "$staging" -cf "$topdir/SOURCES/reatoll-kernel-modules.tar" usr
install -m 0644 "$manifest" "$topdir/SOURCES/"
install -m 0644 "$spec_file" "$topdir/SPECS/"

build_root=$(mktemp -d "${TMPDIR:-/tmp}/kernel-modules-reatoll-build.XXXXXXXX")
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$build_root"
}
trap cleanup EXIT
rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/kernel-modules-luma-reatoll.spec"

rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'kernel-modules-luma-reatoll-7.2.15-1.luma.reatoll1.24.*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'kernel-modules-luma-reatoll-7.2.15-1.luma.reatoll1.24.*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

# Verify the packaged payload, not only the pre-rpmbuild staging tree.
payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
packaged_modules=$payload_dir/usr/lib/modules/$kver
[ -d "$packaged_modules" ] || die 'packaged module directory is missing'
(
  cd "$packaged_modules"
  sha256sum --check --strict --quiet "$manifest"
  test "$(find kernel -type f -name '*.ko.zst' | wc -l)" -eq 806
)
(
  cd "$packaged_modules"
  find . -type f -printf '%P\n' | LC_ALL=C sort
) > "$output_dir/actual-packaged-files.sorted"
diff -u "$output_dir/expected-payload-files.sorted" \
  "$output_dir/actual-packaged-files.sorted" ||
  die 'packaged payload has missing or extra files'
[ "$(wc -l < "$output_dir/actual-packaged-files.sorted")" -eq 820 ] ||
  die 'packaged payload must contain exactly 820 allowed files'
extra=$(find "$payload_dir" -type f | grep -vF "$packaged_modules/" || true)
[ -z "$extra" ] || die "files outside the expected module directory: $extra"
[ -z "$(find "$payload_dir" -type l -print -quit)" ] ||
  die 'unexpected symlink in packaged payload'

{
  printf 'LUMA_REATOLL_KERNEL_MODULES_BUILD_VERSION=8\n'
  printf 'KERNEL_IMAGE_SOURCE_HEAD=%s\n' "$image_source_head"
  printf 'CAMERA_MODULE_SOURCE_HEAD=%s\n' "$module_source_head"
  printf 'NATIVE_REBUILD_CONFIG_SHA256=%s\n' "$expected_config_sha256"
  printf 'NATIVE_REBUILD_IMAGE_SHA256=%s\n' "$expected_image_sha256"
  printf 'NATIVE_REBUILD_IMAGE_MD5=%s\n' "$expected_image_md5"
  printf 'RUNNING_KERNEL_IMAGE_UNCHANGED=true\n'
  printf 'BOOT_PARTITION_FLASHED=false\n'
  printf 'FULL_KERNEL_RECOMPILE=false\n'
  printf 'FULL_KERNEL_RECOMPILE_SCOPE=packaging_only\n'
  printf 'MODULE_BUILD_PERFORMED_BY_PACKAGING=false\n'
  printf 'MODULE_BUILD_VERIFIED_BY_PACKAGING=false\n'
  printf 'MODULE_BUILD_EVIDENCE_SCOPE=external_native_rebuild_tree\n'
  printf 'HARDWARE_GATE_PASSED=false\n'
  printf 'HARDWARE_GATE_SCOPE=final_regression_pending_at_packaging\n'
  printf 'PACKAGING_COMPILE_PATH=none\n'
  printf 'MODULE_MANIFEST_SHA256=%s\n' "$manifest_sha256"
  printf 'CAMERA_MODULE_COMPRESSED_SHA256=8d7334a2914ee73a56038c83dbbfeab46d474e1a09450a9f9e3fc3c6df88b396\n'
  printf 'CAMERA_MODULE_UNCOMPRESSED_SHA256=67aaa0320cbfa70a946a5e9bc8c94eb14996b25a643a5d60c540779c330e4c23\n'
  printf 'MODULE_COUNT=806\n'
  printf 'CRITICAL_MODULE_PINS_VERIFIED=true\n'
  printf 'PAYLOAD_FILE_ALLOWLIST_VERIFIED=true\n'
  printf 'MODULE_PAYLOAD_VERIFIED=true\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'PACKAGED_PAYLOAD_VERIFIED=true\n'
  printf 'SRPM_PUBLICATION_CANDIDATE=false\n'
  printf 'GENERATED_MODULE_ARCHIVE_PUBLICATION_CANDIDATE=false\n'
  printf 'RPM_BYTE_IDENTITY_CLAIM=false\n'
  printf 'CROSS_HOST_BINARY_REPRODUCIBILITY_CLAIM=false\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Verified the K3 build-tree anchors and packaged the reatoll1.24 module payload: %s\n' "$rpm_path"
printf 'Packaging did not recompile the payload, access a phone, flash boot, or install the package.\n'
