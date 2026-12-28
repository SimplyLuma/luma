#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) make-dynpart-mappings package on a
# native Fedora 44 AArch64 builder from the pinned postmarketOS upstream
# (flamingradian/make-dynpart-mappings tag 10.2.4, MIT). This script
# never accesses a phone and never installs the resulting package.
#
# Usage:
#   build-make-dynpart-mappings.sh [--dry-run|--stage-only] [--source-archive FILE] [OUTPUT_DIR]
#   --source-archive FILE  use a local copy of the upstream tarball
#                          (or set MAKE_DYNPART_MAPPINGS_ARCHIVE)
#   --dry-run              verify inputs + SHA-256 + restage, exit 0
#   --stage-only           stage SOURCES/SPECS into OUTPUT_DIR/rpmbuild, skip rpmbuild
#   (no flag)              full rpmbuild -ba + payload verification + manifest.env

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
spec_file=$repo_root/packaging/rpm/make-dynpart-mappings.spec

# Pinned upstream: flamingradian/make-dynpart-mappings tag 10.2.4
# (commit 8fe492945e3a91d5585b3917a0a7e46bbad66498, 2022-06-10).
source_url=https://gitlab.com/flamingradian/make-dynpart-mappings/-/archive/10.2.4/make-dynpart-mappings-10.2.4.tar.gz
source_sha256=efda3dfc781cc3582e218a7b7d9618be599eb3b484c167e17873255ddf9ae527
source_archive=${MAKE_DYNPART_MAPPINGS_ARCHIVE:-}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

mode=build
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run)          mode=dry-run;  shift ;;
    --stage-only)       mode=stage-only; shift ;;
    --source-archive)
      shift
      [ $# -gt 0 ] || die '--source-archive requires a FILE argument'
      source_archive=$1
      shift
      ;;
    --help|-h)
      printf 'usage: %s [--dry-run|--stage-only] [--source-archive FILE] [OUTPUT_DIR]\n' "$0"
      exit 0
      ;;
    --*) die "unknown option: $1" ;;
    *) break ;;
  esac
done
output_dir=${1:-$repo_root/build/packages/make-dynpart-mappings}

[ -f "$spec_file" ] || die "missing package spec: $spec_file"

