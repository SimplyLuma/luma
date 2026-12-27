// SPDX-License-Identifier: Apache-2.0
//! Is this partition as its maker signed it? Android Verified Boot, checked by
//! the helper itself, because an unlocked bootloader no longer insists on it.
//!
//! `vbmeta` is signed with the maker's key and names, for `vbmeta_vendor`, the
//! key that one is signed with; `vbmeta_vendor` holds the root digest of
//! `vendor`'s hash tree. [`Checked`] then compares every block with that tree
//! at the moment it is read, so nothing that differs is ever looked at.
//!
//! The format is described in AOSP, `external/avb/README.md`. The signature is
//! RSA PKCS #1 v1.5 with SHA-256 and a 4096-bit key; only checking needs to be
//! done here, with public numbers.

use crate::lp::ReadAt;
use crate::sha256;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::io;
use std::sync::Mutex;

const BLOCK: usize = 4096;
/// `AVB_ALGORITHM_TYPE_SHA256_RSA4096`
const ALGORITHM: u64 = 2;
/// Bytes of a 4096-bit number.
const RSA: usize = 512;

type Fault = String;

fn cut(data: &[u8], at: u64, length: u64) -> Result<&[u8], Fault> {
    let end = at.checked_add(length).ok_or("a length that can't be")?;
    data.get(usize::try_from(at).map_err(|_| "too large")?..usize::try_from(end).map_err(|_| "too large")?)
        .ok_or_else(|| "it is cut off".into())
}

fn number(data: &[u8], at: u64, bytes: u64) -> Result<u64, Fault> {
    Ok(cut(data, at, bytes)?.iter().fold(0, |n, b| n << 8 | *b as u64))
}

/// What a signed `vbmeta` says.
#[derive(Debug, Default)]
pub struct Vbmeta {
    properties: HashMap<String, String>,
    /// Partition and the key its own `vbmeta` has to be signed with.
    chains: HashMap<String, Vec<u8>>,
    trees: HashMap<String, Tree>,
}

/// The description of a partition's hash tree.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Tree {
    size: u64,
    offset: u64,
    salt: Vec<u8>,
    root: [u8; 32],
}

/// Check the signature of `data` and read it. `trusted` says whether a key, as
/// AVB stores it, is the right one.
fn signed(data: &[u8], trusted: impl FnOnce(&[u8]) -> bool) -> Result<Vbmeta, Fault> {
    if cut(data, 0, 4)? != b"AVB0" || number(data, 4, 4)? != 1 {
        return Err("not a vbmeta image".into());
    }
    let (auth, aux) = (number(data, 12, 8)?, number(data, 20, 8)?);
    if auth > 1 << 16 || aux > 1 << 16 {
        return Err("it is too large".into());
    }
    if number(data, 28, 4)? != ALGORITHM {
        return Err("it isn't signed the way the maker signs".into());
    }
    // Bits that switch the checks off are as good as no signature.
    if number(data, 120, 4)? != 0 {
        return Err("its checks are switched off".into());
    }
    let header = cut(data, 0, 256)?;
    let authentication = cut(data, 256, auth)?;
    let auxiliary = cut(data, 256 + auth, aux)?;
    let part = |of, at| cut(of, number(data, at, 8)?, number(data, at + 8, 8)?);
    let (hash, signature, key) = (part(authentication, 32)?, part(authentication, 48)?, part(auxiliary, 64)?);
    if !trusted(key) {
        return Err("another key".into());
    }
    let digest = Sha256::new().chain_update(header).chain_update(auxiliary).finalize();
    if hash != &digest[..] || !rsa(key, signature, &digest) {
        return Err("the signature is wrong".into());
    }
    let mut out = Vbmeta::default();
    let mut rest = part(auxiliary, 96)?;
    while !rest.is_empty() {
        let (tag, length) = (number(rest, 0, 8)?, number(rest, 8, 8)?);
        let d = cut(rest, 16, length)?;
        rest = &rest[16 + length as usize..];
        let text = |at, length| Ok::<_, Fault>(String::from_utf8_lossy(cut(d, at, length)?).into_owned());
        match tag {
            0 => {
                let (key, value) = (number(d, 0, 8)?, number(d, 8, 8)?);
                cut(d, 16, key)?;
                out.properties.insert(text(16, key)?, text(17 + key, value)?);
            }
            1 => {
                let [name, salt, root] = [88, 92, 96].map(|at| number(d, at, 4));
                let (name, salt, root) = (name?, salt?, root?);
                let plain =
                    number(d, 28, 4)? == BLOCK as u64 && number(d, 32, 4)? == BLOCK as u64 && cut(d, 56, 7)? == b"sha256\0";
                if number(d, 0, 4)? != 1 || !plain || root != 32 {
                    return Err("a hash tree of another kind".into());
                }
                let tree = Tree {
                    size: number(d, 4, 8)?,
                    offset: number(d, 12, 8)?,
                    salt: cut(d, 164 + name, salt)?.to_vec(),
                    root: cut(d, 164 + name + salt, 32)?.try_into().map_err(|_| "digest")?,
                };
                out.trees.insert(text(164, name)?, tree);
            }
            4 => {
                let (name, key) = (number(d, 4, 4)?, number(d, 8, 4)?);
                out.chains.insert(text(76, name)?, cut(d, 76 + name, key)?.to_vec());
            }
            _ => {}
        }
    }
    Ok(out)
}

