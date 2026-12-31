#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

# Build the Realme 6 Pro (reatoll) hexagonrpcd package on a native
# Fedora 44 AArch64 builder from the pinned linux-msm/hexagonrpc
# upstream commit 598b591ae9da6a6cfe2ca5ea78998019ca6395ea plus the
# five committed patches in patches/hexagonrpc/ (the pull request #27
# stack) and the five committed source files in src/hexagonrpcd/.
# This script never accesses a phone and never installs the resulting
# package.
#
# Usage:
#   build-hexagonrpcd.sh [--dry-run|--stage-only] [--source-archive FILE] [OUTPUT_DIR]
#   --source-archive FILE  use a local copy of the upstream tarball
#                          (or set HEXAGONRPC_SOURCE_ARCHIVE)
#   --dry-run              verify inputs + SHA-256 + patch series + sysusers, exit 0
#   --stage-only           stage SOURCES/SPECS into OUTPUT_DIR/rpmbuild, skip rpmbuild
#   (no flag)              full rpmbuild -ba + payload verification + manifest.env

set -euo pipefail
umask 077

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
spec_file=$repo_root/packaging/rpm/hexagonrpcd.spec
patch_dir=$repo_root/patches/hexagonrpc
src_dir=$repo_root/src/hexagonrpcd

# Pinned upstream: linux-msm/hexagonrpc commit 598b591ae9da6a6cfe2ca5ea78998019ca6395ea.
source_url=https://github.com/linux-msm/hexagonrpc/archive/598b591ae9da6a6cfe2ca5ea78998019ca6395ea.tar.gz
source_sha256=05181d130f1e3a3f4c368be606a627562f7abd972c5efff92a21d66d35a2fe51
source_archive=${HEXAGONRPC_SOURCE_ARCHIVE:-}

patches=(
  0001-hexagonfs-add-create-write-truncate-unlink-and-renam.patch
  0002-apps_std-serve-fopen-fwrite-fsync-fremove-ftrunc-and.patch
  0003-listener-answer-unsupported-requests-and-fetch-input.patch
  0004-rpcd_builder-map-the-registry-s-parent-directory-whe.patch
  0005-hexagonrpcd-fix-descriptor-lifetimes-and-the-write-p.patch
)
sources=(
  hexagonrpcd-adsp-rootpd.service
  hexagonrpcd-adsp-sensorspd.service
  hexagonrpcd-sdsp.service
  10-fastrpc.rules
  hexagonrpcd.conf
)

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
output_dir=${1:-$repo_root/build/packages/hexagonrpcd}

[ -f "$spec_file" ] || die "missing package spec: $spec_file"
[ -d "$patch_dir" ] || die "missing patch directory: $patch_dir"
[ -d "$src_dir" ] || die "missing source directory: $src_dir"
for patch_name in "${patches[@]}"; do
  [ -f "$patch_dir/$patch_name" ] || die "missing patch: $patch_dir/$patch_name"
done
for source_name in "${sources[@]}"; do
  [ -f "$src_dir/$source_name" ] || die "missing source file: $src_dir/$source_name"
done

# The fixed sysusers fragment must not reintroduce the '-:-' parse error
# (reports/systemd-waydroid.md section 2). Reject it here fail-closed
# even before systemd-sysusers runs.
if grep -v '^[[:space:]]*#' "$src_dir/hexagonrpcd.conf" | grep -q 'u fastrpc -:-'; then
  die 'hexagonrpcd.conf still carries the invalid "u fastrpc -:-" sysusers line'
fi
if command -v systemd-sysusers >/dev/null; then
  systemd-sysusers --dry-run "$src_dir/hexagonrpcd.conf" >/dev/null 2>&1 ||
    die 'hexagonrpcd.conf fails systemd-sysusers --dry-run validation'
fi

