#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Join a split Qualcomm firmware image (NAME.mdt + NAME.b00..bNN) into one NAME.mbn.

Android keeps remote-processor firmware split: NAME.mdt holds the ELF header and
program headers (and the hash segment), NAME.bNN holds program segment NN. The
Linux kernel loads one ELF file. This writes the ELF and program headers from
the .mdt, then every segment with a file size at its p_offset, from NAME.bNN,
or from the .mdt itself when the segment lies inside it, as linux-msm's
pil-squasher does.

usage: squash-qcom-mdt.py NAME.mdt OUTPUT.mbn
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path


class SquashError(Exception):
    pass


def program_headers(mdt: bytes) -> list[tuple[int, int, int]]:
    """(index, p_offset, p_filesz) of every program header."""
    if mdt[:4] != b"\x7fELF":
        raise SquashError("not an ELF file")
    cls, data = mdt[4], mdt[5]
    if data != 1:
        raise SquashError("big-endian ELF is not a Qualcomm firmware image")
    if cls == 1:
        phoff, = struct.unpack_from("<I", mdt, 28)
        phentsize, phnum = struct.unpack_from("<HH", mdt, 42)
        fmt, off_at, size_at = "<IIIIIIII", 1, 4
    elif cls == 2:
        phoff, = struct.unpack_from("<Q", mdt, 32)
        phentsize, phnum = struct.unpack_from("<HH", mdt, 54)
        fmt, off_at, size_at = "<IIQQQQQQ", 2, 5
    else:
        raise SquashError("unknown ELF class")
    if phoff + phentsize * phnum > len(mdt):
        raise SquashError("program headers run past the .mdt")
    headers = []
    for i in range(phnum):
        fields = struct.unpack_from(fmt, mdt, phoff + i * phentsize)
        headers.append((i, fields[off_at], fields[size_at]))
    return headers, phoff + phentsize * phnum


def squash(mdt_path: Path) -> bytes:
    mdt = mdt_path.read_bytes()
    headers, header_end = program_headers(mdt)
    out = bytearray(mdt[:header_end])
    for index, offset, size in headers:
        if size == 0:
            continue
        split = mdt_path.with_suffix(f".b{index:02d}")
        if split.is_file():
            segment = split.read_bytes()
        elif offset + size <= len(mdt):
            segment = mdt[offset:offset + size]
        else:
            raise SquashError(f"segment {index} is in neither {split.name} nor the .mdt")
        if len(segment) < size:
            raise SquashError(f"{split.name} holds {len(segment)} bytes, segment {index} needs {size}")
        if len(out) < offset:
            out.extend(b"\0" * (offset - len(out)))
        out[offset:offset + size] = segment[:size]
    return bytes(out)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[-1], file=sys.stderr)
        return 2
    try:
        data = squash(Path(argv[1]))
    except (SquashError, OSError, struct.error) as exc:
        print(f"squash-qcom-mdt: {exc}", file=sys.stderr)
        return 1
    Path(argv[2]).write_bytes(data)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
