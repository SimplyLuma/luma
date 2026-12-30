// SPDX-License-Identifier: Apache-2.0
//! The system calls the standard library has no safe wrapper for. All of the
//! crate's `unsafe` is here and in nothing else.

use std::ffi::CString;
use std::fs::File;
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, RawFd};
use std::os::unix::ffi::OsStrExt;
use std::path::Path;

const BLKROSET: u64 = 0x125d;
const BLKROGET: u64 = 0x125e;
const BLKFLSBUF: u64 = 0x1261;
const BLKDISCARD: u64 = 0x1277;
const BLKGETSIZE64: u64 = 0x8008_1272;
const LOOP_CLR_FD: u64 = 0x4c01;
const LOOP_CONFIGURE: u64 = 0x4c0a;
const LOOP_CTL_GET_FREE: u64 = 0x4c82;
const FBIOGET_VSCREENINFO: u64 = 0x4600;
const FBIOGET_FSCREENINFO: u64 = 0x4602;
const FBIOBLANK: u64 = 0x4611;
const KDSETMODE: u64 = 0x4b3a;
const KD_GRAPHICS: usize = 1;

fn check(ret: libc::c_int) -> io::Result<libc::c_int> {
    if ret < 0 { Err(io::Error::last_os_error()) } else { Ok(ret) }
}

/// An ioctl whose argument is a pointer to `T`, read or written by the kernel.
fn ioctl_ref<T>(fd: RawFd, request: u64, arg: &mut T) -> io::Result<libc::c_int> {
    // SAFETY: every caller in this file pairs the request with the struct the
    // kernel expects for it; `arg` is valid and exclusive for the call.
    check(unsafe { libc::ioctl(fd, request as _, arg as *mut T) })
}

/// An ioctl whose argument is a plain number.
fn ioctl_value(fd: RawFd, request: u64, arg: usize) -> io::Result<libc::c_int> {
    // SAFETY: no memory is passed.
    check(unsafe { libc::ioctl(fd, request as _, arg) })
}

pub fn set_read_only(device: &File, read_only: bool) -> io::Result<()> {
    let mut value: libc::c_int = read_only.into();
    ioctl_ref(device.as_raw_fd(), BLKROSET, &mut value).map(drop)
}

pub fn is_read_only(device: &File) -> io::Result<bool> {
    let mut value: libc::c_int = 0;
    ioctl_ref(device.as_raw_fd(), BLKROGET, &mut value)?;
    Ok(value != 0)
}

pub fn device_size(device: &File) -> io::Result<u64> {
    let mut size = 0u64;
    ioctl_ref(device.as_raw_fd(), BLKGETSIZE64, &mut size)?;
    Ok(size)
}

/// Write out and forget what the kernel remembers of a block device, so that
/// the next read comes from the storage itself.
pub fn forget_cache(device: &File) -> io::Result<()> {
    device.sync_all()?;
    ioctl_value(device.as_raw_fd(), BLKFLSBUF, 0).map(drop)
}

pub fn discard(device: &File, offset: u64, length: u64) -> io::Result<()> {
    ioctl_ref(device.as_raw_fd(), BLKDISCARD, &mut [offset, length]).map(drop)
}

fn c_path(path: &Path) -> io::Result<CString> {
    CString::new(path.as_os_str().as_bytes()).map_err(|_| io::ErrorKind::InvalidInput.into())
}

pub fn mount(source: &str, target: &Path, kind: &str, flags: u64, options: &str) -> io::Result<()> {
    let zero = |_| io::Error::from(io::ErrorKind::InvalidInput);
    let source = CString::new(source).map_err(zero)?;
    let target = c_path(target)?;
    let kind = CString::new(kind).map_err(zero)?;
    let options = CString::new(options).map_err(zero)?;
    // SAFETY: all pointers are NUL-terminated strings that outlive the call.
    check(unsafe { libc::mount(source.as_ptr(), target.as_ptr(), kind.as_ptr(), flags as _, options.as_ptr().cast()) }).map(drop)
}

pub fn unmount(target: &Path) -> io::Result<()> {
    let target = c_path(target)?;
    // SAFETY: a NUL-terminated string that outlives the call.
    check(unsafe { libc::umount2(target.as_ptr(), 0) }).map(drop)
}

pub fn sync_filesystem(file: &File) -> io::Result<()> {
    // SAFETY: an open file descriptor.
    check(unsafe { libc::syncfs(file.as_raw_fd()) }).map(drop)
}

pub fn set_label(path: &Path, label: &str) -> io::Result<()> {
    let path = c_path(path)?;
    let label = CString::new(label).map_err(|_| io::Error::from(io::ErrorKind::InvalidInput))?;
    let value = label.as_bytes_with_nul();
    // SAFETY: valid strings; the value's length is passed with it.
    check(unsafe { libc::lsetxattr(path.as_ptr(), c"security.selinux".as_ptr(), value.as_ptr().cast(), value.len(), 0) })
        .map(drop)
}

