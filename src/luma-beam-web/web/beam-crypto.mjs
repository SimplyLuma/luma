// SPDX-License-Identifier: MPL-2.0
// SPAKE2 (RFC 9382, P256-SHA256-HKDF-HMAC) and SHA-256/HMAC/HKDF in plain JavaScript.
// crypto.subtle exists only in secure contexts, and the receiver page is usually
// served over plain HTTP from the sender on the LAN, so nothing here depends on it.
// Mirrors luma_beam_web/spake2.py; both are tested against RFC 9382 Appendix B.

const K256 = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

export function sha256(data) {
  const bitLen = data.length * 8;
  const padded = new Uint8Array(((data.length + 9 + 63) >> 6) << 6);
  padded.set(data);
  padded[data.length] = 0x80;
  const view = new DataView(padded.buffer);
  view.setUint32(padded.length - 8, Math.floor(bitLen / 0x100000000));
  view.setUint32(padded.length - 4, bitLen >>> 0);
  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const w = new Uint32Array(64);
  const rotr = (x, n) => (x >>> n) | (x << (32 - n));
  for (let off = 0; off < padded.length; off += 64) {
    for (let i = 0; i < 16; i++) w[i] = view.getUint32(off + i * 4);
    for (let i = 16; i < 64; i++) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i++) {
      const t1 = (hh + (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) + ((e & f) ^ (~e & g)) + K256[i] + w[i]) >>> 0;
      const t2 = ((rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) + ((a & b) ^ (a & c) ^ (b & c))) >>> 0;
      hh = g; g = f; f = e; e = (d + t1) >>> 0; d = c; c = b; b = a; a = (t1 + t2) >>> 0;
    }
    const add = [a, b, c, d, e, f, g, hh];
    for (let i = 0; i < 8; i++) h[i] = (h[i] + add[i]) >>> 0;
  }
  const out = new Uint8Array(32);
  const outView = new DataView(out.buffer);
  for (let i = 0; i < 8; i++) outView.setUint32(i * 4, h[i]);
  return out;
}

export function concat(...parts) {
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let off = 0;
  for (const p of parts) { out.set(p, off); off += p.length; }
  return out;
}

export const utf8 = (s) => new TextEncoder().encode(s);
export const toHex = (b) => Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
export function fromHex(s) {
  if (s.length % 2 || /[^0-9a-f]/i.test(s)) throw new Error('bad hex');
  const out = new Uint8Array(s.length / 2);
  for (let i = 0; i < out.length; i++) out[i] = parseInt(s.substr(i * 2, 2), 16);
  return out;
}

export function hmac(key, message) {
  let k = key.length > 64 ? sha256(key) : key;
  const block = new Uint8Array(64);
  block.set(k);
  const ipad = block.map((x) => x ^ 0x36);
  const opad = block.map((x) => x ^ 0x5c);
  return sha256(concat(opad, sha256(concat(ipad, message))));
}

export function hkdf(ikm, salt, info, length) {
  const prk = hmac(salt.length ? salt : new Uint8Array(32), ikm);
  const out = [];
  let block = new Uint8Array(0);
  for (let counter = 1, have = 0; have < length; counter++) {
    block = hmac(prk, concat(block, info, new Uint8Array([counter])));
    out.push(block);
    have += block.length;
  }
  return concat(...out).slice(0, length);
}

export function equalBytes(a, b) {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];
  return diff === 0;
}

// P-256
const P = 0xffffffff00000001000000000000000000000000ffffffffffffffffffffffffn;
const A = P - 3n;
const B = 0x5ac635d8aa3a93e7b3ebbd55769886bc651d06b0cc53b0f63bce3c3e27d2604bn;
const N = 0xffffffff00000000ffffffffffffffffbce6faada7179e84f3b9cac2fc632551n;
const G = [
  0x6b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296n,
  0x4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5n,
];

