#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only

"""
tlv_packer.py — QCA TLV Packaging Tool for WCN3990 Bluetooth Firmware
======================================================================

CLEAN-ROOM RECONSTRUCTION FROM BINARY ANALYSIS

This tool packages compiled ARM Thumb-2 code and NVM data into the
Qualcomm TLV (Type-Length-Value) format used by WCN3990 Bluetooth
firmware files (crbtfw21.tlv, crnv21.bin).

The TLV format is defined in the Linux kernel source:
  drivers/bluetooth/btqca.h (GPL-2.0-only)
  Copyright (c) 2015 The Linux Foundation. All rights reserved.

TLV Structure:
  [4-byte type_len header]
    bits[7:0]  = TLV type (1=PATCH, 2=NVM, 3=ELF_PATCH, 4=ENCLOSING)
    bits[31:8] = length of following data
  [data...]

PATCH TLV (type 1):
  [4-byte type_len]
  [24-byte patch header]
    total_size:    uint32  — total size including headers
    data_length:   uint32  — length of patch data
    format_version: uint8  — format version (1)
    signature:     uint8  — signature version (2)
    download_mode: uint8  — 0=NONE, 1=SKIP_VSE, 2=SKIP_CC, 3=SKIP_VSE_CC
    reserved1:     uint8  — reserved (0)
    product_id:    uint16 — product ID (0x000a for WCN3990)
    rom_build:     uint16 — ROM build version (0x0201)
    patch_version: uint16 — patch version (0x0002)
    reserved2:     uint16 — reserved (0x8000)
    entry:         uint32 — entry point address (0x000209e4)
  [patch data...]

NVM TLV (type 2, enclosed in type 4):
  [4-byte type_len: type=4, length=total]
  [4-byte type_len: type=2, length=nvm_data]
  [NVM tags...]
    Each tag: [2-byte tag_id][2-byte tag_len][4-byte res1][4-byte res2][data...]

Usage:
  python3 tlv_packer.py patch  --input code.bin --output crbtfw21.tlv \
      --entry 0x209e4 --product-id 0x000a --rom-build 0x0201
  python3 tlv_packer.py nvm    --input nvm_tags.json --output crnv21.bin
  python3 tlv_packer.py verify --input crbtfw21.tlv

PAS-LOCKED: The WCN3990 is PAS-locked. Custom firmware built with this
tool CANNOT be loaded on production devices. This tool is for REVIEW
and DOCUMENTATION purposes only.
"""

import argparse
import json
import struct
import sys
import os

# ==========================================================================
# TLV TYPE DEFINITIONS (from Linux kernel btqca.h)
# ==========================================================================

TLV_TYPE_PATCH = 1
TLV_TYPE_NVM = 2
TLV_TYPE_ELF_PATCH = 3
TLV_TYPE_ENCLOSING = 4

TLV_TYPE_NAMES = {
    1: "PATCH",
    2: "NVM",
    3: "ELF_PATCH",
    4: "ENCLOSING",
}

# Download modes
DOWNLOAD_MODES = {
    0: "QCA_SKIP_EVT_NONE",
    1: "QCA_SKIP_EVT_VSE",
    2: "QCA_SKIP_EVT_CC",
    3: "QCA_SKIP_EVT_VSE_CC",
}

# NVM Tag IDs (from btqca.h)
NVM_TAG_NAMES = {
    2: "BD_ADDR",
    17: "HCI_TRANSPORT",
    27: "DEEP_SLEEP",
}

# ==========================================================================
# PATCH HEADER STRUCTURE (24 bytes)
# ==========================================================================

PATCH_HEADER_FORMAT = '<IIBBBBHHHHI'
PATCH_HEADER_SIZE = struct.calcsize(PATCH_HEADER_FORMAT)

assert PATCH_HEADER_SIZE == 24, f"Patch header size mismatch: {PATCH_HEADER_SIZE}"


def build_patch_header(total_size, data_length, format_version=1, signature=2,
                        download_mode=3, reserved1=0, product_id=0x000a,
                        rom_build=0x0201, patch_version=0x0002,
                        reserved2=0x8000, entry=0x000209e4):
    """Build a 24-byte patch header."""
    return struct.pack(PATCH_HEADER_FORMAT,
                        total_size, data_length,
                        format_version, signature, download_mode, reserved1,
                        product_id, rom_build, patch_version, reserved2,
                        entry)


