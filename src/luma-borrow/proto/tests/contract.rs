// SPDX-License-Identifier: Apache-2.0
use luma_borrow_proto::*;

#[path = "../src/fake/samples.rs"]
mod samples;

const GOLDEN: &str = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/golden");

fn golden(name: &str, bytes: &[u8]) {
    let path = format!("{GOLDEN}/{name}");
    let hex: String = bytes.chunks(32).map(|c| c.iter().map(|b| format!("{b:02x}")).collect::<String>() + "\n").collect();
    if std::env::var_os("LUMA_BORROW_WRITE_GOLDEN").is_some() {
        std::fs::write(&path, &hex).unwrap();
    }
    assert_eq!(std::fs::read_to_string(&path).unwrap(), hex, "{name}: the wire format changed");
}

/// The files in tests/golden are the format. A test that fails here means: old devices break.
#[test]
fn golden_files() {
    let (viewer, host) = samples::conversation();
    for (name, messages, from_viewer) in [("viewer.hex", &viewer, true), ("host.hex", &host, false)] {
        let bytes: Vec<u8> = messages.iter().flat_map(encode).collect();
        golden(name, &bytes);
        assert_eq!(&Decoder::default().push(&bytes).unwrap(), messages);
        for m in messages {
            assert!(m.allowed_from(from_viewer), "{m:?}");
            check(m).unwrap();
        }
    }
    let ids: std::collections::BTreeSet<u16> = viewer.iter().chain(&host).map(Control::id).collect();
    assert_eq!(ids.len(), 38, "every message has a sample");
    for (i, d) in samples::datagrams().iter().enumerate() {
        let bytes = d.encode();
        assert!(bytes.len() <= MAX_DATAGRAM);
        golden(&format!("datagram-{i}.hex"), &bytes);
        assert_eq!(&Datagram::parse(&bytes).unwrap(), d);
    }
}

#[test]
fn arrives_in_pieces() {
    let (viewer, _) = samples::conversation();
    let bytes: Vec<u8> = viewer.iter().flat_map(encode).collect();
    let mut d = Decoder::default();
    let got: Vec<Control> = bytes.iter().flat_map(|b| d.push(&[*b]).unwrap()).collect();
    assert_eq!(got, viewer);
}

#[test]
fn newer_and_older() {
    // More fields than this reader knows: ignored.
    let mut body = Control::Cursor(Cursor { shape: 3 }).body();
    body.extend_from_slice(&[9; 40]);
    assert_eq!(Control::parse(0x030b, &body), Ok(Control::Cursor(Cursor { shape: 3 })));
    // An optional message: skipped. A required one: an error, and the stream stays dead.
    assert_eq!(Control::parse(0x8fff, b"?"), Ok(Control::Skipped(0x8fff)));
    let mut d = Decoder::default();
    assert_eq!(d.push(&[2, 0, 0, 0, 0xff, 0x0f]), Err(Error::Unknown(0x0fff)));
    assert!(d.push(&encode(&Control::Cursor(Cursor { shape: 1 }))).is_err());
    let hello = |min, max| Hello { min_version: min, max_version: max, ..Default::default() };
    assert_eq!(agree(&hello(1, 3), &hello(2, 5)), Some(3));
    assert_eq!(agree(&hello(1, 1), &hello(2, 5)), None);
    assert_eq!(agree(&hello(0, 0), &hello(0, 0)), None);
}

