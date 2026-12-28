#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
Generator for board-2.bin — WCN3990 WLAN board configuration data.

Rebuilds the binary from structured JSON data produced by extract_board2.py.

Format:
  [0x00:0x11]  Magic: "QCA-ATH10K-BOARD\0" (17 bytes)
  [0x11:0x18]  "mmm\0" + padding (7 bytes)
  [0x18:0x1c]  Board ID (u32 LE)
  [0x1c:0x20]  Reserved (u32 LE)
  [0x20:0x24]  String length (u32 LE)
  [0x24:...]   Board string
  [...]        Raw board data (RF calibration, regulatory, etc.)
"""

import struct
import json
import base64
import sys
import os


def generate(json_path: str, output_path: str):
    with open(json_path, 'r') as f:
        spec = json.load(f)

    data = bytearray()

    # Magic (17 bytes)
    magic = spec["header"]["magic"].encode('latin-1')
    data.extend(magic)
    assert len(data) == 0x11, f"Magic length wrong: {len(data)}"

    # Version string "mmm\0" + padding to 0x18
    version = spec["header"]["version_string"].encode('latin-1')
    data.extend(version)
    while len(data) < 0x18:
        data.append(0)

    # Board ID (u32 LE at 0x18)
    data.extend(struct.pack('<I', spec["header"]["board_id"]))

    # Reserved (u32 LE at 0x1c)
    data.extend(struct.pack('<I', spec["header"]["reserved"]))

    # String length (u32 LE at 0x20)
    board_str = spec["board_string"]["value"].encode('latin-1')
    data.extend(struct.pack('<I', len(board_str)))

    # Board string (at 0x24)
    data.extend(board_str)

    # Raw data sections
    raw_data = base64.b64decode(spec["raw_data_b64"])
    data.extend(raw_data)

    # Pad to expected size if specified
    expected_size = spec.get("size", len(data))
    while len(data) < expected_size:
        data.append(0)

    with open(output_path, 'wb') as f:
        f.write(data)

    print(f"Generated {output_path}: {len(data)} bytes")

    # Verify against original
    orig_path = os.path.join(os.path.dirname(__file__), 'blobs', 'board-2.bin')
    try:
        with open(orig_path, 'rb') as f:
            original = f.read()
        if bytes(data) == original:
            print("MATCH: Byte-identical to original")
        else:
            print(f"DIFF: Original={len(original)}, generated={len(data)}")
            min_len = min(len(data), len(original))
            for i in range(min_len):
                if data[i] != original[i]:
                    print(f"  First diff at 0x{i:06x}: gen=0x{data[i]:02x} orig=0x{original[i]:02x}")
                    break
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    json_path = sys.argv[1] if len(sys.argv) > 1 else "blobs/board-2-extracted.json"
    output_path = sys.argv[2] if len(sys.argv) > 2 else "build/board-2.bin"
    generate(json_path, output_path)
