#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build fprintd-reatoll from the official fprintd archive on native
# Fedora 44 AArch64. Never accesses a phone or installs the package.
set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${1:-$repo_root/build/mobile/reatoll/fprintd-reatoll}
source_url=https://gitlab.freedesktop.org/libfprint/fprintd/-/archive/v1.94.4/fprintd-v1.94.4.tar.gz
source_sha256=f58355c4c40d351db0af99f37ae3eb9f901bd0fae3ea84ea5f731fe1ce235cbe
source_archive=${FPRINTD_SOURCE_ARCHIVE:-}
spec_file=$repo_root/packaging/rpm/fprintd-reatoll.spec
export SOURCE_DATE_EPOCH=${SOURCE_DATE_EPOCH:-1796428800}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'fprintd reatoll build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'fprintd reatoll build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'fprintd reatoll build requires Fedora 44'
for command in cpio curl rpm rpm2cpio rpmbuild sha256sum tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
[ -f "$spec_file" ] || die "missing package spec: $spec_file"
[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
fixed_build_root=$repo_root/.fprintd-reatoll-build-fixed
[ ! -e "$fixed_build_root" ] || die "fixed build path is already in use: $fixed_build_root"
install -d -m 0700 "$fixed_build_root/BUILD" "$fixed_build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$fixed_build_root"
}
trap cleanup EXIT

archive=$topdir/SOURCES/fprintd-v1.94.4.tar.gz
if [ -n "$source_archive" ]; then
  [ -f "$source_archive" ] || die "missing supplied source archive: $source_archive"
  install -m 0644 "$source_archive" "$archive"
else
  curl -L --fail --silent --show-error -o "$archive" "$source_url"
fi
printf '%s  %s\n' "$source_sha256" "$archive" | sha256sum --check --status ||
  die 'official fprintd source checksum mismatch'
install -m 0644 "$spec_file" "$topdir/SPECS/"

# Independent archive sanity check before rpmbuild repeats the setup.
check_dir=$output_dir/source-check
install -d -m 0700 "$check_dir"
tar -xzf "$archive" -C "$check_dir"
test -f "$check_dir/fprintd-v1.94.4/meson.build"

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $fixed_build_root/BUILD" \
  --define "_buildrootdir $fixed_build_root/BUILDROOT" \
  "$topdir/SPECS/fprintd-reatoll.spec"

rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'fprintd-reatoll-1.94.4-1.luma.reatoll1.2.*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'fprintd-reatoll-1.94.4-1.luma.reatoll1.2.*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'
nevra=$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}\n' "$rpm_path")
case "$nevra" in
  fprintd-reatoll-1.94.4-1.luma.reatoll1.2.*.aarch64) ;;
  *) die "unexpected RPM identity: $nevra" ;;
esac

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
test -f "$payload_dir/usr/lib/systemd/system/fprintd.service"
pam_module=$(find "$payload_dir/usr" -type f -name 'pam_fprintd.so' -print -quit)
[ -n "$pam_module" ] || die 'pam_fprintd.so is missing from the payload'

{
  printf 'LUMA_REATOLL_FPRINTD_BUILD_VERSION=1\n'
  printf 'UPSTREAM_VERSION=1.94.4\n'
  printf 'SOURCE_URL=%s\n' "$source_url"
  printf 'SOURCE_SHA256=%s\n' "$source_sha256"
  printf 'SOURCE_DATE_EPOCH=%s\n' "$SOURCE_DATE_EPOCH"
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'RECIPE_PACKAGE_NAME=fprintd-reatoll\n'
  printf 'ARCHIVED_PHONE_HEADER_NAME=fprintd\n'
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'BINARY_IDENTITY_CLAIM=false\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"
printf 'Official-source fprintd-reatoll built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
