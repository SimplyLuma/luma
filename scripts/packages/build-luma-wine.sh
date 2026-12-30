#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Windows programs on ARM: fex-emu-wine (the translator) and luma-wine (Wine),
# built from the upstream sources named in patches/luma-wine/sources.txt.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"

for tool in curl mktemp podman sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required Windows runtime build tool is missing: %s\n' "$tool" >&2
    exit 1
  }
done
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
[ "$(uname -s)" = Linux ] && [ "$architecture" = aarch64 ] || {
  printf 'error: build the Windows runtime on Linux/aarch64; x86_64 uses the Wine of Fedora\n' >&2
  exit 1
}
export LUMA_RPM_BUILDER_ARCHITECTURE=$architecture

cache_dir="$repo_root/build/cache/luma-wine"
output_dir="$repo_root/build/packages/luma-wine/$architecture"
mkdir -p "$cache_dir" "$output_dir"
work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
mkdir -p "$work_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}

while read -r sha256 name url; do
  case $sha256 in ''|'#'*) continue ;; esac
  [ -f "$cache_dir/$name" ] || curl -fL --retry 3 -o "$cache_dir/$name" "$url"
  printf '%s  %s\n' "$sha256" "$cache_dir/$name" | sha256sum --check --status || {
    printf 'error: checksum mismatch: %s\n' "$name" >&2
    exit 1
  }
  install -m 0644 "$cache_dir/$name" "$work_dir/SOURCES/$name"
done <"$repo_root/patches/luma-wine/sources.txt"
install -m 0644 "$repo_root"/patches/luma-wine/*.patch "$repo_root"/patches/luma-wine/{make-template.py,varargs-exit-thunk.S} \
  "$repo_root/src/luma-relay/windows/luma-start.c" "$work_dir/SOURCES/"
install -m 0644 "$repo_root/packaging/rpm/fex-emu-wine.spec" "$repo_root/packaging/rpm/luma-wine.spec" \
  "$work_dir/SPECS/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$work_dir" "$FEDORA_RPM_BUILD_CONTAINER_AARCH64" '
    set -euo pipefail
    dnf5 -y install rpm-build dnf5-plugins cpio
    # Not on the mounted folder: hundreds of thousands of small files.
    work=$(mktemp -d /var/tmp/luma-wine.XXXXXX)
    cp -a SPECS SOURCES "$work/"
    build() {
      dnf5 -y builddep "$work/SPECS/$1.spec"
      rpmbuild -ba --define "_topdir $work" "$work/SPECS/$1.spec"
      rm -rf "$work/BUILD"
    }
    build fex-emu-wine
    dnf5 -y install "$work"/RPMS/aarch64/fex-emu-wine-*.rpm
    build luma-wine
    cp -r --no-preserve=ownership "$work/RPMS" "$work/SRPMS" .
    rm -rf "$work"
  '

rm -rf "$output_dir/RPMS" "$output_dir/SRPMS"
mkdir -p "$output_dir/RPMS" "$output_dir/SRPMS"
find "$work_dir/RPMS" -type f -name '*.rpm' -exec install -m 0644 {} "$output_dir/RPMS/" \;
find "$work_dir/SRPMS" -type f -name '*.src.rpm' -exec install -m 0644 {} "$output_dir/SRPMS/" \;
for nevra in "$LUMA_WINE_AARCH64_NEVRA" "$LUMA_WINE_MONO_NEVRA" "$FEX_EMU_WINE_AARCH64_NEVRA"; do
  [ -f "$output_dir/RPMS/$nevra.rpm" ] || {
    printf 'error: the build did not make the pinned package: %s\n' "$nevra" >&2
    exit 1
  }
done
( cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS )
printf 'Luma Windows runtime packages: %s\n' "$output_dir"
