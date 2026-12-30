#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Makes a complete release for the pretend phone in DIR, signed with a new test
# key: demo-release.sh PUBLISH-TOOL DIR BASE-URL [IMAGE]
# Without IMAGE it makes one of 200 MB: half of it random, half of it empty.
set -eu
tool=$1 dir=$2 base=$3 image=${4:-}
here=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p "$dir"
"$tool" test-key "$dir/../test-key.secret" > "$dir/test-key.pub"
# The helper takes whole blocks of 4096 bytes only.
key="--test-key $dir/../test-key.secret"
if [ -z "$image" ]; then
  image=$dir/../demo.raw
  { head -c 50331648 /dev/urandom; head -c 100663296 /dev/zero; head -c 50331648 /dev/urandom; } > "$image"
fi
"$tool" cut "$image" --image luma-aarch64 --build 20261226.1 --out "$dir" --level 3 $key
head -c 41943040 /dev/urandom > "$dir/../kit.raw"
{ printf 'ANDROID!pretend-luma'; head -c $((67108864 - 20)) /dev/urandom; } > "$dir/luma-boot-google-tokay.bin"
"$tool" cut "$dir/luma-boot-google-tokay.bin" --image boot-google-tokay --build 20261226.1 --out "$dir" --level 3 $key
{ printf 'ANDROID!pretend-helper'; head -c 60000000 /dev/urandom; } > "$dir/luma-helper-google-tokay.bin"
for id in unihertz-titan2elite fairphone-fp6; do
  "$tool" cut "$dir/../kit.raw" --image "kit-$id" --build 20261226.1 --out "$dir" --level 3 $key
  { printf 'ANDROID!pretend-helper'; head -c 60000000 /dev/urandom; } > "$dir/luma-helper-$id.bin"
  { printf 'ANDROID!pretend-luma'; head -c $((67108864 - 20)) /dev/urandom; } > "$dir/luma-boot-$id.bin"
done
head -c 31457280 /dev/zero > "$dir/dtbo-blank.bin"
"$tool" test-catalogue "$here"/recipes/*.toml --base "$base" --dir "$dir" --date "$(date -u +%Y-%m-%dT%H:%M:%SZ)" $key
rm -f "$dir/../kit.raw"