#[test]
fn hostile_lengths() {
    let mut d = Decoder::default();
    assert_eq!(d.push(&u32::MAX.to_le_bytes()), Err(Error::TooLong { limit: MAX_CONTROL, got: u32::MAX as usize }));
    assert!(matches!(Decoder::default().push(&[1, 0, 0, 0]), Err(Error::Short)));
    // 256 sessions announced, none there.
    assert_eq!(Control::parse(0x0302, &[0, 1, 0, 0]), Err(Error::Short));
    assert!(matches!(Control::parse(0x0302, &[1, 1, 0, 0]), Err(Error::TooLong { .. })));
    assert_eq!(Control::parse(0x0201, &[2, 0, 0, 0, 0xc3, 0x28]), Err(Error::Invalid("text")));
    assert_eq!(Text::<5>::new("aaaaé").as_str(), "aaaa");
    assert!(Datagram::parse(&[b'i'; 1201]).is_err());
    let bad = Control::Take(Take { width: 40000, scale120: 120, refresh_mhz: 60000, ..Default::default() });
    assert!(check(&bad).is_err());
    let cursor = CursorPicture { width: 120, height: 120, scale120: 120, pixels: List::new(vec![0; 57600]).unwrap(), ..Default::default() };
    assert!(encode(&Control::CursorPicture(cursor.clone())).len() < MAX_CONTROL);
    assert!(check(&Control::CursorPicture(cursor.clone())).is_ok());
    assert!(check(&Control::CursorPicture(CursorPicture { height: 119, ..cursor })).is_err());
}

#[test]
fn input_once_and_in_order() {
    let event = |sequence| Event { sequence, time_ms: 0, what: InputEvent::Key { key: sequence, down: true } };
    let packet = |after, range: std::ops::RangeInclusive<u32>| InputPacket {
        after,
        number: 1,
        motion: List::new(vec![Motion { window: 1, x: after as i32, y: 0 }]).unwrap(),
        events: List::new(range.map(event).collect()).unwrap(),
    };
    let mut order = InputOrder::default();
    let mut keys = Vec::new();
    // Lost, late, doubled.
    for (p, moves) in [(packet(2, 1..=2), true), (packet(1, 1..=1), false), (packet(4, 4..=4), false), (packet(4, 2..=4), true), (packet(4, 3..=4), true)] {
        let (events, motion) = order.accept(&p);
        keys.extend(events.iter().map(|e| e.sequence));
        assert_eq!(motion.is_some(), moves);
    }
    assert_eq!(keys, [1, 2, 3, 4]);
    assert_eq!(order.acknowledged(), InputAck { sequence: 4 });
}

/// Mutated valid traffic and noise: no panic, no large allocation, and what parses survives a
/// round trip. LUMA_BORROW_FUZZ sets the number of rounds (CI 200,000; a release 50,000,000).
#[test]
fn fuzz() {
    let rounds: u64 = std::env::var("LUMA_BORROW_FUZZ").ok().and_then(|v| v.parse().ok()).unwrap_or(200_000);
    let (viewer, host) = samples::conversation();
    let mut seeds: Vec<Vec<u8>> = viewer.iter().chain(&host).map(encode).collect();
    seeds.extend(samples::datagrams().iter().map(Datagram::encode));
    let mut x = 0x9e37_79b9_7f4a_7c15u64;
    let mut next = move || { x ^= x << 13; x ^= x >> 7; x ^= x << 17; x as usize };
    for round in 0..rounds {
        let mut bytes = seeds[next() % seeds.len()].clone();
        for _ in 0..1 + next() % 6 {
            let i = next() % bytes.len();
            match next() % 5 {
                0 => bytes[i] = next() as u8,
                1 => bytes[i] ^= 1 << (next() % 8),
                2 => bytes.truncate(i + 1),
                3 => bytes.insert(i, next() as u8),
                _ => { let v = [0u32, 1, 0xff, 0x7fff_ffff, u32::MAX][next() % 5].to_le_bytes(); let n = 4.min(bytes.len() - i); bytes[i..i + n].copy_from_slice(&v[..n]) }
            }
        }
        if round % 16 == 0 { bytes.iter_mut().for_each(|b| *b = next() as u8) }
        if let Ok(messages) = Decoder::default().push(&bytes) {
            for m in messages.iter().filter(|m| !matches!(m, Control::Skipped(_))) {
                let _ = check(m);
                assert_eq!(Decoder::default().push(&encode(m)).as_deref(), Ok(std::slice::from_ref(m)));
            }
        }
        if let Ok(d) = Datagram::parse(&bytes) {
            assert_eq!(Datagram::parse(&d.encode()), Ok(d));
        }
    }
}
