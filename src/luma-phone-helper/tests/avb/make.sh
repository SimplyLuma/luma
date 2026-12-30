#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: make.sh AVBTOOL
# Makes the signed images src/avb.rs is tested with, with a new key each time.
# Made-up content only: no byte of a phone, and the private key is deleted.
set -euo pipefail
avbtool=$1 here=$(cd "$(dirname "$0")" && pwd) w=$(mktemp -d); trap 'rm -rf "$w"' EXIT
size=$((2 << 20)) build=luma/test/test:1/TEST.260101.001/1:user/test-keys
for k in first second; do openssl genrsa -out "$w/$k.pem" 4096 2>/dev/null; python3 "$avbtool" extract_public_key --key "$w/$k.pem" --output "$w/$k.key"; done
python3 -I - "$w/vendor.img" $size <<'P'
import struct, sys
open(sys.argv[1], "wb").write(b"".join(struct.pack("<I", i * 2654435761 & 0xffffffff) for i in range(int(sys.argv[2]) // 4)))
P
python3 "$avbtool" add_hashtree_footer --image "$w/vendor.img" --partition_name vendor --partition_size $((size + (1 << 20))) --hash_algorithm sha256 \
	--salt 6c756d61 --do_not_generate_fec --prop com.android.build.vendor.fingerprint:$build
python3 "$avbtool" make_vbmeta_image --output "$here/vbmeta_vendor.bin" --key "$w/second.pem" --algorithm SHA256_RSA4096 --include_descriptors_from_image "$w/vendor.img"
python3 "$avbtool" make_vbmeta_image --output "$here/vbmeta.bin" --key "$w/first.pem" --algorithm SHA256_RSA4096 \
	--chain_partition vbmeta_vendor:3:"$w/second.key" --prop com.android.build.vendor_boot.fingerprint:$build
tree=$(python3 "$avbtool" info_image --image "$here/vbmeta_vendor.bin" | awk '/Tree Size/ {print $3}')
dd if="$w/vendor.img" of="$here/tree.bin" bs=4096 skip=$((size / 4096)) count=$((tree / 4096)) status=none
sha256sum "$w/first.key" | cut -d' ' -f1 > "$here/key.sha256"
ls -l "$here"