def build_tlv_header(tlv_type, length):
    """Build a 4-byte TLV type_len header."""
    type_len = (length << 8) | (tlv_type & 0xff)
    return struct.pack('<I', type_len)


# ==========================================================================
# PATCH TLV BUILDER
# ==========================================================================

def build_patch_tlv(patch_data, entry=0x000209e4, product_id=0x000a,
                     rom_build=0x0201, patch_version=0x0002,
                     download_mode=3, format_version=1, signature=2,
                     signature_data=None):
    """
    Build a complete PATCH TLV file (crbtfw21.tlv format).

    Layout:
      [4-byte TLV header] [24-byte patch header] [patch data] [256-byte signature]

    The original crbtfw21.tlv has a 256-byte RSA-2048 signature appended.
    total_size in the patch header = 24 (patch header) + data_length.
    TLV length field = 24 + data_length + len(signature_data).

    Args:
        patch_data: Raw ARM Thumb-2 code bytes
        entry: Entry point address (default 0x209e4 for WCN3990)
        product_id: Product ID (default 0x000a for WCN3990)
        rom_build: ROM build version (default 0x0201)
        patch_version: Patch version (default 0x0002)
        download_mode: Download mode (default 3 = QCA_SKIP_EVT_VSE_CC)
        format_version: Format version (default 1)
        signature: Signature version (default 2)
        signature_data: Optional signature bytes (e.g., 256-byte RSA-2048 sig)

    Returns:
        Complete TLV file as bytes
    """
    data_length = len(patch_data)
    sig_len = len(signature_data) if signature_data else 0

    # total_size = patch header (24) + data_length
    # (does NOT include the 4-byte TLV header or the signature)
    total_size = PATCH_HEADER_SIZE + data_length

    # TLV length = patch header + data + signature
    tlv_length = PATCH_HEADER_SIZE + data_length + sig_len

    tlv_hdr = build_tlv_header(TLV_TYPE_PATCH, tlv_length)
    patch_hdr = build_patch_header(
        total_size=total_size,
        data_length=data_length,
        format_version=format_version,
        signature=signature,
        download_mode=download_mode,
        product_id=product_id,
        rom_build=rom_build,
        patch_version=patch_version,
        entry=entry,
    )

    result = tlv_hdr + patch_hdr + patch_data
    if signature_data:
        result += signature_data

    return result


# ==========================================================================
# NVM TLV BUILDER
# ==========================================================================

def build_nvm_tag(tag_id, data, reserve1=0, reserve2=0):
    """Build a single NVM tag."""
    tag_len = len(data)
    header = struct.pack('<HHII', tag_id, tag_len, reserve1, reserve2)
    return header + data


def build_nvm_tlv(tags, enclosing=True):
    """
    Build a complete NVM TLV file (crnv21.bin format).

    Args:
        tags: List of (tag_id, data_bytes) tuples
        enclosing: If True, wrap in type-4 enclosing header (default True)

    Returns:
        Complete TLV file as bytes
    """
    # Build NVM tags data
    nvm_data = b''
    for tag_id, tag_data in tags:
        nvm_data += build_nvm_tag(tag_id, tag_data)

    # Inner TLV (type 2 = NVM)
    inner_tlv = build_tlv_header(TLV_TYPE_NVM, len(nvm_data)) + nvm_data

    if enclosing:
        # Outer TLV (type 4 = enclosing)
        outer_tlv = build_tlv_header(TLV_TYPE_ENCLOSING, len(inner_tlv)) + inner_tlv
        return outer_tlv
    else:
        return inner_tlv


def load_nvm_tags_from_json(json_path):
    """Load NVM tags from a JSON file.

    JSON format:
    [
        {"tag_id": 2, "data_hex": "000764219 039"},
        {"tag_id": 17, "data_hex": "820111080 40a280215"},
        ...
    ]
    """
    with open(json_path, 'r') as f:
        tags_json = json.load(f)

    tags = []
    for tag in tags_json:
        tag_id = tag['tag_id']
        data_hex = tag['data_hex'].replace(' ', '')
        data = bytes.fromhex(data_hex)
        tags.append((tag_id, data))

    return tags


