// SPDX-License-Identifier: Apache-2.0
//! This device's addresses changed (rtnetlink RTM_NEWADDR/RTM_DELADDR): Wi-Fi joined or left, a cable went in, a
//! DHCP lease moved. Hop offers itself again so the account's other devices dial where it is now. Same as luma-glide's.
use std::io;
use std::os::fd::{AsRawFd, FromRawFd, OwnedFd};

use tokio::io::unix::AsyncFd;

pub struct AddrWatch(AsyncFd<OwnedFd>);

impl AddrWatch {
    pub fn new() -> io::Result<AddrWatch> {
        let fd = unsafe { libc::socket(libc::AF_NETLINK, libc::SOCK_RAW | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC, libc::NETLINK_ROUTE) };
        if fd < 0 { return Err(io::Error::last_os_error()); }
        let fd = unsafe { OwnedFd::from_raw_fd(fd) };
        let mut sa: libc::sockaddr_nl = unsafe { std::mem::zeroed() };
        sa.nl_family = libc::AF_NETLINK as libc::sa_family_t;
        sa.nl_groups = (libc::RTMGRP_IPV4_IFADDR | libc::RTMGRP_IPV6_IFADDR) as u32;
        let r = unsafe {
            libc::bind(fd.as_raw_fd(), &sa as *const libc::sockaddr_nl as *const libc::sockaddr, std::mem::size_of::<libc::sockaddr_nl>() as libc::socklen_t)
        };
        if r < 0 { return Err(io::Error::last_os_error()); }
        // SAFETY: an OwnedFd: valid, open and the same descriptor until the AsyncFd drops it.
        let fd = unsafe { AsyncFd::register_with_interest(fd, tokio::io::Interest::READABLE) };
        Ok(AddrWatch(fd.map_err(|e| io::Error::other(e.to_string()))?))
    }

    /// Wait until an address was added or removed (everything queued is read: one wake per burst).
    pub async fn changed(&self) -> io::Result<()> {
        let mut buf = [0u8; 8192];
        loop {
            let mut ready = self.0.readable().await?;
            let mut any = false;
            loop {
                let n = unsafe { libc::recv(self.0.get_ref().as_raw_fd(), buf.as_mut_ptr() as *mut libc::c_void, buf.len(), 0) };
                if n > 0 { any = true; continue; }
                let e = io::Error::last_os_error();
                match e.raw_os_error() {
                    Some(libc::EAGAIN) => break,
                    Some(libc::ENOBUFS) => { any = true; continue; }   // the queue overflowed: something changed
                    Some(libc::EINTR) => continue,
                    _ if n == 0 => break,
                    _ => return Err(e),
                }
            }
            ready.clear_ready();
            if any { return Ok(()); }
        }
    }
}
