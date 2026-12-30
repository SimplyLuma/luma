//! Just enough of D-Bus to ask a question and read the answer, without starting a program for each one.
use std::io::{Read, Write};
use std::os::unix::net::UnixStream;
use std::time::Duration;

#[derive(Clone, Debug, PartialEq)]
pub enum V {
    S(String),
    I(i32),
    U(u32),
    B(bool),
}
impl V {
    pub fn text(&self) -> &str {
        if let V::S(s) = self {
            s
        } else {
            ""
        }
    }
}

pub struct Bus {
    s: UnixStream,
    serial: u32,
}

fn pad(b: &mut Vec<u8>, n: usize) {
    while b.len() % n != 0 {
        b.push(0)
    }
}
fn put_text(b: &mut Vec<u8>, s: &str) {
    pad(b, 4);
    b.extend((s.len() as u32).to_le_bytes());
    b.extend(s.as_bytes());
    b.push(0);
}
fn u32_at(b: &[u8], at: usize) -> Option<u32> {
    Some(u32::from_le_bytes(b.get(at..at + 4)?.try_into().ok()?))
}
/// The simple values at the start of a message body; it ends at the first other kind.
fn values(sig: &str, b: &[u8]) -> Vec<V> {
    let (mut p, mut v) = (0usize, vec![]);
    let mut kinds: Vec<char> = sig.chars().rev().collect();
    while let Some(k) = kinds.pop() {
        match k {
            'v' => {
                let Some(n) = b.get(p).map(|n| *n as usize) else { break };
                let Some(s) = b.get(p + 1..p + 1 + n) else { break };
                kinds.extend(String::from_utf8_lossy(s).chars().rev());
                p += n + 2;
            }
            's' | 'o' => {
                p = (p + 3) & !3;
                let Some(n) = u32_at(b, p) else { break };
                let Some(s) = b.get(p + 4..p + 4 + n as usize) else { break };
                v.push(V::S(String::from_utf8_lossy(s).into()));
                p += 5 + n as usize;
            }
            'i' | 'u' | 'b' => {
                p = (p + 3) & !3;
                let Some(n) = u32_at(b, p) else { break };
                v.push(match k {
                    'i' => V::I(n as i32),
                    'u' => V::U(n),
                    _ => V::B(n != 0),
                });
                p += 4;
            }
            _ => break,
        }
    }
    v
}

