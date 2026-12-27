// SPDX-License-Identifier: Apache-2.0
//! The device side of the fastboot protocol.

use crate::Refusal;
use std::io;

/// Longest command accepted.
pub const COMMAND: usize = 256;
/// Longest answer the common clients accept.
const ANSWER: usize = 256;
/// Bulk packet size at the highest speed; a multiple of it at every other.
const PACKET: usize = 1024;

/// The two bulk pipes.
pub trait Pipe {
    /// One transfer of at most `data.len()` bytes. An error means the host is
    /// gone or has started over.
    fn receive(&mut self, data: &mut [u8]) -> io::Result<usize>;
    fn send(&mut self, data: &[u8]) -> io::Result<()>;
}

/// What a command leads to.
pub enum Answer {
    Okay(String),
    /// Send these bytes, then OKAY.
    Data(Vec<u8>),
    /// OKAY, then restart. `true` stops in the bootloader.
    Restart(bool),
}

pub type Reply = Result<Answer, Refusal>;

pub trait Handler {
    /// Everything but `download`. `data` is what the last download brought;
    /// it is gone afterwards. `info` sends a line and keeps the host waiting.
    fn command(&mut self, command: &str, data: Vec<u8>, info: &mut dyn FnMut(&str)) -> Reply;
    /// How large a download may be now.
    fn download(&mut self, size: usize) -> Result<(), Refusal>;
    fn received(&mut self, _bytes: usize) {}
    fn restart(&mut self, bootloader: bool);
}

fn answer(pipe: &mut dyn Pipe, kind: &str, text: &str) -> io::Result<()> {
    let mut line = format!("{kind}{}", text.replace('\n', " "));
    let mut end = line.len().min(ANSWER);
    while !line.is_char_boundary(end) {
        end -= 1;
    }
    line.truncate(end);
    pipe.send(line.as_bytes())
}

fn is_command(data: &[u8]) -> bool {
    const KNOWN: [&[u8]; 7] = [b"getvar:", b"download:", b"oem ", b"reboot", b"upload", b"continue", b"flash"];
    data.len() <= COMMAND && KNOWN.iter().any(|k| data.starts_with(k)) && data.iter().all(|b| (0x20..0x7f).contains(b))
}

/// A download, or the command of a host that gave the download up and started
/// over without a USB reset.
enum Download {
    Complete(Vec<u8>),
    Command(Vec<u8>),
}

fn download(pipe: &mut dyn Pipe, size: usize, handler: &mut dyn Handler) -> io::Result<Download> {
    let mut data = vec![0u8; size.next_multiple_of(PACKET)];
    let mut have = 0;
    while have < size {
        let want = (data.len() - have).min(1 << 20);
        let got = pipe.receive(&mut data[have..have + want])?;
        have += got;
        // A transfer that doesn't end on a full packet ends the download.
        if have < size && have % PACKET != 0 {
            let tail = &data[have / PACKET * PACKET..have];
            if is_command(tail) {
                return Ok(Download::Command(tail.to_vec()));
            }
            return Err(io::Error::other("the download stopped"));
        }
        handler.received(have.min(size));
    }
    if have > size {
        return Err(io::Error::other("more data than announced"));
    }
    data.truncate(size);
    Ok(Download::Complete(data))
}

