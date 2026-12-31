#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""
Generator for firmware-5.bin — ath10k metadata stub for WCN3990.

This is a 60-byte metadata file that the ath10k kernel driver reads
to determine firmware capabilities. The format is:

Offset  Size  Field
0x00    11    Magic: "QCA-ATH10K\0"
0x0b    1     Padding/format byte: 0x77
0x0c    4     Version: 1
0x10    4     Flags field 1: 4
0x14    4     CRC32/timestamp: 0x5bbee4a4 (2018-10-10)
0x18    4     Flags field 2: 2
0x1c    4     Flags field 3: 3
0x20    4     Feature flags: 0x770c0040
0x24    4     Field: 5
0x28    4     Field: 4
0x2c    4     Field: 4
0x30    4     Field: 6
0x34    4     Field: 4
0x38    4     Field: 3
0x3c    4     (padding to 64 bytes, file is 60 bytes)

Total: 60 bytes

Reference: ath10k kernel driver (drivers/net/wireless/ath/ath10k/core.c)
"""

import os
import struct
import sys

# Metadata fields — all values documented from binary analysis
FIRMWARE_5_FIELDS = {
    "magic": b"QCA-ATH10K\x00",       # 11 bytes: ath10k firmware magic
    "format_byte": 0x77,                # 1 byte: format identifier
    "version": 1,                       # u32: metadata version
    "flags_1": 4,                       # u32: capability flags
    "crc_or_timestamp": 0x5bbee4a4,    # u32: CRC32 or build timestamp (2018-10-10)
    "flags_2": 2,                       # u32: capability flags
    "flags_3": 3,                       # u32: capability flags
    "feature_flags": 0x770c0040,       # u32: feature bitmask
    "field_5": 5,                       # u32: HW parameter
    "field_6": 4,                       # u32: HW parameter
    "field_7": 4,                       # u32: HW parameter
    "field_8": 6,                       # u32: HW parameter
    "field_9": 4,                       # u32: HW parameter
    "field_10": 3,                      # u32: HW parameter
}


def generate() -> bytes:
    """Generate the 60-byte firmware-5.bin metadata stub."""
    data = bytearray()

    # Magic string (11 bytes)
    data.extend(FIRMWARE_5_FIELDS["magic"])

    # Format byte (1 byte)
    data.append(FIRMWARE_5_FIELDS["format_byte"])

    # 12 x u32 fields (48 bytes)
    fields = [
        "version", "flags_1", "crc_or_timestamp", "flags_2", "flags_3",
        "feature_flags", "field_5", "field_6", "field_7", "field_8",
        "field_9", "field_10",
    ]
    for field in fields:
        data.extend(struct.pack("<I", FIRMWARE_5_FIELDS[field]))

    assert len(data) == 60, f"Expected 60 bytes, got {len(data)}"
    return bytes(data)


def main():
    output = sys.argv[1] if len(sys.argv) > 1 else "firmware-5.bin"
    data = generate()
    with open(output, "wb") as f:
        f.write(data)
    print(f"Generated {output}: {len(data)} bytes")

    # Verify against original if available
    try:
        with open(os.path.join(os.path.dirname(__file__), "blobs", "firmware-5.bin"), "rb") as f:
            original = f.read()
        if data == original:
            print("MATCH: Byte-identical to original")
        else:
            print(f"DIFF: Original is {len(original)} bytes")
            for i, (a, b) in enumerate(zip(data, original)):
                if a != b:
                    print(f"  Offset 0x{i:02x}: generated=0x{a:02x} original=0x{b:02x}")
    except FileNotFoundError:
        pass


if __name__ == "__main__":
    main()
