#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) qcom-efsd package on a native Fedora 44
# AArch64 builder from the committed src/qcom-efsd/ tree (catxeon
# qcom-efs-browser v1.4.9, BSD-3-Clause). This script never accesses a
# phone and never installs the resulting package.
#
# Usage:
#   build-qcom-efsd.sh [--dry-run|--stage-only] [OUTPUT_DIR]
#   --dry-run     verify all inputs and the deterministic tar, exit 0
#   --stage-only  stage SOURCES/SPECS into OUTPUT_DIR/rpmbuild, skip rpmbuild
#   (no flag)     full rpmbuild -ba + payload verification + manifest.env

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
efsd_src=$repo_root/src/qcom-efsd
efsd_spec=$repo_root/packaging/rpm/qcom-efsd.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

mode=build
case "${1:-}" in
  --dry-run)    mode=dry-run;  shift ;;
  --stage-only) mode=stage-only; shift ;;
  --help|-h)
    printf 'usage: %s [--dry-run|--stage-only] [OUTPUT_DIR]\n' "$0"
    exit 0
    ;;
esac
output_dir=${1:-$repo_root/build/packages/qcom-efsd}

[ -d "$efsd_src" ] || die "missing source tree: $efsd_src"
[ -f "$efsd_spec" ] || die "missing package spec: $efsd_spec"
[ -f "$efsd_src/src/main.c" ] || die "missing daemon source: $efsd_src/src/main.c"
[ -f "$efsd_src/LICENSE" ] || die "missing license file: $efsd_src/LICENSE"

if [ "$mode" = build ]; then
  [ "$(uname -s)" = Linux ] || die 'qcom-efsd build requires Linux'
  [ "$(uname -m)" = aarch64 ] || die 'qcom-efsd build requires native AArch64'
  # shellcheck disable=SC1091
  . /etc/os-release
  [ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'qcom-efsd build requires Fedora 44'
  for command in cpio gcc rpm rpm2cpio rpmbuild sha256sum strings tar; do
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

# Assemble the source tarball from the committed tree (sorted, owner 0).
# The spec expects Source0: qcom-efsd.tar with top-level dir qcom-efsd/.
tar --sort=name --owner=0 --group=0 --numeric-owner -C "$efsd_src/.." \
  -cf "$topdir/SOURCES/qcom-efsd.tar" qcom-efsd
install -m 0644 "$efsd_spec" "$topdir/SPECS/"

# Verify the staged tar is deterministic and complete. Capture the listing
# first: grep -q exits at the first match and under pipefail the SIGPIPE in
# tar would abort the script with 141.
tar_listing=$(tar -tf "$topdir/SOURCES/qcom-efsd.tar")
grep -qx 'qcom-efsd/src/main.c' <<<"$tar_listing" ||
  die 'staged qcom-efsd.tar is missing qcom-efsd/src/main.c'
grep -qx 'qcom-efsd/LICENSE' <<<"$tar_listing" ||
  die 'staged qcom-efsd.tar is missing qcom-efsd/LICENSE'

if [ "$mode" != build ]; then
  {
    printf 'LUMA_QCOM_EFSD_BUILD_VERSION=1\n'
    printf 'MODE=%s\n' "$mode"
    printf 'EFSD_SPEC_SHA256=%s\n' "$(sha256sum "$efsd_spec" | awk '{print $1}')"
    printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/qcom-efsd.tar" | awk '{print $1}')"
    printf 'PHONE_ACCESSED=false\n'
    printf 'PACKAGE_INSTALLED=false\n'
  } >"$output_dir/manifest.env"
  chmod 0600 "$output_dir/manifest.env"
  printf 'qcom-efsd %s complete: %s\n' "$mode" "$topdir"
  exit 0
fi

build_root=$(mktemp -d "${TMPDIR:-/tmp}/qcom-efsd-build.XXXXXXXX")
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$build_root"
}
trap cleanup EXIT

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/qcom-efsd.spec"

identity_suffix=
if [ -n "${LUMA_STAGING_ID:-}" ]; then
  identity_suffix="^staging.$LUMA_STAGING_ID"
fi
rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'qcom-efsd-1.4.9-1.luma.1*.aarch64.rpm' ! -name '*debug*' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'qcom-efsd-1.4.9-1.luma.1*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

nevra=$(rpm -qp --qf '%{NAME}-%{EVR}.%{ARCH}\n' "$rpm_path")
[ "$nevra" = "qcom-efsd-1.4.9-1.luma.1.fc44${identity_suffix}.aarch64" ] ||
  die "unexpected RPM identity: $nevra"

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
sbindir=$(rpm --eval '%{_sbindir}')
binary=$payload_dir$sbindir/qcom-efsd
[ -x "$binary" ] || die 'qcom-efsd binary is missing from the payload'
# Capture strings(1) output first: grep -q/-qx exit at the first match and
# under pipefail the SIGPIPE in strings would abort the script with 141.
binary_strings=$(strings "$binary")
grep -Fq 'refusing to start without peer authentication' <<<"$binary_strings" ||
  die 'peer-auth refusal string is missing from the payload'
grep -Fq 'qcom-efsd %s ready' <<<"$binary_strings" ||
  die 'ready string is missing from the payload'
[ -f "$payload_dir/usr/share/licenses/qcom-efsd/LICENSE" ] ||
  die 'license file is missing from the payload'

{
  printf 'LUMA_QCOM_EFSD_BUILD_VERSION=1\n'
  printf 'MODE=build\n'
  printf 'UPSTREAM_VERSION=1.4.9\n'
  printf 'UPSTREAM_URL=https://github.com/catxeon/qcom-efs-browser\n'
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'EFSD_SPEC_SHA256=%s\n' "$(sha256sum "$efsd_spec" | awk '{print $1}')"
  printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/qcom-efsd.tar" | awk '{print $1}')"
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'RUNTIME_BINARY_SHA256=%s\n' "$(sha256sum "$binary" | awk '{print $1}')"
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll qcom-efsd package built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
