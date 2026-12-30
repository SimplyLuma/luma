//! Somebody types without a pause while the desktops change, and everybody who hands a key over is late by up to half a second, at random:
//! the desktop before, the controller, the desktop after, the keeper and the app's process. Every letter arrives once, in order, as it was typed.
//! LUMA_LETTERS=RUNS cargo test --release letters: that many times twelve at once.
use super::*;
use std::sync::atomic::{AtomicBool, Ordering::SeqCst};

struct Dice(u64);
impl Dice {
    fn n(&mut self, n: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 >> 11) % n
    }
    /// Mostly quick, sometimes very late.
    fn late(&mut self) -> u64 {
        match self.n(6) {
            0 => self.n(500),
            1 => self.n(80),
            _ => self.n(4),
        }
    }
}
fn ms(n: u64) {
    std::thread::sleep(Duration::from_millis(n))
}
type Ev = (u32, u32, u32);
/// The kernel's list of keys.
type Kernel = Mutex<Vec<Ev>>;
/// A desktop that has the keyboard open from `open` to `shut`.
#[derive(Default)]
struct Eyes {
    open: AtomicBool,
    shut: AtomicBool,
}
fn reads(kernel: &Kernel, e: &Eyes, tell: Sender<Do>, end: &AtomicBool, mut z: Dice) {
    while !e.open.load(SeqCst) {
        if end.load(SeqCst) {
            return;
        }
        ms(1)
    }
    let mut at = kernel.lock().unwrap().len();
    let mut down: Vec<u32> = vec![];
    while !e.shut.load(SeqCst) && !end.load(SeqCst) {
        let Some((t, k, v)) = kernel.lock().unwrap().get(at).copied() else {
            ms(1);
            continue;
        };
        // so long after it was typed
        let late = z.late() as u32;
        while now().wrapping_sub(t) < late && !e.shut.load(SeqCst) {
            ms(1)
        }
        if e.shut.load(SeqCst) {
            return; // what it has not read is not there any more
        }
        at += 1;
        if v == 0 && !down.contains(&k) {
            continue;
        }
        down.retain(|x| *x != k);
        if v == 1 {
            down.push(k)
        }
        let _ = tell.send(Do::Key(t, k, v));
        if k == 42 {
            let _ = tell.send(Do::Mods(v));
        }
    }
}
fn types(kernel: &Kernel, on: &AtomicBool, mut z: Dice) {
    let mut last = 0;
    let mut put = |k: u32, v: u32| {
        last = now().max(last + z_step());
        kernel.lock().unwrap().push((last, k, v))
    };
    let mut before = None;
    while on.load(SeqCst) {
        let shift = z.n(6) == 0;
        if shift {
            put(42, 1);
            ms(z.n(20))
        }
        for _ in 0..1 + shift as u64 * z.n(3) {
            let k = [16, 17, 18, 19, 20, 21, 22, 23, 30, 31, 32, 33, 34, 35, 36, 44, 45, 46, 47, 48][z.n(20) as usize];
            if before == Some(k) {
                put(k, 0);
                before = None
            }
            put(k, 1);
            ms(z.n(60));
            if let Some(b) = before.replace(k) {
                put(b, 0) // two fingers at once
            }
            if z.n(2) == 0 {
                ms(z.n(40));
                put(k, 0);
                before = None
            }
            ms(z.n(90))
        }
        if shift {
            put(42, 0);
            ms(z.n(20))
        }
    }
    if let Some(b) = before {
        put(b, 0)
    }
}
/// Two keys in the same millisecond happen, but not often.
fn z_step() -> u32 {
    (now() % 5 != 0) as u32
}
fn one(seed: u64, changes: usize) -> Result<usize, String> {
    let mut z = Dice(seed.wrapping_mul(0x9e37_79b9_7f4a_7c15) | 1);
    let pr = protos();
    let h = Hold::new(&format!("late-{seed}"));
    let d: Vec<Desk> = (0..=changes).map(|n| h.desk(&format!("d{n}"))).collect();
    h.swap(&d[0], "");
    let (mut a, mut b) = (App::new(&h.app(), &pr), App::new(&h.app(), &pr));
    let w = window(&mut a, "letter", 64);
    if seed % 2 == 0 {
        // every desktop's input method makes the letters, and the releases come as keys
        a.writes = true;
        let m = a.bind("zwp_text_input_manager_v3", 1);
        a.make(m, "get_text_input", "zwp_text_input_v3", &[R::Id(w.seat)]);
    }
    window(&mut b, "other", 64);
    if !(d[0].shows("letter") && d[0].shows("other")) {
        return Err("no windows".into());
    }
    d[0].say(Do::Focus("letter".into()));
    if wait(8000, || (a.heard("wl_keyboard", "enter") > 0).then_some(())).is_none() {
        return Err("no keyboard".into());
    }
    let (kernel, on, end) = (Kernel::default(), AtomicBool::new(true), AtomicBool::new(false));
    let eyes: Vec<Eyes> = (0..=changes).map(|_| Eyes::default()).collect();
    let mut dice = || Dice(z.n(u64::MAX >> 12) | 1);
    let notes = Mutex::new(vec![]);
    std::thread::scope(|s| {
        for (e, d) in eyes.iter().zip(&d) {
            let (t, z, k, end) = (d.tell.clone(), dice(), &kernel, &end);
            s.spawn(move || reads(k, e, t, end, z));
        }
        eyes[0].open.store(true, SeqCst);
        ms(30);
        let (z1, mut z2, z3, h, kernel, on, end, eyes, d, notes) = (dice(), dice(), dice(), &h, &kernel, &on, &end, &eyes, &d, &notes);
        s.spawn(move || types(kernel, on, z1));
        let work = s.spawn(move || {
            let mut z3 = z3;
            for n in 1..=changes {
                ms(300 + z2.n(700));
                // the keyboards are opened before the click, longer than anybody is late
                let from = kernel.lock().unwrap().len();
                ms(600 + z2.late());
                let r = h.say("keys-begin");
                if r != "ok\n" {
                    notes.lock().unwrap().push(format!("keys-begin: {r}"))
                }
                let mut c = UnixStream::connect(h.dir.join("ctl")).unwrap();
                let mut z = Dice(z3.n(u64::MAX >> 12) | 1);
                let gone = s.spawn(move || {
                    let (mut at, t) = (from, Instant::now());
                    while !end.load(SeqCst) && t.elapsed().as_secs() < 60 {
                        let Some((t, k, v)) = kernel.lock().unwrap().get(at).copied() else {
                            ms(1);
                            let mut p = libc::pollfd { fd: c.as_raw_fd(), events: libc::POLLRDHUP, revents: 0 };
                            if unsafe { libc::poll(&mut p, 1, 0) } > 0 {
                                return true;
                            }
                            continue;
                        };
                        let late = z.late() as u32;
                        while now().wrapping_sub(t) < late {
                            ms(1)
                        }
                        at += 1;
                        if c.write_all(format!("key {t} {k} {v}\n").as_bytes()).is_err() {
                            return true;
                        }
                    }
                    false
                });
                ms(z2.late());
                eyes[n - 1].shut.store(true, SeqCst); // the screen changes hands
                let (e, t, a, b, bounce) = (&eyes[n], d[n].tell.clone(), z2.n(1500), z2.n(1500), z2.n(600));
                s.spawn(move || {
                    ms(a);
                    e.open.store(true, SeqCst)
                });
                let focus = s.spawn(move || {
                    ms(b);
                    for _ in 0..200 {
                        if d[n].see().shown.iter().any(|t| t == "letter") {
                            break;
                        }
                        ms(10)
                    }
                    let _ = t.send(Do::Focus("letter".into()));
                    if bounce < 300 {
                        // a desktop that is not sure yet: what is typed meanwhile it gives to nobody
                        ms(bounce);
                        let _ = t.send(Do::Blur);
                        ms(bounce / 2);
                        let _ = t.send(Do::Focus("letter".into()));
                    }
                });
                ms(z2.late());
                let r = h.swap(&d[n], "keys together");
                if !r.starts_with("swapped") {
                    notes.lock().unwrap().push(r)
                }
                let _ = focus.join();
                if !gone.join().unwrap() {
                    notes.lock().unwrap().push(format!("change {n}: the hold never took the keys from the desktop"))
                }
            }
            ms(400);
            on.store(false, SeqCst);
            ms(3500);
            end.store(true, SeqCst)
        });
        while !work.is_finished() {
            a.pump();
            b.pump();
            ms(1)
        }
    });
    a.pump();
    b.pump();
    let n = |a: &[R], k: usize| if let R::I(x) = a[k] { x } else { 0 };
    let (mut got, mut m, mut down) = (vec![], 0, vec![]);
    let mut texts = 0;
    for l in &a.log {
        match (l.1.as_str(), &l.2[..]) {
            ("commit_string", [R::S(Some(t))]) => {
                let t = String::from_utf8_lossy(&t[..t.len() - 1]).to_string();
                let v: Vec<u32> = t.split(' ').filter_map(|n| n.parse().ok()).collect();
                texts += 1;
                got.push((v[0], v[1], v[2]))
            }
            _ if l.0 != "wl_keyboard" => {}
            ("modifiers", [_, R::I(x), ..]) => m = *x,
            ("leave" | "enter", _) => down.clear(),
            ("key", [_, R::I(t), R::I(k), R::I(v)]) => {
                if *v == 1 && *k != 42 {
                    got.push((*t, *k, m))
                }
                if *v == 1 && down.contains(k) {
                    let near = |x: &&Ev| (x.0.wrapping_sub(*t) as i32).abs() < 900;
                    let app: Vec<Ev> = a.log.iter().filter(|l| l.1 == "key").map(|l| (n(&l.2, 1), n(&l.2, 2), n(&l.2, 3))).collect();
                    let app: Vec<&Ev> = app.iter().filter(near).collect();
                    let kernel = kernel.lock().unwrap();
                    let k: Vec<&Ev> = kernel.iter().filter(near).collect();
                    notes.lock().unwrap().push(format!("goes down twice {t} app {app:?} KERNEL {k:?}"))
                }
                down.retain(|x| x != k);
                if *v == 1 {
                    down.push(*k)
                }
            }
            _ => {}
        }
    }
    let (mut want, mut m) = (vec![], 0);
    for (t, k, v) in kernel.lock().unwrap().iter() {
        match (k, v) {
            (42, v) => m = *v,
            (k, 1) => want.push((*t, *k, m)),
            _ => {}
        }
    }
    let mut e = notes.into_inner().unwrap();
    if !down.is_empty() {
        e.push(format!("still down: {down:?}"))
    }
    if !b.keys().is_empty() {
        e.push(format!("in the other window: {:?}", b.keys()))
    }
    if got != want {
        let l = std::fs::read_to_string(h.dir.join("log")).unwrap_or_default();
        e.extend(l.lines().filter(|l| l.contains("answer") || l.contains("FAULT")).map(String::from));
        let lost: Vec<_> = want.iter().filter(|x| !got.contains(x)).collect();
        let more: Vec<_> = got.iter().filter(|x| !want.contains(x) || got.iter().filter(|y| y == x).count() > 1).collect();
        e.push(format!("{} typed, {} arrived, lost or changed {lost:?}, too many {more:?}", want.len(), got.len()))
    }
    if seed % 2 == 0 && texts == 0 {
        e.push(format!("the input method never wrote; {texts}"))
    }
    if e.is_empty() {
        return Ok(want.len());
    }
    if std::env::var_os("LUMA_KEEP").is_some() {
        let _ = std::fs::write(std::env::temp_dir().join(format!("letters-{seed}")), format!("{:?}\n{:?}", want, got));
    }
    Err(e.join("; "))
}
#[test]
fn letters() {
    let runs: u64 = std::env::var("LUMA_LETTERS").ok().and_then(|n| n.parse().ok()).unwrap_or(1);
    let first: u64 = std::env::var("LUMA_SEED").ok().and_then(|n| n.parse().ok()).unwrap_or(1);
    let (mut n, mut bad) = (0, vec![]);
    for r in 0..runs {
        let l: Vec<_> = (0..12).map(|k| first + r * 12 + k).map(|k| (k, std::thread::spawn(move || one(k, 3)))).collect();
        for (k, t) in l {
            match t.join() {
                Ok(Ok(x)) => n += x,
                Ok(Err(e)) => bad.push(format!("{k}: {}", e.chars().take(4000).collect::<String>())),
                Err(_) => bad.push(format!("{k}: a fault of the test")),
            }
        }
    }
    println!("{} changes, {n} letters, {} runs with a fault", runs * 36, bad.len());
    assert!(bad.is_empty(), "{}", bad[..bad.len().min(6)].join("\n"))
}
