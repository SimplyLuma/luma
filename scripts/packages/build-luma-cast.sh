#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build the architecture-independent luma-cast and luma-cast-loopback RPMs.
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

[ "$(uname -s)" = Linux ] || { printf 'error: build luma-cast on a Fedora Linux builder\n' >&2; exit 1; }
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

output_dir="$repo_root/build/packages/luma-cast"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
source_dir="$work_dir/luma-cast"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$source_dir"
# The service and its test backend; protocol backends (backends/googlecast,
# airplay, miracast) are packaged by their own specs.
cp -R "$repo_root/src/luma-cast/luma_cast" "$repo_root/src/luma-cast/bin" "$repo_root/src/luma-cast/data" \
  "$repo_root/src/luma-cast/LICENSES" "$repo_root/src/luma-cast/meson.build" "$source_dir/"
mkdir -p "$source_dir/backends" "$source_dir/tests"
cp -R "$repo_root/src/luma-cast/backends/loopback" "$source_dir/backends/"
# test_googlecast.py runs in luma-cast-googlecast's %check, next to the backend it imports.
for test in "$repo_root"/tests/luma-cast/test_*.py; do
  [ "$(basename "$test")" = test_googlecast.py ] || cp "$test" "$source_dir/tests/"
done
cp "$repo_root/config/shared/design-tokens.json" "$source_dir/tests/"
find "$source_dir" -type d -name __pycache__ -prune -exec rm -rf {} +
source_date_epoch=${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct HEAD)}
tar -C "$work_dir" --sort=name --mtime="@$source_date_epoch" --owner=0 --group=0 \
  --numeric-owner -cf - luma-cast | gzip -n >"$rpmbuild_dir/SOURCES/luma-cast.tar.gz"
install -m 0644 "$repo_root/packaging/rpm/luma-cast.spec" "$rpmbuild_dir/SPECS/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$builder_container" "
    set -euo pipefail
    dnf5 -q -y install --allowerasing meson ninja-build python3-devel rpm-build systemd-rpm-macros \
      glib2-devel python3-gobject python3-cairo gstreamer1-plugins-base gstreamer1-plugins-good
    rpmbuild -ba --define \"_topdir \$PWD\" SPECS/luma-cast.spec
  "

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
printf 'luma-cast RPMs: %s\n' "$output_dir/RPMS/noarch"
