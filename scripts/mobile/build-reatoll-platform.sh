#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) platform package on a native Fedora 44
# AArch64 builder. The source tar is ASSEMBLED HERE from the committed
# src/luma-reatoll-platform/root tree: no archive is committed (docs/devices.md
# keeps src/ and packaging/ source-only, and tools/check-devices.py refuses
# build output there). This script never accesses a phone and never installs
# the resulting package.

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${1:-$repo_root/build/mobile/reatoll/platform}
platform_src=$repo_root/src/luma-reatoll-platform
spec=$repo_root/packaging/rpm/luma-reatoll-platform.spec
geometry=$repo_root/config/mobile/display-geometry/realme-reatoll.json

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'platform build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'platform build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'platform build requires Fedora 44'

for command in cpio cmp gcc make rpm rpm2cpio rpmbuild sha256sum tar pkg-config; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for package in dbus-devel diffutils gcc make pkgconf-pkg-config python3 systemd-rpm-macros; do
  rpm -q "$package" >/dev/null || die "missing build dependency: $package"
done
[ -f "$spec" ] || die "missing package spec: $spec"
[ -f "$geometry" ] || die "missing canonical display geometry: $geometry"
[ -d "$platform_src/root" ] || die "missing platform source tree: $platform_src/root"
[ ! -e "$output_dir" ] || die 'refusing to replace existing output: $output_dir'
[ ! -e "$platform_src/reatoll-platform.tar" ] || die 'a committed tar must not exist: docs/devices.md keeps src/ source-only'

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
fixed_build_root=$repo_root/.platform-build-fixed
[ ! -e "$fixed_build_root" ] || die 'fixed build path is already in use: $fixed_build_root'
install -d -m 0700 "$fixed_build_root/BUILD" "$fixed_build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$fixed_build_root"
}
trap cleanup EXIT

# Assemble the source tar from the committed tree (sorted, owner 0), into
# SOURCES - never into src/.
# Generated Python caches (gitignored __pycache__/*.pyc left by local
# test runs) must never reach the payload: check-files rejects them as
# installed-but-unpackaged and the build fails.
tar --sort=name --owner=0 --group=0 --numeric-owner --exclude='__pycache__' --exclude='*.pyc' -C "$platform_src" \
  -cf "$topdir/SOURCES/reatoll-platform.tar" root
install -m 0644 "$geometry" "$topdir/SOURCES/reatoll-display-geometry.json"
install -m 0644 "$spec" "$topdir/SPECS/"

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $fixed_build_root/BUILD" \
  --define "_buildrootdir $fixed_build_root/BUILDROOT" \
  "$topdir/SPECS/luma-reatoll-platform.spec"

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
for rpm_path in "$topdir"/RPMS/aarch64/*.rpm; do
  [ -f "$rpm_path" ] || die 'expected AArch64 RPMs were not produced'
  { rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
done
# The payload must carry the committed tree plus the binaries built in
# %build; the spec %check pins the rest. No NM connection may be shipped:
# the run-time generator creates it from the SIM (docs/devices.md).
for binary in gnssmon qraw nmea-sock q6voiced; do
  [ -x "$payload_dir/usr/sbin/$binary" ] || die "missing built binary: $binary"
done
[ -x "$payload_dir/usr/sbin/luma-mobile-profile" ] || die 'missing run-time profile generator'
[ -f "$payload_dir/usr/lib/systemd/system/fprintd.service.d/10-luma-no-idle-exit.conf" ] ||
  die 'missing packaged fprintd no-idle-exit drop-in'
[ -x "$payload_dir/usr/sbin/luma-reatoll-migrate-stale" ] ||
  die 'missing platform stale-file migration'
migration_dry_run=$("$payload_dir/usr/sbin/luma-reatoll-migrate-stale" --root "$payload_dir" --dry-run) ||
  die 'platform stale-file migration failed its payload dry-run'
if grep -q '^would back up and remove /' <<<"$migration_dry_run"; then
  printf '%s\n' "$migration_dry_run" >&2
  die 'platform migration allow-list overlaps the RPM payload'
fi
cmp -s "$geometry" "$payload_dir/usr/share/luma/display-geometry.json" || \
  die 'RPM display geometry differs from the canonical Realme profile'
if find "$payload_dir" -name '*.nmconnection' | grep -q .; then
  die 'a committed NM connection must not be shipped'
fi

{
  printf 'LUMA_REATOLL_PLATFORM_BUILD_VERSION=2\n'
  printf 'FPRINTD_NO_IDLE_EXIT_PACKAGED=true\n'
  printf 'STALE_MIGRATION_PAYLOAD_VERIFIED=true\n'
  printf 'SOURCE_TAR=assembled from src/luma-reatoll-platform/root at build time (not committed)\n'
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec" | awk '{print $1}')"
  printf 'DISPLAY_GEOMETRY_SHA256=%s\n' "$(sha256sum "$geometry" | awk '{print $1}')"
  for rpm_path in "$topdir"/RPMS/aarch64/*.rpm; do
    printf 'RPM_SHA256:%s=%s\n' "$(basename "$rpm_path")" "$(sha256sum "$rpm_path" | awk '{print $1}')"
  done
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll platform package built in: %s\n' "$topdir/RPMS/aarch64"
printf 'No phone was accessed and no package was installed by this script.\n'
