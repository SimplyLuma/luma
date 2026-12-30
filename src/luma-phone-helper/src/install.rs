// SPDX-License-Identifier: Apache-2.0
//! Writing the image, one checked piece at a time.
//!
//! Every step can be cut off at any point and repeated. The tests below cut
//! the power at every single write and flush, lose what was not flushed, and
//! go on from what is left.

use crate::guard::Disk;
use crate::journal::{Journal, RECORD, Record, TAIL};
use crate::{Outcome, Refusal, gpt, hex, is_sha256, log, sha256, storage};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::{self, Read};

/// Largest piece, unpacked.
pub const PIECE: u64 = 32 << 20;
/// Packed: data that can't be compressed gets a little larger.
pub const PACKED: u64 = 33 << 20;
/// Room for what comes with the image and waits until the image is checked.
const ROOM: u64 = 512 << 20;
const ALIGN: u64 = RECORD as u64;

/// Called while something takes long, with bytes done and bytes in all.
pub type Progress<'a> = &'a mut dyn FnMut(u64, u64);

/// Puts the firmware into the image: the disk, the image's size, and Luma's
/// own boot image when it came along.
pub type Place<'a, D> = &'a mut dyn FnMut(&D, u64, Option<Vec<u8>>) -> Outcome<()>;

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum State {
    New,
    Partial(u64),
    Done,
}

/// What can come with the image.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub enum Extra {
    /// The phone's kit: a file system image for the partition LumaBoot.
    Kit,
    /// Luma's own boot image, as a file for the installed Luma's slot step.
    Boot,
}

impl Extra {
    fn code(self) -> &'static str {
        ["kit", "boot"][self as usize]
    }

    fn name(self) -> &'static str {
        ["The phone's kit", "Luma's boot image"][self as usize]
    }

    /// Where it waits, from the start of the room, and how large it may be.
    fn place(self) -> (u64, u64) {
        [(0, 384 << 20), (384 << 20, 128 << 20)][self as usize]
    }
}

struct Coming {
    sha256: String,
    bytes: u64,
    /// Bytes received without a gap.
    have: u64,
}

pub struct Install<D: Disk> {
    pub disk: D,
    journal: Journal,
    coming: BTreeMap<Extra, Coming>,
    /// Pieces that read back wrong in the last `finish`.
    pub bad: Vec<u64>,
}

fn image(text: impl Into<String>) -> Refusal {
    Refusal::new("image", text)
}

fn chunk(text: impl Into<String>) -> Refusal {
    Refusal::new("chunk", text)
}

/// Unpack one zstd frame of exactly `length` bytes and check it.
pub fn unpack(packed: &[u8], length: u64, digest: &str) -> Outcome<Vec<u8>> {
    let failed = |e: String| {
        log::line(&format!("chunk: {e}"));
        chunk("A piece arrived damaged.")
    };
    let mut rest = packed;
    let mut data = Vec::with_capacity(length as usize + 1);
    let mut decoder = ruzstd::decoding::StreamingDecoder::new(&mut rest).map_err(|e| failed(e.to_string()))?;
    (&mut decoder).take(length + 1).read_to_end(&mut data).map_err(|e| failed(e.to_string()))?;
    drop(decoder);
    if data.len() as u64 != length || !rest.is_empty() {
        return Err(failed(format!("{} bytes unpacked, not {length}; {} left over", data.len(), rest.len())));
    }
    if sha256(&data) != digest {
        return Err(failed("wrong digest".into()));
    }
    Ok(data)
}

fn room(size: u64) -> u64 {
    (size & !(ALIGN - 1)).saturating_sub(TAIL + ROOM)
}

/// Can this image be installed on storage of this size?
pub fn acceptable(digest: &str, bytes: u64, size: u64) -> Outcome<()> {
    if !is_sha256(digest) || bytes == 0 || !bytes.is_multiple_of(ALIGN) {
        return Err(image("The image's size or digest is not valid."));
    }
    if bytes > room(size) {
        return Err(Refusal::new("space", "This phone's storage is too small for Luma."));
    }
    Ok(())
}

