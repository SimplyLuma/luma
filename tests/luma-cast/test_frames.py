# SPDX-License-Identifier: MPL-2.0
import unittest

from luma_cast import frames


class FramesTest(unittest.TestCase):
    def test_header_is_32_bytes_little_endian(self):
        packed = frames.pack(frames.KIND_VIDEO, b"abc", flags=frames.FLAG_KEYFRAME, pts=5, capture_time=7, sequence=9)
        self.assertEqual(len(packed), 35)
        self.assertEqual(packed[:4], b"LCF1")
        self.assertEqual(packed[4], 1)
        self.assertEqual(packed[5], 1)
        self.assertEqual(int.from_bytes(packed[8:16], "little"), 5)
        self.assertEqual(int.from_bytes(packed[16:24], "little"), 7)
        self.assertEqual(int.from_bytes(packed[24:28], "little"), 3)
        self.assertEqual(int.from_bytes(packed[28:32], "little"), 9)

    def test_reader_handles_split_input(self):
        stream = frames.pack_format({"media": "video", "codec": "vp8"}) + frames.pack(
            frames.KIND_VIDEO, b"x" * 1000, flags=1, pts=1) + frames.pack(frames.KIND_END, b"")
        reader = frames.Reader()
        out = []
        for i in range(0, len(stream), 7):
            out += reader.feed(stream[i:i + 7])
        self.assertEqual([f.kind for f in out], [3, 1, 4])
        self.assertEqual(out[0].format()["codec"], "vp8")
        self.assertTrue(out[1].keyframe)
        self.assertEqual(len(out[1].payload), 1000)

    def test_bad_magic_is_rejected(self):
        with self.assertRaises(ValueError):
            frames.Reader().feed(b"XXXX" + bytes(28))


if __name__ == "__main__":
    unittest.main()
