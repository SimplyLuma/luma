# SPDX-License-Identifier: Apache-2.0
"""scripts/devices/squash-qcom-mdt.py joins NAME.mdt + NAME.bNN like pil-squasher."""
import importlib.util
import struct
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("squash", ROOT / "scripts/devices/squash-qcom-mdt.py")
squash = importlib.util.module_from_spec(spec)
spec.loader.exec_module(squash)


def elf32(segments):
    """An ELF32 image: header, program headers, then each (offset, data) segment."""
    phoff, phnum = 52, len(segments)
    header = bytearray(b"\x7fELF\x01\x01\x01" + b"\0" * 9)
    header += struct.pack("<HHIIIIIHHHHHH", 2, 164, 1, 0, phoff, 0, 0, 52, 32, phnum, 0, 0, 0)
    for offset, data in segments:
        header += struct.pack("<IIIIIIII", 1, offset, 0, 0, len(data), len(data), 4, 4)
    image = bytearray(header)
    for offset, data in segments:
        image.extend(b"\0" * (offset + len(data) - len(image)))
        image[offset:offset + len(data)] = data
    return bytes(image), len(header)


class Squash(unittest.TestCase):
    def split(self, tmp, image, header_end, segments, keep_in_mdt=1):
        # Android's layout: the .mdt holds the headers and the first segment(s); .bNN each segment.
        mdt_end = max([header_end] + [o + len(d) for o, d in segments[:keep_in_mdt]])
        (tmp / "fw.mdt").write_bytes(image[:mdt_end])
        for i, (offset, data) in enumerate(segments):
            if i >= keep_in_mdt:
                (tmp / f"fw.b{i:02d}").write_bytes(data)
        return tmp / "fw.mdt"

    def test_split_image_joins_back_byte_for_byte(self):
        segments = [(0x100, b"H" * 64), (0x1000, b"A" * 300), (0x3000, b"B" * 17)]
        image, header_end = elf32(segments)
        with tempfile.TemporaryDirectory() as t:
            mdt = self.split(Path(t), image, header_end, segments)
            self.assertEqual(squash.squash(mdt), image)

    def test_missing_segment_is_an_error(self):
        segments = [(0x100, b"H" * 64), (0x1000, b"A" * 300)]
        image, header_end = elf32(segments)
        with tempfile.TemporaryDirectory() as t:
            mdt = self.split(Path(t), image, header_end, segments)
            (Path(t) / "fw.b01").unlink()
            with self.assertRaises(squash.SquashError):
                squash.squash(mdt)

    def test_short_segment_file_is_an_error(self):
        segments = [(0x100, b"H" * 64), (0x1000, b"A" * 300)]
        image, header_end = elf32(segments)
        with tempfile.TemporaryDirectory() as t:
            mdt = self.split(Path(t), image, header_end, segments)
            (Path(t) / "fw.b01").write_bytes(b"A" * 10)
            with self.assertRaises(squash.SquashError):
                squash.squash(mdt)

    def test_not_elf_is_refused(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "fw.mdt").write_bytes(b"not firmware")
            with self.assertRaises(squash.SquashError):
                squash.squash(Path(t) / "fw.mdt")


if __name__ == "__main__":
    unittest.main()