impl<D: Disk> Install<D> {
    pub fn open(disk: D) -> Outcome<Install<D>> {
        if disk.size() < 2 * (TAIL + ROOM) {
            return Err(Refusal::new("space", "This phone's storage is too small for Luma."));
        }
        let journal = Journal::load(&disk).map_err(|e| storage("read", e))?;
        Ok(Install { disk, journal, coming: BTreeMap::new(), bad: Vec::new() })
    }

    pub fn state(&self) -> State {
        match &self.journal.begin {
            None => State::New,
            Some(_) if self.journal.done => State::Done,
            Some(_) => State::Partial(self.journal.without_gap()),
        }
    }

    /// The digest of the image that is here, whole or in part.
    pub fn image(&self) -> Option<&str> {
        self.journal.begin.as_ref().map(|b| b.0.as_str())
    }

    pub fn total(&self) -> u64 {
        self.journal.begin.as_ref().map_or(0, |b| b.1)
    }

    fn room(&self) -> u64 {
        room(self.disk.size())
    }

    /// The first step that erases anything. The same image again goes on where
    /// it stopped, and stays as it is when it's finished: a computer that lost
    /// the last answer asks again. Any other image, or `fresh`, starts over.
    pub fn begin(&mut self, digest: &str, bytes: u64, fresh: bool, run: [u8; 16], progress: Progress) -> Outcome<()> {
        acceptable(digest, bytes, self.disk.size())?;
        if !fresh && self.journal.begin.as_ref().is_some_and(|b| b.0 == digest && b.1 == bytes) {
            // Whether the image is right was seen before the last start, and
            // since then a system may have run from it. It is read again.
            self.journal.verified = false;
            log::line(&format!("begin: going on at {}", self.journal.without_gap()));
            return Ok(());
        }
        let failed = |e| storage("erase", e);
        self.journal = Journal::default();
        self.coming.clear();
        self.bad.clear();
        Journal::erase(&self.disk).map_err(failed)?;
        let size = self.disk.size();
        let step = 4 << 30;
        let mut at = 0;
        while at < size {
            if let Err(e) = self.disk.discard(at, step.min(size - at)) {
                // Only makes the storage faster; every byte of the image is written anyway.
                log::line(&format!("begin: discard: {e}"));
                break;
            }
            at += step;
            progress(at.min(size), size);
        }
        self.journal = Journal::start(&self.disk, run, digest, bytes).map_err(failed)?;
        log::line(&format!("begin: {bytes} bytes, {digest}"));
        Ok(())
    }

    /// Unpack, check, and only then write one piece. Repeating one is harmless.
    pub fn write(&mut self, offset: u64, length: u64, digest: &str, packed: &[u8]) -> Outcome<()> {
        let Some((_, bytes)) = &self.journal.begin else { return Err(image("Nothing was begun.")) };
        if length == 0 || length > PIECE || !offset.is_multiple_of(ALIGN) || !length.is_multiple_of(ALIGN) || !is_sha256(digest) {
            return Err(chunk("The piece's place or size is not valid."));
        }
        if offset.checked_add(length).is_none_or(|end| end > *bytes) {
            return Err(chunk("The piece is outside the image."));
        }
        if self.journal.pieces.get(&offset).is_some_and(|p| p.length == length && p.sha256 == digest) {
            return Ok(());
        }
        if self.journal.verified || self.journal.done {
            return Err(image("The image is complete already."));
        }
        let data = unpack(packed, length, digest)?;
        let failed = |e| storage("write", e);
        for old in self.journal.touching(offset, length) {
            self.journal.add(&self.disk, Record::Drop { offset: old }).map_err(failed)?;
        }
        self.disk.write(offset, &data).map_err(failed)?;
        self.disk.sync().map_err(failed)?;
        self.journal.add(&self.disk, Record::Piece { offset, length, sha256: digest.into() }).map_err(failed)
    }

