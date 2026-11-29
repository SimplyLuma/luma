#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# flatpak build-update-repo --prune must keep every object a kept commit
# references. The two files below have different content checksums whose
# _ostree_object_name_hash() values (g_str_hash of the hex checksum plus the
# object type) collide. flatpak 1.18.4's _ostree_object_name_equal() compared
# its first argument with itself, so the reachable set kept only one of them
# and prune deleted the other (patches/flatpak/0001).
#
#   luma-test-prune-collision.sh [FLATPAK]

set -euo pipefail

flatpak=${1:-flatpak}
a_checksum=6a20b70142775f5b3023a95d98daa27c05d4aa4a589190d11b25a96822b39645
b_checksum=7ec725fef8782e8bcb0a476796e73364f1eb275a1c6eacbd5dfa707296ec764f
ref=app/org.projectluma.PruneCollision/x86_64/master

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

mkdir -p "$work/tree/files"
printf 'prune collision 47836\n' >"$work/tree/files/a"
printf 'prune collision 59662\n' >"$work/tree/files/b"
printf 'kept\n' >"$work/tree/files/c"
chmod 0644 "$work/tree/files/"*
ostree --repo="$work/repo" init --mode=archive-z2
ostree --repo="$work/repo" commit --branch="$ref" --canonical-permissions \
  --no-xattrs --fsync=false "$work/tree" >/dev/null

object() { printf '%s/repo/objects/%s/%s.filez' "$work" "${1:0:2}" "${1:2}"; }
# The fixture only proves something while the two checksums still collide.
for checksum in "$a_checksum" "$b_checksum"; do
  [ -f "$(object "$checksum")" ] || {
    printf 'error: fixture object %s was not committed\n' "$checksum" >&2
    exit 2
  }
done
python3 -I - "$a_checksum" "$b_checksum" <<'PY'
import sys
def g_str_hash(s):
    h = 5381
    for c in s.encode():
        h = (h * 33 + c) & 0xffffffff
    return h
a, b = sys.argv[1:]
if a == b or g_str_hash(a) != g_str_hash(b):
    sys.exit("error: fixture checksums no longer collide")
PY

"$flatpak" build-update-repo --prune "$work/repo" >"$work/prune.log" 2>&1 || {
  cat "$work/prune.log" >&2
  exit 1
}

status=0
for checksum in "$a_checksum" "$b_checksum"; do
  if [ ! -f "$(object "$checksum")" ]; then
    printf 'FAIL: prune deleted %s.file, still referenced by %s\n' "$checksum" "$ref" >&2
    status=1
  fi
done
ostree --repo="$work/repo" fsck --quiet >"$work/fsck.log" 2>&1 || {
  cat "$work/fsck.log" >&2
  status=1
}
[ "$status" = 0 ] && printf 'PASS: prune kept both colliding objects\n'
exit "$status"
