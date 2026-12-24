#!/usr/bin/env python3
"""
Generator for crnv21.bin — WCN3990 Bluetooth NVRAM configuration.

File format (4587 bytes total):

  [0:4]      Outer TLV header: type=4, length=4583 (0x11e7)
  [4:8]      Inner TLV header: type=2 (NVM), length=3575 (0x0df7)
  [8:3583]   44 NVM tags (3575 bytes)
  [3583:3587] Section 2 TLV header: type=3, length=1000 (0x03e8)
  [3587:4587] Section 2 data (1000 bytes, vendor-specific config)

NVM tag format (12-byte header + data):
  [0:2]   tag_id (u16 LE)
  [2:4]   tag_len (u16 LE)
  [4:8]   reserve1 (u32 LE, always 0)
  [8:12]  reserve2 (u32 LE, always 0)
  [12:]   tag data (tag_len bytes)

Reference: Qualcomm WCN3990 BT firmware documentation,
           Linux kernel drivers/bluetooth/btqca.c
"""

import struct
import sys
import os

# Import the data
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'data'))
from crnv21_data import NVM_TAGS, SECTION2_DATA

# TLV type constants
TLV_TYPE_ENCLOSING = 4
TLV_TYPE_NVM = 2
TLV_TYPE_VENDOR = 3


def build_nvm_section() -> bytes:
    """Build the NVM tag section (type 2)."""
    tags_data = bytearray()
    for tag_id, tag_data in NVM_TAGS:
        tag_len = len(tag_data)
        # Tag header: tag_id(2) + tag_len(2) + reserve1(4) + reserve2(4)
        tags_data.extend(struct.pack('<H', tag_id))
        tags_data.extend(struct.pack('<H', tag_len))
        tags_data.extend(struct.pack('<I', 0))  # reserve1
        tags_data.extend(struct.pack('<I', 0))  # reserve2
        tags_data.extend(tag_data)
    return bytes(tags_data)


def pack_tlv(tlv_type: int, data: bytes) -> bytes:
    """Pack data into a TLV structure: [4-byte header][data]."""
    length = len(data)
    type_len = (length << 8) | tlv_type
    return struct.pack('<I', type_len) + data


def generate() -> bytes:
    """Generate the complete crnv21.bin file."""
    # Build NVM section
    nvm_data = build_nvm_section()
    nvm_tlv = pack_tlv(TLV_TYPE_NVM, nvm_data)

    # Build section 2 (vendor data)
    section2_tlv = pack_tlv(TLV_TYPE_VENDOR, SECTION2_DATA)

    # Combine inner content
    inner_content = nvm_tlv + section2_tlv

    # Wrap in outer TLV (type 4 = enclosing)
    result = pack_tlv(TLV_TYPE_ENCLOSING, inner_content)

    return result


def main():
    output = sys.argv[1] if len(sys.argv) > 1 else "crnv21.bin"
    data = generate()

    with open(output, "wb") as f:
        f.write(data)

    print(f"Generated {output}: {len(data)} bytes")
    print(f"  NVM tags: {len(NVM_TAGS)}")
    print(f"  Section 2: {len(SECTION2_DATA)} bytes")

    # Verify against original if available
    orig_path = os.path.join(os.path.dirname(__file__), '..', '..', 'blobs', 'crnv21.bin')
    try:
        with open(orig_path, "rb") as f:
            original = f.read()
        if data == original:
            print("MATCH: Byte-identical to original")
        else:
            print(f"DIFF: Original is {len(original)} bytes, generated is {len(data)} bytes")
            min_len = min(len(data), len(original))
            for i in range(min_len):
                if data[i] != original[i]:
                    print(f"  First diff at offset 0x{i:04x}: gen=0x{data[i]:02x} orig=0x{original[i]:02x}")
                    break
    except FileNotFoundError:
        print(f"(Original not found at {orig_path}, skipping verification)")


if __name__ == "__main__":
    main()
