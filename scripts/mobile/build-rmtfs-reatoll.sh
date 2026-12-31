#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) rmtfs package on a native Fedora 44
# AArch64 builder. This script never accesses a phone and never installs the
# resulting package.

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output_dir=${1:-$repo_root/build/mobile/reatoll/rmtfs-reatoll}
source_sha512=0cd4dfe00e9a679563a631d8f28f7336c79b016e0c15f1bf20529243944b86b31a01a82a0ddb244d13aafbf04fc31ea9d82d8055d49d843cfba0739f7a802e95
source_url=https://github.com/linux-msm/rmtfs/archive/v1.3/rmtfs-1.3.tar.gz
source_archive=${RMTFS_SOURCE_ARCHIVE:-}
shadow_patch=$repo_root/patches/rmtfs/reatoll/0001-reatoll-oem-nv-shadow.patch
synth_patch=$repo_root/patches/rmtfs/reatoll/0002-reatoll-oem-partion-synthesis.patch
unit_dropin=$repo_root/src/rmtfs-reatoll/rmtfs.service.d/10-oppostanvbk.conf
migration_script=$repo_root/src/rmtfs-reatoll/luma-rmtfs-migrate-stale
spec_file=$repo_root/packaging/rpm/rmtfs-reatoll.spec

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

[ "$(uname -s)" = Linux ] || die 'rmtfs reatoll build requires Linux'
[ "$(uname -m)" = aarch64 ] || die 'rmtfs reatoll build requires native AArch64'
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'rmtfs reatoll build requires Fedora 44'

for command in cpio curl gcc make python3 rpm rpm2cpio rpmbuild sha256sum sha512sum strings; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done
for package in qrtr-devel; do
  rpm -q "$package" >/dev/null || die "missing build dependency: $package"
done
[ -f "$shadow_patch" ] || die "missing source patch: $shadow_patch"
[ -f "$synth_patch" ] || die "missing source patch: $synth_patch"
[ -f "$unit_dropin" ] || die "missing unit drop-in: $unit_dropin"
[ -f "$migration_script" ] || die "missing migration script: $migration_script"
[ -f "$spec_file" ] || die "missing package spec: $spec_file"
[ ! -e "$output_dir" ] || die 'refusing to replace existing output: $output_dir'

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
fixed_build_root=$repo_root/.rmtfs-reatoll-build-fixed
[ ! -e "$fixed_build_root" ] || die 'fixed build path is already in use: $fixed_build_root'
install -d -m 0700 "$fixed_build_root/BUILD" "$fixed_build_root/BUILDROOT"
cleanup() {
  rm -rf -- "$fixed_build_root"
}
trap cleanup EXIT

if [ -n "$source_archive" ]; then
  [ -f "$source_archive" ] || die "missing supplied source archive: $source_archive"
  install -m 0644 "$source_archive" "$topdir/SOURCES/rmtfs-1.3.tar.gz"
else
  curl -L --fail --silent --show-error -o "$topdir/SOURCES/rmtfs-1.3.tar.gz" "$source_url"
fi
printf '%s  %s\n' "$source_sha512" "$topdir/SOURCES/rmtfs-1.3.tar.gz" |
  sha512sum --check --status || die 'upstream rmtfs source checksum mismatch'
install -m 0644 "$shadow_patch" "$topdir/SOURCES/0001-reatoll-oem-nv-shadow.patch"
install -m 0644 "$synth_patch" "$topdir/SOURCES/0002-reatoll-oem-partion-synthesis.patch"
install -m 0644 "$unit_dropin" "$topdir/SOURCES/10-oppostanvbk.conf"
install -m 0755 "$migration_script" "$topdir/SOURCES/luma-rmtfs-migrate-stale"
install -m 0644 "$spec_file" "$topdir/SPECS/"

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $fixed_build_root/BUILD" \
  --define "_buildrootdir $fixed_build_root/BUILDROOT" \
  "$topdir/SPECS/rmtfs-reatoll.spec"

identity_suffix=
if [ -n "${LUMA_STAGING_ID:-}" ]; then
  identity_suffix="^staging.$LUMA_STAGING_ID"
fi
rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'rmtfs-reatoll-1.3-2.luma.1*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'rmtfs-reatoll-1.3-2.luma.1*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

nevra=$(rpm -qp --qf '%{NAME}-%{EVR}.%{ARCH}\n' "$rpm_path")
[ "$nevra" = "rmtfs-reatoll-1.3-2.luma.1.fc44${identity_suffix}.aarch64" ]
rpm -qp --scripts "$rpm_path" >/dev/null
payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
sbindir=$(rpm --eval '%{_sbindir}')
binary=$payload_dir$sbindir/rmtfs-reatoll
# Capture strings(1) output first: grep -q/-qx exit at the first match and
# under pipefail the SIGPIPE in strings would abort the script with 141.
binary_strings=$(strings "$binary")
grep -Fqx '/sys/devices/soc0/serial_number' <<<"$binary_strings"
grep -Fq 'partition oppodycnvbk@0x200' <<<"$binary_strings"
grep -Fq 'partition oppostanvbk@0x200' <<<"$binary_strings"
grep -Fq 'DISCARDED (shadow)' <<<"$binary_strings"
grep -Fqx 'ExecStart=/usr/sbin/rmtfs-reatoll -r -P -s -v' \
  "$payload_dir/usr/lib/systemd/system/rmtfs.service.d/10-oppostanvbk.conf"
[ -x "$payload_dir$sbindir/luma-rmtfs-migrate-stale" ] ||
  die 'missing rmtfs stale-override migration'
migration_dry_run=$("$payload_dir$sbindir/luma-rmtfs-migrate-stale" --root "$payload_dir" --dry-run) ||
  die 'rmtfs stale-override migration failed its payload dry-run'
if grep -q '^would back up and remove /' <<<"$migration_dry_run"; then
  printf '%s\n' "$migration_dry_run" >&2
  die 'rmtfs migration allow-list overlaps the RPM payload'
fi
if grep -Fq 'dev4=0x%' <<<"$binary_strings"; then
  die 'derived identity value logging is forbidden'
fi

{
  printf 'LUMA_REATOLL_RMTFS_BUILD_VERSION=2\n'
  printf 'STALE_MIGRATION_PAYLOAD_VERIFIED=true\n'
  printf 'MIGRATION_SCRIPT_SHA256=%s\n' "$(sha256sum "$migration_script" | awk '{print $1}')"
  printf 'UPSTREAM_VERSION=1.3\n'
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'SOURCE_SHA512=%s\n' "$source_sha512"
  printf 'SHADOW_PATCH_SHA256=%s\n' "$(sha256sum "$shadow_patch" | awk '{print $1}')"
  printf 'SYNTH_PATCH_SHA256=%s\n' "$(sha256sum "$synth_patch" | awk '{print $1}')"
  printf 'UNIT_DROPIN_SHA256=%s\n' "$(sha256sum "$unit_dropin" | awk '{print $1}')"
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_BYTES=%s\n' "$(stat -c '%s' "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'RPM_SIGNATURE=false\n'
  printf 'RUNTIME_BINARY_SHA256=%s\n' "$(sha256sum "$binary" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_BYTES=%s\n' "$(stat -c '%s' "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'OEM_NV_RAM_SHADOW=true\n'
  printf 'OEM_PARTION_SYNTHESIS=true\n'
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll rmtfs package built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
