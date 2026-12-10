// SPDX-License-Identifier: Apache-2.0
//! Trusty: the AOSP Rust KeyMint TA (`com.android.trusty.keymint`), reached
//! through the kernel's tipc character device. This is the same TA and the same
//! messages as Android's `android.hardware.security.keymint-service.rust.trusty`
//! (system/core/trusty/keymint), so no translation is needed.

use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;

pub const DEFAULT_DEVICE: &str = "/dev/trusty-ipc-dev0";
pub const KEYMINT_PORT: &str = "com.android.trusty.keymint";
/// First byte of a TA response chunk when another chunk follows
/// (`NEXT_MESSAGE_SIGNAL_TRUE` in kmr-hal and kmr-ta).
const NEXT_MESSAGE_SIGNAL_TRUE: u8 = 0b0000_0001;
const RECV_BUFFER: usize = 4096;

// _IOW('r', 0x80, char *) from include/uapi/linux/trusty/ipc.h.
const TIPC_IOC_CONNECT: u64 = (1 << 30) | ((std::mem::size_of::<usize>() as u64) << 16) | ((b'r' as u64) << 8) | 0x80;

extern "C" {
    fn ioctl(fd: i32, request: u64, ...) -> i32;
}

pub struct Trusty {
    file: File,
    device: String,
}

impl Trusty {
    pub fn connect(device: &str, port: &str) -> io::Result<Self> {
        let file = OpenOptions::new().read(true).write(true).open(device)?;
        let name = std::ffi::CString::new(port).map_err(|_| io::ErrorKind::InvalidInput)?;
        // SAFETY: valid fd and a NUL-terminated port name that outlives the call.
        let rc = unsafe { ioctl(file.as_raw_fd(), TIPC_IOC_CONNECT, name.as_ptr()) };
        if rc < 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(Self { file, device: device.to_string() })
    }
}

/// Reassemble a chunked TA response; `recv` returns one tipc message per call.
pub fn reassemble(mut recv: impl FnMut() -> io::Result<Vec<u8>>, limit: usize) -> io::Result<Vec<u8>> {
    let mut full = Vec::new();
    loop {
        let chunk = recv()?;
        if chunk.len() < 2 {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "short TA response"));
        }
        full.extend_from_slice(&chunk[1..]);
        if full.len() > limit {
            return Err(io::Error::new(io::ErrorKind::InvalidData, "TA response too large"));
        }
        if chunk[0] != NEXT_MESSAGE_SIGNAL_TRUE {
            return Ok(full);
        }
    }
}

impl super::Backend for Trusty {
    fn execute(&mut self, req: &[u8]) -> io::Result<Vec<u8>> {
        // tipc keeps message boundaries: one write is one message.
        self.file.write_all(req)?;
        let file = &mut self.file;
        reassemble(|| {
            let mut buf = vec![0u8; RECV_BUFFER];
            let n = file.read(&mut buf)?;
            buf.truncate(n);
            Ok(buf)
        }, crate::wire::MAX_RESPONSE)
    }

    fn describe(&self) -> String {
        format!("trusty {} port {}", self.device, KEYMINT_PORT)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ioctl_number_matches_arm64() {
        assert_eq!(TIPC_IOC_CONNECT, 0x4008_7280);
    }

    #[test]
    fn chunks_reassemble() {
        let mut chunks = vec![vec![1, 0x82, 0x00], vec![0, 0x81, 0x80]].into_iter();
        let out = reassemble(|| Ok(chunks.next().unwrap()), 64).unwrap();
        assert_eq!(out, vec![0x82, 0x00, 0x81, 0x80]);
        let mut short = vec![vec![0]].into_iter();
        assert!(reassemble(|| Ok(short.next().unwrap()), 64).is_err());
    }
}
