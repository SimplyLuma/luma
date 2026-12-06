#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# build.sh --repo OSTREE_REPO --ref REF --work DIR [--image IMAGE] [--base-only]
# build.sh --work DIR [--image IMAGE]      (DIR/base taken earlier with --base-only, e.g. on another host)
#
# Builds the kde-plasma Mod (scripts/mods/kde-plasma/container.sh) against one Luma OS commit, on a host of
# the commit's CPU (x86_64 or aarch64; the container runs natively). The base's rpm database, os-release and
# SELinux file contexts and its /usr and /opt listing are read from the commit with `ostree cat` (the repository is only read). DIR must be
# empty or a previous work dir of this script; the result is DIR/out/kde-plasma.raw.
# Runs as root (rootful podman): the layer's files must be root-owned.
set -euo pipefail
image=registry.fedoraproject.org/fedora:44
repo= ref= work= base_only=
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=$2; shift 2 ;;
    --ref) ref=$2; shift 2 ;;
    --work) work=$2; shift 2 ;;
    --image) image=$2; shift 2 ;;
    --base-only) base_only=1; shift ;;
    *) echo "usage: $0 --repo OSTREE_REPO --ref REF --work DIR [--image IMAGE] [--base-only]" >&2; exit 2 ;;
  esac
done
[ -n "$work" ] && { [ -n "$repo" ] && [ -n "$ref" ] || [ -f "$work/base/commit" ]; } ||
  { echo "usage: $0 --repo OSTREE_REPO --ref REF --work DIR [--image IMAGE] [--base-only]" >&2; exit 2; }
src=$(cd "$(dirname "$0")/../../.." && pwd)
mkdir -p "$work"; work=$(cd "$work" && pwd); base=$work/base
if [ -n "$repo" ]; then
  commit=$(ostree --repo="$repo" rev-parse "$ref")
  rm -rf "$base"; mkdir -p "$base/rpm" "$base/selinux"
  ostree --repo="$repo" cat "$commit" /usr/lib/os-release > "$base/os-release"
  for f in file_contexts file_contexts.subs file_contexts.subs_dist file_contexts.local; do
    ostree --repo="$repo" cat "$commit" "/usr/etc/selinux/targeted/contexts/files/$f" > "$base/selinux/$f"
  done
  ostree --repo="$repo" ls "$commit" /usr/share/rpm | awk '$1 ~ /^-/ {print $NF}' | while read -r path; do
    ostree --repo="$repo" cat "$commit" "$path" > "$base/rpm/${path##*/}"
  done
  # Every path of the base's /usr and /opt: the layer may add, never shadow (scripts/mods/check-layer.py).
  { ostree --repo="$repo" ls -R "$commit" /usr; ostree --repo="$repo" ls -R "$commit" /opt 2>/dev/null || true; } > "$base/usr.txt"
  echo "$commit $ref" > "$base/commit"
fi
[ -z "$base_only" ] || exit 0
read -r commit ref < "$base/commit"
echo "kde-plasma Mod: base $ref ($commit), host $(uname -m), image $image"
podman run --rm --network=host --security-opt label=disable \
  -v "$src:/src:ro" -v "$work:/w" "$image" bash /src/scripts/mods/kde-plasma/container.sh
cp "$base/commit" "$work/out/base-commit.txt"
