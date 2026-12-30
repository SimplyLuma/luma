// Nonsense, part of hold.rs: apps that say anything, well formed or not, while desktops come and go. One good app goes through all of it.
struct Dice(u64);
impl Dice {
    fn n(&mut self, of: u64) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0 % of.max(1)
    }
    fn pick<T: Copy>(&mut self, l: &[T]) -> Option<T> {
        if l.is_empty() {
            None
        } else {
            Some(l[self.n(l.len() as u64) as usize])
        }
    }
}
/// One request that a libwayland client could send, with objects of the right kind; now and then one it could not.
fn anything(a: &mut App, r: &mut Dice, evil: bool) {
    let l: Vec<u32> = a.ob.keys().copied().collect();
    let Some(o) = r.pick(&l) else { return };
    if o == 2 || r.n(12) == 0 {
        if let Some(g) = (!a.glob.is_empty()).then(|| a.glob[r.n(a.glob.len() as u64) as usize].clone()) {
            a.bind_to(g.0, &g.1, 1 + r.n(g.2 as u64) as u32);
        }
        return;
    }
    let i = a.ob[&o];
    if i.req.is_empty() || i.name == "wl_registry" {
        return;
    }
    let op = r.n(i.req.len() as u64) as usize;
    let m = &i.req[op];
    if m.destructor && r.n(4) != 0 || m.name == "get_registry" && r.n(20) != 0 {
        return;
    }
    let mut v = vec![];
    let mut new = None;
    for (k, (t, ifn, _)) in m.args.iter().enumerate() {
        v.push(match t {
            K::Int | K::Fixed | K::Uint => R::I(match r.n(8) {
                0 => r.n(1 << 32) as u32,
                1 => 0,
                2 => u32::MAX,
                _ => r.n(300) as u32,
            }),
            K::Serial => R::I(if r.n(4) == 0 { r.n(9999) as u32 } else { a.serial }),
            K::Str => match r.n(6) {
                0 => R::S(None),
                1 => s(&"long ".repeat(r.n(700) as usize)),
                _ => s(["text/plain", "text/plain;charset=utf-8", "a", "", "\u{1F600}"][r.n(5) as usize]),
            },
            K::Arr => R::A(vec![7; r.n(40) as usize]),
            K::Fd => R::F(Rc::new(mem("picture", 4096))),
            K::New => {
                let n = a.id();
                new = Some((n, ifn.unwrap()));
                R::Id(n)
            }
            K::Obj => {
                let of: Vec<u32> = a.ob.iter().filter(|x| ifn.map(|i| i == x.1.name).unwrap_or(true)).map(|x| *x.0).collect();
                let x = if evil && r.n(60) == 0 { r.pick(&l) } else { r.pick(&of) };
                match x {
                    Some(x) if m.must[k] || r.n(6) != 0 => R::Id(x),
                    _ if m.must[k] && !evil => return,
                    _ => R::Id(0),
                }
            }
        })
    }
    if let Some((n, i)) = new {
        a.ob.insert(n, a.pr.get(i));
    }
    let (mut b, mut f) = encode(o, op as u16, &v);
    if evil && r.n(150) == 0 {
        match r.n(5) {
            0 => {
                let k = r.n(b.len() as u64) as usize;
                b[k] ^= 1 << r.n(8)
            }
            1 => b.truncate(r.n(b.len() as u64) as usize),
            2 => f.clear(),
            3 => f.extend((0..20).map(|_| Rc::new(mem("picture", 1)))),
            _ => b = (0..64).map(|_| r.n(256) as u8).collect(),
        }
    }
    if m.destructor {
        a.ob.remove(&o);
    }
    if !b.is_empty() {
        a.c.push(b, f)
    }
}
#[test]
#[ignore]
fn fuzz() {
    let secs: u64 = std::env::var("LUMA_FUZZ").ok().and_then(|f| f.parse().ok()).unwrap_or(20);
    let seed: u64 = std::env::var("LUMA_SEED").ok().and_then(|f| f.parse().ok()).unwrap_or(now() as u64 | 1);
    let lanes: u64 = std::env::var("LUMA_LANES").ok().and_then(|f| f.parse().ok()).unwrap_or(3);
    println!("seed {seed}");
    let (mut h, pr) = (Hold::new("fuzz"), protos());
    let mut r = Dice(seed);
    let mut d = [h.desk("d1"), h.desk("d2")];
    h.swap(&d[0], "");
    let mut good = App::new(&h.app(), &pr);
    window(&mut good, "good", 64);
    assert!(d[0].shows("good"));
    let end = Instant::now() + Duration::from_secs(secs);
    let l: Vec<_> = (0..lanes)
        .map(|k| {
            let (at, mut r) = (h.app(), Dice(seed.wrapping_mul(k + 3) | 1));
            std::thread::spawn(move || {
                let pr = protos();
                let (mut sent, mut lives) = (0u64, 0u64);
                while Instant::now() < end {
                    let mut a = App::new(&at, &pr);
                    let evil = r.n(3) != 0;
                    if a.glob.is_empty() {
                        continue; // no desktop just now
                    }
                    window(&mut a, "fuzz", 64);
                    a.evil = evil;
                    lives += 1;
                    let n = 50 + r.n(8000);
                    for _ in 0..n {
                        if a.gone || Instant::now() > end {
                            break;
                        }
                        anything(&mut a, &mut r, evil);
                        sent += 1;
                        if r.n(12) == 0 {
                            a.pump()
                        }
                        if a.ob.len() > 3000 {
                            break;
                        }
                    }
                    if r.n(2) == 0 {
                        a.pump()
                    }
                }
                (sent, lives)
            })
        })
        .collect();
    let (mut at, mut swaps, mut faults, mut top, mut early) = (0, 0u64, 0u64, 0, 0);
    let mut wrong: HashMap<String, u64> = HashMap::new();
    while Instant::now() < end {
        std::thread::sleep(Duration::from_millis(r.n(300)));
        h.manage();
        for x in &d {
            for w in std::mem::take(&mut x.seen.lock().unwrap().wrong) {
                *wrong
                    .entry(
                        w.split(' ').map(|c| if c.len() < 6 && c.parse::<u32>().is_ok() { "#" } else { c }).collect::<Vec<_>>().join(" "),
                    )
                    .or_default() += 1
            }
        }
        let dice = r.n(10);
        let mut last = format!("{dice}");
        match dice {
            0..=3 => {
                // the desktop is replaced, sometimes the one before is dead already
                let to = 1 - at;
                if r.n(3) == 0 {
                    d[at].stop()
                }
                d[to].stop();
                d[to] = h.desk(["d1", "d2"][to]);
                let how = ["", "keys", "together keys", "together", "keys tiles largest together", "together staying=app:fuzz keys"]
                    [r.n(6) as usize];
                let s = h.swap(&d[to], how);
                last += how;
                assert!(s.starts_with("swapped"), "{s}");
                h.say(&format!("keys-end {}", now()));
                h.say("drop-old");
                if r.n(2) == 0 {
                    h.say(&format!("keys-over {}", now()));
                }
                at = to;
                swaps += 1
            }
            4 => {
                d[at].stop(); // crashed; the next comes at the same place
                d[at] = h.desk(["d1", "d2"][at]);
                h.swap(&d[at], "together");
            }
            5 => {
                h.manage();
                h.kill();
                h.again();
                faults += 1
            }
            6 => d[at].say(Do::Screens(r.n(4) as usize)),
            7 => {
                let mut k = UnixStream::connect(h.dir.join("ctl")).unwrap();
                key(&mut k, r.n(130) as u32)
            }
            8 => d[at].say(Do::Focus(["good", "fuzz"][r.n(2) as usize].into())),
            _ => {
                for q in ["focus", "status", "behind", "quiet"] {
                    let s = h.say(q);
                    assert!(s.ends_with("ok\n"), "{q}: {s}")
                }
            }
        }
        assert!(h.alive(), "the keeper ended");
        let t = good.trip();
        assert!(!good.gone, "the good app ended");
        assert!(t.is_some(), "the good app hears nothing for 3 s, after {last}: {}", h.say("status"));
        assert!(d[at].shows("good"), "the good app's window is not there after {swaps} changes");
        let m = h.memory();
        top = top.max(m);
        if early == 0 && swaps > 5 {
            early = m
        }
    }
    let n = l.into_iter().map(|l| l.join().unwrap()).fold((0, 0), |a, b| (a.0 + b.0, a.1 + b.1));
    std::thread::sleep(Duration::from_millis(500));
    h.manage();
    println!(
        "{} messages of {} apps, {swaps} changes, the keeper killed {faults} times; processes {}, memory {early} kB at first, {top} at most, {} now, pictures open {}",
        n.0, n.1, h.all().len(), h.memory(), h.pictures()
    );
    let mut w: Vec<_> = wrong.into_iter().collect();
    w.sort_by_key(|w| std::cmp::Reverse(w.1));
    println!("what the desktops found wrong: {:?}", &w[..w.len().min(12)]);
}
