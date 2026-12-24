#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build luma-lpac natively on Fedora 44 (x86_64 or aarch64), as root: the test
# plays the peer the driver accepts, a root-owned socket.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
commit=3ff35594ec15062a3ed10c3da1c26eb0a13390b8
tar_sha256=ffa9b3692709a28db018869bd94ffd00db7cd737594b772c27a1979b2c6addb9
output_dir=${1:-$repo_root/build/packages/luma-lpac/$(uname -m)}
die() { printf 'error: %s\n' "$*" >&2; exit 1; }
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}:${VERSION_ID:-}" = fedora:44 ] || die 'Fedora 44 builder required'
[ "$(id -u)" = 0 ] || die 'run as root in a build container'
[ ! -e "$output_dir" ] || die "output already exists: $output_dir"
topdir=$output_dir/rpmbuild
install -d "$topdir"/{SOURCES,SPECS} "$output_dir"/{RPMS,SRPMS}
source_tree=$(mktemp -d)
trap 'rm -rf "$source_tree"' EXIT
git -C "$source_tree" init -q
git -C "$source_tree" fetch -q --depth 1 https://github.com/estkme-group/lpac.git "$commit"
tarball=$topdir/SOURCES/lpac-$commit.tar
git -C "$source_tree" archive --format=tar --prefix="lpac-$commit/" -o "$tarball" "$commit"
echo "$tar_sha256  $tarball" | sha256sum -c --quiet || die 'lpac source differs from the pin'
gzip -n "$tarball"
install -m 0644 "$repo_root"/patches/lpac/* "$topdir/SOURCES/"
install -m 0644 "$repo_root/packaging/rpm/luma-lpac.spec" "$topdir/SPECS/"
dnf5 -y builddep "$topdir/SPECS/luma-lpac.spec"
rpmbuild -ba --define "_topdir $topdir" "$topdir/SPECS/luma-lpac.spec"
find "$topdir/RPMS" -name '*.rpm' -exec install -m 0644 -t "$output_dir/RPMS" {} +
find "$topdir/SRPMS" -name '*.rpm' -exec install -m 0644 -t "$output_dir/SRPMS" {} +
(cd "$output_dir" && sha256sum RPMS/*.rpm SRPMS/*.rpm >SHA256SUMS && cat SHA256SUMS)
