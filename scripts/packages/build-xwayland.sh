#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

for tool in cpio curl mktemp patch podman rpm2cpio sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required Xwayland build tool is missing: %s\n' "$tool" >&2
    exit 1
  }
done

if [ "$(uname -s)" != Linux ]; then
  printf 'error: build the Luma Xwayland RPM on a Linux builder\n' >&2
  exit 1
fi

architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64)
    builder_container=$FEDORA_RPM_BUILD_CONTAINER
    package_nevra=$XWAYLAND_NEVRA
    ;;
  aarch64)
    builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64
    package_nevra=${XWAYLAND_NEVRA%.x86_64}.aarch64
    ;;
  *)
    printf 'error: unsupported Xwayland target architecture: %s\n' "$architecture" >&2
    exit 1
    ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

cache_dir="$repo_root/build/cache/srpm"
output_dir="$repo_root/build/packages/xwayland"
mkdir -p "$cache_dir" "$output_dir"

srpm_name=xorg-x11-server-Xwayland-24.1.13-1.fc44.src.rpm
srpm_url=https://kojipkgs.fedoraproject.org/packages/xorg-x11-server-Xwayland/24.1.13/1.fc44/src/$srpm_name
srpm_sha256=87b121967f3f3d3ed0e2c8250e9dc657d2d802850eb88ce71bd3d45bf7d2e7d3
srpm="$cache_dir/$srpm_name"
if [ ! -f "$srpm" ]; then
  curl -fL --retry 3 -o "$srpm" "$srpm_url"
fi

printf '%s  %s\n' "$srpm_sha256" "$srpm" | sha256sum --check --status || {
  printf 'error: Xwayland source RPM checksum mismatch\n' >&2
  exit 1
}

work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
rpmbuild_dir="$work_dir/rpmbuild"
mkdir -p "$rpmbuild_dir/BUILD" "$rpmbuild_dir/BUILDROOT" \
  "$rpmbuild_dir/RPMS" "$rpmbuild_dir/SOURCES" \
  "$rpmbuild_dir/SPECS" "$rpmbuild_dir/SRPMS"

(
  cd "$work_dir"
  rpm2cpio "$srpm" >payload.cpio
  cpio -idm --quiet <payload.cpio
  rm payload.cpio
)

mv "$work_dir/xorg-x11-server-Xwayland.spec" "$rpmbuild_dir/SPECS/"
find "$work_dir" -maxdepth 1 -type f -exec mv -t "$rpmbuild_dir/SOURCES" {} +
install -m 0644 "$repo_root"/patches/xwayland/0001-*.patch "$rpmbuild_dir/SOURCES/"

(
  cd "$rpmbuild_dir/SPECS"
  patch --batch --forward --fuzz=0 -p1 \
    <"$repo_root/patches/xwayland/0000-luma-fedora-spec.patch"
)

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$rpmbuild_dir" \
  "$builder_container" '
    set -euo pipefail
    dnf5 -y install rpm-build dnf5-plugins
    dnf5 -y builddep SPECS/xorg-x11-server-Xwayland.spec
    rpmbuild -ba --define "_topdir $PWD" SPECS/xorg-x11-server-Xwayland.spec
  '

stable_rpms="$output_dir/RPMS/$architecture"
stable_srpms="$output_dir/SRPMS"
rm -rf "$stable_rpms" "$stable_srpms" "$output_dir/SHA256SUMS"
install -d -m 0755 "$stable_rpms" "$stable_srpms"
install -m 0644 "$rpmbuild_dir/RPMS/$architecture/$package_nevra.rpm" "$stable_rpms/"
install -m 0644 "$rpmbuild_dir"/SRPMS/*.src.rpm "$stable_srpms/"

(
  cd "$output_dir"
  find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS
)

printf 'Luma Xwayland packages: %s\n' "$output_dir"