# ==========================================================================
# TLV PARSER / VERIFIER
# ==========================================================================

def parse_tlv(data, offset=0):
    """Parse a TLV record at the given offset."""
    if offset + 4 > len(data):
        return None

    type_len = struct.unpack_from('<I', data, offset)[0]
    tlv_type = type_len & 0xff
    tlv_length = type_len >> 8

    result = {
        'offset': offset,
        'type': tlv_type,
        'type_name': TLV_TYPE_NAMES.get(tlv_type, f'UNKNOWN_{tlv_type}'),
        'length': tlv_length,
        'data_offset': offset + 4,
    }

    if tlv_type == TLV_TYPE_PATCH and offset + 4 + PATCH_HEADER_SIZE <= len(data):
        phdr_off = offset + 4
        (total_size, data_length, format_version, signature, download_mode,
         reserved1, product_id, rom_build, patch_version, reserved2, entry) = \
            struct.unpack_from(PATCH_HEADER_FORMAT, data, phdr_off)

        result['patch'] = {
            'total_size': total_size,
            'data_length': data_length,
            'format_version': format_version,
            'signature': signature,
            'download_mode': download_mode,
            'download_mode_name': DOWNLOAD_MODES.get(download_mode, f'UNKNOWN_{download_mode}'),
            'reserved1': reserved1,
            'product_id': product_id,
            'rom_build': rom_build,
            'patch_version': patch_version,
            'reserved2': reserved2,
            'entry': entry,
        }
        result['patch_data_offset'] = phdr_off + PATCH_HEADER_SIZE
        result['patch_data_len'] = data_length

    return result


def verify_tlv_file(filepath):
    """Verify a TLV file and print its structure."""
    with open(filepath, 'rb') as f:
        data = f.read()

    print(f"File: {filepath}")
    print(f"Size: {len(data)} bytes")
    print()

    result = parse_tlv(data, 0)
    if result is None:
        print("ERROR: Could not parse TLV header")
        return False

    print(f"TLV Type: {result['type']} ({result['type_name']})")
    print(f"TLV Length: {result['length']} bytes")
    print()

    if 'patch' in result:
        p = result['patch']
        print("=== PATCH Header ===")
        print(f"  Total Size:        {p['total_size']} bytes (0x{p['total_size']:x})")
        print(f"  Data Length:       {p['data_length']} bytes (0x{p['data_length']:x})")
        print(f"  Format Version:    {p['format_version']}")
        print(f"  Signature:         {p['signature']}")
        print(f"  Download Mode:     {p['download_mode']} ({p['download_mode_name']})")
        print(f"  Product ID:        0x{p['product_id']:04x}")
        print(f"  ROM Build:         0x{p['rom_build']:04x}")
        print(f"  Patch Version:     0x{p['patch_version']:04x}")
        print(f"  Reserved2:         0x{p['reserved2']:04x}")
        print(f"  Entry Point:       0x{p['entry']:08x}")
        print()
        print(f"  Patch Data Offset: {result['patch_data_offset']} (0x{result['patch_data_offset']:x})")
        print(f"  Patch Data Length: {result['patch_data_len']} bytes")

        # Verify sizes
        # total_size = patch header (24) + data_length (does NOT include TLV hdr or signature)
        expected_total = PATCH_HEADER_SIZE + p['data_length']
        if p['total_size'] != expected_total:
            print(f"  WARNING: total_size mismatch (expected {expected_total}, got {p['total_size']})")

        # File size = 4 (TLV hdr) + total_size + signature
        # The TLV length field tells us the total including signature
        expected_file_size = 4 + result['length']
        actual_file_size = len(data)
        if actual_file_size != expected_file_size:
            print(f"  WARNING: file size mismatch (TLV says {expected_file_size}, actual {actual_file_size})")

        # Calculate signature size
        sig_size = result['length'] - PATCH_HEADER_SIZE - p['data_length']
        if sig_size > 0:
            print(f"  Signature Size:    {sig_size} bytes (appended after patch data)")

    return True


# ==========================================================================
# COMMAND LINE INTERFACE
# ==========================================================================

