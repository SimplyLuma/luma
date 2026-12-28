#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0

"""Generate the WCN3990 crnv21 structure without tracked donor payloads.

File format (4587 bytes total):
  [0:4]      Outer TLV header: type=4, length=4583
  [4:8]      Inner TLV header: type=2 (NVM), length=3575
  [8:3583]   44 NVM tags (3575 bytes)
  [3583:3587] Section 2 TLV header: type=3, length=1000
  [3587:4587] Section 2 data

NVM tag format (12-byte header + data):
  [0:2] tag_id (u16 LE), [2:4] tag_len (u16 LE),
  [4:8] reserve1 (u32 LE), [8:12] reserve2 (u32 LE), [12:] data.

The tracked crnv21_data.py contains tag IDs/lengths and all-zero payload
placeholders only. Default output is a non-deployable structural reference.
Capture-specific generation requires WCN3990_CRNV21_JSON pointing to a local,
untracked JSON file containing every NVM payload and section 2 as hex. Values
are validated by tag ID and length, never logged, and no license over local
input or donor firmware is asserted. The legacy WCN3990_BD_ADDR override changes
only tag 2 and is not sufficient for a capture-specific identity claim.
"""

import json
import os
import struct
import sys

from crnv21_data import NVM_TAGS, SECTION2_DATA

TLV_TYPE_ENCLOSING = 4
TLV_TYPE_NVM = 2
TLV_TYPE_VENDOR = 3
BD_ADDR_TAG = 2


def parse_bd_addr(value: str) -> bytes:
    """Return canonical bytes from six colon-separated hex octets."""
    octets = value.split(":")
    if len(octets) != 6 or any(len(octet) != 2 for octet in octets):
        raise ValueError("WCN3990_BD_ADDR must contain six colon-separated hex octets")
    try:
        canonical = bytes(int(octet, 16) for octet in octets)
    except ValueError as exc:
        raise ValueError("WCN3990_BD_ADDR contains a non-hexadecimal octet") from exc
    if canonical == bytes(6):
        raise ValueError("the all-zero placeholder is not a valid local override")
    return canonical


def _payload_bytes(value, expected_length: int, label: str) -> bytes:
    if isinstance(value, str):
        try:
            data = bytes.fromhex(value)
        except ValueError as exc:
            raise ValueError(f"{label} is not valid hexadecimal") from exc
    elif isinstance(value, bytes):
        data = value
    else:
        raise ValueError(f"{label} must be a hexadecimal string or bytes")
    if len(data) != expected_length:
        raise ValueError(
            f"{label} has length {len(data)}; expected {expected_length}"
        )
    return data


def validate_local_data(raw) -> dict:
    """Validate a complete local payload mapping without returning its values in errors."""
    if not isinstance(raw, dict) or set(raw) != {"nvm_tags", "section2"}:
        raise ValueError("local input must contain exactly nvm_tags and section2")
    raw_tags = raw["nvm_tags"]
    if not isinstance(raw_tags, dict):
        raise ValueError("nvm_tags must be an object keyed by decimal tag ID")
    expected = dict(NVM_TAGS)
    tags = {}
    for key, value in raw_tags.items():
        try:
            tag_id = int(key)
        except (TypeError, ValueError) as exc:
            raise ValueError("NVM tag IDs must be decimal integers") from exc
        if tag_id in tags:
            raise ValueError(f"duplicate NVM tag {tag_id}")
        if tag_id not in expected:
            raise ValueError(f"unexpected NVM tag {tag_id}")
        tags[tag_id] = _payload_bytes(
            value, len(expected[tag_id]), f"NVM tag {tag_id}"
        )
    missing = sorted(set(expected) - set(tags))
    if missing:
        raise ValueError(f"missing NVM tag IDs: {missing}")
    if tags[BD_ADDR_TAG] == bytes(6):
        raise ValueError("NVM tag 2 cannot use the all-zero placeholder as local input")
    section2 = _payload_bytes(raw["section2"], len(SECTION2_DATA), "section 2")
    return {"nvm_tags": tags, "section2": section2}


def load_local_input(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as stream:
            raw = json.load(stream)
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError("cannot read valid local CRNV21 JSON input") from exc
    return validate_local_data(raw)


def build_nvm_section(bd_addr: bytes | None = None, local_data=None) -> bytes:
    """Build NVM from zeroed template data or validated complete local input."""
    if bd_addr is not None and local_data is not None:
        raise ValueError("BD_ADDR and complete local input are mutually exclusive")
    if bd_addr is not None and len(bd_addr) != 6:
        raise ValueError("canonical BD_ADDR must contain exactly six bytes")
    normalized = validate_local_data(local_data) if local_data is not None else None
    tags_data = bytearray()
    for tag_id, template_data in NVM_TAGS:
        tag_data = template_data
        if normalized is not None:
            tag_data = normalized["nvm_tags"][tag_id]
        elif tag_id == BD_ADDR_TAG and bd_addr is not None:
            # NVM stores the canonical address in reverse octet order.
            tag_data = bd_addr[::-1]
        tags_data.extend(struct.pack("<H", tag_id))
        tags_data.extend(struct.pack("<H", len(tag_data)))
        tags_data.extend(struct.pack("<I", 0))
        tags_data.extend(struct.pack("<I", 0))
        tags_data.extend(tag_data)
    return bytes(tags_data)


def pack_tlv(tlv_type: int, data: bytes) -> bytes:
    """Pack data as [4-byte type/length header][data]."""
    return struct.pack("<I", (len(data) << 8) | tlv_type) + data


def generate(bd_addr: bytes | None = None, local_data=None) -> bytes:
    """Generate crnv21.bin from placeholders or validated local input."""
    normalized = validate_local_data(local_data) if local_data is not None else None
    if bd_addr is not None and normalized is not None:
        raise ValueError("BD_ADDR and complete local input are mutually exclusive")
    inner = pack_tlv(TLV_TYPE_NVM, build_nvm_section(bd_addr, normalized))
    section2 = normalized["section2"] if normalized is not None else SECTION2_DATA
    inner += pack_tlv(TLV_TYPE_VENDOR, section2)
    return pack_tlv(TLV_TYPE_ENCLOSING, inner)


def main() -> int:
    output = sys.argv[1] if len(sys.argv) > 1 else "crnv21.bin"
    local_path = os.environ.get("WCN3990_CRNV21_JSON")
    override = os.environ.get("WCN3990_BD_ADDR")
    try:
        if local_path and override:
            raise ValueError("WCN3990_CRNV21_JSON and WCN3990_BD_ADDR are mutually exclusive")
        local_data = load_local_input(local_path) if local_path else None
        bd_addr = parse_bd_addr(override) if override else None
        data = generate(bd_addr=bd_addr, local_data=local_data)
        with open(output, "wb") as stream:
            stream.write(data)
    except (OSError, ValueError) as exc:
        raise SystemExit(f"error: {exc}") from exc

    print(f"Generated {output}: {len(data)} bytes")
    print(f"  NVM tags: {len(NVM_TAGS)}")
    print(f"  Section 2: {len(SECTION2_DATA)} bytes")
    if local_data is not None:
        print("  Payload: complete local input applied (values not logged; deployment not validated)")
    elif bd_addr is not None:
        print("  Payload: tag 2 local override only; other placeholders remain (not deployable)")
    else:
        print("  Payload: all-zero structural placeholders (not deployable)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
