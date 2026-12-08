# SPDX-License-Identifier: BSD-3-Clause
"""Tests for luma_acdb and luma-acdb-extract on synthetic ACDB files only.
No vendor data is used or needed: every value below is made up."""

import importlib.machinery
import importlib.util
import os
import struct
import tempfile
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
import sys  # noqa: E402
sys.path.insert(0, HERE)
import luma_acdb  # noqa: E402

_loader = importlib.machinery.SourceFileLoader("extract", os.path.join(HERE, "luma-acdb-extract"))
_spec = importlib.util.spec_from_loader("extract", _loader)
extract = importlib.util.module_from_spec(_spec)
_loader.exec_module(extract)

SG = 0xB0000001
SP, VI, OTHER = 0x100, 0x101, 0x102  # synthetic instance ids


def u32(*v):
    return struct.pack(f"<{len(v)}I", *v)


class Pool:
    def __init__(self):
        self.data = b""

    def add(self, payload):
        off = len(self.data)
        self.data += u32(len(payload)) + payload
        return off


def static_cfg(speakers, rate=8000):
    return u32(speakers, rate, 40, 1000, 1, 0, 0, 8, 1, 0, 200)


def chmap(n):
    return u32(n, *range(1, n + 1))


def build_acdb(speakers=4, sp_module=0x070010E2, extra_default=(), tag_values=(4,), drop_chunk=None):
    pool = Pool()
    # graph: one GKV {0x1000006: 1} -> subgraph list [SG]
    sglist = pool.add(u32(1, SG, 0))
    gkvt = u32(1, 1, 1, 0x1000006, 0)
    gkvl = u32(1, 1, 1, sglist, 0)
    # default calibration (CSLU -> CAKT key table 0 keys -> CDLU 0 keys 1 entry)
    defaults = [(SP, 0x08001026, u32(1)), (SP, 0x080011EA, u32(0)),
                (VI, 0x080011F6, static_cfg(4)), (VI, 0x08001203, chmap(8)),
                (OTHER, 0x08001026, u32(1))] + list(extra_default)
    cdde = u32(len(defaults)) + b"".join(u32(i, p) for i, p, _ in defaults)
    cddo = u32(len(defaults)) + b"".join(u32(pool.add(d)) for _, _, d in defaults)
    cslu = u32(1, SG, 1, 0, 0)
    cakt = u32(0)
    cdlu = u32(0, 1, 0, 0, 0)
    # tag 0x401000b keyed by speaker count: 2 and 4
    tagged = []
    for n in (2, 4):
        tagged.append(((n,), [(VI, 0x080011F6, static_cfg(n)), (VI, 0x08001203, chmap(2 * n))]))
    mtde = mtdo = b""
    mtlu = u32(1, len(tagged))
    for keys, params in tagged:
        d_off, o_off = len(mtde), len(mtdo)
        mtde += u32(len(params)) + b"".join(u32(i, p) for i, p, _ in params)
        mtdo += u32(len(params)) + b"".join(u32(pool.add(d)) for _, _, d in params)
        mtlu += u32(*keys, d_off, o_off)
    mtkt = u32(1, SG, 0x401000B, 0)
    mods = [(sp_module, SP), (0x070010E3, VI), (0x07001024, OTHER)]
    sgit_body = u32(2, len(mods)) + b"".join(u32(m, i) for m, i in mods)
    sgit = u32(1, SG, 1, len(sgit_body)) + sgit_body
    chunks = [("HEAD", u32(1, 1)), ("GKVT", gkvt), ("GKVL", gkvl), ("CSLU", cslu), ("CAKT", cakt),
              ("CDLU", cdlu), ("CDDE", cdde), ("CDDO", cddo), ("MTKT", mtkt), ("MTLU", mtlu),
              ("MTDE", mtde), ("MTDO", mtdo), ("SGIT", sgit), ("POOL", pool.data)]
    body = b"".join(c.encode() + u32(len(d)) + d for c, d in chunks if c != drop_chunk)
    return b"ACDB" + u32(0, len(body)) + body


ROW = {"amps": "4", "sp_subgraph": hex(SG), "vi_rate": "48000",
       "sp_map": f"{SP:#x}:0x070010e2:0x6054,{VI:#x}:0x070010e3:0x61b2", "sp_tags": "0x401000b=4"}


