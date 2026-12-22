#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Resolve the published reatoll kernel config fragments, then verify and
# package a supplied reatoll 1.20 modules_install tree on native Fedora 44
# AArch64. This is not a kernel or module recompile and does not prove that
# the generated config matches the deployed kernel. The compile commands for
# a future fresh build live in SimplyLuma/linux PR #12 at
# luma/reatoll/7.2.15-luma1/BUILD.md. This script never accesses a phone and
# never installs the resulting package.
set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${OUTPUT_DIR:-$repo_root/build/mobile/reatoll/kernel-modules-luma-reatoll}
kernel_src=
module_tree=
kver=7.2.15-luma1-reatoll+
kernel_head=925382a3f081ebb04c33f85c766df577346c8b6f
luma_fragment_sha256=7ff75a86483cf2aa094b5c7757209fce7ba98da5771428b5c48379d914451a64
sm7125_fragment_sha256=f2f770baa341ea18297d54f8167a2acce1dc2d8e56e794d1822282b25721ac4c
release_fragment_sha256=b06b682217d78f2b3a05a7842d352306616af29d2c3f0330becea5ef8d70a9ba
manifest_sha256=e44f561a569ad7cfd6eb0a26824f0af340bff268a8e51c0a59d2e58dcb83b38f
manifest=$repo_root/packaging/rpm/kernel-modules-luma-reatoll-1.20.modules.sha256
spec_file=$repo_root/packaging/rpm/kernel-modules-luma-reatoll.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}
usage() {
  printf 'usage: %s --kernel LINUX_SRC --tree MODULES_INSTALL_DIR\n' "$0"
  printf 'environment: OUTPUT_DIR=/path/to/new/output (default: repo build tree)\n'
}

while [ "$#" -gt 0 ]; do
  case "$1" in
    --kernel)
      [ "$#" -ge 2 ] || die '--kernel needs a path'
      kernel_src=$2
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
[ -n "$kernel_src" ] && [ -n "$module_tree" ] || {
  usage >&2
  die '--kernel and --tree are required'
}

[ "$(uname -s)" = Linux ] || die 'kernel module packaging requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'kernel module packaging requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'kernel module packaging requires Fedora 44'
for command in awk cpio diff find git make rpm rpm2cpio rpmbuild sha256sum sort tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for input in "$manifest" "$spec_file"; do
  [ -f "$input" ] || die "missing source input: $input"
