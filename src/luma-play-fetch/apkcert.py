# SPDX-License-Identifier: Apache-2.0
"""Signer certificates of an APK from its APK Signing Block (v3, then v2).

Only reads the certificates; it does not verify the signatures over the APK
contents (Android's package manager does that at install time). The point here
is to refuse anything not signed by the expected Google certificate before it
is offered to the instance at all.
"""
import hashlib
import struct


MAGIC = b"APK Sig Block 42"
V2 = 0x7109871A
V3 = 0xF05368C0


def _lp(buf, off):
    """Length-prefixed (uint32 LE) slice -> (bytes, next offset)."""
    (n,) = struct.unpack_from("<I", buf, off)
    return buf[off + 4:off + 4 + n], off + 4 + n


def _signing_block(data):
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise ValueError("not a zip")
    (cd_off,) = struct.unpack_from("<I", data, eocd + 16)
    if data[cd_off - 16:cd_off] != MAGIC:
        raise ValueError("no APK Signing Block")
    (size,) = struct.unpack_from("<Q", data, cd_off - 24)
    start = cd_off - size - 8
    pairs = data[start + 8:cd_off - 24]
    out, off = {}, 0
    while off < len(pairs):
        (n,) = struct.unpack_from("<Q", pairs, off)
        (pid,) = struct.unpack_from("<I", pairs, off + 8)
        out[pid] = pairs[off + 12:off + 8 + n]
        off += 8 + n
    return out


def signer_certs(path):
    """DER certificates of the first signer, from the v3 block if present, else v2."""
    data = open(path, "rb").read()
    block = _signing_block(data)
    scheme = V3 if V3 in block else V2
    if scheme not in block:
        raise ValueError("no v2/v3 signature")
    signers, _ = _lp(block[scheme], 0)
    signer, _ = _lp(signers, 0)
    signed_data, _ = _lp(signer, 0)
    _digests, off = _lp(signed_data, 0)
    certs_seq, _ = _lp(signed_data, off)
    certs, off = [], 0
    while off < len(certs_seq):
        c, off = _lp(certs_seq, off)
        certs.append(c)
    return certs


def signer_sha256(path):
    return hashlib.sha256(signer_certs(path)[0]).hexdigest()


if __name__ == "__main__":
    import sys
    for p in sys.argv[1:]:
        certs = signer_certs(p)
        print(hashlib.sha256(certs[0]).hexdigest(), hashlib.sha1(certs[0]).hexdigest(), p)