    pub fn extra_begin(&mut self, extra: Extra, digest: &str, bytes: u64) -> Outcome<()> {
        let refuse = |t: String| Err(Refusal::new(extra.code(), t));
        if self.journal.begin.is_none() || self.journal.done {
            return refuse(format!("{} comes after the image was begun.", extra.name()));
        }
        if !is_sha256(digest) || bytes == 0 || !bytes.is_multiple_of(ALIGN) || bytes > extra.place().1 {
            return refuse("The size or digest is not valid.".into());
        }
        self.journal.add(&self.disk, Record::Extra { extra, sha256: digest.into(), bytes }).map_err(|e| storage("write", e))?;
        self.coming.insert(extra, Coming { sha256: digest.into(), bytes, have: 0 });
        Ok(())
    }

    pub fn extra_write(&mut self, extra: Extra, offset: u64, length: u64, digest: &str, packed: &[u8]) -> Outcome<()> {
        let at = self.room() + extra.place().0;
        let Some(coming) = self.coming.get_mut(&extra) else {
            return Err(Refusal::new(extra.code(), "Nothing was begun."));
        };
        let end = offset.checked_add(length).filter(|e| *e <= coming.bytes && length <= PIECE);
        let good = length > 0 && offset.is_multiple_of(ALIGN) && offset <= coming.have && is_sha256(digest);
        let (Some(end), true) = (end, good) else {
            return Err(Refusal::new(extra.code(), "The piece's place or size is not valid."));
        };
        let data = unpack(packed, length, digest)?;
        self.disk.write(at + offset, &data).map_err(|e| storage("write", e))?;
        coming.have = coming.have.max(end);
        Ok(())
    }

    /// Read back what came with the image, checked, one part after the other.
    fn extra_read(&self, extra: Extra, each: &mut dyn FnMut(u64, &[u8]) -> io::Result<()>) -> Outcome<()> {
        let Some(coming) = self.coming.get(&extra) else { return Ok(()) };
        let failed = |e| storage("read back", e);
        let from = self.room() + extra.place().0;
        self.disk.sync().map_err(failed)?;
        self.disk.forget().map_err(failed)?;
        let mut whole = Sha256::new();
        let mut at = 0;
        while at < coming.bytes {
            let mut data = vec![0; PIECE.min(coming.bytes - at) as usize];
            self.disk.read(from + at, &mut data).map_err(failed)?;
            whole.update(&data);
            each(at, &data).map_err(failed)?;
            at += data.len() as u64;
        }
        if hex(&whole.finalize()) != coming.sha256 {
            return Err(Refusal::new(
                extra.code(),
                format!("{} was not stored correctly. It has to be sent again.", extra.name()),
            ));
        }
        Ok(())
    }

    pub fn has(&self, extra: Extra) -> Option<u64> {
        self.coming.get(&extra).filter(|c| c.have == c.bytes).map(|c| c.bytes)
    }

    /// Read everything back and compare. `place` then puts the firmware in,
    /// and the record that says "done" is the very last thing written.
    pub fn finish(&mut self, digest: &str, android: &str, progress: Progress, place: Place<D>) -> Outcome<()> {
        let Some((begun, bytes)) = self.journal.begin.clone() else { return Err(image("Nothing was begun.")) };
        if begun != digest {
            return Err(image("Another image was begun."));
        }
        if self.journal.done {
            return Ok(());
        }
        let have = self.journal.without_gap();
        if have != bytes {
            return Err(image(format!("The image is not complete ({have} of {bytes} bytes).")));
        }
        for (extra, (sha, size)) in &self.journal.extras {
            let complete = self.coming.get(extra).is_some_and(|c| c.sha256 == *sha && c.bytes == *size && c.have == *size);
            if !complete {
                return Err(Refusal::new(extra.code(), format!("{} is not complete.", extra.name())));
            }
        }
        if !self.journal.verified {
            self.verify(digest, bytes, progress)?;
        }
        self.put_kit(bytes)?;
        let mut boot = None;
        self.extra_read(Extra::Boot, &mut |_, data| {
            boot.get_or_insert_with(Vec::new).extend_from_slice(data);
            Ok(())
        })?;
        place(&self.disk, bytes, boot)?;
        self.journal.add(&self.disk, Record::Done { android: android.into() }).map_err(|e| storage("write", e))?;
        log::line("finish: done");
        Ok(())
    }

