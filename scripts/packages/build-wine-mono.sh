#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# wine-mono (noarch, x86_64 images): the Wine project's release in place of
# Fedora's. packaging/rpm/wine-mono.spec has the reasons.

set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
archive=wine-mono-11.3.0-x86.tar.xz
archive_url=https://dl.winehq.org/wine/wine-mono/11.3.0/$archive
# The same archive as in patches/luma-wine/sources.txt.
archive_sha256=54a1b0111c3fe4b785eae688af94d27e64995707ad648b6fee8000381b80d298

for tool in curl mktemp podman sha256sum; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'error: required wine-mono build tool is missing: %s\n' "$tool" >&2
    exit 1
  }
done
[ "$(uname -s)" = Linux ] && [ "${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}" = x86_64 ] || {
  printf 'error: build wine-mono on Linux/x86_64; on ARM it comes with luma-wine\n' >&2
  exit 1
}
export LUMA_RPM_BUILDER_ARCHITECTURE=x86_64

cache_dir="$repo_root/build/cache/wine-mono"
output_dir="$repo_root/build/packages/wine-mono"
mkdir -p "$cache_dir" "$output_dir"
[ -f "$cache_dir/$archive" ] || curl -fL --retry 3 -o "$cache_dir/$archive" "$archive_url"
printf '%s  %s\n' "$archive_sha256" "$cache_dir/$archive" | sha256sum --check --status || {
  printf 'error: checksum mismatch: %s\n' "$archive" >&2
  exit 1
}

work_dir=$(mktemp -d "$output_dir/work.XXXXXX")
trap 'rm -rf "$work_dir"' EXIT INT TERM
mkdir -p "$work_dir"/{BUILD,BUILDROOT,RPMS,SOURCES,SPECS,SRPMS}
install -m 0644 "$cache_dir/$archive" "$repo_root/packaging/wine-mono/COPYING" "$work_dir/SOURCES/"
install -m 0644 "$repo_root/packaging/rpm/wine-mono.spec" "$work_dir/SPECS/"

"$repo_root/scripts/packages/run-in-rpm-builder.sh" \
  "$work_dir" "$FEDORA_RPM_BUILD_CONTAINER" '
    set -euo pipefail
    dnf5 -q -y install rpm-build util-linux xz
    rpmbuild -ba --define "_topdir $PWD" SPECS/wine-mono.spec
  '

rm -rf "$output_dir/RPMS" "$output_dir/SRPMS"
install -d -m 0755 "$output_dir/RPMS/noarch" "$output_dir/SRPMS"
install -m 0644 "$work_dir"/RPMS/noarch/*.rpm "$output_dir/RPMS/noarch/"
install -m 0644 "$work_dir"/SRPMS/*.src.rpm "$output_dir/SRPMS/"
( cd "$output_dir" && find RPMS SRPMS -type f -name '*.rpm' -exec sha256sum {} + | sort >SHA256SUMS )
printf 'wine-mono packages: %s\n' "$output_dir"
