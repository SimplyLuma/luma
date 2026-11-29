// SPDX-License-Identifier: MPL-2.0
// node tests/crypto.test.mjs [VECTORS_JSON] — the browser crypto against RFC 9382 and the
// Python room-code derivation (tests/test_js_interop.py writes it).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createHash, createHmac } from 'node:crypto';
import { Spake2, sha256, hmac, hkdf, toHex, fromHex, utf8, passwordScalar } from '../web/beam-crypto.mjs';

for (const s of ['', 'abc', 'x'.repeat(55), 'y'.repeat(56), 'z'.repeat(64), 'w'.repeat(1000)]) {
  assert.equal(toHex(sha256(utf8(s))), createHash('sha256').update(s).digest('hex'));
  assert.equal(toHex(hmac(utf8('k'.repeat(70)), utf8(s))), createHmac('sha256', 'k'.repeat(70)).update(s).digest('hex'));
}
// RFC 5869 test case 1
assert.equal(
  toHex(hkdf(fromHex('0b'.repeat(22)), fromHex('000102030405060708090a0b0c'), fromHex('f0f1f2f3f4f5f6f7f8f9'), 42)),
  '3cb25f25faacd57a90434f64d0362f2a2d2d0a90cf1a5a4c5db02d56ecc4c5bf34007208d5b887185865');

const vectors = JSON.parse(readFileSync(process.argv[2], 'utf8'));
for (const v of vectors.rfc9382) {
  const w = BigInt('0x' + v.w);
  const a = new Spake2('A', w, utf8(v.A), utf8(v.B), BigInt('0x' + v.x));
  const b = new Spake2('B', w, utf8(v.A), utf8(v.B), BigInt('0x' + v.y));
  assert.equal(toHex(a.message), v.pA);
  assert.equal(toHex(b.message), v.pB);
  for (const keys of [a.finish(b.message), b.finish(a.message)]) {
    assert.equal(toHex(keys.ke), v.Ke);
    assert.equal(toHex(keys.confirmation('A')), v.cA);
    assert.equal(toHex(keys.confirmation('B')), v.cB);
  }
}
for (const [code, w] of Object.entries(vectors.password_scalars)) {
  assert.equal(passwordScalar(code).toString(16), w);
}
console.log('beam-crypto: ok');
