// SPDX-License-Identifier: Apache-2.0
//! The other luma-borrowd, for a stream that is built alone. Speaks the control lane over a unix
//! socket where the real one has a QUIC stream.
//!
//!   luma-borrow-fake host SOCKET     answers a viewer: one Notes window, a menu on right click
//!   luma-borrow-fake viewer SOCKET   takes the first session, shows it, gives it back
//!   luma-borrow-fake dump            messages on stdin (or hex, as in tests/golden) as text
use luma_borrow_proto::*;
use std::io::{self, Read, Write};
use std::os::unix::net::{UnixListener, UnixStream};

#[path = "../fake/samples.rs"]
mod samples;

fn bad(e: Error) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, e)
}

/// Reads until the socket closes; prints everything and answers with what `answer` returns.
fn talk(mut s: UnixStream, viewer: bool, mut answer: impl FnMut(&Control) -> Vec<Control>) -> io::Result<()> {
    let (mut d, mut buf) = (Decoder::default(), [0; 4096]);
    loop {
        let n = s.read(&mut buf)?;
        if n == 0 {
            return Ok(());
        }
        for m in d.push(&buf[..n]).map_err(bad)? {
            println!("< {m:?}");
            if !m.allowed_from(!viewer) || check(&m).is_err() {
                s.write_all(&encode(&Control::Goodbye(Goodbye { problem: Problem::Protocol, detail: Text::new("not from this side") })))?;
                return Err(io::Error::new(io::ErrorKind::InvalidData, "protocol error"));
            }
            for a in answer(&m) {
                println!("> {a:?}");
                s.write_all(&encode(&a))?;
            }
            if matches!(m, Control::Goodbye(_)) {
                return Ok(());
            }
        }
    }
}

fn host(s: UnixStream) -> io::Result<()> {
    let (_, all) = samples::conversation();
    let pick = |ids: &[u16]| -> Vec<Control> { ids.iter().filter_map(|i| all.iter().find(|m| m.id() == *i).cloned()).collect() };
    let mut frame = 1;
    talk(s, false, move |m| match m {
        Control::Hello(_) => pick(&[0x0101, 0x0304]),
        Control::Prove(p) if p.password.reveal() == "wrong" => vec![Control::Failed(Failed { problem: Problem::WrongPassword, ..Default::default() })],
        Control::Prove(_) => pick(&[0x0301]),
        Control::ListSessions(_) => pick(&[0x0302]),
        Control::Take(t) => {
            let mut v = pick(&[0x0303, 0x0305, 0x0307, 0x030a]);
            if let Control::Shown(s) = &mut v[0] { s.request = t.request }
            v
        }
        Control::WindowConfigure(c) => {
            let mut v = pick(&[0x030a]);
            frame += 1;
            if let Control::WindowState(s) = &mut v[0] { (s.width, s.height, s.frame) = (c.width, c.height, frame) }
            v
        }
        Control::GiveBack(g) => vec![Control::SessionState(SessionState { session: g.session, state: State::Here, ..Default::default() })],
        Control::PutAway(g) => vec![Control::SessionState(SessionState { session: g.session, state: State::Waiting, ..Default::default() })],
        _ => vec![],
    })
}

fn viewer(mut s: UnixStream) -> io::Result<()> {
    let (all, _) = samples::conversation();
    let one = |id: u16| all.iter().find(|m| m.id() == id).cloned().unwrap();
    s.write_all(&encode(&one(0x0101)))?;
    let mut session = [0; 16];
    talk(s, true, move |m| match m {
        Control::Failed(f) if f.problem == Problem::NeedPassword => vec![one(0x0201)],
        Control::Granted(_) => vec![one(0x0202), one(0x0203)],
        Control::Sessions(s) => match s.sessions.as_slice().first() {
            Some(first) => {
                session = first.id;
                let mut t = one(0x0204);
                if let Control::Take(t) = &mut t { (t.session, t.window) = (first.id, 0) }
                vec![t]
            }
            None => vec![one(0x0102)],
        },
        Control::WindowState(w) => {
            let shown = Control::FrameShown(FrameShown { window: w.window, frame: w.frame });
            if w.frame == 1 { vec![shown, one(0x0205)] } else { vec![shown, Control::GiveBack(GiveBack { session })] }
        }
        Control::SessionState(s) if s.state == State::Here => vec![one(0x0102)],
        _ => vec![],
    })
}

fn main() -> io::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.iter().map(String::as_str).collect::<Vec<_>>()[..] {
        ["host", path] => {
            let _ = std::fs::remove_file(path);
            let listener = UnixListener::bind(path)?;
            for s in listener.incoming() {
                if let Err(e) = host(s?) { eprintln!("{e}") }
                if std::env::var_os("LUMA_BORROW_ONCE").is_some() { break }
            }
            Ok(())
        }
        ["viewer", path] => viewer(UnixStream::connect(path)?),
        ["dump"] => {
            let mut bytes = Vec::new();
            io::stdin().read_to_end(&mut bytes)?;
            if bytes.iter().all(|b| b.is_ascii_hexdigit() || b.is_ascii_whitespace()) {
                let hex: Vec<u8> = bytes.into_iter().filter(u8::is_ascii_hexdigit).collect();
                bytes = hex.chunks(2).map(|c| u8::from_str_radix(std::str::from_utf8(c).unwrap(), 16).unwrap()).collect();
            }
            match Datagram::parse(&bytes) {
                Ok(d) => println!("{d:?}"),
                Err(_) => Decoder::default().push(&bytes).map_err(bad)?.iter().for_each(|m| println!("{m:?}")),
            }
            Ok(())
        }
        _ => { eprintln!("usage: luma-borrow-fake host SOCKET | viewer SOCKET | dump"); std::process::exit(2) }
    }
}