if [ "$mode" = build ]; then
  [ "$(uname -s)" = Linux ] || die 'hexagonrpcd build requires Linux'
  [ "$(uname -m)" = aarch64 ] || die 'hexagonrpcd build requires native AArch64'
  # shellcheck disable=SC1091
  . /etc/os-release
  [ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'hexagonrpcd build requires Fedora 44'
  for command in cpio curl gcc meson patch rpm rpm2cpio rpmbuild sha256sum tar; do
    command -v "$command" >/dev/null || die "missing build command: $command"
  done
fi
for command in patch sha256sum tar; do
  command -v "$command" >/dev/null || die "missing build command: $command"
done

[ ! -e "$output_dir" ] || die "refusing to replace existing output: $output_dir"

install -d -m 0700 "$output_dir"
topdir=$output_dir/rpmbuild
install -d -m 0700 "$topdir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}

# Fetch or accept the pinned upstream tarball and verify SHA-256 fail-closed.
upstream_archive=$topdir/SOURCES/hexagonrpc-598b591.tar.gz
if [ -n "$source_archive" ]; then
  [ -f "$source_archive" ] || die "missing supplied source archive: $source_archive"
  install -m 0644 "$source_archive" "$upstream_archive"
else
  command -v curl >/dev/null || die 'missing build command: curl'
  curl -L --fail --silent --show-error -o "$upstream_archive" "$source_url"
fi
printf '%s  %s\n' "$source_sha256" "$upstream_archive" |
  sha256sum --check --status || die 'upstream hexagonrpc checksum mismatch'

# Restage: the spec expects Source0: hexagonrpc.tar with top-level dir
# hexagonrpc/ (the upstream tarball uses hexagonrpc-598b591.../). Also
# verify the full patch series applies cleanly in sequence -- patch 0005
# depends on 0001-0004, so they must be applied in order.
restage_dir=$(mktemp -d "${TMPDIR:-/tmp}/hexagonrpcd-restage.XXXXXXXX")
cleanup() {
  rm -rf -- "$restage_dir"
}
trap cleanup EXIT
tar -xzf "$upstream_archive" -C "$restage_dir"
# Determine the top-level directory name from the extracted tree (no pipe,
# so no SIGPIPE under pipefail).
upstream_top=
for entry in "$restage_dir"/*/; do
  [ -d "$entry" ] || continue
  if [ -z "$upstream_top" ]; then
    upstream_top=$(basename "$entry")
  else
    die 'upstream tarball has multiple top-level directories'
  fi
done
[ -n "$upstream_top" ] || die 'cannot determine upstream tarball top directory'
# Verify the full patch series applies cleanly in sequence by actually
# applying it to a scratch copy (patch 0005 depends on 0001-0004, so
# independent --dry-run runs against the pristine tree would falsely
# fail). The tree is then reset to pristine for the staged tar; the spec
# applies the patches itself via %patch -P N.
mv "$restage_dir/$upstream_top" "$restage_dir/hexagonrpc"
(
  cd "$restage_dir/hexagonrpc"
  for patch_name in "${patches[@]}"; do
    patch -p1 -s --forward < "$patch_dir/$patch_name" ||
      die "patch does not apply cleanly in series: $patch_name"
  done
)
# Reset to pristine and re-stage.
rm -rf "$restage_dir/hexagonrpc"
tar -xzf "$upstream_archive" -C "$restage_dir"
mv "$restage_dir/$upstream_top" "$restage_dir/hexagonrpc"
tar --sort=name --owner=0 --group=0 --numeric-owner -C "$restage_dir" \
  -cf "$topdir/SOURCES/hexagonrpc.tar" hexagonrpc
rm -f "$upstream_archive"

# Capture the listing first: grep -q exits at the first match and under
# pipefail the SIGPIPE in tar would abort the script with 141.
tar_listing=$(tar -tf "$topdir/SOURCES/hexagonrpc.tar")
grep -qx 'hexagonrpc/meson.build' <<<"$tar_listing" ||
  die 'staged hexagonrpc.tar is missing hexagonrpc/meson.build'

for patch_name in "${patches[@]}"; do
  install -m 0644 "$patch_dir/$patch_name" "$topdir/SOURCES/"
done
for source_name in "${sources[@]}"; do
  install -m 0644 "$src_dir/$source_name" "$topdir/SOURCES/"
done
install -m 0644 "$spec_file" "$topdir/SPECS/"

if [ "$mode" != build ]; then
  {
    printf 'LUMA_HEXAGONRPCD_BUILD_VERSION=1\n'
    printf 'MODE=%s\n' "$mode"
    printf 'UPSTREAM_COMMIT=598b591ae9da6a6cfe2ca5ea78998019ca6395ea\n'
    printf 'SOURCE_URL=%s\n' "$source_url"
    printf 'SOURCE_SHA256=%s\n' "$source_sha256"
    printf 'PATCH_SERIES_VERIFIED=true\n'
    printf 'SYSUSERS_SYNTAX_VERIFIED=true\n'
    printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
    printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/hexagonrpc.tar" | awk '{print $1}')"
    for patch_name in "${patches[@]}"; do
      printf 'PATCH_SHA256:%s=%s\n' "$patch_name" "$(sha256sum "$patch_dir/$patch_name" | awk '{print $1}')"
    done
    for source_name in "${sources[@]}"; do
      printf 'SOURCE_SHA256:%s=%s\n' "$source_name" "$(sha256sum "$src_dir/$source_name" | awk '{print $1}')"
    done
    printf 'PHONE_ACCESSED=false\n'
    printf 'PACKAGE_INSTALLED=false\n'
  } >"$output_dir/manifest.env"
  chmod 0600 "$output_dir/manifest.env"
  printf 'hexagonrpcd %s complete: %s\n' "$mode" "$topdir"
  exit 0
fi

build_root=$(mktemp -d "${TMPDIR:-/tmp}/hexagonrpcd-build.XXXXXXXX")
install -d -m 0700 "$build_root/BUILD" "$build_root/BUILDROOT"
trap 'rm -rf -- "$build_root" "$restage_dir"' EXIT

rpmbuild -ba \
  --define "_topdir $topdir" \
  --define "_builddir $build_root/BUILD" \
  --define "_buildrootdir $build_root/BUILDROOT" \
  "$topdir/SPECS/hexagonrpcd.spec"

identity_suffix=
if [ -n "${LUMA_STAGING_ID:-}" ]; then
  identity_suffix="^staging.$LUMA_STAGING_ID"
fi
rpm_path=$(find "$topdir/RPMS/aarch64" -maxdepth 1 -type f -name 'hexagonrpcd-0-0.1.20261206git598b591*.aarch64.rpm' -print -quit)
srpm_path=$(find "$topdir/SRPMS" -maxdepth 1 -type f -name 'hexagonrpcd-0-0.1.20261206git598b591*.src.rpm' -print -quit)
[ -n "$rpm_path" ] || die 'expected AArch64 RPM was not produced'
[ -n "$srpm_path" ] || die 'expected source RPM was not produced'

nevra=$(rpm -qp --qf '%{NAME}-%{EVR}.%{ARCH}\n' "$rpm_path")
case "$nevra" in
  hexagonrpcd-0-0.1.20261206git598b591.fc44${identity_suffix}.aarch64) ;;
  *) die "unexpected RPM identity: $nevra" ;;
esac

payload_dir=$output_dir/payload
install -d -m 0700 "$payload_dir"
{ rpm2cpio "$rpm_path" || [ $? -eq 141 ]; } | (cd "$payload_dir" && cpio -idm --quiet)
[ -x "$payload_dir/usr/bin/hexagonrpcd" ] ||
  die 'hexagonrpcd binary is missing from the payload'
udevrulesdir=$(rpm --eval '%{_udevrulesdir}')
[ -f "$payload_dir$udevrulesdir/10-fastrpc.rules" ] ||
  die "10-fastrpc.rules is missing from the payload at $udevrulesdir"
sysusersdir=$(rpm --eval '%{_sysusersdir}')
[ -f "$payload_dir$sysusersdir/hexagonrpcd.conf" ] ||
  die "hexagonrpcd.conf is missing from the payload at $sysusersdir"
# Validate the shipped sysusers fragment with the real tool.
if command -v systemd-sysusers >/dev/null; then
  systemd-sysusers --dry-run "$payload_dir$sysusersdir/hexagonrpcd.conf" >/dev/null 2>&1 ||
    die 'shipped hexagonrpcd.conf fails systemd-sysusers --dry-run validation'
fi
grep -q 'OWNER="fastrpc"' "$payload_dir$udevrulesdir/10-fastrpc.rules" ||
  die '10-fastrpc.rules is missing the fastrpc OWNER assignment'
unitdir=$(rpm --eval '%{_unitdir}')
for unit in hexagonrpcd-adsp-rootpd.service hexagonrpcd-adsp-sensorspd.service hexagonrpcd-sdsp.service; do
  [ -f "$payload_dir$unitdir/$unit" ] || die "missing unit in payload: $unit"
done

{
  printf 'LUMA_HEXAGONRPCD_BUILD_VERSION=1\n'
  printf 'MODE=build\n'
  printf 'UPSTREAM_COMMIT=598b591ae9da6a6cfe2ca5ea78998019ca6395ea\n'
  printf 'SOURCE_URL=%s\n' "$source_url"
  printf 'SOURCE_SHA256=%s\n' "$source_sha256"
  printf 'PATCH_SERIES_VERIFIED=true\n'
  printf 'SYSUSERS_SYNTAX_VERIFIED=true\n'
  printf 'FEDORA_RELEASE=44\n'
  printf 'ARCHITECTURE=aarch64\n'
  printf 'SPEC_SHA256=%s\n' "$(sha256sum "$spec_file" | awk '{print $1}')"
  printf 'STAGED_TAR_SHA256=%s\n' "$(sha256sum "$topdir/SOURCES/hexagonrpc.tar" | awk '{print $1}')"
  for patch_name in "${patches[@]}"; do
    printf 'PATCH_SHA256:%s=%s\n' "$patch_name" "$(sha256sum "$patch_dir/$patch_name" | awk '{print $1}')"
  done
  for source_name in "${sources[@]}"; do
    printf 'SOURCE_SHA256:%s=%s\n' "$source_name" "$(sha256sum "$src_dir/$source_name" | awk '{print $1}')"
  done
  printf 'RPM_FILENAME=%s\n' "$(basename "$rpm_path")"
  printf 'RPM_SHA256=%s\n' "$(sha256sum "$rpm_path" | awk '{print $1}')"
  printf 'SRPM_FILENAME=%s\n' "$(basename "$srpm_path")"
  printf 'SRPM_SHA256=%s\n' "$(sha256sum "$srpm_path" | awk '{print $1}')"
  printf 'PHONE_ACCESSED=false\n'
  printf 'PACKAGE_INSTALLED=false\n'
} >"$output_dir/manifest.env"
chmod 0600 "$output_dir/manifest.env"

printf 'Offline reatoll hexagonrpcd package built: %s\n' "$rpm_path"
printf 'No phone was accessed. Package installation remains unauthorized.\n'
