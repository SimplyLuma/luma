// SPDX-License-Identifier: Apache-2.0
//! The contract between the installer and the helper on a Pixel, version 1, as
//! one list of questions and answers. The pretend phone has to pass it
//! (tests/contract.rs) and so has the real helper (`luma-phone-install
//! --contract` in the VM of src/luma-phone-helper/tests/joined). What only one
//! of them does isn't part of the contract until it stands here.

use luma_phone_install::chunks::ChunkList;
use luma_phone_install::host::{Usb, UsbError};
use std::time::Duration;

/// An image and Luma's boot image, in pieces. The image has at least 4.
pub struct Material {
    pub image: Pieces,
    pub boot: Pieces,
}

pub struct Pieces {
    pub list: ChunkList,
    pub packed: Vec<Vec<u8>>,
}

impl Pieces {
    /// Cuts the packed file as its list says.
    pub fn new(list: ChunkList, file: &[u8]) -> Pieces {
        let packed = (0..list.chunks.len()).map(|i| file[list.packed_offset(i) as usize..][..list.chunks[i].compressed_length as usize].to_vec()).collect();
        Pieces { list, packed }
    }

    fn line(&self, verb: &str, i: usize) -> String {
        let c = &self.list.chunks[i];
        format!("oem luma-{verb} {} {} {}", c.offset, c.length, c.sha256)
    }

    fn end(&self, i: usize) -> u64 {
        self.list.chunks[i].offset + self.list.chunks[i].length
    }
}

pub struct Reply {
    pub okay: bool,
    pub text: String,
    pub info: Vec<String>,
}

pub struct Contract<'a, U: Usb<Bytes = Vec<u8>>> {
    usb: &'a U,
    /// What was asked and answered wrongly.
    pub wrong: Vec<String>,
    pub asked: usize,
}

/// The largest packed piece the helper takes: 32 MiB that don't compress.
pub const MAX_DOWNLOAD: u64 = 33 << 20;
const SESSION: &str = "0123456789abcdef";

impl<'a, U: Usb<Bytes = Vec<u8>>> Contract<'a, U> {
    pub fn new(usb: &'a U) -> Self {
        Contract { usb, wrong: Vec::new(), asked: 0 }
    }

    /// The one phone there is, opened. Returns its serial number on USB.
    pub async fn open(&self) -> Result<String, UsbError> {
        let all = self.usb.phones().await?;
        let [phone] = &all[..] else { return Err(UsbError::Gone) };
        self.usb.open(&phone.id, false).await?;
        Ok(phone.serial.clone().unwrap_or_default())
    }

    async fn packet(&self) -> Result<Vec<u8>, UsbError> {
        self.usb.receive(Duration::from_secs(120)).await
    }

    async fn answer(&self) -> Result<Reply, UsbError> {
        let mut info = Vec::new();
        loop {
            let raw = self.packet().await?;
            let text = String::from_utf8_lossy(raw.get(4..).unwrap_or_default()).into_owned();
            match raw.get(..4) {
                Some(b"OKAY") => return Ok(Reply { okay: true, text, info }),
                Some(b"FAIL") => return Ok(Reply { okay: false, text, info }),
                Some(b"INFO") => info.push(text),
                _ => return Err(UsbError::Other(format!("not an answer: {raw:?}"))),
            }
        }
    }

    pub async fn command(&self, line: &str) -> Result<Reply, UsbError> {
        self.usb.send(line.as_bytes(), Duration::from_secs(5)).await?;
        self.answer().await
    }

    async fn download(&self, data: &Vec<u8>) -> Result<Reply, UsbError> {
        self.usb.send(format!("download:{:08x}", data.len()).as_bytes(), Duration::from_secs(5)).await?;
        let raw = self.packet().await?;
        if raw.starts_with(b"FAIL") {
            return Ok(Reply { okay: false, text: String::from_utf8_lossy(&raw[4..]).into_owned(), info: Vec::new() });
        }
        if raw != format!("DATA{:08x}", data.len()).as_bytes() {
            return Err(UsbError::Other(format!("not DATA: {raw:?}")));
        }
        self.usb.send_bytes(data, Duration::from_secs(60)).await?;
        self.answer().await
    }

    fn judge(&mut self, what: &str, right: bool, got: &str) {
        self.asked += 1;
        if !right {
            self.wrong.push(format!("{what}: {got:?}"));
        }
    }

