//! Protocol traces: every message between one app and the hold, for the regression tests (wtrace plays them).
//! record: side u8 (0 app, 1 hold) | ms u32 | bytes u32 | fds u8 | size of each fd u64 | the message
use std::io::Write;
use std::os::fd::{AsRawFd, OwnedFd};
use std::rc::Rc;
use std::time::Instant;
pub struct Rec {
    f: std::io::BufWriter<std::fs::File>,
    t: Instant,
}
impl Rec {
    pub fn new(dir: &str, id: u64, comm: &str) -> Option<Rec> {
        let n = comm.replace(['/', ' '], "_");
        std::fs::File::create(format!("{dir}/{id:03}-{n}.wtrace")).ok().map(|f| Rec { f: std::io::BufWriter::new(f), t: Instant::now() })
    }
    pub fn put(&mut self, side: u8, b: &[u8], fds: &[Rc<OwnedFd>]) {
        let mut h = vec![side];
        h.extend((self.t.elapsed().as_millis() as u32).to_le_bytes());
        h.extend((b.len() as u32).to_le_bytes());
        h.push(fds.len() as u8);
        for f in fds {
            let mut s: libc::stat = unsafe { std::mem::zeroed() };
            unsafe { libc::fstat(f.as_raw_fd(), &mut s) };
            h.extend((s.st_size as u64).to_le_bytes())
        }
        let _ = self.f.write_all(&h);
        let _ = self.f.write_all(b);
        let _ = self.f.flush();
    }
}