/// Restart. `None` starts the phone normally, `Some("bootloader")` stops in
/// the bootloader. Only returns when the kernel refused.
pub fn restart(argument: Option<&str>) -> io::Error {
    // SAFETY: sync takes nothing; the reboot argument is a NUL-terminated
    // string the kernel copies before it acts.
    unsafe {
        libc::sync();
        match argument.map(CString::new) {
            Some(Ok(argument)) => {
                libc::syscall(
                    libc::SYS_reboot,
                    libc::LINUX_REBOOT_MAGIC1,
                    libc::LINUX_REBOOT_MAGIC2,
                    libc::LINUX_REBOOT_CMD_RESTART2,
                    argument.as_ptr(),
                );
            }
            _ => {
                libc::reboot(libc::LINUX_REBOOT_CMD_RESTART);
            }
        }
    }
    io::Error::last_os_error()
}

#[repr(C)]
struct LoopInfo {
    device: u64,
    inode: u64,
    rdevice: u64,
    offset: u64,
    size_limit: u64,
    number: u32,
    encrypt_type: u32,
    encrypt_key_size: u32,
    flags: u32,
    file_name: [u8; 64],
    crypt_name: [u8; 64],
    encrypt_key: [u8; 32],
    init: [u64; 2],
}

#[repr(C)]
struct LoopConfig {
    fd: u32,
    block_size: u32,
    info: LoopInfo,
    reserved: [u64; 8],
}

/// A window onto a part of an already opened device, as a block device of its
/// own. It is released when dropped.
pub struct Window {
    file: File,
    path: String,
}

impl Window {
    pub fn open(backing: &File, offset: u64, length: u64, block_size: u32, read_only: bool) -> io::Result<Window> {
        let control = File::open("/dev/loop-control")?;
        for _ in 0..8 {
            let number = ioctl_value(control.as_raw_fd(), LOOP_CTL_GET_FREE, 0)?;
            let path = format!("/dev/loop{number}");
            let file = std::fs::OpenOptions::new().read(true).write(!read_only).open(&path)?;
            let mut config = LoopConfig {
                fd: backing.as_raw_fd() as u32,
                block_size,
                info: LoopInfo {
                    device: 0,
                    inode: 0,
                    rdevice: 0,
                    offset,
                    size_limit: length,
                    number: 0,
                    encrypt_type: 0,
                    encrypt_key_size: 0,
                    flags: read_only.into(),
                    file_name: [0; 64],
                    crypt_name: [0; 64],
                    encrypt_key: [0; 32],
                    init: [0; 2],
                },
                reserved: [0; 8],
            };
            match ioctl_ref(file.as_raw_fd(), LOOP_CONFIGURE, &mut config) {
                Ok(_) => return Ok(Window { file, path }),
                Err(e) if e.raw_os_error() == Some(libc::EBUSY) => continue,
                Err(e) => return Err(e),
            }
        }
        Err(io::ErrorKind::ResourceBusy.into())
    }

    pub fn path(&self) -> &str {
        &self.path
    }
}

impl Drop for Window {
    fn drop(&mut self) {
        let _ = ioctl_value(self.file.as_raw_fd(), LOOP_CLR_FD, 0);
    }
}

#[repr(C)]
#[derive(Default)]
struct BsgHeader {
    guard: i32,
    protocol: u32,
    subprotocol: u32,
    request_len: u32,
    request: u64,
    request_tag: u64,
    request_attr: u32,
    request_priority: u32,
    request_extra: u32,
    max_response_len: u32,
    response: u64,
    unused: [u64; 4],
    timeout: u32,
    flags: u32,
    user: u64,
    spare_in: u32,
    driver_status: u32,
    transport_status: u32,
    device_status: u32,
    retry_delay: u32,
    info: u32,
    duration: u32,
    response_len: u32,
    residual: [i32; 2],
    tag: u64,
    spare_out: u32,
    padding: u32,
}

/// The storage controller itself, for requests that are not reads and writes.
pub fn storage_controller() -> io::Result<File> {
    let mut found = Vec::new();
    for folder in ["/dev/bsg", "/dev"] {
        for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
            if entry.file_name().to_string_lossy().starts_with("ufs-bsg") {
                found.push(entry.path());
            }
        }
    }
    match found.as_slice() {
        [one] => std::fs::OpenOptions::new().read(true).write(true).open(one),
        _ => Err(io::Error::other(format!("{} storage controllers", found.len()))),
    }
}

/// Which boot unit the phone starts from (UFS bBootLunEn: 1 is slot a, 2 is
/// slot b), read, or written and read back.
#[cfg(not(feature = "pretend-unit"))]
pub fn boot_unit(write: Option<u32>) -> io::Result<u32> {
    attribute(&storage_controller()?, 0, write)
}

