// SPDX-License-Identifier: Apache-2.0
//! What two devices say to each other. One QUIC stream per request; a frame is a u32 length and a postcard
//! body of at most `MAX_FRAME`, file contents follow a frame as plain bytes. Paths are relative to the served
//! folder and never leave it (`jail.rs`); numbers are errno values.
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use std::io;

pub const ALPN: &[u8] = b"luma-files/1";
pub const VERSION: u32 = 1;
pub const MAX_FRAME: usize = 256 * 1024;
/// One piece of a file on the wire, and the most one write operation carries.
pub const CHUNK: usize = 1 << 20;

/// A file up to this size is sent whole with its neighbours when somebody reads through a folder.
pub const SMALL: u64 = 64 * 1024;
pub const SMALLS: usize = 256;

pub type Path = Vec<u8>;

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind { File, Dir, Link }

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
pub struct Attr {
    pub kind: Kind,
    pub mode: u16,
    pub size: u64,
    pub blocks: u64,
    pub mtime: (i64, u32),
    pub dev: u64,
    pub ino: u64,
}

impl Attr {
    pub fn id(&self) -> (u64, u64) { (self.dev, self.ino) }
    /// Same file with the same content, as far as a file system can say.
    pub fn same(&self, o: &Attr) -> bool { (self.dev, self.ino, self.size, self.mtime) == (o.dev, o.ino, o.size, o.mtime) }
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub enum Change {
    Mkdir { path: Path, mode: u16 },
    Symlink { path: Path, target: Vec<u8> },
    /// `keep`: fail when `to` exists.
    Rename { from: Path, to: Path, keep: bool },
    Remove { path: Path, dir: bool },
    Set { path: Path, mode: Option<u16>, size: Option<u64>, mtime: Option<(i64, u32)> },
    /// An empty file that holds the name while the save `save` brings its content; gone again if that never ends.
    Create { path: Path, mode: u16, excl: bool, save: u64 },
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub enum Req {
    /// First on every connection. `run`: this start of the asking program; saves of an earlier one have nobody left
    /// and are dropped, as those of this one that aren't in `open`.
    /// `start`: this start of the asking computer; another number after it was locked out. See grants.rs.
    Hello { v: u32, run: u64, open: Vec<u64>, start: u64 },
    /// The password of the device that has the files, typed on the other. Answered with `Door`.
    Password { password: Vec<u8> },
    /// The person confirmed with a finger, face or PIN on the asking device. Answered with `Door`.
    Confirmed,
    Stat { path: Path },
    /// Answered with `Entries` frames, the last one empty.
    List { path: Path },
    Readlink { path: Path },
    Space { path: Path },
    /// `id` makes a change happen once however often it is asked: an answer lost with the connection is repeated.
    /// `again`: asked before without an answer. When the other side was started anew meanwhile it knows from `was`
    /// (dev, ino of the file meant) whether the change had happened.
    Change { id: u64, again: bool, was: Option<(u64, u64)>, change: Change },
    /// Answered with `Attr` and then the bytes. The file must still be the one that was opened (dev, ino).
    Read { path: Path, dev: u64, ino: u64, save: Option<u64>, off: u64, len: u64 },
    /// Small files of one folder, whole. For each name `Small` or `Err`, in the same order; the bytes follow a `Small`.
    Smalls { dir: Path, names: Vec<Vec<u8>> },
    /// A save. `Op`s follow, each answered by `Done`. `whole`: the new content replaces the file only when it is
    /// complete. The same `save` on another stream goes on where the last one stopped. `base`: the file as it was when
    /// the save began. `from`: operations up to this one are no longer here. `fin`: the first `Finish` without an answer.
    Write { save: u64, path: Path, whole: bool, base: Option<Attr>, from: u64, fin: Option<u64> },
    /// The person called this save off: nothing of it stays, at once.
    Never { save: u64 },
    /// The server's `Changed` frames from now on, for every folder this connection lists.
    Events,
    /// The disks of that device: each is a folder at its top. Answered with `Drives`.
    Drives,
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug, PartialEq, Eq)]
pub enum What {
    /// `len` bytes follow.
    Data { off: u64, len: u32 },
    Size(u64),
    Mode(u16),
    /// The time of the last change, for the operations before it.
    Time((i64, u32)),
    /// Everything before this is the file now. `sync`: and on its disk.
    Finish { sync: bool },
}

#[derive(Serialize, Deserialize, Clone, Copy, Debug)]
pub struct Op { pub seq: u64, pub what: What }

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Entry { pub name: Vec<u8>, pub attr: Attr }

#[derive(Serialize, Deserialize, Clone, Debug)]
pub enum Rsp {
    Err(i32),
    Ok,
    Hello { v: u32, name: String },
    Attr(Attr),
    Entries(Vec<Entry>),
    Link(Vec<u8>),
    Space { size: u64, free: u64, files: u64, files_free: u64 },
    /// Operations up to `seq` are in, those up to `safe` survive a power cut. `kept_as`: the file had been changed there meanwhile, so this save got its own name.
    Done { seq: u64, safe: u64, attr: Option<Attr>, kept_as: Option<Vec<u8>> },
    /// `now`: as it is, or None when nothing has that name any more.
    Changed { dir: Path, name: Vec<u8>, now: Option<Attr> },
    /// `attr.size` bytes follow: the whole file, as it was at one moment.
    Small(Attr),
    /// Instead of `Hello`: what is needed first.
    Door(crate::grants::Door),
    Drives(Vec<DriveInfo>),
}

/// `kind`: disk, usb or card. `here`: plugged in.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Default)]
pub struct DriveInfo { pub name: String, pub kind: String, pub note: String, pub size: u64, pub free: u64, pub here: bool }

pub fn bad(s: &'static str) -> io::Error { io::Error::new(io::ErrorKind::InvalidData, s) }

pub fn encode<T: Serialize>(v: &T) -> Vec<u8> {
    let mut out = postcard::to_extend(v, vec![0u8; 4]).expect("plain data");
    let n = (out.len() - 4) as u32;
    out[..4].copy_from_slice(&n.to_le_bytes());
    out
}

pub fn decode<T: DeserializeOwned>(body: &[u8]) -> io::Result<T> {
    match postcard::take_from_bytes(body) {
        Ok((v, [])) => Ok(v),
        _ => Err(bad("frame")),
    }
}

pub async fn send<T: Serialize>(s: &mut luma_hop_net::quinn::SendStream, v: &T) -> io::Result<()> {
    s.write_all(&encode(v)).await.map_err(io::Error::other)
}

/// The next frame, or None at a clean end of the stream.
pub async fn recv<T: DeserializeOwned>(r: &mut luma_hop_net::quinn::RecvStream) -> io::Result<Option<T>> {
    let mut n = [0u8; 4];
    match r.read_exact(&mut n).await {
        Ok(()) => {}
        Err(luma_hop_net::quinn::ReadExactError::FinishedEarly(0)) => return Ok(None),
        Err(e) => return Err(io::Error::other(e)),
    }
    let n = u32::from_le_bytes(n) as usize;
    if n > MAX_FRAME { return Err(bad("frame too long")); }
    let mut body = vec![0u8; n];
    r.read_exact(&mut body).await.map_err(io::Error::other)?;
    decode(&body).map(Some)
}

/// Windows for one fast stream over a long path; a lost connection is noticed in 10 s instead of 30.
pub fn transport(t: &mut luma_hop_net::quinn::TransportConfig) {
    t.stream_receive_window((8u32 << 20).into());
    t.receive_window((64u32 << 20).into());
    t.send_window(64 << 20);
    t.max_concurrent_bidi_streams(1024u32.into());
    t.keep_alive_interval(Some(std::time::Duration::from_secs(2)));
    t.initial_rtt(std::time::Duration::from_millis(100)); // a first packet that got lost is sent again after 0.3 s, not 1
    t.max_idle_timeout(Some(std::time::Duration::from_secs(10).try_into().unwrap()));
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn frames() {
        let f = encode(&Op { seq: 7, what: What::Size(9) });
        assert_eq!(f[..4], ((f.len() - 4) as u32).to_le_bytes());
        assert_eq!(decode::<Op>(&f[4..]).unwrap().seq, 7);
        assert!(decode::<Op>(&f[4..f.len() - 1]).is_err());
        assert!(decode::<Op>(&[&f[4..], &[0]].concat()).is_err(), "nothing may follow");
    }
    /// Whatever arrives is refused or read, never a crash and never more memory than the frame.
    #[test]
    fn noise() {
        use rand::{Rng, SeedableRng};
        let mut r = rand::rngs::StdRng::seed_from_u64(1);
        for _ in 0..200_000 {
            let n = r.gen_range(0..64);
            let b: Vec<u8> = (0..n).map(|_| r.gen()).collect();
            let _ = decode::<Req>(&b);
            let _ = decode::<Rsp>(&b);
            let _ = decode::<Op>(&b);
        }
    }
}
