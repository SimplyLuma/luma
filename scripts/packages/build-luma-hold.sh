#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build luma-hold (apps stay open while the desktop changes) from locked, vendored source.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture
output_dir="$repo_root/build/packages/luma-hold"
mkdir -p "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
tar -C "$repo_root/src" --exclude=target --exclude=vendor --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner \
  -czf "$rpmbuild_dir/SOURCES/luma-hold.tar.gz" luma-hold
install -m 0644 "$repo_root/LICENSE.md" "$rpmbuild_dir/SOURCES/"
install -m 0644 "$repo_root/packaging/rpm/luma-hold.spec" "$rpmbuild_dir/SPECS/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$rpmbuild_dir" "$builder_container" '
  set -euo pipefail
  dnf5 -q -y install cargo rust gcc rpm-build cargo-rpm-macros
  # every dependency at the version and checksum in Cargo.lock, so the package builds offline
  tar -xzf SOURCES/luma-hold.tar.gz
  (cd luma-hold && cargo vendor --locked vendor >/dev/null)
  crates=$(find luma-hold/vendor -mindepth 1 -maxdepth 1 -type d | wc -l)
  [ "$crates" -ge "$(grep -c "^source = \"registry" luma-hold/Cargo.lock)" ] || { echo "error: crates are missing" >&2; exit 1; }
  tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C luma-hold -czf SOURCES/luma-hold-vendor.tar.gz vendor
  dnf5 -q -y builddep SPECS/luma-hold.spec
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-hold.spec
'
install -d "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir/RPMS/$architecture"/luma-hold-*.rpm "$output_dir/RPMS/$architecture/"
install -m 0644 "$rpmbuild_dir/SRPMS"/luma-hold-*.src.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf 'luma-hold packages: %s\n' "$output_dir"
