#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
Extract board-2.bin into structured, reviewable data format.

board-2.bin format (QCA-ATH10K-BOARD):
  [0x00:0x11]  Magic: "QCA-ATH10K-BOARD\0" (17 bytes)
  [0x11:0x18]  "mmm\0" + padding (7 bytes)
  [0x18:0x1c]  Board ID (u32 LE) = 67
  [0x1c:0x20]  Reserved (u32 LE) = 0
  [0x20:0x24]  String length (u32 LE) = 24
  [0x24:0x3c]  Board string: "bus=snoc,qmi-board-id=67" (24 bytes)
  [0x3c:]      Board data sections (RF calibration, regulatory, etc.)

The board data section contains TLV-like structures with RF calibration
values, power tables, and regulatory domain data specific to this board.

Output: JSON file with header fields + base64-encoded data sections.
"""

import struct
import json
import base64
import sys


def extract(input_path: str, output_path: str):
    with open(input_path, 'rb') as f:
        data = f.read()

    result = {
        "format": "QCA-ATH10K-BOARD",
        "size": len(data),
        "header": {
            "magic": data[:17].decode('latin-1'),
            "version_string": data[0x11:0x14].decode('latin-1'),
            "board_id": struct.unpack('<I', data[0x18:0x1c])[0],
            "reserved": struct.unpack('<I', data[0x1c:0x20])[0],
        },
        "board_string": {
            "length": struct.unpack('<I', data[0x20:0x24])[0],
            "value": data[0x24:0x24+24].decode('latin-1'),
        },
        "data_sections": []
    }

    # Extract data sections after header (offset 0x3c)
    # The data is organized in 64KB blocks with calibration data
    offset = 0x3c
    section_idx = 0
    while offset < len(data):
        # Find next non-zero region
        chunk_start = offset
        # Scan for non-zero data
        while offset < len(data) and data[offset] == 0:
            offset += 1
        if offset >= len(data):
            break

        # Found non-zero data, find its extent
        data_start = offset
        while offset < len(data) and data[offset] != 0:
            offset += 1
        data_end = offset

        if data_end > data_start:
            section_data = data[data_start:data_end]
            result["data_sections"].append({
                "offset": data_start,
                "size": len(section_data),
                "data_b64": base64.b64encode(section_data).decode('ascii'),
            })
            section_idx += 1

        offset += 1

    # Also store the raw data after header as a single blob for exact reproduction
    result["raw_data_b64"] = base64.b64encode(data[0x3c:]).decode('ascii')

    with open(output_path, 'w') as f:
        json.dump(result, f, indent=2)

    print(f"Extracted {input_path} -> {output_path}")
    print(f"  Header: board_id={result['header']['board_id']}, string={result['board_string']['value']}")
    print(f"  Data sections found: {len(result['data_sections'])}")
    print(f"  Raw data size: {len(data) - 0x3c} bytes")


if __name__ == "__main__":
    input_path = sys.argv[1] if len(sys.argv) > 1 else "blobs/board-2.bin"
    output_path = sys.argv[2] if len(sys.argv) > 2 else "blobs/board-2-extracted.json"
    extract(input_path, output_path)