/// Answer one host until it goes away.
pub fn serve(pipe: &mut dyn Pipe, handler: &mut dyn Handler) -> io::Result<()> {
    let mut staged = Vec::new();
    let mut next: Option<Vec<u8>> = None;
    loop {
        let line = match next.take() {
            Some(line) => line,
            None => {
                let mut line = vec![0; 4096];
                let got = pipe.receive(&mut line)?;
                line.truncate(got);
                line
            }
        };
        if line.is_empty() {
            continue;
        }
        let command = match std::str::from_utf8(&line) {
            Ok(c) if line.len() <= COMMAND && !c.contains('\0') => c.trim_end(),
            _ => {
                answer(pipe, "FAIL", "command: This is not a command.")?;
                continue;
            }
        };
        if let Some(size) = command.strip_prefix("download:") {
            staged = Vec::new();
            let size = if size.len() == 8 { usize::from_str_radix(size, 16).ok() } else { None };
            let Some(size) = size.filter(|s| *s > 0) else {
                answer(pipe, "FAIL", "command: The size is not valid.")?;
                continue;
            };
            if let Err(e) = handler.download(size) {
                answer(pipe, "FAIL", &e.to_string())?;
                continue;
            }
            answer(pipe, "DATA", &format!("{size:08x}"))?;
            match download(pipe, size, handler)? {
                Download::Complete(data) => {
                    staged = data;
                    answer(pipe, "OKAY", "")?;
                }
                Download::Command(line) => next = Some(line),
            }
            continue;
        }
        let mut lost = None;
        let reply = handler.command(command, std::mem::take(&mut staged), &mut |text| {
            if lost.is_none()
                && let Err(e) = answer(pipe, "INFO", text)
            {
                lost = Some(e);
            }
        });
        if let Some(e) = lost {
            return Err(e);
        }
        match reply {
            Ok(Answer::Okay(text)) => answer(pipe, "OKAY", &text)?,
            Ok(Answer::Data(data)) => {
                answer(pipe, "DATA", &format!("{:08x}", data.len()))?;
                for piece in data.chunks(1 << 16) {
                    pipe.send(piece)?;
                }
                answer(pipe, "OKAY", "")?;
            }
            Ok(Answer::Restart(bootloader)) => {
                answer(pipe, "OKAY", "")?;
                handler.restart(bootloader);
            }
            Err(e) => answer(pipe, "FAIL", &e.to_string())?,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;

    #[derive(Default)]
    struct Wire {
        come: VecDeque<Vec<u8>>,
        went: Vec<String>,
    }

    impl Pipe for Wire {
        fn receive(&mut self, data: &mut [u8]) -> io::Result<usize> {
            let Some(mut transfer) = self.come.pop_front() else { return Err(io::ErrorKind::BrokenPipe.into()) };
            if transfer.len() > data.len() {
                let rest = transfer.split_off(data.len());
                self.come.push_front(rest);
            }
            data[..transfer.len()].copy_from_slice(&transfer);
            Ok(transfer.len())
        }
        fn send(&mut self, data: &[u8]) -> io::Result<()> {
            self.went.push(String::from_utf8_lossy(data).into_owned());
            Ok(())
        }
    }

    struct Echo;
    impl Handler for Echo {
        fn command(&mut self, command: &str, data: Vec<u8>, info: &mut dyn FnMut(&str)) -> Reply {
            match command {
                "slow" => {
                    info("wait");
                    Ok(Answer::Okay("ok".into()))
                }
                "upload" => Ok(Answer::Data(b"log".to_vec())),
                "bad" => Err(Refusal::new("x", "é".repeat(200))),
                _ => Ok(Answer::Okay(format!("{command} {}", data.len()))),
            }
        }
        fn download(&mut self, size: usize) -> Result<(), Refusal> {
            if size > 1 << 20 { Err(Refusal::new("chunk", "too large")) } else { Ok(()) }
        }
        fn restart(&mut self, _: bool) {}
    }

    fn talk(come: &[&[u8]]) -> Vec<String> {
        let mut wire = Wire { come: come.iter().map(|c| c.to_vec()).collect(), went: Vec::new() };
        assert!(serve(&mut wire, &mut Echo).is_err());
        wire.went
    }

    #[test]
    fn commands_and_downloads() {
        assert_eq!(
            talk(&[b"getvar:x", b"slow", b"upload"]),
            ["OKAYgetvar:x 0", "INFOwait", "OKAYok", "DATA00000003", "log", "OKAY"]
        );
        let data = vec![7; 3000];
        assert_eq!(
            talk(&[b"download:00000bb8", &data[..2048], &data[2048..], b"oem w", b"oem w"]),
            ["DATA00000bb8", "OKAY", "OKAYoem w 3000", "OKAYoem w 0"]
        );
    }

    #[test]
    fn a_host_that_starts_over_is_understood() {
        let data = vec![7; 2048];
        assert_eq!(
            talk(&[b"download:00000bb8", &data, b"getvar:product", b"getvar:x"]),
            ["DATA00000bb8", "OKAYgetvar:product 0", "OKAYgetvar:x 0"]
        );
        assert_eq!(talk(&[b"download:00000bb8", &data[..500]]), ["DATA00000bb8"]);
    }

    #[test]
    fn nonsense_is_refused() {
        let long = [b'a'; COMMAND + 1];
        for bad in
            [&b"download:1"[..], b"download:00000000", b"download:zzzzzzzz", b"download:7fffffff", b"\xff\xfe", b"a\0b", &long]
        {
            let went = talk(&[bad]);
            assert!(went.len() == 1 && went[0].starts_with("FAIL"), "{bad:?} {went:?}");
        }
        let went = talk(&[b"bad"]);
        assert!(went[0].len() <= ANSWER && went[0].starts_with("FAILx: é"));
    }
}
