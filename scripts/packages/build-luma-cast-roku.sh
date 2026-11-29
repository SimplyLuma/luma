#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Build the noarch luma-cast-roku RPM in the Fedora 44 builder.
#   scripts/packages/build-luma-cast-roku.sh   (RPMs in build/packages/luma-cast-roku)
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

[ "$(uname -s)" = Linux ] || { printf 'error: build luma-cast-roku on a Fedora Linux builder\n' >&2; exit 1; }
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

name=luma-cast-roku
spec="$repo_root/packaging/rpm/$name.spec"
version=$(awk '/^Version:/ {print $2; exit}' "$spec")
output_dir="$repo_root/build/packages/$name"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
src="$work_dir/$name-$version"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$src/LICENSES"
cp -R "$repo_root/src/luma-cast/backends/roku" "$src/"
cp "$repo_root/src/luma-cast/LICENSES/MPL-2.0.txt" "$src/LICENSES/"
find "$src" -type d -name __pycache__ -prune -exec rm -rf {} +
source_date_epoch=${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct HEAD)}
tar -C "$work_dir" --sort=name --mtime="@$source_date_epoch" --owner=0 --group=0 \
  --numeric-owner -cf - "$name-$version" | gzip -n >"$rpmbuild_dir/SOURCES/$name-$version.tar.gz"
install -m 0644 "$spec" "$rpmbuild_dir/SPECS/"

# BuildRequires luma-cast-backend-common (%check imports it): the given RPM, the pinned one
# staged under build/packages/luma-cast-dlna, or one built from this tree.
common_rpm=${LUMA_CAST_BACKEND_COMMON_RPM:-$repo_root/build/packages/luma-cast-dlna/RPMS/noarch/$LUMA_CAST_BACKEND_COMMON_NEVRA.rpm}
if [ ! -f "$common_rpm" ]; then
  bash "$repo_root/scripts/packages/build-luma-cast-dlna.sh"
  common_rpm=$(ls "$repo_root"/build/packages/luma-cast-dlna/RPMS/noarch/luma-cast-backend-common-*.rpm)
fi
mkdir -p "$rpmbuild_dir/deps" && cp "$common_rpm" "$rpmbuild_dir/deps/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$builder_container" "
    set -euo pipefail
    dnf5 -q -y install --allowerasing rpm-build dnf5-plugins
    dnf5 -q -y install ./deps/*.rpm
    dnf5 -q -y builddep --allowerasing SPECS/$name.spec
    rpmbuild -ba --define \"_topdir \$PWD\" SPECS/$name.spec
  "

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(cd "$output_dir" && sha256sum RPMS/*/*.rpm SRPMS/*.rpm >SHA256SUMS)
printf '%s RPMs: %s\n' "$name" "$output_dir/RPMS/noarch"