/// What the maker's signature says about `partition`.
#[derive(Debug)]
pub struct Vouched {
    pub tree: Tree,
    /// The build both signed images were made for.
    pub fingerprint: String,
}

/// Follow the signatures from `vbmeta` over `vbmeta_<partition>` to the hash
/// tree. `key` is the SHA-256 of the maker's key.
pub fn vouched(vbmeta: &[u8], chained: &[u8], partition: &str, key: &str) -> Result<Vouched, Fault> {
    let first = signed(vbmeta, |k| sha256(k) == key).map_err(|e| format!("vbmeta: {e}"))?;
    let name = format!("vbmeta_{partition}");
    let expected = first.chains.get(&name).ok_or_else(|| format!("vbmeta names no {name}"))?;
    let second = signed(chained, |k| k == &expected[..]).map_err(|e| format!("{name}: {e}"))?;
    let tree = second.trees.get(partition).ok_or_else(|| format!("{name} has no hash tree"))?.clone();
    let build = |v: &Vbmeta, of: &str| v.properties.get(&format!("com.android.build.{of}.fingerprint")).cloned();
    let fingerprint = build(&second, partition).ok_or_else(|| format!("{name} names no build"))?;
    // Both from one release, not one old and one new.
    if build(&first, "vendor_boot").as_ref() != Some(&fingerprint) {
        return Err("the signed parts belong to different builds".into());
    }
    Ok(Vouched { tree, fingerprint })
}

/// A device whose every block is compared with a signed hash tree.
pub struct Checked<D> {
    device: D,
    tree: Tree,
    /// Where each level of the tree starts, from the data upwards.
    levels: Vec<u64>,
    /// Blocks of the tree that were right.
    known: Mutex<HashMap<u64, Box<[u8; BLOCK]>>>,
}

fn bad(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, format!("hash tree: {what}"))
}

impl<D: ReadAt> Checked<D> {
    pub fn new(device: D, tree: Tree) -> io::Result<Checked<D>> {
        let block = BLOCK as u64;
        if tree.size == 0 || !tree.size.is_multiple_of(block) || tree.size > 1 << 40 || !tree.offset.is_multiple_of(block) {
            return Err(bad("size"));
        }
        let mut sizes = Vec::new();
        let mut size = tree.size;
        while size > block {
            size = (size.div_ceil(block) * 32).next_multiple_of(block);
            sizes.push(size);
        }
        // The highest level comes first.
        let mut at = tree.offset;
        let mut levels = vec![0; sizes.len()];
        for (level, size) in sizes.iter().enumerate().rev() {
            levels[level] = at;
            at = at.checked_add(*size).ok_or_else(|| bad("size"))?;
        }
        Ok(Checked { device, tree, levels, known: Mutex::default() })
    }

    fn digest(&self, block: &[u8]) -> [u8; 32] {
        Sha256::new().chain_update(&self.tree.salt).chain_update(block).finalize().into()
    }

    /// The digest that block `index` below `level` has to have.
    fn expected(&self, level: usize, index: u64) -> io::Result<[u8; 32]> {
        let Some(start) = self.levels.get(level) else { return Ok(self.tree.root) };
        let (at, within) = (start + index / 128 * BLOCK as u64, (index % 128) as usize * 32);
        let entry = |b: &[u8; BLOCK]| -> [u8; 32] { std::array::from_fn(|i| b[within + i]) };
        if let Some(known) = self.known.lock().map_err(|_| bad("lock"))?.get(&at) {
            return Ok(entry(known));
        }
        let mut block = Box::new([0; BLOCK]);
        self.device.read_at(at, &mut block[..])?;
        if self.digest(&block[..]) != self.expected(level + 1, index / 128)? {
            return Err(bad("it isn't what was signed"));
        }
        let out = entry(&block);
        self.known.lock().map_err(|_| bad("lock"))?.insert(at, block);
        Ok(out)
    }
}

