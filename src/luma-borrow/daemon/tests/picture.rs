// SPDX-License-Identifier: Apache-2.0
//! luma-borrow-picture: right pixels for a right PNG, and nothing but an end for everything else.
use std::io::Write;
use std::process::{Command, Stdio};

fn png(w: u32, h: u32, colour: png::ColorType, data: &[u8]) -> Vec<u8> {
    let mut out = Vec::new();
    let mut e = png::Encoder::new(&mut out, w, h);
    e.set_color(colour);
    e.set_depth(png::BitDepth::Eight);
    e.write_header().unwrap().write_image_data(data).unwrap();
    out
}

fn run(input: &[u8]) -> Option<Vec<u8>> {
    let mut c = Command::new(env!("CARGO_BIN_EXE_luma-borrow-picture")).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
    let (mut to, data) = (c.stdin.take().unwrap(), input.to_vec());
    // It may end before it has read everything.
    let t = std::thread::spawn(move || { let _ = to.write_all(&data); });
    let o = c.wait_with_output().unwrap();
    t.join().unwrap();
    o.status.success().then_some(o.stdout)
}

#[test]
fn pixels() {
    let data: Vec<u8> = (0..300 * 200 * 4).map(|i| (i * 7 % 251) as u8).collect();
    let good = png(300, 200, png::ColorType::Rgba, &data);
    let out = run(&good).unwrap();
    assert_eq!((&out[..4], &out[4..8]), (&300u32.to_le_bytes()[..], &200u32.to_le_bytes()[..]));
    assert!(out[8..] == data[..]);
    let rgb = run(&png(2, 1, png::ColorType::Rgb, &[1, 2, 3, 4, 5, 6])).unwrap();
    assert_eq!(rgb[8..], [1, 2, 3, 255, 4, 5, 6, 255]);
    for bad in [&b""[..], b"\x89PNG\r\n\x1a\n", &good[..good.len() / 2], &[7; 4096]] { assert!(run(bad).is_none()); }
    assert!(run(&png(4097, 1, png::ColorType::Rgba, &vec![0; 4097 * 4])).is_none(), "too wide");
    // Whatever is changed in it: an answer of the right size, or none.
    let mut x = 0x9e37_79b9u32;
    for _ in 0..200 {
        let mut b = good.clone();
        for _ in 0..3 { x ^= x << 13; x ^= x >> 17; x ^= x << 5; let i = x as usize % b.len(); b[i] ^= 1 << (x >> 29); }
        if let Some(o) = run(&b) { let n = |i: usize| u32::from_le_bytes(o[i..i + 4].try_into().unwrap()) as usize; assert_eq!(o.len(), 8 + n(0) * n(4) * 4); }
    }
}
