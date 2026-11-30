//! /usr/libexec/luma-beam-engine: started by luma-nearbyd with fd 3 = a
//! peer-to-peer D-Bus connection and fd 4 = the cast's SOCK_SEQPACKET socket
//! (docs/beam/api.md §6).

use std::os::fd::{FromRawFd, OwnedFd};

fn fd(n: i32) -> anyhow::Result<OwnedFd> {
    // SAFETY: fcntl only queries the descriptor.
    if unsafe { libc::fcntl(n, libc::F_GETFD) } < 0 {
        anyhow::bail!("fd {n} is not open (luma-beam-engine is started by luma-nearbyd)");
    }
    // SAFETY: luma-nearbyd hands this process fds 3 and 4; nothing else owns them.
    let fd = unsafe { OwnedFd::from_raw_fd(n) };
    // SAFETY: setting FD_CLOEXEC on a descriptor we own.
    unsafe { libc::fcntl(n, libc::F_SETFD, libc::FD_CLOEXEC) };
    Ok(fd)
}

fn main() -> anyhow::Result<()> {
    env_logger::Builder::from_env(env_logger::Env::default().default_filter_or("warn")).init();
    let (dbus, transport) = (fd(3)?, fd(4)?);
    beam_media::init()?;
    let rt = tokio::runtime::Builder::new_multi_thread().enable_all().build()?;
    rt.block_on(luma_beam::engine::serve(dbus, transport))?;
    // Pipelines may hold threads; the cast is over.
    std::process::exit(0)
}