impl<D: ReadAt> ReadAt for Checked<D> {
    fn read_at(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
        if offset.checked_add(data.len() as u64).is_none_or(|end| end > self.tree.size) {
            return Err(bad("outside of what is signed"));
        }
        let mut block = [0; BLOCK];
        let mut done = 0;
        while done < data.len() {
            let at = offset + done as u64;
            let (index, from) = (at / BLOCK as u64, (at % BLOCK as u64) as usize);
            self.device.read_at(index * BLOCK as u64, &mut block)?;
            if self.digest(&block) != self.expected(0, index)? {
                return Err(bad("a block isn't what was signed"));
            }
            let take = (BLOCK - from).min(data.len() - done);
            data[done..done + take].copy_from_slice(&block[from..from + take]);
            done += take;
        }
        Ok(())
    }
}

// --- the arithmetic of the signature ---

/// A 4096-bit number, lowest word first.
type Big = [u32; RSA / 4];

fn big(bytes: &[u8]) -> Option<Big> {
    let bytes: &[u8; RSA] = bytes.try_into().ok()?;
    Some(std::array::from_fn(|i| u32::from_be_bytes(std::array::from_fn(|b| bytes[RSA - 4 - 4 * i + b]))))
}

fn less(a: &Big, b: &Big) -> bool {
    a.iter().rev().cmp(b.iter().rev()).is_lt()
}

/// `a - b`, without the borrow of the highest word.
fn minus(a: &Big, b: &Big) -> Big {
    let mut borrow = 0;
    std::array::from_fn(|i| {
        let d = a[i] as i64 - b[i] as i64 + borrow;
        borrow = d >> 32;
        d as u32
    })
}

/// `2 a mod n`, for `a < n`.
fn double(a: &Big, n: &Big) -> Big {
    let high = a[a.len() - 1] >> 31;
    let twice: Big = std::array::from_fn(|i| a[i] << 1 | if i > 0 { a[i - 1] >> 31 } else { 0 });
    if high == 1 || !less(&twice, n) { minus(&twice, n) } else { twice }
}

/// `a b / 2^4096 mod n` (Montgomery), for `a, b < n`.
fn times(a: &Big, b: &Big, n: &Big, inverse: u32) -> Big {
    let mut sum = [0u32; RSA / 4 + 1];
    for x in a {
        let mut top = 0;
        for pass in 0..2 {
            let (factor, with) = if pass == 0 { (*x, b) } else { (sum[0].wrapping_mul(inverse), n) };
            let mut carry = 0;
            for (s, w) in sum.iter_mut().zip(with) {
                carry += *s as u64 + factor as u64 * *w as u64;
                *s = carry as u32;
                carry >>= 32;
            }
            carry += sum[RSA / 4] as u64;
            sum[RSA / 4] = carry as u32;
            top += carry >> 32;
        }
        // The lowest word is zero now: move everything down by one.
        sum.copy_within(1.., 0);
        sum[RSA / 4] = top as u32;
    }
    let out: Big = std::array::from_fn(|i| sum[i]);
    if sum[RSA / 4] != 0 || !less(&out, n) { minus(&out, n) } else { out }
}

