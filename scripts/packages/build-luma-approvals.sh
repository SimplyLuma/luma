#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Build luma-approvals (join, Beam, Nearby and pairing approvals for sessions
# without Luma's shell; Python with an embedded-interpreter launcher) as an RPM
# for the target architecture, from a tree whose releases are written
# (scripts/os/release-at-merge.py candidate).

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

for tool in mktemp podman sha256sum tar; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required approvals build tool is missing: %s\n' "$tool" >&2
    exit 1
  }
done

[ "$(uname -s)" = Linux ] || {
  printf 'error: build the approvals RPM on a Fedora Linux builder\n' >&2
  exit 1
}

architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 ;;
  *) printf 'error: unsupported approvals build architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

output_dir="$repo_root/build/packages/luma-approvals"
mkdir -p "$(dirname "$output_dir")"
work_dir=$(mktemp -d "$output_dir.work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
source_dir="$work_dir/luma-approvals"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS} "$source_dir"
cp -R "$repo_root/src/luma-approvals/." "$source_dir/"
install -m 0644 "$repo_root/LICENSE.md" "$source_dir/LICENSE.md"
find "$source_dir" -type d -name __pycache__ -prune -exec rm -rf {} +
# CI checkouts belong to another uid than the job container user.
source_date_epoch=${SOURCE_DATE_EPOCH:-$(git -c safe.directory="$repo_root" -C "$repo_root" log -1 --format=%ct HEAD)}
tar -C "$work_dir" --sort=name --mtime="@$source_date_epoch" --owner=0 --group=0 \
  --numeric-owner -cf - luma-approvals | gzip -n >"$rpmbuild_dir/SOURCES/luma-approvals.tar.gz"
if grep -q '@RELEASE' "$repo_root/packaging/rpm/luma-approvals.spec"; then
  printf 'error: luma-approvals.spec still carries @RELEASE tokens; run scripts/os/release-at-merge.py candidate first\n' >&2
  exit 1
fi
install -m 0644 "$repo_root/packaging/rpm/luma-approvals.spec" "$rpmbuild_dir/SPECS/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" "$builder_container" "
    set -euo pipefail
    dnf5 -q -y install --allowerasing \
      bash gcc meson ninja-build python3-devel rpm-build systemd-rpm-macros
    rpmbuild -ba --define \"_topdir \$PWD\" SPECS/luma-approvals.spec
  "

rm -rf "$output_dir"
install -d -m 0755 "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
install -m 0644 "$rpmbuild_dir"/RPMS/"$architecture"/*.rpm "$output_dir/RPMS/$architecture/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.rpm "$output_dir/SRPMS/"
(
  cd "$output_dir"
  find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS
)

printf 'Approvals packages: %s\n' "$output_dir"
