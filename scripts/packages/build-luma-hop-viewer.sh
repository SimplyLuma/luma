#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build the Hop viewer (org.projectluma.Hop) RPM natively for x86_64 or aarch64 against the exact pinned Luma
# developer platform (LumaUI-1), from a tree whose releases are written (release-at-merge.py candidate).
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
. "$repo_root/config/desktop/inputs.env"

[ "$(uname -s)" = Linux ] || { printf 'error: build luma-hop-viewer on a Fedora Linux builder\n' >&2; exit 1; }
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
[ "$architecture" = "$(uname -m)" ] || { printf 'error: the Hop viewer needs a native builder\n' >&2; exit 1; }
case "$architecture" in
  x86_64) builder_container=$FEDORA_RPM_BUILD_CONTAINER platform_nevra=$LUMA_DEVELOPER_PLATFORM_X86_64_NEVRA
          expected=$LUMA_HOP_VIEWER_NEVRA ;;
  aarch64) builder_container=$FEDORA_RPM_BUILD_CONTAINER_AARCH64 platform_nevra=$LUMA_DEVELOPER_PLATFORM_AARCH64_NEVRA
           expected=$LUMA_HOP_VIEWER_AARCH64_NEVRA ;;
  *) printf 'error: unsupported Hop viewer architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

name=luma-hop-viewer
spec="$repo_root/packaging/rpm/$name.spec"
version=$(awk '/^Version:/ {print $2; exit}' "$spec")
if grep -q '@RELEASE' "$spec"; then
  printf 'error: %s still carries @RELEASE tokens; run scripts/os/release-at-merge.py candidate first\n' "$spec" >&2
  exit 1
fi
platform="$repo_root/build/packages/luma-developer-platform/$architecture/RPMS/$platform_nevra.rpm"
platform_devel="$repo_root/build/packages/luma-developer-platform/$architecture/RPMS/${platform_nevra/luma-developer-platform-/luma-developer-platform-devel-}.rpm"
for rpm in "$platform" "$platform_devel"; do
  [ -f "$rpm" ] || { printf 'error: build the exact pinned Luma platform first: %s\n' "$rpm" >&2; exit 1; }
  [ "$(rpm -qp --qf '%{NVRA}' "$rpm")" = "$(basename "$rpm" .rpm)" ] || {
    printf 'error: %s does not carry the NEVRA its name says\n' "$rpm" >&2; exit 1; }
done

output_dir="$repo_root/build/packages/$name"
mkdir -p "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
rpmbuild_dir="$work_dir/rpmbuild"
src="$work_dir/$name-$version"
mkdir -p "$rpmbuild_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS,dependencies} "$src/LICENSES"
cp -R "$repo_root/src/luma-hop-viewer/." "$src/"
install -m 0644 "$repo_root/LICENSE.md" "$src/LICENSE.md"
install -m 0644 "$repo_root/LICENSES/Apache-2.0.txt" "$src/LICENSES/"
find "$src" -type d \( -name build -o -name __pycache__ \) -prune -exec rm -rf {} +
source_date_epoch=${SOURCE_DATE_EPOCH:-$(git -C "$repo_root" log -1 --format=%ct HEAD)}
tar -C "$work_dir" --sort=name --mtime="@$source_date_epoch" --owner=0 --group=0 \
  --numeric-owner -cf - "$name-$version" | gzip -n >"$rpmbuild_dir/SOURCES/$name-$version.tar.gz"
install -m 0644 "$spec" "$rpmbuild_dir/SPECS/"
install -m 0644 "$platform" "$platform_devel" "$rpmbuild_dir/dependencies/"

export LUMA_RPM_BUILDER_NAME=${LUMA_RPM_BUILDER_NAME:-luma-hop-viewer-rpm-builder-f44}
"$repo_root/scripts/packages/run-in-rpm-builder.sh" "$rpmbuild_dir" "$builder_container" "
  set -euo pipefail
  dnf5 -q -y --setopt=install_weak_deps=False install rpm-build dnf5-plugins dependencies/*.rpm
  dnf5 -q -y builddep SPECS/$name.spec
  rpmbuild -ba --define \"_topdir \$PWD\" SPECS/$name.spec
"

rpm="$rpmbuild_dir/RPMS/$architecture/$expected.rpm"
srpm=$(find "$rpmbuild_dir/SRPMS" -name "$name-$version-*.src.rpm" -print -quit)
[ -f "$rpm" ] && [ -n "$srpm" ] || { printf 'error: expected %s and its SRPM\n' "$expected" >&2; exit 1; }
[ "$(rpm -qp --qf '%{NAME}-%{VERSION}-%{RELEASE}.%{ARCH}' "$rpm")" = "$expected" ] || {
  printf 'error: Hop viewer RPM header differs from its admitted pin\n' >&2; exit 1; }
install -d "$output_dir/RPMS/$architecture" "$output_dir/SRPMS"
for artifact in "$rpm" "$srpm"; do
  case "$artifact" in
    *.src.rpm) destination="$output_dir/SRPMS/$(basename "$artifact")" ;;
    *) destination="$output_dir/RPMS/$architecture/$(basename "$artifact")" ;;
  esac
  if [ -e "$destination" ]; then
    cmp -s "$artifact" "$destination" || { printf 'error: refusing to replace existing artifact identity\n' >&2; exit 1; }
  else
    install -m 0644 "$artifact" "$destination"
  fi
done
(cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS)
printf 'Hop viewer packages: %s\n' "$output_dir"