    fn verify(&mut self, digest: &str, bytes: u64, progress: Progress) -> Outcome<()> {
        let failed = |e| storage("read back", e);
        self.disk.sync().map_err(failed)?;
        self.disk.forget().map_err(failed)?;
        let mut whole = Sha256::new();
        let mut at = 0;
        self.bad.clear();
        for (offset, piece) in &self.journal.pieces {
            let mut data = vec![0; piece.length as usize];
            self.disk.read(*offset, &mut data).map_err(failed)?;
            // Pieces never overlap: a new one drops the old ones it touches.
            let right = std::thread::scope(|s| {
                let own = s.spawn(|| sha256(&data) == piece.sha256);
                whole.update(&data);
                own.join().unwrap_or(false)
            });
            if !right {
                self.bad.push(*offset);
            }
            at += piece.length;
            progress(at, bytes);
        }
        if !self.bad.is_empty() {
            log::line(&format!("finish: {} pieces read back wrong: {:?}", self.bad.len(), self.bad));
            for offset in self.bad.clone() {
                self.journal.add(&self.disk, Record::Drop { offset }).map_err(|e| storage("write", e))?;
            }
            return Err(image("Some of Luma was not stored correctly. It has to be sent again."));
        }
        if hex(&whole.finalize()) != digest {
            return Err(image("The pieces don't make up the image that was announced."));
        }
        self.journal.add(&self.disk, Record::Verified).map_err(|e| storage("write", e))?;
        log::line("finish: the image reads back right");
        Ok(())
    }