done
[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"
kernel_src=$(CDPATH= cd -- "$kernel_src" && pwd)
module_tree=$(CDPATH= cd -- "$module_tree" && pwd)
install -d -m 0700 "$output_dir"

check_sha256() {
  printf '%s  %s\n' "$1" "$2" | sha256sum --check --status ||
    die "SHA-256 mismatch: $2"
}

# Source identity and cleanliness are mandatory. Use a fresh worktree:
# Kbuild O= refuses a source tree containing an in-tree config or generated
# compile products, and tracked edits or unignored files are always rejected.
actual_head=$(git -C "$kernel_src" rev-parse HEAD)
[ "$actual_head" = "$kernel_head" ] ||
  die "linux head is $actual_head, expected $kernel_head"
status=$(git -C "$kernel_src" status --porcelain=v1 --untracked-files=all)
if [ -n "$status" ]; then
  printf '%s\n' "$status" >&2
  die 'linux source tree is not clean'
fi
[ ! -e "$kernel_src/.config" ] ||
  die 'in-tree .config is forbidden; use a clean worktree and O= output'
for removed in   arch/arm64/configs/reatoll_defconfig   luma/reatoll/7.2.15-luma1/config-7.2.15-luma1
do
  [ ! -e "$kernel_src/$removed" ] ||
    die "removed full per-device config is still present: $removed"
done

luma_fragment=$kernel_src/luma/config/luma.fragment
sm7125_fragment=$kernel_src/luma/config/sm7125.fragment
release_fragment=$kernel_src/luma/config/release.fragment
check_sha256 "$luma_fragment_sha256" "$luma_fragment"
check_sha256 "$sm7125_fragment_sha256" "$sm7125_fragment"
check_sha256 "$release_fragment_sha256" "$release_fragment"
check_sha256 "$manifest_sha256" "$manifest"

# Resolve a new config entirely in the output directory. Success means the
# published fragments resolve at the pinned head; it does not mean the result
# equals the config captured from the deployed 1.20 kernel.
kernel_output=$output_dir/kernel-config
install -d -m 0700 "$kernel_output"
make -C "$kernel_src" O="$kernel_output" ARCH=arm64 LLVM=1 defconfig
(
  cd "$kernel_output"
  "$kernel_src/scripts/kconfig/merge_config.sh" -m -O "$kernel_output" \
    "$kernel_output/.config" \
    "$luma_fragment" "$sm7125_fragment" "$release_fragment"
)
make -C "$kernel_src" O="$kernel_output" ARCH=arm64 LLVM=1 olddefconfig
[ -s "$kernel_output/.config" ] || die 'fragment config resolution produced no .config'
status=$(git -C "$kernel_src" status --porcelain=v1 --untracked-files=all)
[ -z "$status" ] || die 'linux source tree changed during config resolution'
generated_config_sha256=$(sha256sum "$kernel_output/.config" | awk '{print $1}')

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

# The manifest is a complete allow-list for the supplied deployed 1.20
# payload: 806 entries, no missing modules, no extra modules, and every
# compressed module hash must match. These checks are not a fresh build.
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

# Critical fingerprint, fastrpc and call-audio pins are called out separately
# so a manifest regeneration cannot silently drop them.
while read -r expected_hash module_path; do
  [ -n "$expected_hash" ] || continue
  actual_line=$(grep -F "  $module_path" "$manifest" || true)
  [ "$actual_line" = "$expected_hash  $module_path" ] ||
    die "critical module pin mismatch: $module_path"
done <<'PINS'
82f9f3db52a0e30b67f30dd38af3787e0d760218a761e4ba46a595e21a4be6cc kernel/drivers/misc/fastrpc.ko.zst
dc6ebef01dcc0ab54eec7ff70539e3d407908bbcffec522b88398683a9bbfd63 kernel/drivers/misc/goodix_fp_tee.ko.zst
03917bd2e1a2e88fac26b6254a1fc1fe68c8a15df3c95b441b64597f3405817d kernel/sound/soc/codecs/snd-soc-tfa9874.ko.zst
afeeab6666d0e5e75f4615a530e0944b48ad106642326077bb4fc357b6d27f11 kernel/sound/soc/qcom/qdsp6/q6asm.ko.zst
d39f4536da29cb47d7e47c0b3b911d5445cb792c16fef6a9c72ca66739cb9411 kernel/sound/soc/qcom/qdsp6/q6voice-common.ko.zst
PINS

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

fixed_build_root=$repo_root/.kernel-modules-luma-reatoll-build-fixed
[ ! -e "$fixed_build_root" ] || die "fixed build path is already in use: $fixed_build_root"
install -d -m 0700 "$fixed_build_root/BUILD" "$fixed_build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$fixed_build_root"
}
trap cleanup EXIT
rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $fixed_build_root/BUILD" \
  --define "_buildrootdir $fixed_build_root/BUILDROOT" \
  "$topdir/SPECS/kernel-modules-luma-reatoll.spec"

rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'kernel-modules-luma-reatoll-7.2.15-1.luma.reatoll1.20.*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'kernel-modules-luma-reatoll-7.2.15-1.luma.reatoll1.20.*.src.rpm' -print -quit)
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

{
  printf 'LUMA_REATOLL_KERNEL_MODULES_BUILD_VERSION=2\n'
  printf 'KERNEL_SOURCE_HEAD=%s\n' "$kernel_head"
  printf 'KERNEL_SOURCE_CLEAN=true\n'
  printf 'LUMA_FRAGMENT_SHA256=%s\n' "$luma_fragment_sha256"
  printf 'SM7125_FRAGMENT_SHA256=%s\n' "$sm7125_fragment_sha256"
  printf 'RELEASE_FRAGMENT_SHA256=%s\n' "$release_fragment_sha256"
  printf 'GENERATED_CONFIG_SHA256=%s\n' "$generated_config_sha256"
  printf 'FRAGMENT_CONFIG_RESOLUTION_PASS=true\n'
  printf 'DEPLOYED_CONFIG_REPRODUCED=false\n'
  printf 'FULL_KERNEL_RECOMPILE=false\n'
  printf 'HARDWARE_GATE_PASSED=false\n'
  printf 'REQUIRED_COMPILE_PATH=/ksrc\n'
  printf 'MODULE_MANIFEST_SHA256=%s\n' "$manifest_sha256"
  printf 'MODULE_COUNT=806\n'
  printf 'CRITICAL_MODULE_PINS_VERIFIED=true\n'
  printf 'DEPLOYED_MODULE_PAYLOAD_VERIFIED=true\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'PACKAGED_PAYLOAD_VERIFIED=true\n'
  printf 'RPM_BYTE_IDENTITY_CLAIM=false\n'
  printf 'CROSS_HOST_BINARY_REPRODUCIBILITY_CLAIM=false\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Resolved published fragments and verified the supplied reatoll 1.20 module payload: %s\n' "$rpm_path"
printf 'No kernel recompile or deployed-config equivalence is claimed. No phone was accessed; package installation remains unauthorized.\n'
