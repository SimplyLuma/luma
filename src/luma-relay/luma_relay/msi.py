"""Name and maker of a program from its .msi file, read without running anything.

An .msi is a small file system (MS-CFB); one stream in it holds a summary as
Windows shows it under Properties: subject = the program, author = its maker.
"""
from __future__ import annotations

import re
import struct
from pathlib import Path

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
SUMMARY = "\x05SummaryInformation"
END = 0xFFFFFFFA  # this and everything above is no sector
LARGEST_STREAM = 1 << 20
SUBJECT, AUTHOR = 3, 4
#: What makers add for themselves; a person looks for "7-Zip".
ASIDE = re.compile(r"""\s*(\([^()]*(x64|x86|arm64|\d\d-?bit|edition|installer|msi)[^()]*\)
                       |\b(installer|setup|package|installation|(64|32)-?bit|x64|x86)\b(?=\W*$))""", re.I | re.X)
VERSION = re.compile(r"\s*\b(?:version|release|v)?\s*(\d+(?:\.\d+)+)\b", re.I)


def _chain(table: list[int], start: int, limit: int) -> list[int]:
    found = []
    while start < END and start < len(table) and len(found) < limit:
        found.append(start)
        start = table[start]
    return found


def _stream(data, name: str) -> bytes:
    head = data(0, 512)
    if head[:8] != MAGIC:
        return b""
    big, small = 1 << struct.unpack_from("<H", head, 30)[0], 1 << struct.unpack_from("<H", head, 32)[0]
    if big not in (512, 4096) or small != 64:
        return b""
    fats, directory = struct.unpack_from("<II", head, 44)
    limit, first_small = struct.unpack_from("<II", head, 56)
    first_more, more = struct.unpack_from("<II", head, 68)

    def sector(number: int) -> bytes:
        return data((number + 1) * big, big)

    places = list(struct.unpack_from("<109I", head, 76))
    while first_more < END and more and len(places) < 1 << 16:
        words = struct.unpack(f"<{big // 4}I", sector(first_more))
        places += words[:-1]
        first_more, more = words[-1], more - 1
    table: list[int] = []
    for place in places[:min(fats, 1 << 12)]:
        if place < END:
            table += struct.unpack(f"<{big // 4}I", sector(place))
    root = None
    for number in _chain(table, directory, 1 << 10):
        block = sector(number)
        for at in range(0, big, 128):
            length = struct.unpack_from("<H", block, at + 64)[0]
            start, size = struct.unpack_from("<II", block, at + 116)
            if block[at + 66] == 5:
                root = start
            if block[at + 66] != 2 or block[at:at + max(0, min(length, 64) - 2)].decode("utf-16-le", "replace") != name:
                continue
            size = min(size, LARGEST_STREAM)
            if size >= limit:
                return b"".join(sector(item) for item in _chain(table, start, size // big + 1))[:size]
            minis = b"".join(sector(item) for item in _chain(table, first_small, 1 << 10))
            small_table = list(struct.unpack(f"<{len(minis) // 4}I", minis))
            body = b"".join(sector(item) for item in _chain(table, root or 0, 1 << 11))
            return b"".join(body[item * 64:item * 64 + 64] for item in _chain(small_table, start, size // 64 + 1))[:size]
    return b""


def summary(path: Path) -> dict[int, str]:
    """The texts of the summary; nothing when the file is damaged."""
    try:
        with path.open("rb") as stream:
            def data(offset: int, length: int) -> bytes:
                stream.seek(offset)
                found = stream.read(length)
                if len(found) != length:
                    raise ValueError("short")
                return found
            values = _stream(data, SUMMARY)
        start = struct.unpack_from("<I", values, 44)[0]
        count = struct.unpack_from("<I", values, start + 4)[0]
        found, encoding = {}, "cp1252"
        for index in range(min(count, 64)):
            key, offset = struct.unpack_from("<II", values, start + 8 + 8 * index)
            kind = struct.unpack_from("<I", values, start + offset)[0]
            if key == 1 and kind == 2:
                page = struct.unpack_from("<H", values, start + offset + 4)[0]
                encoding = "utf-8" if page == 65001 else f"cp{page}" if page else encoding
            if kind == 30:
                length = struct.unpack_from("<I", values, start + offset + 4)[0]
                raw = values[start + offset + 8:start + offset + 8 + min(length, 1024)]
                found[key] = raw.split(b"\0")[0].decode(encoding, "replace").strip()
        return found
    except (OSError, ValueError, struct.error, LookupError):
        return {}


def describe(path: Path) -> tuple[str, str, str]:
    """(name, version, maker), each empty when the file doesn't say."""
    found = summary(path)
    name, version = found.get(SUBJECT, ""), ""
    if name.lower() in {"blank project template", "installation database"}:
        name = ""
    before = None
    while before != name:
        before, name = name, ASIDE.sub("", name).strip(" -,")
    match = VERSION.search(name)
    if match and match.start():
        version, name = match.group(1), (name[:match.start()] + name[match.end():]).strip(" -,")
    return name, version, ASIDE.sub("", found.get(AUTHOR, "")).strip()