    fn put_kit(&mut self, image_bytes: u64) -> Outcome<()> {
        let Some(kit) = self.coming.get(&Extra::Kit) else { return Ok(()) };
        let failed = |e| storage("kit", e);
        let to = gpt::find(&self.disk, image_bytes, "LumaBoot").map_err(failed)?;
        if kit.bytes > to.length {
            return Err(Refusal::new("kit", "The phone's kit doesn't fit into the image."));
        }
        let wrong = || io::Error::other("the copy differs");
        self.extra_read(Extra::Kit, &mut |at, data| self.disk.write(to.offset + at, data))?;
        self.extra_read(Extra::Kit, &mut |at, data| {
            let mut copy = vec![0; data.len()];
            self.disk.read(to.offset + at, &mut copy)?;
            if copy == data { Ok(()) } else { Err(wrong()) }
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::{Cell, RefCell};
    use std::collections::HashMap;
    use std::rc::Rc;

    const B: usize = 4096;

    /// A disk that loses power after a given number of steps. What was not
    /// flushed is then kept, lost or torn at random, block by block.
    #[derive(Default)]
    struct Sim {
        size: u64,
        safe: RefCell<HashMap<u64, Vec<u8>>>,
        waiting: RefCell<Vec<(u64, Vec<u8>)>>,
        left: Cell<Option<u64>>,
        steps: Cell<u64>,
    }

    impl Sim {
        fn new() -> Rc<Sim> {
            Rc::new(Sim { size: 4 << 30, ..Sim::default() })
        }

        fn step(&self) -> io::Result<()> {
            self.steps.set(self.steps.get() + 1);
            match self.left.get() {
                Some(0) => Err(io::Error::other("no power")),
                Some(n) => {
                    self.left.set(Some(n - 1));
                    Ok(())
                }
                None => Ok(()),
            }
        }

        fn cut(&self, seed: u64) {
            let mut random = seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1;
            let mut safe = self.safe.borrow_mut();
            for (at, data) in self.waiting.borrow_mut().drain(..) {
                random ^= random << 13;
                random ^= random >> 7;
                random ^= random << 17;
                match random % 3 {
                    0 => {}
                    1 => {
                        safe.insert(at, data);
                    }
                    _ => {
                        let old = safe.entry(at).or_insert_with(|| vec![0; B]);
                        let cut = 512 * ((random >> 8) % 8) as usize;
                        old[..cut].copy_from_slice(&data[..cut]);
                    }
                }
            }
            self.left.set(None);
        }
    }

    impl Disk for Rc<Sim> {
        fn size(&self) -> u64 {
            self.size
        }
        fn write(&self, offset: u64, data: &[u8]) -> io::Result<()> {
            assert_eq!(offset % B as u64, 0);
            for (i, block) in data.chunks(B).enumerate() {
                self.step()?;
                self.waiting.borrow_mut().push((offset + (i * B) as u64, block.to_vec()));
            }
            Ok(())
        }
        fn read(&self, offset: u64, data: &mut [u8]) -> io::Result<()> {
            for (i, block) in data.chunks_mut(B).enumerate() {
                let at = offset + (i * B) as u64;
                let waiting = self.waiting.borrow();
                let safe = self.safe.borrow();
                match waiting.iter().rev().find(|w| w.0 == at).map(|w| &w.1).or(safe.get(&at)) {
                    Some(d) => block.copy_from_slice(&d[..block.len()]),
                    None => block.fill(0),
                }
            }
            Ok(())
        }
        fn sync(&self) -> io::Result<()> {
            self.step()?;
            let mut safe = self.safe.borrow_mut();
            safe.extend(self.waiting.borrow_mut().drain(..));
            Ok(())
        }
        fn forget(&self) -> io::Result<()> {
            Ok(())
        }
        fn discard(&self, _: u64, _: u64) -> io::Result<()> {
            Err(io::ErrorKind::Unsupported.into())
        }
    }

    struct Image {
        data: Vec<u8>,
        sha: String,
        pieces: Vec<(u64, String, Vec<u8>)>,
    }

    fn image_of(blocks: usize, per: usize, salt: u8) -> Image {
        let data: Vec<u8> = (0..blocks * B).map(|i| (i / 7) as u8 ^ (i >> 12) as u8 ^ salt).collect();
        let pieces = data
            .chunks(per * B)
            .enumerate()
            .map(|(i, d)| {
                let packed = ruzstd::encoding::compress_to_vec(d, ruzstd::encoding::CompressionLevel::Fastest);
                ((i * per * B) as u64, sha256(d), packed)
            })
            .collect();
        Image { sha: sha256(&data), data, pieces }
    }

    fn run(disk: &Rc<Sim>, image: &Image, number: u8) -> Outcome<()> {
        let mut i = Install::open(disk.clone())?;
        i.begin(&image.sha, image.data.len() as u64, false, [number; 16], &mut |_, _| ())?;
        let have = match i.state() {
            State::Partial(have) => have,
            State::Done => return Ok(()),
            State::New => panic!(),
        };
        for (offset, sha, packed) in &image.pieces {
            let length = (image.data.len() as u64 - offset).min(3 * B as u64);
            if offset + length > have {
                i.write(*offset, length, sha, packed)?;
            }
        }
        i.finish(&image.sha, "test", &mut |_, _| (), &mut |_, _, _| Ok(()))
    }

    fn content(disk: &Rc<Sim>, length: usize) -> Vec<u8> {
        let mut data = vec![0; length];
        disk.read(0, &mut data).unwrap();
        data
    }

    #[test]
    fn power_lost_at_every_step_and_then_repeated() {
        let image = image_of(10, 3, 0);
        let disk = Sim::new();
        run(&disk, &image, 1).unwrap();
        let steps = disk.steps.get();
        assert!(steps > 20);
        for cut in 0..steps {
            for seed in 1..=8 {
                let disk = Sim::new();
                disk.left.set(Some(cut));
                assert!(run(&disk, &image, 1).is_err());
                disk.cut(seed * 31 + cut);
                let before = Install::open(disk.clone()).unwrap().state();
                if let State::Partial(n) = before {
                    assert_eq!(content(&disk, n as usize), image.data[..n as usize], "cut {cut}: a record without its data");
                }
                run(&disk, &image, 2).unwrap();
                assert_eq!(content(&disk, image.data.len()), image.data);
                assert_eq!(Install::open(disk.clone()).unwrap().state(), State::Done);
            }
        }
    }

    #[test]
    fn power_lost_twice() {
        let image = image_of(10, 3, 0);
        for first in (0..60).step_by(7) {
            for second in 0..40 {
                let disk = Sim::new();
                disk.left.set(Some(first));
                let _ = run(&disk, &image, 1);
                disk.cut(first + 1);
                disk.left.set(Some(second));
                let _ = run(&disk, &image, 2);
                disk.cut(second + 99);
                run(&disk, &image, 3).unwrap();
                assert_eq!(content(&disk, image.data.len()), image.data);
            }
        }
    }

    #[test]
    fn another_image_starts_over_even_when_cut_off() {
        let (one, two) = (image_of(10, 3, 0), image_of(8, 3, 0x55));
        for cut in 0..60 {
            let disk = Sim::new();
            run(&disk, &one, 1).unwrap();
            disk.left.set(Some(cut));
            let _ = run(&disk, &two, 2);
            disk.cut(cut + 5);
            run(&disk, &two, 3).unwrap();
            assert_eq!(content(&disk, two.data.len()), two.data);
        }
    }

    #[test]
    fn the_same_image_can_be_asked_for_afresh() {
        let image = image_of(6, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        assert_eq!(i.image(), None);
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        i.write(0, 3 * B as u64, &image.pieces[0].1, &image.pieces[0].2).unwrap();
        i.begin(&image.sha, image.data.len() as u64, true, [2; 16], &mut |_, _| ()).unwrap();
        assert_eq!((i.state(), i.image()), (State::Partial(0), Some(image.sha.as_str())));
        assert_eq!(Install::open(disk).unwrap().state(), State::Partial(0));
    }

    #[test]
    fn a_finished_image_stays_until_asked_afresh() {
        let image = image_of(6, 3, 0);
        let disk = Sim::new();
        run(&disk, &image, 1).unwrap();
        let steps = disk.steps.get();
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [2; 16], &mut |_, _| ()).unwrap();
        assert_eq!((i.state(), disk.steps.get()), (State::Done, steps), "something was written");
        i.begin(&image.sha, image.data.len() as u64, true, [2; 16], &mut |_, _| ()).unwrap();
        assert_eq!(i.state(), State::Partial(0));
    }

    #[test]
    fn an_image_that_ran_without_being_finished_is_read_again() {
        let image = image_of(6, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        for (offset, sha, packed) in &image.pieces {
            i.write(*offset, 3 * B as u64, sha, packed).unwrap();
        }
        let mut fail = |_: &Rc<Sim>, _, _| Err(Refusal::new("storage", "x"));
        assert!(i.finish(&image.sha, "t", &mut |_, _| (), &mut fail).is_err());
        // The image was right, the record says so, and then something changed it.
        disk.safe.borrow_mut().get_mut(&(4 * B as u64)).unwrap()[9] ^= 1;
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [2; 16], &mut |_, _| ()).unwrap();
        assert_eq!(i.finish(&image.sha, "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap_err().code, "image");
        run(&disk, &image, 3).unwrap();
        assert_eq!(content(&disk, image.data.len()), image.data);
    }

    #[test]
    fn a_piece_that_rots_is_found_and_sent_again() {
        let image = image_of(10, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        for (offset, sha, packed) in &image.pieces {
            i.write(*offset, (image.data.len() as u64 - offset).min(3 * B as u64), sha, packed).unwrap();
        }
        disk.safe.borrow_mut().get_mut(&(4 * B as u64)).unwrap()[9] ^= 1;
        let error = i.finish(&image.sha, "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap_err();
        assert_eq!((error.code, i.bad.clone()), ("image", vec![3 * B as u64]));
        assert_eq!(i.state(), State::Partial(3 * B as u64));
        run(&disk, &image, 2).unwrap();
        assert_eq!(content(&disk, image.data.len()), image.data);
    }

    #[test]
    fn damaged_and_misplaced_pieces_change_nothing() {
        let image = image_of(6, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        let (_, sha, packed) = &image.pieces[0];
        let l = 3 * B as u64;
        assert_eq!(i.write(0, l, sha, packed).unwrap_err().code, "image");
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        let steps = disk.steps.get();
        let mut torn = packed.clone();
        torn.truncate(torn.len() - 1);
        let mut extra = packed.clone();
        extra.push(0);
        for (offset, length, sha, data) in [
            (0, l, "0".repeat(64), packed.clone()),
            (0, l, sha.clone(), torn),
            (0, l, sha.clone(), extra),
            (0, l, sha.clone(), Vec::new()),
            (0, l - B as u64, sha.clone(), packed.clone()),
            (0, l + B as u64, sha.clone(), packed.clone()),
            (1, l, sha.clone(), packed.clone()),
            (4 * B as u64, l, sha.clone(), packed.clone()),
            (u64::MAX - 4095, l, sha.clone(), packed.clone()),
            (0, 0, sha.clone(), packed.clone()),
            (0, PIECE + B as u64, sha.clone(), packed.clone()),
        ] {
            assert_eq!(i.write(offset, length, &sha, &data).unwrap_err().code, "chunk");
        }
        assert_eq!(disk.steps.get(), steps, "something was written");
        i.write(0, l, sha, packed).unwrap();
        let steps = disk.steps.get();
        i.write(0, l, sha, packed).unwrap();
        assert_eq!(disk.steps.get(), steps, "a repeated piece was written again");
        assert_eq!(i.finish(&image.sha, "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap_err().code, "image");
        assert_eq!(i.finish(&"1".repeat(64), "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap_err().code, "image");
    }

    #[test]
    fn a_kit_that_was_announced_must_arrive() {
        let image = image_of(6, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        for (offset, sha, packed) in &image.pieces {
            i.write(*offset, 3 * B as u64, sha, packed).unwrap();
        }
        i.extra_begin(Extra::Kit, &image.sha, image.data.len() as u64).unwrap();
        let mut again = Install::open(disk.clone()).unwrap();
        for i in [&mut i, &mut again] {
            assert_eq!(i.finish(&image.sha, "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap_err().code, "kit");
        }
    }

    #[test]
    fn done_is_not_recorded_when_the_firmware_fails() {
        let image = image_of(3, 3, 0);
        let disk = Sim::new();
        let mut i = Install::open(disk.clone()).unwrap();
        i.begin(&image.sha, image.data.len() as u64, false, [1; 16], &mut |_, _| ()).unwrap();
        i.write(0, 3 * B as u64, &image.pieces[0].1, &image.pieces[0].2).unwrap();
        let mut fail = |_: &Rc<Sim>, _, _| Err(Refusal::new("storage", "x"));
        assert!(i.finish(&image.sha, "t", &mut |_, _| (), &mut fail).is_err());
        assert_eq!(Install::open(disk.clone()).unwrap().state(), State::Partial(3 * B as u64));
        i.finish(&image.sha, "t", &mut |_, _| (), &mut |_, _, _| Ok(())).unwrap();
        assert_eq!(Install::open(disk).unwrap().state(), State::Done);
    }
}
