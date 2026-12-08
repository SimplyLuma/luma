# SPDX-License-Identifier: BSD-3-Clause
"""Read-only parser for Qualcomm AudioReach ACDB calibration databases.

The file is a little-endian chunk container: "ACDB", u32 version, u32 size,
then chunks of (4-byte id, u32 size, data). This module walks the chunks that
hold subgraph calibration (CSLU -> CAKT/CDLU -> CDDE/CDDO -> POOL) and the
graph key tables (GKVT -> GKVL -> POOL subgraph lists). It never writes and
never trusts an offset: every read is bounds-checked against its chunk.
"""

import struct
from dataclasses import dataclass, field

MAGIC = b"ACDB"


class AcdbError(ValueError):
    pass


@dataclass(frozen=True)
class Param:
    """One calibration parameter: module instance id, parameter id, payload."""
    iid: int
    pid: int
    data: bytes


@dataclass
class CalEntry:
    """Parameters selected by one calibration key vector of one subgraph."""
    subgraph: int
    ckv: tuple  # ((key, value), ...), empty for the default entry
    params: list = field(default_factory=list)


@dataclass
class TagEntry:
    """Parameters selected by one module tag and its key values."""
    subgraph: int
    tag: int
    keys: tuple  # key values, in the tag's key order
    params: list = field(default_factory=list)


@dataclass
class Graph:
    gkv: tuple  # ((key, value), ...)
    subgraphs: tuple  # subgraph ids


class Chunk:
    def __init__(self, cid, data):
        self.cid = cid
        self.data = data

    def u32(self, off):
        if off < 0 or off + 4 > len(self.data):
            raise AcdbError(f"{self.cid}: read at {off:#x} outside {len(self.data):#x} bytes")
        return struct.unpack_from("<I", self.data, off)[0]

    def u32s(self, off, n):
        if n < 0 or off < 0 or off + 4 * n > len(self.data):
            raise AcdbError(f"{self.cid}: {n} words at {off:#x} outside {len(self.data):#x} bytes")
        return struct.unpack_from(f"<{n}I", self.data, off)

    def bytes(self, off, n):
        if n < 0 or off < 0 or off + n > len(self.data):
            raise AcdbError(f"{self.cid}: {n} bytes at {off:#x} outside {len(self.data):#x} bytes")
        return self.data[off:off + n]