/// For the VM tests: QEMU's storage has no boot units to choose from.
#[cfg(feature = "pretend-unit")]
pub fn boot_unit(write: Option<u32>) -> io::Result<u32> {
    let path =
        ["/w/unit", "/run/vm/w/unit"].into_iter().find(|p| std::path::Path::new(p).exists()).ok_or(io::ErrorKind::NotFound)?;
    if let Some(unit) = write {
        std::fs::write(path, unit.to_string())?;
        File::open(path)?.sync_all()?;
    }
    std::fs::read_to_string(path)?.trim().parse().map_err(io::Error::other)
}

/// Read, or write and read back, one of the storage's attributes.
pub fn attribute(device: &File, which: u8, write: Option<u32>) -> io::Result<u32> {
    const QUERY: u32 = 0x16;
    let mut request = [0u8; 36];
    request[..4].copy_from_slice(&QUERY.to_ne_bytes());
    request[4] = QUERY as u8;
    // Function: standard read or write; then the opcode for an attribute.
    // Its index and selector are 0.
    request[9] = if write.is_some() { 0x81 } else { 0x01 };
    request[16] = if write.is_some() { 4 } else { 3 };
    request[17] = which;
    request[24..28].copy_from_slice(&write.unwrap_or(0).to_be_bytes());
    let mut reply = [0u8; 40];
    let mut header = BsgHeader {
        guard: 'Q' as i32,
        subprotocol: 2,
        request_len: request.len() as u32,
        request: request.as_ptr() as u64,
        max_response_len: reply.len() as u32,
        response: reply.as_mut_ptr() as u64,
        timeout: 5000,
        ..BsgHeader::default()
    };
    const SG_IO: u64 = 0x2285;
    ioctl_ref(device.as_raw_fd(), SG_IO, &mut header)?;
    let result = i32::from_ne_bytes([reply[0], reply[1], reply[2], reply[3]]);
    // The device's own verdict is byte 6 of the answer, after 8 bytes.
    if result != 0 || header.transport_status != 0 || header.device_status != 0 || reply[8 + 6] != 0 {
        return Err(io::Error::other(format!("the storage refused ({result}, {})", reply[8 + 6])));
    }
    if write.is_some() {
        return attribute(device, which, None);
    }
    Ok(u32::from_be_bytes([reply[28], reply[29], reply[30], reply[31]]))
}

/// What a frame buffer looks like: width, height, bits per pixel, bytes per
/// row, and the bit offsets of red, green and blue.
pub struct Frame {
    pub width: usize,
    pub height: usize,
    pub depth: usize,
    pub stride: usize,
    pub shift: [u32; 3],
}

pub fn frame(device: &File) -> io::Result<Frame> {
    let mut var = [0u32; 40];
    ioctl_ref(device.as_raw_fd(), FBIOGET_VSCREENINFO, &mut var)?;
    // struct fb_fix_screeninfo, 80 bytes on 64-bit: line_length is at 48.
    let mut fix = [0u64; 10];
    ioctl_ref(device.as_raw_fd(), FBIOGET_FSCREENINFO, &mut fix)?;
    let stride = fix[6] as u32;
    Ok(Frame {
        width: var[0] as usize,
        height: var[1] as usize,
        depth: var[6] as usize,
        stride: stride as usize,
        shift: [var[8], var[11], var[14]],
    })
}

pub fn light_up(device: &File) {
    let _ = ioctl_value(device.as_raw_fd(), FBIOBLANK, 0);
}

/// Keep the kernel's text console from drawing over the picture.
pub fn quiet_console(console: &File) {
    let _ = ioctl_value(console.as_raw_fd(), KDSETMODE, KD_GRAPHICS);
}

pub fn reap() {
    // SAFETY: a null status pointer is allowed; only collects dead children.
    while unsafe { libc::waitpid(-1, std::ptr::null_mut(), libc::WNOHANG) } > 0 {}
}

/// Standard input, output and error for the first process, which the kernel
/// starts without any when there is no console.
pub fn open_standard_files() {
    if let Ok(null) = std::fs::OpenOptions::new().read(true).write(true).open("/dev/null") {
        for fd in 0..3 {
            // SAFETY: plain descriptor calls; 0-2 are only filled when closed.
            unsafe {
                if libc::fcntl(fd, libc::F_GETFD) < 0 {
                    libc::dup2(null.as_raw_fd(), fd);
                }
            }
        }
        if null.as_raw_fd() < 3 {
            std::mem::forget(null);
        }
    }
}

pub fn kernel_messages() -> io::Result<File> {
    let path = c"/dev/kmsg";
    // SAFETY: a NUL-terminated path; the new descriptor is owned by the File.
    unsafe {
        let fd = check(libc::open(path.as_ptr(), libc::O_RDONLY | libc::O_NONBLOCK | libc::O_CLOEXEC))?;
        Ok(File::from_raw_fd(fd))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_structs_have_the_kernels_sizes() {
        assert_eq!(size_of::<LoopInfo>(), 232);
        assert_eq!(size_of::<LoopConfig>(), 304);
        assert_eq!(size_of::<BsgHeader>(), 160);
    }
}
