// SPDX-License-Identifier: Apache-2.0
//! Fastboot's packets on one USB connection.
//!
//! What can be said to a phone is not decided here: a program brings its own
//! list of commands as [`Line`]. The two this crate says by itself move data
//! into and out of the phone's memory.
#![allow(async_fn_in_trait)]

use std::time::Duration;

/// A command, as text.
pub trait Line {
    fn line(&self) -> String;
    /// How long the phone may stay silent.
    fn patience(&self) -> Duration {
        Duration::from_secs(60)
    }
}

/// More lines than this in one answer, and it isn't a phone that is busy.
const TALK: usize = 20_000;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum UsbError {
    /// The phone is no longer there: cable out, restarted, switched off.
    Gone,
    Timeout,
    /// The computer doesn't let us at it: permission, driver, another program.
    Denied(String),
    Other(String),
}

/// A phone on the bus that offers fastboot.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Seen {
    /// The host's own handle; may change whenever the phone restarts.
    pub id: String,
    pub serial: Option<String>,
}

/// One connection at a time. Large data stays in the host's own type `Bytes`
/// so that a browser never copies it in and out of WebAssembly.
pub trait Usb {
    type Bytes;
    /// Every connected device with a fastboot interface (class ff/42/03).
    async fn phones(&self) -> Result<Vec<Seen>, UsbError>;
    /// Opens a phone and closes any other. `reset` asks for a USB reset first,
    /// which makes the phone forget a half-received download.
    async fn open(&self, id: &str, reset: bool) -> Result<(), UsbError>;
    async fn close(&self);
    async fn send(&self, data: &[u8], limit: Duration) -> Result<(), UsbError>;
    async fn send_bytes(&self, data: &Self::Bytes, limit: Duration) -> Result<(), UsbError>;
    /// One answer packet, at most 4096 bytes.
    async fn receive(&self, limit: Duration) -> Result<Vec<u8>, UsbError>;
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum WireError {
    Usb(UsbError),
    /// The phone took the command and was gone before it answered.
    Left,
    /// The phone said FAIL.
    Refused(String),
    /// Not a fastboot answer: cut short, or something else entirely.
    Nonsense(String),
}

impl From<UsbError> for WireError {
    fn from(e: UsbError) -> Self {
        WireError::Usb(e)
    }
}

#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Answer {
    pub info: Vec<String>,
    pub value: String,
}

enum Packet {
    Okay(String),
    Fail(String),
    Info(String),
    Data(u32),
}

fn endless() -> WireError {
    WireError::Nonsense("an answer without an end".into())
}

fn read(raw: &[u8]) -> Result<Packet, WireError> {
    let odd = || WireError::Nonsense(format!("{:?}", String::from_utf8_lossy(&raw[..raw.len().min(64)])));
    if raw.len() < 4 || raw.len() > 4096 {
        return Err(odd());
    }
    let rest = String::from_utf8_lossy(&raw[4..]).trim_end_matches('\0').to_string();
    match &raw[..4] {
        b"OKAY" => Ok(Packet::Okay(rest)),
        b"FAIL" => Ok(Packet::Fail(rest)),
        b"INFO" | b"TEXT" => Ok(Packet::Info(rest)),
        b"DATA" if rest.len() == 8 => u32::from_str_radix(&rest, 16).map(Packet::Data).map_err(|_| odd()),
        _ => Err(odd()),
    }
}

/// The wire to one open phone.
pub struct Wire<'a, U: Usb>(pub &'a U);

