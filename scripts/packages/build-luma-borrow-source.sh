#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Make the luma-borrow source archive: src/luma-borrow and the luma-hop-net crate it links, at the paths they have in
# the repository, and every dependency vendored at the versions and checksums in Cargo.lock, so the RPM builds offline.
# Needs cargo and network access for the download; run it in the RPM builder.
set -euo pipefail

if [ "$#" -ne 1 ]; then
  printf 'usage: %s OUTPUT.tar.gz\n' "$0" >&2
  exit 2
fi
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
output=$(realpath -m "$1")
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir "$work/luma-borrow"
(cd "$repo_root" && tar --exclude=target --exclude=vendor --exclude=__pycache__ --exclude=src/luma-borrow/rig -cf - LICENSE.md docs/borrow src/luma-borrow src/luma-hop-net) | tar -C "$work/luma-borrow" -xf -
crate="$work/luma-borrow/src/luma-borrow/daemon"
[ -f "$crate/Cargo.lock" ] || { printf 'error: Cargo.lock is missing; the archive must pin every crate\n' >&2; exit 1; }
mkdir -p "$crate/.cargo"
(cd "$crate" && cargo vendor --locked --versioned-dirs vendor > .cargo/config.toml)
# A vendor step that fetched nothing is a failure, not an empty archive.
crates=$(find "$crate/vendor" -mindepth 1 -maxdepth 1 -type d | wc -l)
locked=$(grep -c '^source = "registry' "$crate/Cargo.lock")
if [ "$crates" -lt "$locked" ] || [ "$crates" -eq 0 ]; then
  printf 'error: vendored %s crates but Cargo.lock names %s from the registry\n' "$crates" "$locked" >&2
  exit 1
fi
grep -q 'vendored-sources' "$crate/.cargo/config.toml" || { printf 'error: cargo vendor wrote no source replacement\n' >&2; exit 1; }
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$work" -czf "$output" luma-borrow
printf 'vendored %s crates\n' "$crates"
sha256sum "$output"