class Acdb:
    # Upper bound on table counts, far above anything a real file holds; stops
    # a corrupt count from turning into a long loop.
    MAX_COUNT = 1 << 16

    def __init__(self, blob):
        if len(blob) < 12 or blob[:4] != MAGIC:
            raise AcdbError("not an ACDB file")
        _, size = struct.unpack_from("<II", blob, 4)
        if size != len(blob) - 12:
            raise AcdbError(f"header size {size} != file size {len(blob) - 12}")
        self.chunks = {}
        off = 12
        while off < len(blob):
            if off + 8 > len(blob):
                raise AcdbError("truncated chunk header")
            cid = blob[off:off + 4].decode("ascii", "replace")
            (csize,) = struct.unpack_from("<I", blob, off + 4)
            if off + 8 + csize > len(blob):
                raise AcdbError(f"chunk {cid} overruns the file")
            if cid in self.chunks:
                raise AcdbError(f"duplicate chunk {cid}")
            self.chunks[cid] = Chunk(cid, blob[off + 8:off + 8 + csize])
            off += 8 + csize

    def chunk(self, cid):
        try:
            return self.chunks[cid]
        except KeyError:
            raise AcdbError(f"missing chunk {cid}") from None

    def _count(self, n, what):
        if n > self.MAX_COUNT:
            raise AcdbError(f"implausible {what} count {n}")
        return n

    def pool_entry(self, off):
        pool = self.chunk("POOL")
        size = pool.u32(off)
        return pool.bytes(off + 4, size)

    def graphs(self):
        """Every graph key vector with its subgraph ids (GKVT -> GKVL -> POOL)."""
        gkvt, gkvl, pool = self.chunk("GKVT"), self.chunk("GKVL"), self.chunk("POOL")
        out = []
        off = 0
        ntables = self._count(gkvt.u32(off), "GKV table")
        off += 4
        for _ in range(ntables):
            nkeys, nentries = gkvt.u32s(off, 2)
            self._count(nkeys, "GKV key")
            self._count(nentries, "GKV entry")
            off += 8
            for _ in range(nentries):
                words = gkvt.u32s(off, nkeys + 1)
                off += 4 * (nkeys + 1)
                keys, lut = words[:nkeys], words[nkeys]
                lk, le = gkvl.u32s(lut, 2)
                if lk != nkeys:
                    raise AcdbError(f"GKVL table at {lut:#x} has {lk} keys, GKVT {nkeys}")
                self._count(le, "GKVL entry")
                loff = lut + 8
                for _ in range(le):
                    w = gkvl.u32s(loff, nkeys + 2)
                    loff += 4 * (nkeys + 2)
                    sgs = self._sg_list(pool, w[nkeys])
                    out.append(Graph(tuple(zip(keys, w[:nkeys])), sgs))
        return out

    def _sg_list(self, pool, off):
        size, nsg = pool.u32s(off, 2)
        self._count(nsg, "subgraph")
        end = off + 4 + size
        p = off + 8
        sgs = []
        for _ in range(nsg):
            sg, ndst = pool.u32s(p, 2)
            self._count(ndst, "subgraph destination")
            sgs.append(sg)
            p += 8 + 4 * ndst
        if p > end:
            raise AcdbError(f"subgraph list at {off:#x} overruns its size")
        return tuple(sgs)

    def subgraph_cal(self):
        """Every non-persistent calibration entry (CSLU walk), in file order."""
        cslu, cakt, cdlu = self.chunk("CSLU"), self.chunk("CAKT"), self.chunk("CDLU")
        out = []
        off = 0
        nsg = self._count(cslu.u32(off), "subgraph")
        off += 4
        for _ in range(nsg):
            sg, nckv = cslu.u32s(off, 2)
            self._count(nckv, "CKV table")
            off += 8
            for _ in range(nckv):
                kt_off, lut_off = cslu.u32s(off, 2)
                off += 8
                nk = self._count(cakt.u32(kt_off), "CKV key")
                keys = cakt.u32s(kt_off + 4, nk)
                lk, le = cdlu.u32s(lut_off, 2)
                if lk != nk:
                    raise AcdbError(f"CDLU table at {lut_off:#x} has {lk} keys, CAKT {nk}")
                self._count(le, "CDLU entry")
                p = lut_off + 8
                for _ in range(le):
                    w = cdlu.u32s(p, nk + 3)
                    p += 4 * (nk + 3)
                    entry = CalEntry(sg, tuple(zip(keys, w[:nk])))
                    entry.params = self._def_dot(w[nk], w[nk + 1])
                    out.append(entry)
        return out

    def tag_cal(self):
        """Every module tag calibration entry (MTKT -> MTLU -> MTDE/MTDO -> POOL)."""
        mtkt, mtlu = self.chunk("MTKT"), self.chunk("MTLU")
        out = []
        n = self._count(mtkt.u32(0), "tagged subgraph")
        for i in range(n):
            sg, tag, lut = mtkt.u32s(4 + 12 * i, 3)
            nk, ne = mtlu.u32s(lut, 2)
            self._count(nk, "tag key")
            self._count(ne, "tag entry")
            p = lut + 8
            for _ in range(ne):
                w = mtlu.u32s(p, nk + 2)
                p += 4 * (nk + 2)
                entry = TagEntry(sg, tag, tuple(w[:nk]))
                entry.params = self._def_dot(w[nk], w[nk + 1], "MTDE", "MTDO")
                out.append(entry)
        return out

    def subgraph_modules(self):
        """{subgraph: {instance id: module id}} from the SGIT chunk."""
        c = self.chunk("SGIT")
        n = self._count(c.u32(0), "subgraph")
        off = 4
        out = {}
        for _ in range(n):
            sg, ndom, size = c.u32s(off, 3)
            self._count(ndom, "processor domain")
            p, end = off + 12, off + 12 + size
            mods = {}
            for _ in range(ndom):
                _, nmod = c.u32s(p, 2)
                self._count(nmod, "module")
                w = c.u32s(p + 8, 2 * nmod)
                for k in range(nmod):
                    mods[w[2 * k + 1]] = w[2 * k]
                p += 8 + 8 * nmod
            if p != end:
                raise AcdbError(f"SGIT entry for {sg:#x} has {end - p} stray bytes")
            out[sg] = mods
            off = end
        return out

    def _def_dot(self, def_off, dot_off, cdef="CDDE", cdot="CDDO"):
        cdde, cddo = self.chunk(cdef), self.chunk(cdot)
        n = self._count(cdde.u32(def_off), "parameter")
        if cddo.u32(dot_off) != n:
            raise AcdbError(f"CDDE {def_off:#x} and CDDO {dot_off:#x} disagree on the count")
        pairs = cdde.u32s(def_off + 4, 2 * n)
        offs = cddo.u32s(dot_off + 4, n)
        return [Param(pairs[2 * i], pairs[2 * i + 1], self.pool_entry(offs[i])) for i in range(n)]

    def header(self):
        h = self.chunk("HEAD")
        return {"header_version": h.u32(0), "file_version": h.u32(4)}


def load(path):
    with open(path, "rb") as f:
        return Acdb(f.read())