if [ "$mode" = build ]; then
  [ "$(uname -s)" = Linux ] || die 'make-dynpart-mappings build requires Linux'
  [ "$(uname -m)" = aarch64 ] || die 'make-dynpart-mappings build requires native AArch64'
  # shellcheck disable=SC1091
  . /etc/os-release
  [ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'make-dynpart-mappings build requires Fedora 44'
  for command in cpio curl gcc make rpm rpm2cpio rpmbuild sha256sum tar; do
    command -v "$command" >/dev/null || die "missing build command: $command"
  done
fi
for command in sha256sum tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done

[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}

# Fetch or accept the pinned upstream tarball and verify SHA-256 fail-closed.
upstream_archive=$topdir/SOURCES/make-dynpart-mappings-10.2.4.tar.gz
if [ -n "$source_archive" ]; then
  [ -f "$source_archive" ] || die "missing supplied source archive: $source_archive"
  install -m 0644 "$source_archive" "$upstream_archive"
else
  command -v curl >/dev/null || die 'missing build command: curl'
  curl -L --fail --silent --show-error -o "$upstream_archive" "$source_url"
fi
printf '%s  %s\n' "$source_sha256" "$upstream_archive" |
  sha256sum --check --status || die 'upstream make-dynpart-mappings checksum mismatch'

# Restage: the spec expects Source0: make-dynpart-mappings.tar with
# top-level dir make-dynpart-mappings/ (the upstream tarball uses
# make-dynpart-mappings-10.2.4/). Re-create deterministically.
restage_dir=$(mktemp -d "${TMPDIR:-/tmp}/make-dynpart-mappings-restage.XXXXXXXX")
cleanup() {
  rm -rf -- "$restage_dir"
}
trap cleanup EXIT
tar -xzf "$upstream_archive" -C "$restage_dir"
[ -d "$restage_dir/make-dynpart-mappings-10.2.4" ] ||
  die 'upstream tarball does not contain make-dynpart-mappings-10.2.4/'
mv "$restage_dir/make-dynpart-mappings-10.2.4" "$restage_dir/make-dynpart-mappings"
tar --sort=name --owner=0 --group=0 --numeric-owner -C "$restage_dir" \
  -cf "$topdir/SOURCES/make-dynpart-mappings.tar" make-dynpart-mappings
rm -f "$upstream_archive"

# Verify the staged tar is complete. Capture the listing first: grep -q
# exits at the first match and under pipefail the SIGPIPE in tar would
# abort the script with 141.
tar_listing=$(tar -tf "$topdir/SOURCES/make-dynpart-mappings.tar")
grep -qx 'make-dynpart-mappings/main.c' <<<"$tar_listing" ||
  die 'staged make-dynpart-mappings.tar is missing make-dynpart-mappings/main.c'
grep -qx 'make-dynpart-mappings/Makefile' <<<"$tar_listing" ||
  die 'staged make-dynpart-mappings.tar is missing make-dynpart-mappings/Makefile'
grep -qx 'make-dynpart-mappings/LICENSE' <<<"$tar_listing" ||
  die 'staged make-dynpart-mappings.tar is missing make-dynpart-mappings/LICENSE'
install -m 0644 "$spec_file" "$topdir/SPECS/"

if [ "$mode" != build ]; then
  {
    printf 'LUMA_MAKE_DYNPART_MAPPINGS_BUILD_VERSION=1\n'
    printf 'MODE=%s\n' "$mode"
    printf 'UPSTREAM_VERSION=10.2.4\n'
    printf 'UPSTREAM_COMMIT=8fe492945e3a91d5585b3917a0a7e46bbad66498\n'
    printf 'SOURCE_URL=%s\n' "$source_url"
    printf 'SOURCE_SHA256=%s\n' "$source_sha256"
    printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
    printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/make-dynpart-mappings.tar" | awk '{print $1}')"
    printf 'PHONE_ACCESSED=false\n'
    printf 'PACKAGE_INSTALLED=false\n'
  } >"$output_dir/manifest.env"
  chmod 0600 "$output_dir/manifest.env"
  printf 'make-dynpart-mappings %s complete: %s\n' "$mode" "$topdir"
  exit 0
fi

build_root=$(mktemp -d "${TMPDIR:-/tmp}/make-dynpart-mappings-build.XXXXXXXX")
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
trap 'rm -rf -- "$build_root" "$restage_dir"' EXIT

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/make-dynpart-mappings.spec"

identity_suffix=
if [ -n "${LUMA_STAGING_ID:-}" ]; then
  identity_suffix="^staging.$LUMA_STAGING_ID"
fi
rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'make-dynpart-mappings-10.2.4-0.1.git*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'make-dynpart-mappings-10.2.4-0.1.git*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

nevra=$(rpm -qp --qf '%{NAME}-%{EVR}.%{ARCH}\n' "$rpm_path")
case "$nevra" in
  make-dynpart-mappings-10.2.4-0.1.git.fc44${identity_suffix}.aarch64) ;;
  *) die "unexpected RPM identity: $nevra" ;;
esac

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
[ -x "$payload_dir/usr/bin/make-dynpart-mappings" ] ||
  die 'make-dynpart-mappings binary is missing from the payload'

{
  printf 'LUMA_MAKE_DYNPART_MAPPINGS_BUILD_VERSION=1\n'
  printf 'MODE=build\n'
  printf 'UPSTREAM_VERSION=10.2.4\n'
  printf 'UPSTREAM_COMMIT=8fe492945e3a91d5585b3917a0a7e46bbad66498\n'
  printf 'SOURCE_URL=%s\n' "$source_url"
  printf 'SOURCE_SHA256=%s\n' "$source_sha256"
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/make-dynpart-mappings.tar" | awk '{print $1}')"
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll make-dynpart-mappings package built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