class ParserTests(unittest.TestCase):
    def test_walks_graphs_cal_tags_modules(self):
        a = luma_acdb.Acdb(build_acdb())
        self.assertEqual(a.graphs()[0].subgraphs, (SG,))
        self.assertEqual(len(a.subgraph_cal()[0].params), 5)
        self.assertEqual([e.keys for e in a.tag_cal()], [(2,), (4,)])
        self.assertEqual(a.subgraph_modules()[SG][VI], 0x070010E3)

    def test_rejects_garbage(self):
        good = build_acdb()
        for bad in (b"", b"XXXX" + good[4:], good[:-3], good[:12] + b"HEAD" + u32(1 << 30)):
            with self.assertRaises(luma_acdb.AcdbError):
                luma_acdb.Acdb(bad)

    def test_out_of_bounds_offset(self):
        blob = bytearray(build_acdb())
        i = blob.index(b"CSLU") + 8
        struct.pack_into("<I", blob, i + 16, 0x7FFFFFF0)  # CDLU offset far outside
        with self.assertRaises(luma_acdb.AcdbError):
            luma_acdb.Acdb(bytes(blob)).subgraph_cal()


class ExtractTests(unittest.TestCase):
    def records(self, **kw):
        return extract.select(luma_acdb.Acdb(build_acdb(**kw)), dict(ROW))

    def test_select_maps_iids_applies_tags_and_rate(self):
        recs = self.records()
        iids = {r[0] for r in recs}
        self.assertEqual(iids, {0x6054, 0x61B2})  # OTHER is not mapped
        static = next(d for i, p, d in recs if p == 0x080011F6)
        self.assertEqual(struct.unpack_from("<2I", static), (4, 48000))

    def test_refuses(self):
        cases = [
            dict(sp_module=0x07001000),                         # iid is not the SP module
            dict(extra_default=[(SP, 0x080011F5, u32(1))]),     # kernel-owned R0T0
            dict(drop_chunk="MTKT"),                            # damaged file
        ]
        for kw in cases:
            with self.subTest(kw=kw), self.assertRaises((extract.Refuse, luma_acdb.AcdbError)):
                self.records(**kw)
        for key, value in (("amps", "2"), ("sp_tags", "0x401000b=3"), ("sp_tags", ""),
                           ("vi_rate", "44100"), ("sp_subgraph", "0xb0000009")):
            row = dict(ROW, **{key: value})
            with self.subTest(row=key), self.assertRaises(extract.Refuse):
                extract.select(luma_acdb.Acdb(build_acdb()), row)

    def test_encode_decode_roundtrip_and_kernel_checks(self):
        recs = self.records()
        blob = extract.encode(recs)
        self.assertEqual(len(blob) % 8, 0)
        self.assertEqual(extract.decode(blob), recs)
        for bad in (blob[:-8], blob + b"\0" * 8, b"\0" * 4 + blob[4:],
                    blob[:16] + u32(0) + blob[20:]):
            with self.assertRaises(extract.Refuse):
                extract.decode(bad)

    def test_build_cli_pins_hash_and_writes_nothing_on_refusal(self):
        acdb = build_acdb()
        import hashlib
        with tempfile.TemporaryDirectory() as d:
            ap, bp, out = (os.path.join(d, n) for n in ("a.acdb", "boards.tsv", "x-cal.bin"))
            with open(ap, "wb") as f:
                f.write(acdb)
            cols = dict(ROW, source="glymur/X.m4", firmware="qcom/glymur/X-tplg.bin", speakers="validating",
                        acdb_path="a.acdb", acdb_sha256=hashlib.sha256(acdb).hexdigest())
            with open(bp, "w", encoding="utf-8") as f:
                f.write("\t".join(cols[c] for c in extract.BOARD_COLUMNS) + "\n")
            argv = ["build", "--board", "X", "--acdb", ap, "--out", out, "--boards", bp]
            self.assertEqual(extract.main(argv), 0)
            with open(out, "rb") as f:
                self.assertTrue(extract.decode(f.read()))
            os.unlink(out)
            with open(ap, "ab") as f:
                f.write(b"\0")  # hash no longer matches
            self.assertEqual(extract.main(argv), 1)
            self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