    /// `want`: the exact value.
    async fn var(&mut self, name: &str, want: &str) -> Result<(), UsbError> {
        let r = self.command(&format!("getvar:{name}")).await?;
        self.judge(&format!("getvar {name} is {want:?}"), r.okay && r.text == want, &r.text);
        Ok(())
    }

    async fn okay(&mut self, line: &str) -> Result<Reply, UsbError> {
        let r = self.command(line).await?;
        self.judge(line, r.okay, &r.text);
        Ok(r)
    }

    /// FAIL with this code and a reason after it.
    async fn fails(&mut self, code: &str, line: &str) -> Result<(), UsbError> {
        let r = self.command(line).await?;
        let right = !r.okay && r.text.strip_prefix(code).and_then(|t| t.strip_prefix(": ")).is_some_and(|t| t.len() > 5);
        self.judge(&format!("{line} fails with {code}"), right, &r.text);
        Ok(())
    }

    async fn put(&mut self, p: &Pieces, verb: &str, i: usize) -> Result<(), UsbError> {
        let r = self.download(&p.packed[i]).await?;
        self.judge("download", r.okay, &r.text);
        self.okay(&p.line(verb, i)).await.map(drop)
    }

    /// With this data, that line fails.
    async fn refuses(&mut self, code: &str, data: &Vec<u8>, line: &str) -> Result<(), UsbError> {
        let r = self.download(data).await?;
        self.judge("download", r.okay, &r.text);
        self.fails(code, line).await
    }

    async fn state(&mut self, want: u64) -> Result<(), UsbError> {
        self.var("luma-state", &format!("partial:{want}")).await
    }

