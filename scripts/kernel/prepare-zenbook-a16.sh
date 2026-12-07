#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Unpack Linux 7.3.6 and the pinned A16 series (config/kernel/zenbook-a16-7.3.json),
# apply the series in order and require the recorded source tree, then apply
# Luma's patches (luma_patches) and require their recorded tree.
# usage: prepare-zenbook-a16.sh LINUX_TARBALL A16_TARBALL OUTPUT
set -euo pipefail
repo_root=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
lock=$repo_root/config/kernel/zenbook-a16-7.3.json
linux=$(realpath "${1:?usage: prepare-zenbook-a16.sh LINUX_TARBALL A16_TARBALL OUTPUT}")
a16=$(realpath "${2:?}")
out=$(realpath -m "${3:?}")
field() { python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."): d=d[k]
print(d)' "$lock" "$1"; }
[ "$(sha256sum <"$linux" | cut -d' ' -f1)" = "$(field sources.linux.sha256)" ] || { echo "linux tarball hash mismatch" >&2; exit 1; }
[ "$(sha256sum <"$a16" | cut -d' ' -f1)" = "$(field sources.a16.sha256)" ] || { echo "A16 tarball hash mismatch" >&2; exit 1; }
[ ! -e "$out" ] || { echo "$out exists" >&2; exit 1; }
mkdir -p "$out/a16"
tar -xf "$linux" -C "$out"
tar -xzf "$a16" -C "$out/a16" --strip-components=1
src=$out/linux-7.3.6
git -C "$src" init -q
git -C "$src" add -A -f .
series=$out/a16/$(field patch_series.series)
count=0
while read -r patch; do
    [ -n "$patch" ] || continue
    git -C "$src" apply --index "$out/a16/$(field patch_series.directory)/$patch"
    count=$((count + 1))
done <"$series"
[ "$count" = "$(field patch_series.count)" ] || { echo "applied $count patches" >&2; exit 1; }
tree=$(git -C "$src" write-tree)
[ "$tree" = "$(field patch_series.result_tree)" ] || { echo "source tree $tree differs from the lock" >&2; exit 1; }
luma_count=0
while IFS=' ' read -r name sum; do
    patch=$repo_root/$(field luma_patches.directory)/$name
    [ "$(sha256sum <"$patch" | cut -d' ' -f1)" = "$sum" ] || { echo "$name hash mismatch" >&2; exit 1; }
    git -C "$src" apply --index "$patch"
    luma_count=$((luma_count + 1))
done < <(python3 -c 'import json,sys
for p in json.load(open(sys.argv[1]))["luma_patches"]["patches"]: print(p["path"], p["sha256"])' "$lock")
tree=$(git -C "$src" write-tree)
[ "$tree" = "$(field luma_patches.result_tree)" ] || { echo "patched source tree $tree differs from the lock" >&2; exit 1; }
rm -rf "$src/.git"
printf 'Prepared %s (%s + %s patches, tree %s)\n' "$src" "$count" "$luma_count" "$tree"