const mod = (a, m = P) => { const r = a % m; return r < 0n ? r + m : r; };
function inv(a, m = P) {
  let [r0, r1, s0, s1] = [mod(a, m), m, 1n, 0n];
  while (r1 !== 0n) {
    const q = r0 / r1;
    [r0, r1] = [r1, r0 - q * r1];
    [s0, s1] = [s1, s0 - q * s1];
  }
  if (r0 !== 1n) throw new Error('not invertible');
  return mod(s0, m);
}
function powmod(b, e, m = P) {
  let r = 1n; b = mod(b, m);
  while (e > 0n) { if (e & 1n) r = r * b % m; b = b * b % m; e >>= 1n; }
  return r;
}
function add(p1, p2) {
  if (p1 === null) return p2;
  if (p2 === null) return p1;
  const [x1, y1] = p1, [x2, y2] = p2;
  let lam;
  if (x1 === x2) {
    if (mod(y1 + y2) === 0n) return null;
    lam = mod((3n * x1 * x1 + A) * inv(2n * y1));
  } else {
    lam = mod((y2 - y1) * inv(x2 - x1));
  }
  const x3 = mod(lam * lam - x1 - x2);
  return [x3, mod(lam * (x1 - x3) - y1)];
}
const neg = (p) => (p === null ? null : [p[0], mod(-p[1])]);
function mul(k, p) {
  let r = null, q = p;
  k = mod(k, N);
  while (k > 0n) { if (k & 1n) r = add(r, q); q = add(q, q); k >>= 1n; }
  return r;
}
const bytesToInt = (b) => (b.length ? BigInt('0x' + toHex(b)) : 0n);
const intToBytes = (n, len) => fromHex(n.toString(16).padStart(len * 2, '0'));
function onCurve([x, y]) {
  return x >= 0n && x < P && y >= 0n && y < P && mod(y * y - (x * x * x + A * x + B)) === 0n;
}
export function decodePoint(b) {
  let pt;
  if (b.length === 65 && b[0] === 4) {
    pt = [bytesToInt(b.slice(1, 33)), bytesToInt(b.slice(33))];
  } else if (b.length === 33 && (b[0] === 2 || b[0] === 3)) {
    const x = bytesToInt(b.slice(1));
    let y = powmod(x * x * x + A * x + B, (P + 1n) / 4n);
    if ((y & 1n) !== BigInt(b[0] & 1)) y = P - y;
    pt = [x, y];
  } else {
    throw new Error('bad point encoding');
  }
  if (!onCurve(pt)) throw new Error('point not on P-256');
  return pt;
}
const encodePoint = (p) => concat(new Uint8Array([4]), intToBytes(p[0], 32), intToBytes(p[1], 32));
const M = decodePoint(fromHex('02886e2f97ace46e55ba9dd7242579f2993b64e16ef3dcab95afd497333d8fa12f'));
const NPT = decodePoint(fromHex('03d8bbd6c639c62937b04d997f38c3770719c629d7014d49a24b4f98baa1292b49'));

export function passwordScalar(code) {
  const digits = String(code).replace(/\D/g, '');
  return bytesToInt(hkdf(utf8(digits), utf8('luma-beam-web/1'), utf8('room code'), 40)) % N;
}

function randomScalar() {
  const bytes = new Uint8Array(48);
  crypto.getRandomValues(bytes); // available in insecure contexts too
  return (bytesToInt(bytes) % (N - 1n)) + 1n;
}

function lp(b) {
  const len = new Uint8Array(8);
  new DataView(len.buffer).setUint32(0, b.length, true);
  return concat(len, b);
}

// side "A" is the browser, "B" the sender.
export class Spake2 {
  constructor(side, w, idA, idB, scalar) {
    this.side = side; this.w = w; this.idA = idA; this.idB = idB;
    this.x = scalar ?? randomScalar();
    this.message = encodePoint(add(mul(this.x, G), mul(w, side === 'A' ? M : NPT)));
  }

  finish(peerMessage) {
    const peer = decodePoint(peerMessage);
    const k = mul(this.x, add(peer, neg(mul(this.w, this.side === 'A' ? NPT : M))));
    if (k === null) throw new Error('degenerate shared point');
    const [pA, pB] = this.side === 'A' ? [this.message, peerMessage] : [peerMessage, this.message];
    const tt = concat(lp(this.idA), lp(this.idB), lp(pA), lp(pB), lp(encodePoint(k)), lp(intToBytes(this.w, 32)));
    const digest = sha256(tt);
    const kc = hkdf(digest.slice(16), new Uint8Array(0), utf8('ConfirmationKeys'), 32);
    const keys = { ke: digest.slice(0, 16), kcA: kc.slice(0, 16), kcB: kc.slice(16), transcript: tt };
    keys.confirmation = (side) => hmac(side === 'A' ? keys.kcA : keys.kcB, tt);
    return keys;
  }
}