    /// A phone that is `new`, with a helper that has just started.
    pub async fn first_half(&mut self, m: &Material, serial: &str) -> Result<(), UsbError> {
        let (image, boot) = (&m.image, &m.boot);
        let (sha, bytes) = (image.list.sha256.as_str(), image.list.bytes);
        let begin = format!("oem luma-begin {sha} {bytes}");
        let finish = format!("oem luma-finish {sha}");

        // Who it is.
        for (name, want) in [
            ("serialno", serial),
            ("product", "tokay"),
            ("is-userspace", "yes"),
            ("max-download-size", &format!("{MAX_DOWNLOAD:#x}")),
            ("luma-helper", "1:"),
            ("luma-state", "new"),
            ("luma-image", ""),
            ("luma-target", "userdata"),
            ("luma-saved", ""),
            ("luma-bad", ""),
            ("luma-android", "17 CP41.260814.003.B1"),
        ] {
            self.var(name, want).await?;
        }
        let level = self.command("getvar:luma-battery").await?;
        self.judge("getvar luma-battery is a number", level.okay && level.text.parse::<u8>().is_ok_and(|l| l <= 100), &level.text);
        // The installed Luma answers this one; the helper never.
        self.fails("command", "getvar:luma-first-start").await?;
        self.fails("command", "getvar:unlocked").await?;

        // Without a session: questions, the log, a restart. Nothing else.
        for line in [&begin, &finish, "oem luma-check", &image.line("write", 0), "oem luma-nonsense"] {
            self.fails("session", line).await?;
        }
        let r = self.command("download:00001000").await?;
        self.judge("a download without a session", !r.okay && r.text.starts_with("session: "), &r.text);
        // What a bootloader does is never done here.
        for line in ["flash:userdata", "erase:userdata", "boot", "set_active:a", "flashing unlock", "flashing lock", "oem poweroff", "continue"] {
            self.fails("command", line).await?;
        }
        self.log(serial).await?;
        for bad in ["", " 1234", " 0123456789ABCDEF", " 0123456789abcdeg"] {
            let line = format!("oem luma-session{bad}");
            let r = self.command(&line).await?;
            self.judge(&line, !r.okay, &r.text);
        }
        self.okay(&format!("oem luma-session {SESSION}")).await?;
        self.okay(&format!("oem luma-session {SESSION}")).await?;
        self.fails("session", "oem luma-session fedcba9876543210").await?;
        self.var("luma-helper", &format!("1:{SESSION}")).await?;

        // The check changes nothing.
        self.okay("oem luma-check").await?;
        self.var("luma-state", "new").await?;

        // Before the beginning.
        self.fails("image", &finish).await?;
        self.refuses("image", &image.packed[0], &image.line("write", 0)).await?;
        self.fails("image", &format!("oem luma-boot-begin {} {}", boot.list.sha256, boot.list.bytes)).await?;
        self.fails("image", &boot.line("boot", 0)).await?;
        for (code, rest) in [
            ("command", format!("{sha} +{bytes}")),
            ("command", format!("{sha} 0x1000")),
            ("command", sha.to_string()),
            ("command", format!("{sha} {bytes} old")),
            ("command", format!("{sha} {bytes} new new")),
            ("image", format!("{} {bytes}", sha.to_uppercase())),
            ("image", format!("{} {bytes}", &sha[1..])),
            ("image", format!("{sha} 0")),
            ("image", format!("{sha} {}", bytes + 1)),
            ("space", format!("{sha} {}", 1u64 << 47)),
        ] {
            self.fails(code, &format!("oem luma-begin {rest}")).await?;
        }
        self.var("luma-state", "new").await?;

        // Pieces.
        self.okay(&begin).await?;
        self.state(0).await?;
        self.var("luma-image", sha).await?;
        self.put(image, "write", 0).await?;
        self.state(image.end(0)).await?;
        self.put(image, "write", 0).await?;
        self.okay(&begin).await?;
        self.state(image.end(0)).await?;
        let c = &image.list.chunks[1];
        let line = |offset: u64, length: u64, sha: &str| format!("oem luma-write {offset} {length} {sha}");
        self.fails("chunk", &image.line("write", 1)).await?;
        let (good, mut cut, mut longer) = (image.packed[1].clone(), image.packed[1].clone(), image.packed[1].clone());
        cut.pop();
        longer.push(0);
        let mut damaged = good.clone();
        let middle = damaged.len() / 2;
        damaged[middle] ^= 0x10;
        for (data, line) in [
            (&image.packed[0], image.line("write", 1)),
            (&cut, image.line("write", 1)),
            (&longer, image.line("write", 1)),
            (&damaged, image.line("write", 1)),
            (&good, line(c.offset, c.length - 4096, &c.sha256)),
            (&good, line(c.offset + 1, c.length, &c.sha256)),
            (&good, line(bytes, c.length, &c.sha256)),
            (&good, line(u64::MAX - 4095, c.length, &c.sha256)),
            (&good, line(c.offset, 0, &c.sha256)),
            (&good, line(c.offset, (32 << 20) + 4096, &c.sha256)),
        ] {
            self.refuses("chunk", data, &line).await?;
        }
        self.refuses("command", &good, &format!("oem luma-write {} {}", c.offset, c.length)).await?;
        self.refuses("command", &good, &line(c.offset, c.length, &format!("{} x", c.sha256))).await?;
        self.state(image.end(0)).await?;
        // A gap doesn't count until it's closed.
        self.put(image, "write", 2).await?;
        self.state(image.end(0)).await?;
        self.put(image, "write", 1).await?;
        self.state(image.end(2)).await?;
        // Luma's boot image has exactly the size of a boot slot, and comes in order.
        self.fails("boot", &finish).await?;
        self.fails("boot", &format!("oem luma-boot-begin {} {}", boot.list.sha256, boot.list.bytes + 4096)).await?;
        self.fails("boot", &boot.line("boot", 0)).await?;
        self.boot(boot).await?;
        self.fails("image", &finish).await?;
        // Another image starts over.
        let other = "5".repeat(64);
        self.okay(&format!("oem luma-begin {other} {bytes}")).await?;
        self.state(0).await?;
        self.var("luma-image", &other).await?;
        self.okay(&begin).await?;
        self.state(0).await?;
        for i in 0..image.packed.len() - 1 {
            self.put(image, "write", i).await?;
        }
        self.state(image.end(image.packed.len() - 2)).await
    }

