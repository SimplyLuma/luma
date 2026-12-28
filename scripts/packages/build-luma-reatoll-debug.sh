#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build the registered DBG-USB-SERIAL-01 package from the committed source in
# the pinned native Fedora 44 AArch64 kitbuilder. This script never accesses a
# phone, installs a package, or publishes a repository.
set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=$repo_root/build/mobile/reatoll/debug
if [ "$#" -gt 1 ]; then
  printf 'usage: %s [NEW_OUTPUT_DIR]\n' "$0" >&2
  exit 2
fi
if [ "$#" -eq 1 ]; then
  output_dir=$1
fi
debug_src=$repo_root/src/luma-reatoll-debug
spec=$repo_root/packaging/rpm/luma-reatoll-debug.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'debug package build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'debug package build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "$ID:$VERSION_ID" = fedora:44 ] || die 'debug package build requires Fedora 44'
for command in awk basename cpio cmp find git install mktemp rpm rpm2cpio rpmbuild readlink sha256sum stat tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
[ -f "$spec" ] || die "missing package spec: $spec"
[ -d "$debug_src/root" ] || die "missing debug source tree: $debug_src/root"
[ -f "$debug_src/initramfs/51-reatoll-debug-console.sh" ] || die 'missing registered initramfs hook'
[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"
status=$(git -C "$repo_root" status --porcelain=v1 --untracked-files=all)
[ -z "$status" ] || die 'Luma source tree is not clean; refusing to package unrecorded edits'
source_head=$(git -C "$repo_root" rev-parse HEAD)
source_tree=$(git -C "$repo_root" rev-parse 'HEAD^{tree}')
export SOURCE_DATE_EPOCH=1797724800
export TZ=UTC

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
build_root=$(mktemp -d)
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$build_root"
}
trap cleanup EXIT

# Regenerate Source0 from the frozen source on every build. No source archive
# is committed, so a stale payload archive cannot be reused silently.
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --format=gnu \
  -C "$debug_src" -cf "$topdir/SOURCES/reatoll-debug.tar" root initramfs
install -m 0644 "$spec" "$topdir/SPECS/"
rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/luma-reatoll-debug.spec"

rpm_path=$(find "$topdir/RPMS/noarch" -maxdepth 1 -type f -name 'luma-reatoll-debug-*.noarch.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'luma-reatoll-debug-*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected noarch RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'
payload_dir=$output_dir/payload
srpm_dir=$output_dir/srpm-payload
install -d -m 0700 "$payload_dir" "$srpm_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
{ rpm2cpio "$srpm_path" || [ $? -eq 141 ]; } | (cd "$srpm_dir" && cpio -idm --quiet)
cmp -s "$topdir/SOURCES/reatoll-debug.tar" "$srpm_dir/reatoll-debug.tar" || \
  die 'SRPM Source0 differs from the freshly generated source archive'
cmp -s "$debug_src/root/usr/libexec/luma-reatoll-debug-usb-serial" "$payload_dir/usr/libexec/luma-reatoll-debug-usb-serial" || \
  die 'RPM helper differs from the committed helper'
cmp -s "$debug_src/root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service" "$payload_dir/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service" || \
  die 'RPM helper unit differs from source'
cmp -s "$debug_src/root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf" "$payload_dir/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf" || \
  die 'RPM getty drop-in differs from source'
[ "$(find "$payload_dir" -type f | wc -l)" -eq 3 ] || die 'debug RPM must contain exactly three regular files'
[ "$(find "$payload_dir" -type l | wc -l)" -eq 2 ] || die 'debug RPM must contain exactly two enablement links'
[ "$(readlink "$payload_dir/usr/lib/systemd/system/getty.target.wants/serial-getty@ttyGS0.service")" = ../serial-getty@.service ] || \
  die 'unexpected serial getty enablement link'

{
  printf 'LUMA_REATOLL_DEBUG_BUILD_VERSION=1\n'
  printf 'DEBUG_REGISTER=DBG-USB-SERIAL-01\n'
  printf 'SOURCE_HEAD=%s\n' "$source_head"
  printf 'SOURCE_TREE=%s\n' "$source_tree"
  printf 'SOURCE_DATE_EPOCH=%s\n' "$SOURCE_DATE_EPOCH"
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64 builder, noarch payload\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec" | awk '{print $1}')"
  printf 'SOURCE_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/reatoll-debug.tar" | awk '{print $1}')"
  printf 'HELPER_SHA256=%s\n' "$(sha256sum "$debug_src/root/usr/libexec/luma-reatoll-debug-usb-serial" | awk '{print $1}')"
  printf 'HOOK_SHA256=%s\n' "$(sha256sum "$debug_src/initramfs/51-reatoll-debug-console.sh" | awk '{print $1}')"
  printf 'RPM_SHA256:%s=%s\n' "$(basename "$rpm_path")" "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_SHA256:%s=%s\n' "$(basename "$srpm_path")" "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
  printf 'HARDWARE_GATE_PASSED=false\n'
  printf 'PUBLICATION_APPROVED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Offline DBG-USB-SERIAL-01 package built in: %s\n' "$topdir/RPMS/noarch"
printf 'Deployment and publication remain separate runbook steps.\n'
