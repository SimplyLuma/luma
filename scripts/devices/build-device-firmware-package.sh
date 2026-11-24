#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Build a device's firmware package from a firmware directory: exactly the
# files of devices/<vendor>/<codename>/firmware.manifest (names and SHA-256;
# the firmware itself never enters git), as packaging/rpm/<package>.spec
# (Source0 a tar of usr/lib/firmware, Source1 the manifest).
#
# usage: build-device-firmware-package.sh --device VENDOR/CODENAME --package NAME --store DIR --output DIR
#
# DIR (--store) holds the files at their manifest paths, e.g. extracted from
# the device's own Android firmware.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
fail() { printf 'build-device-firmware-package: %s\n' "$*" >&2; exit 1; }
device="" package="" store="" output=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --device) device=${2:?}; shift 2 ;;
    --package) package=${2:?}; shift 2 ;;
    --store) store=$(realpath -e "${2:?}"); shift 2 ;;
    --output) output=${2:?}; shift 2 ;;
    *) sed -n 's/^# usage: /usage: /p' "$0" >&2; exit 2 ;;
  esac
done
[ -n "$device" ] && [ -n "$package" ] && [ -n "$store" ] && [ -n "$output" ] || fail "missing arguments"
manifest="$repo_root/devices/$device/firmware.manifest"
spec="$repo_root/packaging/rpm/$package.spec"
[ -f "$manifest" ] && [ -f "$spec" ] || fail "need $manifest and $spec"
mkdir -p "$output"
out=$(realpath -e "$output")
work=$(mktemp -d "${TMPDIR:-/var/tmp}/device-firmware.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$work/tree/usr/lib/firmware" "$work"/rpmbuild/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
while IFS="$(printf '\t')" read -r kind mode digest relative target; do
  [ "$kind" = F ] || continue
  echo "$digest  $store/$relative" | sha256sum -c --quiet - || fail "$relative differs from the manifest"
  install -D -m 0644 "$store/$relative" "$work/tree/usr/lib/firmware/$relative"
done <"$manifest"
tar -C "$work/tree" --sort=name --owner=0 --group=0 --numeric-owner -cf \
  "$work/rpmbuild/SOURCES/$(sed -n 's/^Source0: *//p' "$spec")" usr
install -m 0644 "$manifest" "$work/rpmbuild/SOURCES/firmware.manifest"
install -m 0644 "$spec" "$work/rpmbuild/SPECS/"
rpmbuild -ba --define "_topdir $work/rpmbuild" "$work/rpmbuild/SPECS/$package.spec" >"$out/rpmbuild-$package.log" 2>&1 ||
  { tail -20 "$out/rpmbuild-$package.log" >&2; fail "rpmbuild $package failed"; }
cp -a "$work"/rpmbuild/RPMS/noarch/*.rpm "$work"/rpmbuild/SRPMS/*.rpm "$out/"
ls -1 "$out"/"$package"-*.rpm