    /// The same phone after its helper has started again.
    pub async fn second_half(&mut self, m: &Material, serial: &str) -> Result<(), UsbError> {
        let (image, boot) = (&m.image, &m.boot);
        let (sha, bytes, last) = (image.list.sha256.as_str(), image.list.bytes, image.packed.len() - 1);
        let begin = format!("oem luma-begin {sha} {bytes}");
        let finish = format!("oem luma-finish {sha}");
        self.var("serialno", serial).await?;
        self.var("luma-helper", "1:").await?;
        self.state(image.end(last - 1)).await?;
        self.var("luma-image", sha).await?;
        self.okay(&format!("oem luma-session {}", SESSION.replace('0', "f"))).await?;
        self.fails("image", &finish).await?;
        self.okay("oem luma-check").await?;
        self.okay(&begin).await?;
        self.put(image, "write", last).await?;
        self.state(bytes).await?;
        // What was kept in memory has to come again.
        self.fails("boot", &finish).await?;
        self.boot(boot).await?;
        self.fails("image", &format!("oem luma-finish {}", "5".repeat(64))).await?;
        let r = self.okay(&finish).await?;
        let total = bytes.to_string();
        let progress: Vec<_> = r.info.iter().filter_map(|l| l.strip_prefix("progress:")?.split_once(':')).collect();
        self.judge("finish says how far it is", progress.last() == Some(&(&total, &total)), &format!("{:?}", r.info));

        // Done, and it stays done until somebody asks for it afresh.
        self.var("luma-state", "done").await?;
        self.var("luma-image", sha).await?;
        self.okay(&finish).await?;
        self.fails("image", &format!("oem luma-finish {}", "5".repeat(64))).await?;
        self.okay("oem luma-check").await?;
        self.okay(&begin).await?;
        self.var("luma-state", "done").await?;
        self.put(image, "write", 0).await?;
        self.refuses("image", &image.packed[1], &image.line("write", 1).replacen(&image.list.chunks[1].offset.to_string(), "0", 1)).await?;
        self.fails("boot", &format!("oem luma-boot-begin {} {}", boot.list.sha256, boot.list.bytes)).await?;
        self.var("luma-state", "done").await?;
        self.okay(&format!("{begin} new")).await?;
        self.state(0).await?;
        self.var("luma-image", sha).await?;
        self.put(image, "write", 0).await?;
        self.state(image.end(0)).await?;
        self.log(serial).await?;
        self.okay("reboot-bootloader").await.map(drop)
    }

    /// The installed Luma, once its boot slots are written. It answers a few
    /// questions and does nothing.
    pub async fn first_start(&mut self, serial: &str) -> Result<(), UsbError> {
        for (name, want) in
            [("luma-helper", "1:"), ("is-userspace", "yes"), ("product", "tokay"), ("serialno", serial), ("luma-first-start", "done")]
        {
            self.var(name, want).await?;
        }
        for line in ["getvar:luma-state", "getvar:luma-image", "oem luma-session 0123456789abcdef", "oem luma-check", "oem luma-log", "upload"] {
            self.fails("command", line).await?;
        }
        for line in ["flash:boot_a", "erase:userdata", "boot", "set_active:a", "reboot", "reboot-bootloader", "download:00001000"] {
            self.fails("command", line).await?;
        }
        self.var("luma-first-start", "done").await
    }

    async fn boot(&mut self, boot: &Pieces) -> Result<(), UsbError> {
        self.okay(&format!("oem luma-boot-begin {} {}", boot.list.sha256, boot.list.bytes)).await?;
        if boot.packed.len() > 1 {
            self.refuses("boot", &boot.packed[1], &boot.line("boot", 1)).await?;
        }
        for i in 0..boot.packed.len() {
            self.put(boot, "boot", i).await?;
        }
        Ok(())
    }

    async fn log(&mut self, serial: &str) -> Result<(), UsbError> {
        self.fails("command", "upload").await?;
        self.okay("oem luma-log").await?;
        self.usb.send(b"upload", Duration::from_secs(5)).await?;
        let head = String::from_utf8_lossy(&self.packet().await?).into_owned();
        let size = head.strip_prefix("DATA").and_then(|n| usize::from_str_radix(n, 16).ok());
        self.judge("upload answers with DATA", size.is_some_and(|s| s > 0), &head);
        let mut text = Vec::new();
        while text.len() < size.unwrap_or(0) {
            text.extend(self.packet().await?);
        }
        let end = self.answer().await?;
        self.judge("upload ends with OKAY", end.okay, &end.text);
        let text = String::from_utf8_lossy(&text).into_owned();
        self.judge("the log doesn't hold the serial number", !text.contains(serial), "it does");
        Ok(())
    }
}
