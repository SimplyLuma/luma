#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Fetch the pycrdt sdist from PyPI (checked against its pinned SHA-256) and
# make the archive of every crate its Cargo.lock names, vendored at the locked
# versions and checksums, so packaging/rpm/python-pycrdt.spec builds offline.
# Needs cargo, curl and network access; run it in the RPM builder.
#
#   build-python-pycrdt-source.sh SOURCES_DIR
set -euo pipefail

version=0.14.13
sdist_sha256=cbed47427bf9d6f9dd77763749354a7d991f55581d6b917f2823c03095d55988

if [ "$#" -ne 1 ]; then
  printf 'usage: %s SOURCES_DIR\n' "$0" >&2
  exit 2
fi
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
spec_version=$(sed -n 's/^Version:[[:space:]]*\([^[:space:]]*\).*/\1/p' "$repo_root/packaging/rpm/python-pycrdt.spec")
[ "$spec_version" = "$version" ] || {
  printf 'error: python-pycrdt.spec is at %s; pin its sdist here\n' "$spec_version" >&2; exit 1;
}
sources=$(realpath -m "$1")
mkdir -p "$sources"
sdist="$sources/pycrdt-$version.tar.gz"
if ! printf '%s  %s\n' "$sdist_sha256" "$sdist" | sha256sum --check --status 2>/dev/null; then
  curl -fsSL --retry 3 -o "$sdist.partial" \
    "https://files.pythonhosted.org/packages/source/p/pycrdt/pycrdt-$version.tar.gz"
  printf '%s  %s\n' "$sdist_sha256" "$sdist.partial" | sha256sum --check --status || {
    printf 'error: the pycrdt %s sdist does not match its pinned SHA-256\n' "$version" >&2; exit 1;
  }
  mv "$sdist.partial" "$sdist"
fi

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar -C "$work" -xzf "$sdist"
source_dir="$work/pycrdt-$version"
[ -f "$source_dir/Cargo.lock" ] || { printf 'error: the sdist has no Cargo.lock\n' >&2; exit 1; }
(cd "$source_dir" && cargo vendor --locked --versioned-dirs vendor >/dev/null)
# A vendor step that fetched nothing is a failure, not an empty archive.
crates=$(find "$source_dir/vendor" -mindepth 1 -maxdepth 1 -type d | wc -l)
locked=$(grep -c '^source = "registry' "$source_dir/Cargo.lock")
if [ "$crates" -lt "$locked" ] || [ "$crates" -eq 0 ]; then
  printf 'error: vendored %s crates but Cargo.lock names %s from the registry\n' "$crates" "$locked" >&2
  exit 1
fi
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$source_dir" -cf - vendor |
  gzip -n >"$sources/pycrdt-$version-vendor.tar.gz"
printf 'vendored %s crates\n' "$crates"
(cd "$sources" && sha256sum "pycrdt-$version.tar.gz" "pycrdt-$version-vendor.tar.gz")