def cmd_patch(args):
    """Build a PATCH TLV file from raw binary code."""
    with open(args.input, 'rb') as f:
        patch_data = f.read()

    print(f"Input:  {args.input} ({len(patch_data)} bytes)")

    signature_data = None
    if args.signature:
        with open(args.signature, 'rb') as f:
            signature_data = f.read()
        print(f"Signature: {args.signature} ({len(signature_data)} bytes)")

    tlv_data = build_patch_tlv(
        patch_data,
        entry=args.entry,
        product_id=args.product_id,
        rom_build=args.rom_build,
        patch_version=args.patch_version,
        download_mode=args.download_mode,
        signature_data=signature_data,
    )

    with open(args.output, 'wb') as f:
        f.write(tlv_data)

    print(f"Output: {args.output} ({len(tlv_data)} bytes)")
    print(f"  Entry point:  0x{args.entry:08x}")
    print(f"  Product ID:   0x{args.product_id:04x}")
    print(f"  ROM Build:    0x{args.rom_build:04x}")
    print(f"  Patch Ver:    0x{args.patch_version:04x}")
    print(f"  DownloadMode: {args.download_mode} ({DOWNLOAD_MODES.get(args.download_mode, '?')})")


def cmd_nvm(args):
    """Build an NVM TLV file from JSON tag definitions."""
    tags = load_nvm_tags_from_json(args.input)

    print(f"Input:  {args.input} ({len(tags)} tags)")

    tlv_data = build_nvm_tlv(tags, enclosing=not args.no_enclosing)

    with open(args.output, 'wb') as f:
        f.write(tlv_data)

    print(f"Output: {args.output} ({len(tlv_data)} bytes)")
    for tag_id, tag_data in tags:
        name = NVM_TAG_NAMES.get(tag_id, f'TAG_{tag_id}')
        print(f"  Tag {tag_id:3d} ({name:15s}): {len(tag_data):4d} bytes")


def cmd_verify(args):
    """Verify a TLV file."""
    verify_tlv_file(args.input)


def main():
    parser = argparse.ArgumentParser(
        description='QCA TLV Packaging Tool for WCN3990 Bluetooth Firmware',
        epilog='PAS-LOCKED: Custom firmware cannot be loaded on production devices. '
               'For review/documentation purposes only.',
    )
    subparsers = parser.add_subparsers(dest='command', help='Command')

    # patch command
    p_patch = subparsers.add_parser('patch', help='Build PATCH TLV from binary')
    p_patch.add_argument('--input', '-i', required=True, help='Input binary file')
    p_patch.add_argument('--output', '-o', required=True, help='Output TLV file')
    p_patch.add_argument('--entry', type=lambda x: int(x, 0), default=0x209e4,
                          help='Entry point address (default: 0x209e4)')
    p_patch.add_argument('--product-id', type=lambda x: int(x, 0), default=0x000a,
                          help='Product ID (default: 0x000a)')
    p_patch.add_argument('--rom-build', type=lambda x: int(x, 0), default=0x0201,
                          help='ROM build version (default: 0x0201)')
    p_patch.add_argument('--patch-version', type=lambda x: int(x, 0), default=0x0002,
                          help='Patch version (default: 0x0002)')
    p_patch.add_argument('--download-mode', type=int, default=3,
                          help='Download mode (default: 3=QCA_SKIP_EVT_VSE_CC)')
    p_patch.add_argument('--signature', type=str, default=None,
                          help='Optional signature file (e.g., 256-byte RSA-2048 sig)')
    p_patch.set_defaults(func=cmd_patch)

    # nvm command
    p_nvm = subparsers.add_parser('nvm', help='Build NVM TLV from JSON')
    p_nvm.add_argument('--input', '-i', required=True, help='Input JSON file')
    p_nvm.add_argument('--output', '-o', required=True, help='Output TLV file')
    p_nvm.add_argument('--no-enclosing', action='store_true',
                        help='Do not wrap in type-4 enclosing header')
    p_nvm.set_defaults(func=cmd_nvm)

    # verify command
    p_verify = subparsers.add_parser('verify', help='Verify TLV file')
    p_verify.add_argument('--input', '-i', required=True, help='Input TLV file')
    p_verify.set_defaults(func=cmd_verify)

    args = parser.parse_args()

    if args.command is None:
        parser.print_help()
        sys.exit(1)

    args.func(args)


if __name__ == '__main__':
    main()
