#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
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
name=luma-thumbnails-0.1.0
output_dir="$repo_root/build/packages/luma-thumbnails"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT
mkdir -p "$work_dir"/rpmbuild/{SOURCES,SPECS}
cp -a "$repo_root/src/luma-thumbnails" "$work_dir/$name"
install -m0644 "$repo_root/LICENSE.md" "$work_dir/$name/"
tar -czf "$work_dir/rpmbuild/SOURCES/$name.tar.gz" -C "$work_dir" "$name"
install -m0644 "$repo_root/packaging/rpm/luma-thumbnails.spec" "$work_dir/rpmbuild/SPECS/"
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$work_dir/rpmbuild" "$builder_container" '
  set -euo pipefail
  dnf5 -y install rpm-build dnf5-plugins
  dnf5 -y builddep SPECS/luma-thumbnails.spec
  rpmbuild -ba --define "_topdir $PWD" SPECS/luma-thumbnails.spec
'
mkdir -p "$output_dir"
cp -a "$work_dir/rpmbuild/RPMS" "$work_dir/rpmbuild/SRPMS" "$output_dir/"