impl<U: Usb> Wire<'_, U> {
    pub async fn command(&self, c: impl Line) -> Result<Answer, WireError> {
        self.command_with(c, |_| ()).await
    }

    /// Like [`Wire::command`], and hands over each INFO line as it arrives.
    pub async fn command_with(&self, c: impl Line, mut info: impl FnMut(&str)) -> Result<Answer, WireError> {
        self.0.send(c.line().as_bytes(), Duration::from_secs(5)).await?;
        let mut a = Answer::default();
        for _ in 0..TALK {
            let raw = self.0.receive(c.patience()).await.map_err(|e| match e {
                UsbError::Gone => WireError::Left,
                e => WireError::Usb(e),
            })?;
            match read(&raw)? {
                Packet::Okay(v) => {
                    a.value = v;
                    return Ok(a);
                }
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(line) => {
                    info(&line);
                    // A phone that never stops talking must not fill the memory.
                    if a.info.len() < 256 {
                        a.info.push(line);
                    }
                }
                Packet::Data(_) => return Err(WireError::Nonsense("DATA out of turn".into())),
            }
        }
        Err(endless())
    }

    /// The value, or `None` where the phone doesn't know the variable.
    pub async fn get(&self, v: impl Line) -> Result<Option<String>, WireError> {
        match self.command(v).await {
            Ok(a) => Ok(Some(a.value.trim().to_string()).filter(|v| !v.is_empty())),
            Err(WireError::Refused(_)) => Ok(None),
            Err(e) => Err(e),
        }
    }

    pub async fn download(&self, data: &U::Bytes, len: u64) -> Result<(), WireError> {
        let n = u32::try_from(len).map_err(|_| WireError::Refused("too large".into()))?;
        let limit = Duration::from_secs(60);
        self.0.send(format!("download:{n:08x}").as_bytes(), Duration::from_secs(5)).await?;
        let mut talk = 0;
        loop {
            talk += 1;
            match read(&self.0.receive(limit).await?)? {
                _ if talk > TALK => return Err(endless()),
                Packet::Data(m) if m == n => break,
                Packet::Data(m) => return Err(WireError::Nonsense(format!("asked for {n} bytes, phone takes {m}"))),
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(_) => (),
                Packet::Okay(_) => return Err(WireError::Nonsense("OKAY instead of DATA".into())),
            }
        }
        // A slow cable still moves 2 MB in a second.
        self.0.send_bytes(data, Duration::from_secs(30 + len / 2_000_000)).await?;
        for _ in 0..TALK {
            match read(&self.0.receive(limit).await?)? {
                Packet::Okay(_) => return Ok(()),
                Packet::Fail(why) => return Err(WireError::Refused(why)),
                Packet::Info(_) => (),
                Packet::Data(_) => return Err(WireError::Nonsense("DATA out of turn".into())),
            }
        }
        Err(endless())
    }

    /// A text the phone lays ready for `c`: the helper's log.
    pub async fn text(&self, c: impl Line) -> Result<String, WireError> {
        self.command(c).await?;
        self.0.send(b"upload", Duration::from_secs(5)).await?;
        let limit = Duration::from_secs(10);
        let Packet::Data(n) = read(&self.0.receive(limit).await?)? else {
            return Err(WireError::Nonsense("no DATA for the log".into()));
        };
        let mut log = Vec::new();
        while log.len() < n.min(256 << 10) as usize {
            let part = self.0.receive(limit).await?;
            if part.is_empty() {
                break;
            }
            log.extend(part);
        }
        read(&self.0.receive(limit).await?)?;
        Ok(String::from_utf8_lossy(&log).into_owned())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn short_and_strange_answers_are_not_answers() {
        for raw in [&b""[..], b"OK", b"OKA", b"DATA", b"DATA0200", b"DATA0200000g", b"DATA002000000", b"okay", b"\0\0\0\0", b"<htm"] {
            assert!(matches!(read(raw), Err(WireError::Nonsense(_))), "{raw:?}");
        }
        assert!(matches!(read(b"DATA02000000"), Ok(Packet::Data(0x200_0000))));
    }

    /// A phone that never comes to an end, and never keeps anybody waiting.
    struct Chatter(&'static [u8]);
    impl Usb for Chatter {
        type Bytes = Vec<u8>;
        async fn phones(&self) -> Result<Vec<Seen>, UsbError> {
            Ok(Vec::new())
        }
        async fn open(&self, _: &str, _: bool) -> Result<(), UsbError> {
            Ok(())
        }
        async fn close(&self) {}
        async fn send(&self, _: &[u8], _: Duration) -> Result<(), UsbError> {
            Ok(())
        }
        async fn send_bytes(&self, _: &Vec<u8>, _: Duration) -> Result<(), UsbError> {
            Ok(())
        }
        async fn receive(&self, _: Duration) -> Result<Vec<u8>, UsbError> {
            Ok(self.0.to_vec())
        }
    }

    struct Say(&'static str);
    impl Line for Say {
        fn line(&self) -> String {
            self.0.into()
        }
    }

    fn now<T>(work: impl Future<Output = T>) -> T {
        let mut cx = std::task::Context::from_waker(std::task::Waker::noop());
        match std::pin::pin!(work).poll(&mut cx) {
            std::task::Poll::Ready(v) => v,
            std::task::Poll::Pending => panic!("nothing here waits"),
        }
    }

    #[test]
    fn an_answer_without_an_end_is_no_answer() {
        let phone = Chatter(b"INFObusy");
        let wire = Wire(&phone);
        assert!(matches!(now(wire.command(Say("getvar:x"))), Err(WireError::Nonsense(_))));
        assert!(matches!(now(wire.get(Say("getvar:x"))), Err(WireError::Nonsense(_))));
        assert!(matches!(now(wire.download(&vec![0; 8], 8)), Err(WireError::Nonsense(_))));
    }
}