impl Bus {
    /// `uid`: whose bus it is; the connection is made as that person, a bus answers nobody else.
    pub fn connect(path: &str, uid: u32) -> Result<Bus, String> {
        let me = unsafe { libc::geteuid() };
        // this thread only: the C library's own call would change all of them
        let as_user = |u: u32| unsafe { libc::syscall(libc::SYS_setresuid, -1i64, u as i64, -1i64) };
        if uid != me {
            as_user(uid);
        }
        let s = UnixStream::connect(path);
        if uid != me {
            as_user(me);
        }
        let mut s = s.map_err(|e| format!("bus: {e}"))?;
        let _ = s.set_read_timeout(Some(Duration::from_secs(2)));
        let hex: String = uid.to_string().bytes().map(|b| format!("{b:02x}")).collect();
        let io = |e: std::io::Error| format!("bus: {e}");
        s.write_all(format!("\0AUTH EXTERNAL {hex}\r\n").as_bytes()).map_err(io)?;
        let mut line = vec![];
        let mut b = [0u8; 1];
        while !line.ends_with(b"\r\n") && line.len() < 512 {
            s.read_exact(&mut b).map_err(io)?;
            line.push(b[0]);
        }
        if !line.starts_with(b"OK") {
            return Err(format!("bus: {}", String::from_utf8_lossy(&line).trim()));
        }
        s.write_all(b"BEGIN\r\n").map_err(io)?;
        let mut bus = Bus { s, serial: 0 };
        bus.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "Hello", &[])?;
        Ok(bus)
    }

    pub fn call(&mut self, dest: &str, path: &str, iface: &str, member: &str, args: &[V]) -> Result<Vec<V>, String> {
        self.serial += 1;
        let (mut body, mut sig) = (vec![], String::new());
        for a in args {
            match a {
                V::S(s) => {
                    sig.push('s');
                    put_text(&mut body, s)
                }
                V::I(i) => {
                    sig.push('i');
                    pad(&mut body, 4);
                    body.extend(i.to_le_bytes())
                }
                V::U(u) => {
                    sig.push('u');
                    pad(&mut body, 4);
                    body.extend(u.to_le_bytes())
                }
                V::B(x) => {
                    sig.push('b');
                    pad(&mut body, 4);
                    body.extend((*x as u32).to_le_bytes())
                }
            }
        }
        let mut h = vec![b'l', 1, 2, 1]; // little endian, a call, nothing is started for it, protocol 1
        h.extend((body.len() as u32).to_le_bytes());
        h.extend(self.serial.to_le_bytes());
        h.extend([0; 4]);
        for (code, kind, text) in [(1u8, b'o', path), (2, b's', iface), (3, b's', member), (6, b's', dest)] {
            pad(&mut h, 8);
            h.extend([code, 1, kind, 0]);
            put_text(&mut h, text);
        }
        if !sig.is_empty() {
            pad(&mut h, 8);
            h.extend([8, 1, b'g', 0, sig.len() as u8]);
            h.extend(sig.as_bytes());
            h.push(0);
        }
        let n = (h.len() - 16) as u32;
        h[12..16].copy_from_slice(&n.to_le_bytes());
        pad(&mut h, 8);
        h.extend(body);
        self.s.write_all(&h).map_err(|e| format!("bus: {e}"))?;
        loop {
            let (kind, to, sig, body) = self.next()?;
            if to != self.serial {
                continue;
            }
            let v = values(&sig, &body);
            return if kind == 2 { Ok(v) } else { Err(v.first().map(|x| x.text().to_string()).unwrap_or("error".into())) };
        }
    }

    /// One message: its kind, which call it answers, its signature and its body.
    fn next(&mut self) -> Result<(u8, u32, String, Vec<u8>), String> {
        let io = |e: std::io::Error| format!("bus: {e}");
        let mut h = [0u8; 16];
        self.s.read_exact(&mut h).map_err(io)?;
        let (body, fields) = (u32_at(&h, 4).unwrap() as usize, u32_at(&h, 12).unwrap() as usize);
        if h[0] != b'l' || body + fields > 1 << 24 {
            return Err("bus: not understood".into());
        }
        let head = (fields + 7) & !7;
        let mut b = vec![0u8; head + body];
        self.s.read_exact(&mut b).map_err(io)?;
        let (mut p, mut to, mut sig) = (0, 0, String::new());
        while p + 4 <= fields {
            let (code, kind) = (b[p], b[p + 2]);
            p += 4;
            match kind {
                b'u' => {
                    p = (p + 3) & !3;
                    if code == 5 {
                        to = u32_at(&b, p).unwrap_or(0)
                    }
                    p += 4;
                }
                b'g' => {
                    let n = *b.get(p).unwrap_or(&0) as usize;
                    if code == 8 {
                        sig = String::from_utf8_lossy(b.get(p + 1..p + 1 + n).unwrap_or(&[])).into()
                    }
                    p += n + 2;
                }
                _ => {
                    p = (p + 3) & !3;
                    p += u32_at(&b, p).unwrap_or(0) as usize + 5;
                }
            }
            p = (p + 7) & !7;
        }
        Ok((h[1], to, sig, b.split_off(head)))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reads_plain_and_wrapped_values() {
        let mut b = vec![];
        put_text(&mut b, "ab");
        pad(&mut b, 4);
        b.extend(7u32.to_le_bytes());
        assert_eq!(values("si", &b), vec![V::S("ab".into()), V::I(7)]);
        assert_eq!(values("v", &[1, b'b', 0, 0, 1, 0, 0, 0]), vec![V::B(true)]);
    }
    #[test]
    fn a_cut_message_is_no_fault() {
        assert_eq!(values("s", &[9, 0, 0, 0, b'x']), vec![]);
        assert_eq!(values("v", &[200]), vec![]);
        assert_eq!(values("i", &[1, 2]), vec![]);
    }
}
