#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build the base-named libfprint from the official archive and committed text
# patch on native Fedora 44 AArch64. Never accesses a phone or installs
# the resulting package.
set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${1:-$repo_root/build/mobile/reatoll/libfprint-reatoll}
source_url=https://gitlab.freedesktop.org/libfprint/libfprint/-/archive/v1.94.9/libfprint-v1.94.9.tar.gz
source_sha256=6398e7a28c91b3a16ff17e6a577c7a03692a5de509e8def817396f1120823ecf
source_archive=${LIBFPRINT_SOURCE_ARCHIVE:-}
patch_file=$repo_root/patches/libfprint/reatoll/0001-goodixqsee-driver.patch
changed_manifest=$repo_root/patches/libfprint/reatoll/libfprint-reatoll-1.94.9-changed-files.sha256
spec_file=$repo_root/packaging/rpm/libfprint.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'libfprint reatoll build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'libfprint reatoll build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'libfprint reatoll build requires Fedora 44'
for command in cpio curl mktemp patch rpm rpm2cpio rpmbuild sha256sum tar strings; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for input in "$patch_file" "$changed_manifest" "$spec_file"; do
  [ -f "$input" ] || die "missing source input: $input"
done
[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
# rpmbuild's own directories live in a root unique to this invocation, outside
# the output tree: a fixed path in the checkout let two runs (a CI job and a
# hand build, or two checkouts of the same repository) build over each other and
# delete each other's tree in their EXIT traps, and a run killed before its trap
# left the path behind so every later run refused to start. The build paths are
# recorded in debug information, so packages from different runs are not
# byte-identical; nothing here claims they are.
build_root=$(mktemp -d "${TMPDIR:-/tmp}/libfprint-reatoll-build.XXXXXXXX")
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$build_root"
}
trap cleanup EXIT

archive=$topdir/SOURCES/libfprint-v1.94.9.tar.gz
if [ -n "$source_archive" ]; then
  [ -f "$source_archive" ] || die "missing supplied source archive: $source_archive"
  install -m 0644 "$source_archive" "$archive"
else
  curl -L --fail --silent --show-error -o "$archive" "$source_url"
fi
printf '%s  %s\n' "$source_sha256" "$archive" | sha256sum --check --status ||
  die 'official libfprint source checksum mismatch'
install -m 0644 "$patch_file" "$changed_manifest" "$topdir/SOURCES/"
install -m 0644 "$spec_file" "$topdir/SPECS/"

# Independently prove that the committed patch applies to the official
# archive and produces exactly the reviewed post-patch files.
check_dir=$output_dir/source-check
install -d -m 0700 "$check_dir"
tar -xzf "$archive" -C "$check_dir"
(
  cd "$check_dir/libfprint-v1.94.9"
  patch -p1 < "$patch_file"
  sha256sum --check --strict --quiet "$changed_manifest"
)

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/libfprint.spec"

rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'libfprint-1.94.9-1.luma.reatoll12.*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'libfprint-1.94.9-1.luma.reatoll12.*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'
nevra=$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n' "$rpm_path")
case "$nevra" in
  libfprint-1.94.9-1.luma.reatoll12.*.aarch64) ;;
  *) die "unexpected RPM identity: $nevra" ;;
esac

rpm -qp --provides "$rpm_path" | grep -Eq 'libfprint-reatoll = 1\.94\.9-1\.luma\.reatoll12' ||
  die 'migration Provides alias missing from the built RPM'
rpm -qp --obsoletes "$rpm_path" | grep -Fq 'libfprint-reatoll' ||
  die 'migration Obsoletes alias missing from the built RPM'

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
binary=$(find "$payload_dir/usr" -name 'libfprint-2.so.2' -print -quit)
[ -n "$binary" ] || die 'libfprint runtime library is missing from the payload'
binary_strings=$(strings "$binary")
grep -Fq 'goodixqsee' <<<"$binary_strings" || die 'goodixqsee driver is missing from the payload'

{
  printf 'LUMA_REATOLL_LIBFPRINT_BUILD_VERSION=2\n'
  printf 'RECIPE_PACKAGE_NAME=libfprint\n'
  printf 'LEGACY_PACKAGE_NAME=libfprint-reatoll\n'
  printf 'MIGRATION_PROVIDES_VERIFIED=true\n'
  printf 'MIGRATION_OBSOLETES_VERIFIED=true\n'
  printf 'UPSTREAM_VERSION=1.94.9\n'
  printf 'SOURCE_URL=%s\n' "$source_url"
  printf 'SOURCE_SHA256=%s\n' "$source_sha256"
  printf 'PATCH_SHA256=%s\n' "$(sha256sum "$patch_file" | awk '{print $1}')"
  printf 'CHANGED_FILES_MANIFEST_SHA256=%s\n' "$(sha256sum "$changed_manifest" | awk '{print $1}')"
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'POST_PATCH_TREE_VERIFIED=true\n'
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'BINARY_IDENTITY_CLAIM=false\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Official-source libfprint built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
