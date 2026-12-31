#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Remove the pinned dormant nested archive from the reatoll donor ramdisk.

The newc filter copies every other entry byte-for-byte and never extracts paths.
The expected hashes make this specific to the reviewed donor input.
"""

import hashlib
import os
import sys

EXPECTED_INPUT_SHA256 = "70024c36676a1cf5725c6dc3df5560ebac11e8768e1c02ee488a70055f178078"
EXPECTED_REMOVED_SHA256 = "a79faa1793340308a4b7c8d6bea800ca7f83675148b1aa93c12b0c4e478aef72"
REMOVED_NAME = "r.cpio"
TRAILER_NAME = "TRAILER!!!"
HEADER_SIZE = 110


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def align4(value: int) -> int:
    return (value + 3) & ~3


def parse_entry(data: bytes, offset: int) -> tuple[str, int, int, int]:
    if offset + HEADER_SIZE > len(data):
        raise ValueError(f"truncated newc header at offset {offset}")
    header = data[offset:offset + HEADER_SIZE]
    if header[:6] != b"070701":
        raise ValueError(f"invalid newc magic at offset {offset}")
    try:
        fields = [int(header[6 + 8 * i:14 + 8 * i], 16) for i in range(13)]
    except ValueError as error:
        raise ValueError(f"invalid newc header at offset {offset}") from error
    file_size = fields[6]
    name_size = fields[11]
    if name_size < 1:
        raise ValueError(f"invalid newc name size at offset {offset}")
    name_start = offset + HEADER_SIZE
    name_end = name_start + name_size
    if name_end > len(data):
        raise ValueError(f"truncated newc name at offset {offset}")
    raw_name = data[name_start:name_end]
    if raw_name[-1:] != b"\0" or b"\0" in raw_name[:-1]:
        raise ValueError(f"invalid newc name at offset {offset}")
    try:
        name = raw_name[:-1].decode("utf-8")
    except UnicodeDecodeError as error:
        raise ValueError(f"non-UTF-8 newc name at offset {offset}") from error
    if name.startswith("/") or ".." in name.split("/"):
        raise ValueError(f"unsafe newc path at offset {offset}: {name!r}")
    data_start = align4(name_end)
    data_end = data_start + file_size
    entry_end = align4(data_end)
    if data_start > len(data) or entry_end > len(data):
        raise ValueError(f"truncated newc payload at offset {offset}")
    return name, data_start, data_end, entry_end


def filter_archive(data: bytes) -> tuple[bytes, int, int]:
    input_hash = sha256(data)
    if input_hash != EXPECTED_INPUT_SHA256:
        raise ValueError(f"unexpected donor cpio SHA-256: {input_hash}")
    output = bytearray()
    offset = 0
    input_entries = 0
    removed = 0
    trailer_found = False
    while offset < len(data):
        name, data_start, data_end, entry_end = parse_entry(data, offset)
        raw_entry = data[offset:entry_end]
        if name == TRAILER_NAME:
            if any(data[entry_end:]):
                raise ValueError("nonzero data follows the newc trailer")
            output.extend(raw_entry)
            offset = entry_end
            trailer_found = True
            break
        input_entries += 1
        normalized_name = name[2:] if name.startswith("./") else name
        if normalized_name == REMOVED_NAME:
            removed += 1
            removed_hash = sha256(data[data_start:data_end])
            if removed_hash != EXPECTED_REMOVED_SHA256:
                raise ValueError(f"unexpected removed payload SHA-256: {removed_hash}")
        else:
            output.extend(raw_entry)
        offset = entry_end
    if not trailer_found:
        raise ValueError("newc trailer is missing")
    if removed != 1:
        raise ValueError(f"expected exactly one {REMOVED_NAME} entry, found {removed}")
    output.extend(b"\0" * (-len(output) % 512))
    return bytes(output), input_entries, removed


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit(f"usage: {sys.argv[0]} INPUT_CPIO OUTPUT_CPIO")
    input_path, output_path = sys.argv[1:]
    with open(input_path, "rb") as source:
        data = source.read()
    cleaned, input_entries, removed = filter_archive(data)
    if os.path.exists(output_path):
        raise ValueError(f"refusing to replace existing output: {output_path}")
    with open(output_path, "xb") as destination:
        destination.write(cleaned)
    print(f"INPUT_SHA256={sha256(data)}")
    print(f"OUTPUT_SHA256={sha256(cleaned)}")
    print(f"REMOVED_SHA256={EXPECTED_REMOVED_SHA256}")
    print(f"INPUT_ENTRIES={input_entries}")
    print(f"OUTPUT_ENTRIES={input_entries - removed}")
    print(f"REMOVED_ENTRIES={removed}")
    print(f"INPUT_BYTES={len(data)}")
    print(f"OUTPUT_BYTES={len(cleaned)}")


if __name__ == "__main__":
    main()
