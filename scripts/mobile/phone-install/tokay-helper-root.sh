#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: tokay-helper-root.sh OUT HELPER [PHONES]
# The helper image's initramfs. HELPER is the static aarch64 program.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1 helper=$2 phones=${3:-$here/../../../src/luma-phone-helper/phones}
[ ! -e "$out" ] || { echo "refusing to replace $out" >&2; exit 1; }
file -b "$helper" | grep -q 'ARM aarch64.*statically linked' || { echo "$helper is not a static aarch64 program" >&2; exit 1; }
umask 022
mkdir -p "$out"/{dev,proc,sys,run,etc}
install -m 0755 "$helper" "$out/init"
cp -r "$phones/tokay" "$out/etc/luma-phone"
chmod -R u=rwX,go=rX "$out"
find "$out" -type f -printf '%P\n' | sort