/// Is `signature` the maker's for this SHA-256 digest? `key` as AVB stores it:
/// its size in bits, one helper word, the modulus, one helper number. The
/// exponent is always 65537.
fn rsa(key: &[u8], signature: &[u8], digest: &[u8]) -> bool {
    const PREFIX: [u8; 19] =
        [0x30, 0x31, 0x30, 0x0d, 0x06, 0x09, 0x60, 0x86, 0x48, 0x01, 0x65, 0x03, 0x04, 0x02, 0x01, 0x05, 0x00, 0x04, 0x20];
    if key.len() != 8 + 2 * RSA || key[..4] != 4096u32.to_be_bytes() {
        return false;
    }
    let (Some(n), Some(s)) = (big(&key[8..8 + RSA]), big(signature)) else { return false };
    if n[0] & 1 == 0 || n[RSA / 4 - 1] >> 31 == 0 || !less(&s, &n) {
        return false;
    }
    // -1/n mod 2^32, by Newton's method.
    let inverse = (0..5).fold(1u32, |i, _| i.wrapping_mul(2u32.wrapping_sub(n[0].wrapping_mul(i)))).wrapping_neg();
    // 2^8192 mod n, from 2^4096 - n.
    let square = (0..RSA * 8).fold(minus(&[0; RSA / 4], &n), |r, _| double(&r, &n));
    let base = times(&s, &square, &n, inverse);
    let power = (0..16).fold(base, |p, _| times(&p, &p, &n, inverse));
    // The last factor without the detour, which also undoes it.
    let result = times(&power, &s, &n, inverse);
    let mut want = vec![0xff; RSA];
    want[..2].copy_from_slice(&[0, 1]);
    let end = RSA - PREFIX.len() - 32;
    want[end - 1] = 0;
    want[end..RSA - 32].copy_from_slice(&PREFIX);
    want[RSA - 32..].copy_from_slice(digest);
    big(&want) == Some(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Made by tests/avb/make.sh with avbtool, openssl and a key that was
    /// thrown away. Nothing in it comes from a phone.
    macro_rules! made {
        ($name:literal) => {
            include_bytes!(concat!("../tests/avb/", $name))
        };
    }
    const VBMETA: &[u8] = made!("vbmeta.bin");
    const CHAINED: &[u8] = made!("vbmeta_vendor.bin");
    const TREE: &[u8] = made!("tree.bin");
    const SIZE: usize = 2 << 20;

    fn key() -> String {
        include_str!("../tests/avb/key.sha256").trim().into()
    }

    /// The partition: made-up content, then the tree avbtool put behind it.
    fn partition() -> Vec<u8> {
        let mut data: Vec<u8> = (0..SIZE / 4).flat_map(|i| (i as u32).wrapping_mul(2_654_435_761).to_le_bytes()).collect();
        data.extend(TREE);
        data
    }

    fn read(device: Vec<u8>, tree: &Tree, at: u64, length: usize) -> io::Result<Vec<u8>> {
        let mut out = vec![0; length];
        Checked::new(device, tree.clone())?.read_at(at, &mut out)?;
        Ok(out)
    }

    #[test]
    fn what_was_signed_is_read() {
        let v = vouched(VBMETA, CHAINED, "vendor", &key()).unwrap();
        assert_eq!(v.fingerprint, "luma/test/test:1/TEST.260101.001/1:user/test-keys");
        let whole = partition();
        assert_eq!(read(whole.clone(), &v.tree, 0, SIZE).unwrap(), whole[..SIZE]);
        assert_eq!(read(whole.clone(), &v.tree, 5000, 9000).unwrap(), whole[5000..14000]);
        assert!(read(whole, &v.tree, SIZE as u64 - 1, 2).is_err());
    }

    #[test]
    fn one_changed_bit_is_seen_and_only_there() {
        let v = vouched(VBMETA, CHAINED, "vendor", &key()).unwrap();
        for at in [0, 777_777, SIZE - 1] {
            let mut d = partition();
            d[at] ^= 1;
            assert!(read(d.clone(), &v.tree, (at / BLOCK * BLOCK) as u64, 1).is_err());
            assert!(read(d, &v.tree, if at < BLOCK { SIZE as u64 / 2 } else { 0 }, 1).is_ok());
        }
        // In the tree: every level counts.
        for at in (SIZE..SIZE + TREE.len()).step_by(BLOCK) {
            let mut d = partition();
            d[at] ^= 1;
            assert!(read(d, &v.tree, 0, SIZE).is_err(), "{at}");
        }
    }

    #[test]
    fn another_key_or_a_changed_signature_is_refused() {
        assert!(vouched(VBMETA, CHAINED, "vendor", &"0".repeat(64)).unwrap_err().contains("another key"));
        assert!(vouched(VBMETA, VBMETA, "vendor", &key()).is_err());
        assert!(vouched(CHAINED, CHAINED, "vendor", &key()).is_err());
        assert!(vouched(VBMETA, CHAINED, "system", &key()).is_err());
        // Whatever bit is turned, anywhere that is used.
        for (n, image) in [VBMETA, CHAINED].into_iter().enumerate() {
            let used = 256 + number(image, 12, 8).unwrap() + number(image, 20, 8).unwrap();
            for at in (0..used as usize).step_by(if cfg!(debug_assertions) { 7 } else { 1 }) {
                let mut changed = image.to_vec();
                changed[at] ^= 1 << (at % 8);
                let result = if n == 0 {
                    vouched(&changed, CHAINED, "vendor", &key())
                } else {
                    vouched(VBMETA, &changed, "vendor", &key())
                };
                // The authentication block is padded behind the signature.
                let padding = (256 + 32 + RSA..256 + number(image, 12, 8).unwrap() as usize).contains(&at);
                assert_eq!(result.is_ok(), padding, "image {n}, byte {at}");
            }
        }
    }

    #[test]
    fn nonsense_never_panics() {
        for length in [0, 3, 4, 255, 256, 700, 1000] {
            assert!(signed(&VBMETA[..length], |_| true).is_err());
        }
        for at in 0..256 {
            for value in [0, 0x7f, 0xff] {
                let mut d = VBMETA.to_vec();
                d[at] = value;
                let _ = signed(&d, |_| true);
            }
        }
        let tree = |size, offset| Tree { size, offset, salt: vec![], root: [0; 32] };
        for t in [tree(0, 0), tree(1, 0), tree(4096, 1), tree(!4095, 0), tree(1 << 40, !4095)] {
            assert!(Checked::new(vec![0u8; 8192], t).is_err());
        }
    }
}
