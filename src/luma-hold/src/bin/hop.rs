//! hop SOCKET N: round trips of wl_display.sync, microseconds (median, 99 %, worst). The price of the extra process per message.
#[path = "../proto.rs"]
#[allow(dead_code)]
mod proto;
#[path = "../wire.rs"]
#[allow(dead_code)]
mod wire;
use std::os::fd::OwnedFd;
use wire::{encode, Conn, R};
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let n: usize = a[2].parse().unwrap();
    let mut c = Conn::new(OwnedFd::from(std::os::unix::net::UnixStream::connect(&a[1]).unwrap()));
    let mut v = vec![];
    for _ in 0..n + 50 {
        let t = std::time::Instant::now();
        let (b, f) = encode(1, 0, &[R::Id(2)]);
        c.push(b, f);
        c.flush();
        let mut got = 0;
        while got < 24 {
            let mut p = libc::pollfd { fd: c.raw(), events: libc::POLLIN, revents: 0 };
            unsafe { libc::poll(&mut p, 1, -1) };
            c.read();
            got += c.inb.len();
            c.inb.clear()
        }
        v.push(t.elapsed().as_nanos() as f64 / 1e3);
        std::thread::sleep(std::time::Duration::from_micros(500));
    }
    let mut v = v.split_off(50);
    v.sort_by(|a, b| a.partial_cmp(b).unwrap());
    println!("{} median {:.0} p99 {:.0} worst {:.0} us", a[1], v[n / 2], v[n * 99 / 100], v[n - 1]);
}
