#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) DIAG packages (andersson/diag router +
# qcom-efs-browser daemon) on a native Fedora 44 AArch64 builder. This
# script never accesses a phone and never installs the resulting packages.

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${1:-$repo_root/build/mobile/reatoll/diag}
diag_src=$repo_root/src/diag
efsd_src=$repo_root/src/qcom-efsd
diag_spec=$repo_root/packaging/rpm/diag.spec
efsd_spec=$repo_root/packaging/rpm/qcom-efsd.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'diag build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'diag build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'diag build requires Fedora 44'

for command in cpio gcc make rpm rpm2cpio rpmbuild sha256sum strings tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for package in qrtr-devel systemd-devel; do
  rpm -q "$package" >/dev/null || die "missing build dependency: $package"
done
[ -f "$diag_spec" ] || die "missing package spec: $diag_spec"
[ -f "$efsd_spec" ] || die "missing package spec: $efsd_spec"
[ ! -e "$output_dir" ] || die 'refusing to replace existing output: $output_dir'

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
fixed_build_root=$repo_root/.diag-build-fixed
[ ! -e "$fixed_build_root" ] || die 'fixed build path is already in use: $fixed_build_root'
install -d -m 0700 "$fixed_build_root/BUILD" "$fixed_build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$fixed_build_root"
}
trap cleanup EXIT

# Assemble the source tarballs from the committed trees (sorted, owner 0).
tar --sort=name --owner=0 --group=0 --numeric-owner -C "$diag_src/.." \
  -cf "$topdir/SOURCES/diag.tar" diag
tar --sort=name --owner=0 --group=0 --numeric-owner -C "$efsd_src/.." \
  -cf "$topdir/SOURCES/qcom-efsd.tar" qcom-efsd
install -m 0644 "$diag_spec" "$efsd_spec" "$topdir/SPECS/"

for spec in diag qcom-efsd; do
  rpmbuild -ba \
    --define "_topdir $topdir" \
    --define "_builddir $fixed_build_root/BUILD" \
    --define "_buildrootdir $fixed_build_root/BUILDROOT" \
    "$topdir/SPECS/$spec.spec"
done

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
for rpm_path in "$topdir"/RPMS/aarch64/*.rpm; do
  [ -f "$rpm_path" ] || die 'expected AArch64 RPMs were not produced'
  { rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
done
# Capture strings(1) output first: grep -q/-qx exit at the first match and
# under pipefail the SIGPIPE in strings would abort the script with 141.
router_strings=$(strings "$payload_dir/usr/bin/diag-router")
grep -Fqx 'usage: diag [-hsu]' <<<"$router_strings"
grep -Fqx 'qrtr_publish' <<<"$router_strings"
efsd_strings=$(strings "$payload_dir/usr/bin/qcom-efsd")
grep -Fq 'refusing to start without peer authentication' <<<"$efsd_strings"
grep -Fq 'qcom-efsd %s ready' <<<"$efsd_strings"

{
  printf 'LUMA_REATOLL_DIAG_BUILD_VERSION=1\n'
  printf 'DIAG_UPSTREAM=andersson/diag@23c12c1 (2026-07-09)\n'
  printf 'EFSD_UPSTREAM=catxeon/qcom-efs-browser@v1.4.9\n'
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'DIAG_SPEC_SHA256=%s\n' "$(sha256sum "$diag_spec" | awk '{print $1}')"
  printf 'EFSD_SPEC_SHA256=%s\n' "$(sha256sum "$efsd_spec" | awk '{print $1}')"
  for rpm_path in "$topdir"/RPMS/aarch64/*.rpm; do
    printf 'RPM_SHA256:%s=%s\n' "$(basename "$rpm_path")" "$(sha256sum "$rpm_path" | awk '{print $1}')"
  done
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll diag packages built in: %s\n' "$topdir/RPMS/aarch64"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
