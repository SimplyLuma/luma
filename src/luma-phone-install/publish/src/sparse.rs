// SPDX-License-Identifier: Apache-2.0
//! Reads an image that is raw or in Android's sparse format, as the raw image.

use std::io::{self, BufRead, BufReader, Read};

const MAGIC: [u8; 4] = [0x3a, 0xff, 0x26, 0xed];

pub fn open<R: Read + 'static>(input: R) -> io::Result<Box<dyn Read>> {
    let mut input = BufReader::with_capacity(1 << 20, input);
    if input.fill_buf()?.starts_with(&MAGIC) { Ok(Box::new(Sparse::new(input)?)) } else { Ok(Box::new(input)) }
}

struct Sparse<R> {
    input: R,
    block: u64,
    chunks: u32,
    chunk_header: u16,
    blocks_left: u64,
    now: Now,
}

enum Now {
    Next,
    Raw(u64),
    Fill([u8; 4], u64),
}

fn bad(m: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, format!("sparse image: {m}"))
}

fn u16le(b: &[u8], at: usize) -> u16 {
    u16::from_le_bytes([b[at], b[at + 1]])
}
fn u32le(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes([b[at], b[at + 1], b[at + 2], b[at + 3]])
}

impl<R: Read> Sparse<R> {
    fn new(mut input: R) -> io::Result<Self> {
        let mut h = [0u8; 28];
        input.read_exact(&mut h)?;
        let (major, header, chunk_header, block) = (u16le(&h, 4), u16le(&h, 8), u16le(&h, 10), u32le(&h, 12));
        if major != 1 || header < 28 || chunk_header < 12 || block == 0 || block % 4 != 0 {
            return Err(bad("unknown header"));
        }
        skip(&mut input, header as u64 - 28)?;
        Ok(Sparse {
            input,
            block: block as u64,
            blocks_left: u32le(&h, 16) as u64,
            chunks: u32le(&h, 20),
            chunk_header,
            now: Now::Next,
        })
    }

    fn next_chunk(&mut self) -> io::Result<()> {
        self.chunks -= 1;
        let mut h = [0u8; 12];
        self.input.read_exact(&mut h)?;
        skip(&mut self.input, self.chunk_header as u64 - 12)?;
        let (kind, blocks, total) = (u16le(&h, 0), u32le(&h, 4) as u64, u32le(&h, 8) as u64);
        let body = total.checked_sub(self.chunk_header as u64).ok_or_else(|| bad("chunk size"))?;
        let bytes = blocks * self.block;
        if kind != 0xcac4 {
            self.blocks_left = self.blocks_left.checked_sub(blocks).ok_or_else(|| bad("more blocks than announced"))?;
        }
        self.now = match kind {
            0xcac1 if body == bytes => Now::Raw(bytes),
            0xcac2 if body == 4 => {
                let mut f = [0u8; 4];
                self.input.read_exact(&mut f)?;
                Now::Fill(f, bytes)
            }
            0xcac3 if body == 0 => Now::Fill([0; 4], bytes),
            0xcac4 => {
                skip(&mut self.input, body)?;
                Now::Next
            }
            _ => return Err(bad("unknown chunk")),
        };
        Ok(())
    }
}

fn skip(r: &mut impl Read, n: u64) -> io::Result<()> {
    if io::copy(&mut r.take(n), &mut io::sink())? == n { Ok(()) } else { Err(bad("cut short")) }
}

impl<R: Read> Read for Sparse<R> {
    fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
        if out.is_empty() {
            return Ok(0);
        }
        loop {
            match &mut self.now {
                Now::Next | Now::Raw(0) | Now::Fill(_, 0) => {
                    if self.chunks == 0 {
                        if self.blocks_left > 0 {
                            // The rest was left out on purpose.
                            self.now = Now::Fill([0; 4], self.blocks_left * self.block);
                            self.blocks_left = 0;
                            continue;
                        }
                        return Ok(0);
                    }
                    self.next_chunk()?;
                }
                Now::Raw(left) => {
                    let n = (*left).min(out.len() as u64) as usize;
                    let n = self.input.read(&mut out[..n])?;
                    if n == 0 {
                        return Err(bad("cut short"));
                    }
                    *left -= n as u64;
                    return Ok(n);
                }
                Now::Fill(f, left) => {
                    // `left` stays a multiple of 4 as long as reads do; keep the phase otherwise.
                    let n = (*left).min(out.len() as u64) as usize;
                    let phase = (4 - (*left % 4) as usize) % 4;
                    for (i, b) in out[..n].iter_mut().enumerate() {
                        *b = f[(phase + i) % 4];
                    }
                    *left -= n as u64;
                    return Ok(n);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chunk(kind: u16, blocks: u32, body: &[u8]) -> Vec<u8> {
        let mut c = Vec::new();
        c.extend(kind.to_le_bytes());
        c.extend(0u16.to_le_bytes());
        c.extend(blocks.to_le_bytes());
        c.extend((12 + body.len() as u32).to_le_bytes());
        c.extend(body);
        c
    }

    fn image(total: u32, chunks: &[Vec<u8>]) -> Vec<u8> {
        let mut s = MAGIC.to_vec();
        for v in [1u16, 0, 28, 12] {
            s.extend(v.to_le_bytes());
        }
        for v in [4096u32, total, chunks.len() as u32, 0] {
            s.extend(v.to_le_bytes());
        }
        s.extend(chunks.concat());
        s
    }

    fn unpack(s: Vec<u8>) -> io::Result<Vec<u8>> {
        let mut out = Vec::new();
        // Odd read sizes, as a decompressor would do.
        let mut r = open(io::Cursor::new(s))?;
        let mut b = [0u8; 1001];
        loop {
            match r.read(&mut b)? {
                0 => return Ok(out),
                n => out.extend(&b[..n]),
            }
        }
    }

    #[test]
    fn sparse_and_raw_give_the_same_image() {
        let data: Vec<u8> = (0..8192u32).map(|i| ((i * 7) >> 3) as u8).collect();
        let s = image(7, &[chunk(0xcac1, 2, &data), chunk(0xcac3, 1, &[]), chunk(0xcac2, 1, &[1, 2, 3, 4]), chunk(0xcac4, 0, &[0; 4])]);
        let mut want = data.clone();
        want.extend([0; 4096]);
        want.extend([1u8, 2, 3, 4].repeat(1024));
        want.extend([0; 3 * 4096]);
        assert_eq!(unpack(s).unwrap(), want);
        assert_eq!(unpack(want.clone()).unwrap(), want);
    }

    #[test]
    fn a_damaged_sparse_image_is_an_error() {
        let whole = image(2, &[chunk(0xcac1, 2, &[5; 8192])]);
        assert!(unpack(whole[..whole.len() - 1].to_vec()).is_err());
        assert!(unpack(image(1, &[chunk(0xcac1, 2, &[5; 8192])])).is_err());
        assert!(unpack(image(1, &[chunk(0xcac9, 1, &[])])).is_err());
        assert!(unpack(image(1, &[chunk(0xcac1, 1, &[5; 100])])).is_err());
    }
}
