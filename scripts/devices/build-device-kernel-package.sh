#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# device.toml [kernel] build for a device on the Luma base that boots an ABL
# header-2 image: the kernel (scripts/kernel/build-device-kernel.sh), its boot
# image (scripts/devices/build-abl-boot-image.py) and the [kernel] package
# carrying the modules and that boot image with its luma-device-boot
# declaration (scripts/devices/device-boot-manifest.py), built from
# packaging/rpm/<package>.spec. The package and the boot image always come
# from the same kernel build.
#
# usage: build-device-kernel-package.sh --device VENDOR/CODENAME --base-ramdisk FILE
#            [--source DIR | --kernel-build DIR] --output DIR
#
# --base-ramdisk is the phone initramfs base pinned by device.toml [initramfs]
# ramdisk_sha256; --source is an unpacked tree of the [kernel] tag (default:
# fetched); --kernel-build packages an existing build-device-kernel.sh output
# instead of building (its manifest.env must name this device and release).
# MKBOOTIMG, UNPACK_BOOTIMG and AVBTOOL name AOSP's tools. DIR receives kernel/
# (the kernel build, unless --kernel-build), boot.img, boot.env, the RPMs and
# SHA256SUMS.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
fail() { printf 'build-device-kernel-package: %s\n' "$*" >&2; exit 1; }
usage() { sed -n 's/^# usage: /usage: /;/^usage: /,/^#$/{s/^#   *//;p}' "$0" >&2; exit 2; }

device="" base="" source_args=() output="" kernel_build=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --device) device=${2:?}; shift 2 ;;
    --base-ramdisk) base=$(realpath -e "${2:?}"); shift 2 ;;
    --source) source_args=(--source "$(realpath -e "${2:?}")"); shift 2 ;;
    --kernel-build) kernel_build=$(realpath -e "${2:?}"); shift 2 ;;
    --output) output=${2:?}; shift 2 ;;
    *) usage ;;
  esac
done
[ -n "$device" ] && [ -n "$base" ] && [ -n "$output" ] || usage
ddir="$repo_root/devices/$device"
eval "$(python3 - "$ddir/device.toml" <<'PY'
import shlex, sys, tomllib
d = tomllib.load(open(sys.argv[1], "rb"))
print(f"package={shlex.quote(d['kernel']['package'])} release={shlex.quote(d['kernel']['release'])}")
print(f"slug={shlex.quote(d['vendor'] + '-' + d['codename'])}")
PY
)" || fail "cannot read $ddir/device.toml"
spec="$repo_root/packaging/rpm/$package.spec"
[ -f "$spec" ] || fail "no $spec"
grep -q "^%global kver $release\$" "$spec" || fail "$spec's kver is not device.toml's kernel release $release"
mkdir -p "$output"
out=$(realpath -e "$output")

if [ -n "$kernel_build" ]; then
  grep -qx "RELEASE=$release" "$kernel_build/manifest.env" || fail "$kernel_build is not a $release kernel build"
  grep -qx "DEVICE=$device" "$kernel_build/manifest.env" || fail "$kernel_build is not a $device kernel build"
  kdir=$kernel_build
else
  bash "$repo_root/scripts/kernel/build-device-kernel.sh" --device "$device" "${source_args[@]}" "$out/kernel"
  kdir=$out/kernel
fi
python3 "$repo_root/scripts/devices/build-abl-boot-image.py" --device "$device" \
  --kernel "$kdir/Image.gz" --dtb "$kdir/dtb" --base-ramdisk "$base" \
  --output "$out/boot.img" --record "$out/boot.env"

kernel_sha=$(sed -n 's/^IMAGE_SHA256=//p' "$kdir/manifest.env")
notes_sha=$(sed -n 's/^KERNEL_NOTES_SHA256=//p' "$kdir/manifest.env")
work=$(mktemp -d "${TMPDIR:-/var/tmp}/device-kernel-package.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/tree/usr/lib/modules" "$work"/rpmbuild/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
[ -f "$kdir/modules/lib/modules/$release/modules.dep" ] || fail "the kernel build has no modules for $release"
cp -a "$kdir/modules/lib/modules/$release" "$work/tree/usr/lib/modules/"
rm -f "$work/tree/usr/lib/modules/$release"/{build,source,vmlinuz,initramfs.img,aboot.img}
python3 "$repo_root/scripts/devices/device-boot-manifest.py" --device "$ddir" --boot-image "$out/boot.img" \
  --kernel-sha256 "$kernel_sha" --kernel-notes-sha256 "$notes_sha" \
  --output "$work/tree/usr/lib/luma/device-boot/$slug"
tar -C "$work/tree" --sort=name --owner=0 --group=0 --numeric-owner -cf \
  "$work/rpmbuild/SOURCES/$(sed -n 's/^Source0: *//p' "$spec")" usr
install -m 0644 "$spec" "$work/rpmbuild/SPECS/"
# Nothing is compiled: the aarch64 package is assembled on any host.
rpmbuild -ba --target aarch64 --define "_topdir $work/rpmbuild" "$work/rpmbuild/SPECS/$package.spec" >"$out/rpmbuild.log" 2>&1 ||
  { tail -20 "$out/rpmbuild.log" >&2; fail "rpmbuild $package failed"; }
cp -a "$work"/rpmbuild/RPMS/aarch64/*.rpm "$work"/rpmbuild/SRPMS/*.rpm "$out/"
(cd "$out" && sha256sum boot.img ./*.rpm >SHA256SUMS)
cat "$out/SHA256SUMS"
