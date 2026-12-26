#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build luma-borrow (windows of one computer on another) from locked, vendored source.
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
output_dir="$repo_root/build/packages/luma-borrow"
mkdir -p "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$rpmbuild_dir/source-repo"/{src,docs,scripts/packages}
cp -R "$repo_root/src/luma-borrow" "$repo_root/src/luma-hop-net" "$rpmbuild_dir/source-repo/src/"
cp -R "$repo_root/docs/borrow" "$rpmbuild_dir/source-repo/docs/"
install -m 0644 "$repo_root/LICENSE.md" "$rpmbuild_dir/source-repo/"
install -m 0755 "$repo_root/scripts/packages/build-luma-borrow-source.sh" "$rpmbuild_dir/source-repo/scripts/packages/"
install -m 0644 "$repo_root/packaging/rpm/luma-borrow.spec" "$rpmbuild_dir/SPECS/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$rpmbuild_dir" "$builder_container" '
  set -euo pipefail
  dnf5 -q -y install cargo rust gcc rpm-build
  source-repo/scripts/packages/build-luma-borrow-source.sh "$PWD/SOURCES/luma-borrow.tar.gz"
  dnf5 -q -y builddep SPECS/luma-borrow.spec
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-borrow.spec
'
install -d "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir/RPMS/$architecture"/luma-borrow-*.rpm "$output_dir/RPMS/$architecture/"
install -m 0644 "$rpmbuild_dir/SRPMS"/luma-borrow-*.src.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf 'luma-borrow packages: %s\n' "$output_dir"
