use super::*;
use crate::client::LAYERS;
use crate::keys::*;
use crate::wire::{encode, R};
use std::rc::Rc;

fn pair() -> (OwnedFd, Conn) {
    let (a, b) = UnixStream::pair().unwrap();
    a.set_nonblocking(true).unwrap();
    b.set_nonblocking(true).unwrap();
    (a.into(), Conn::new(b.into()))
}
fn text(s: &str) -> Vec<u8> {
    let mut v = s.as_bytes().to_vec();
    v.push(0);
    v
}
fn send(c: &mut Conn, id: u32, op: u16, a: &[R]) {
    let (b, f) = encode(id, op, a);
    c.push(b, f);
    c.flush()
}
/// An app with a window, a picture and something copied, connected to a compositor that has the usual parts.
fn app(sh: &mut Shared) -> (Client, Conn, Conn) {
    let (a, mut app) = pair();
    let (u, mut comp) = pair();
    let mut c = Client::new(7, a, 1, None, sh);
    c.connect(u);
    for (k, n) in ["wl_compositor", "wl_shm", "wl_seat", "xdg_wm_base", "wl_data_device_manager"].iter().enumerate() {
        send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
    }
    send(&mut comp, 3, 0, &[R::I(0)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(sh);
    assert!(c.ready);
    let n = |i: &str| PROMISED.iter().position(|p| p.0 == i).unwrap() as u32 + 1;
    send(&mut app, 1, 1, &[R::Id(2)]);
    for (id, i) in [(3, "wl_compositor"), (4, "wl_shm"), (5, "xdg_wm_base"), (6, "wl_data_device_manager")] {
        send(&mut app, 2, 0, &[R::I(n(i)), R::NewGen(text(i), if id == 4 { 1 } else { 3 }, id)])
    }
    let pool = unsafe { OwnedFd::from_raw_fd(libc::memfd_create(c"pool".as_ptr(), 0)) };
    send(&mut app, 3, 0, &[R::Id(7)]);
    send(&mut app, 5, 2, &[R::Id(8), R::Id(7)]);
    send(&mut app, 8, 1, &[R::Id(9)]);
    send(&mut app, 9, 2, &[R::S(Some(text("A letter")))]);
    send(&mut app, 4, 0, &[R::Id(10), R::F(Rc::new(pool)), R::I(64)]);
    send(&mut app, 10, 0, &[R::Id(11), R::I(0), R::I(4), R::I(4), R::I(16), R::I(0)]);
    send(&mut app, 7, 1, &[R::Id(11), R::I(0), R::I(0)]);
    send(&mut app, 7, 6, &[]);
    send(&mut app, 6, 0, &[R::Id(12)]);
    send(&mut app, 12, 0, &[R::S(Some(text("text/plain")))]);
    for _ in 0..4 {
        c.down.read();
        c.from_app(sh)
    }
    assert!(!c.dead);
    assert!(c.windows().contains("A letter"), "{}", c.windows());
    (c, app, comp)
}
/// Is an app told of layer surfaces by a desktop that has them, when this is who it is?
fn hears_of_layers(who: Option<who::Who>) -> bool {
    let mut sh = shared();
    let (a, mut app) = pair();
    let (u, mut comp) = pair();
    let mut c = Client::new(7, a, 1, who, &sh);
    c.connect(u);
    send(&mut app, 1, 1, &[R::Id(2)]);
    c.down.read();
    for (k, n) in ["wl_compositor", LAYERS].iter().enumerate() {
        send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
    }
    send(&mut comp, 3, 0, &[R::I(0)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    c.from_app(&mut sh);
    c.down.flush();
    app.read();
    let has = |n: &str| app.inb.windows(n.len()).any(|w| w == n.as_bytes());
    assert!(c.ready && has("wl_compositor"));
    has(LAYERS)
}
#[test]
fn an_app_nobody_knows_hears_nothing_of_layers() {
    let me = std::process::id() as i32;
    let id = who::id_of(&who::process(me).unwrap()).unwrap();
    assert!(hears_of_layers(Some(who::Who { pid: me, id, given: None })));
    assert!(!hears_of_layers(None));
    // the number is there, the process is another one
    assert!(!hears_of_layers(Some(who::Who { pid: me, id: id + 1, given: None })));
}
#[test]
fn a_flatpak_that_hangs_ends_with_all_its_windows() {
    assert!(ends(3, true) && ends(3, false)); // a window and a file dialog of Filer: two lines, one proxy
    assert!(!ends(0, true) && ends(0, false)); // one of several connections of an ordinary app
}
#[test]
fn windows_come_back_in_the_next_desktop() {
    let mut sh = shared();
    let (mut c, _app, _old) = app(&mut sh);
    sh.epoch += 1;
    c.detach(&sh);
    let (u, mut comp) = pair();
    c.connect(u);
    for (k, n) in ["wl_compositor", "wl_shm", "xdg_wm_base", "wl_seat"].iter().enumerate() {
        send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
    }
    send(&mut comp, 3, 0, &[R::I(0)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    c.up.as_mut().unwrap().flush();
    comp.read();
    assert!(c.ready);
    assert!(comp.inb.windows(8).any(|w| w == b"A letter"));
    assert_eq!(comp.infd.len(), 1);
}
#[test]
fn a_window_draws_itself_for_the_next_desktop_while_that_one_wakes_up() {
    let mut sh = shared();
    let (mut c, mut app, _old) = app(&mut sh);
    app.read();
    app.inb.clear();
    sh.epoch += 1;
    c.detach(&sh);
    sh.at = "/b".into();
    let w = c.live.values().find(|o| o.borrow().surf.is_some()).unwrap().clone();
    {
        let mut b = w.borrow_mut();
        let s = b.surf.as_mut().unwrap();
        s.size = (100, 80);
        s.homes.push(("/b".into(), (300, 200), vec![]))
    }
    c.foresee(&sh);
    c.down.flush();
    app.read();
    let n = app.inb.len();
    let (ser, _) = (
        u32::from_ne_bytes(app.inb[n - 4..].try_into().unwrap()),
        assert!(app.inb.windows(8).any(|x| x == [300u32.to_ne_bytes(), 200u32.to_ne_bytes()].concat())),
    );
    let (u, mut comp) = pair();
    c.connect(u);
    for (k, n) in ["wl_compositor", "wl_shm", "xdg_wm_base"].iter().enumerate() {
        send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
    }
    send(&mut comp, 3, 0, &[R::I(0)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    assert!(c.ready && c.unmapped == 1);
    send(&mut app, 8, 4, &[R::I(ser)]);
    send(&mut app, 7, 1, &[R::Id(11), R::I(0), R::I(0)]);
    send(&mut app, 7, 6, &[]);
    c.down.read();
    c.from_app(&mut sh);
    assert!(!c.dead && c.unmapped == 1);
    c.up.as_mut().unwrap().flush();
    comp.read();
    let sid = |o: &ORef| o.borrow().sid;
    let (sf, xdg, top) = {
        let b = w.borrow();
        let s = b.surf.as_ref().unwrap();
        (sid(&w), sid(&s.xdg.upgrade().unwrap()), sid(&s.top.upgrade().unwrap()))
    };
    let calls = |b: &[u8]| {
        let mut v = vec![];
        let mut i = 0;
        while i + 8 <= b.len() {
            let g = |k: usize| u32::from_ne_bytes(b[k..k + 4].try_into().unwrap());
            v.push((g(i), g(i + 4) as u16));
            i += (g(i + 4) >> 16) as usize
        }
        v
    };
    assert!(!calls(&comp.inb).contains(&(sf, 1)), "a picture before the desktop said yes");
    comp.inb.clear();
    send(&mut comp, top, 0, &[R::I(0), R::I(0), R::A(vec![])]);
    send(&mut comp, xdg, 0, &[R::I(5)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    c.up.as_mut().unwrap().flush();
    comp.read();
    assert_eq!(c.unmapped, 0);
    assert!(calls(&comp.inb).contains(&(sf, 1)));
    assert!(calls(&comp.inb).contains(&(xdg, 4)));
}

/// What a window says before the desktop said yes to it goes there with its first picture, not before, and nothing of it is lost.
#[test]
fn what_is_said_before_the_yes_goes_with_the_picture() {
    let mut sh = shared();
    let (mut c, mut app, _old) = app(&mut sh);
    sh.epoch += 1;
    c.detach(&sh);
    let (u, mut comp) = pair();
    c.connect(u);
    for (k, n) in ["wl_compositor", "wl_shm", "xdg_wm_base"].iter().enumerate() {
        send(&mut comp, 2, 0, &[R::I(k as u32 + 1), R::S(Some(text(n))), R::I(3)])
    }
    send(&mut comp, 3, 0, &[R::I(0)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    c.up.as_mut().unwrap().flush();
    comp.read();
    comp.inb.clear();
    let geo = |w: u32| [R::I(0), R::I(0), R::I(w), R::I(w)];
    send(&mut app, 8, 3, &geo(4)); // xdg_surface.set_window_geometry
    send(&mut app, 7, 4, &[R::Id(0)]); // wl_surface.set_opaque_region: about the surface itself
    send(&mut app, 7, 6, &[]);
    send(&mut app, 8, 3, &geo(5)); // not committed
    c.down.read();
    c.from_app(&mut sh);
    c.up.as_mut().unwrap().flush();
    comp.read();
    assert!(comp.inb.is_empty(), "said too early");
    let (xdg, top) = {
        let w = c.live.values().find(|o| o.borrow().surf.is_some()).unwrap().clone();
        let b = w.borrow();
        let s = b.surf.as_ref().unwrap();
        let sid = |o: Option<ORef>| o.unwrap().borrow().sid;
        (sid(s.xdg.upgrade()), sid(s.top.upgrade()))
    };
    send(&mut comp, top, 0, &[R::I(0), R::I(0), R::A(vec![])]);
    send(&mut comp, xdg, 0, &[R::I(5)]);
    c.up.as_mut().unwrap().read();
    c.from_comp(&mut sh);
    c.up.as_mut().unwrap().flush();
    comp.read();
    let at = |w: u32| {
        let m: Vec<u8> = [xdg, 24 << 16 | 3, 0, 0, w, w].iter().flat_map(|v| v.to_ne_bytes()).collect();
        comp.inb.windows(24).position(|x| x == m)
    };
    let commit = comp.inb.windows(8).rposition(|x| u32::from_ne_bytes(x[4..8].try_into().unwrap()) == 8 << 16 | 6).unwrap();
    assert!(at(4).unwrap() < commit && at(5).unwrap() > commit);
}
#[test]
fn a_clock_of_32_bits_goes_round() {
    assert!(later(5, u32::MAX - 5) && !later(u32::MAX - 5, 5) && !later(7, 7));
    let day = 86_400_000u32;
    assert!(later(24 * day, 0) && !later(25 * day, 0)); // so nothing may be compared that long: the border goes after ten seconds
    let mut l = std::collections::VecDeque::new();
    let t = now();
    note(&mut l, (t.wrapping_sub(11_000), 30, 1));
    note(&mut l, (t, 31, 1));
    forget(&mut l, t);
    assert_eq!(l, [(t, 31, 1)]); // what was typed is not kept
}
/// What an app gets of these keys of the stream, typed `t` milliseconds after the change began; the desktop before had everything up to then.
fn fed(f: &mut Feed, l: &[Ev]) -> Vec<(u32, u32, u32)> {
    let mut out = vec![];
    for x in l {
        f.stream((1000 + x.0, x.1, x.2), &mut (0, 0), &mut out);
    }
    let one = |g: &Give| match g {
        Give::Key((t, k, v)) => (t - 1000, *k, *v),
        Give::Mods(m, _) => (9999, *m, 9),
    };
    out.iter().map(one).collect()
}
fn feed() -> Feed {
    Feed {
        agreed: true,
        calm: Some(std::time::Instant::now() - std::time::Duration::from_secs(5)),
        repeat: (25, 600),
        ..Feed::new(1000, 0, &Default::default(), vec![], 1000)
    }
}
#[test]
fn a_letter_is_repeated_as_often_as_it_was_held_down_and_not_as_long_as_somebody_is_late() {
    let mut f = feed();
    let mut l = vec![(5, 30, 1)];
    l.extend((0..30).map(|n| (255 + n * 33, 30, 2)));
    l.push((1240, 30, 0));
    let n = fed(&mut f, &l).iter().filter(|k| k.2 == 1).count();
    assert_eq!(n, 1 + 1 + (1212 - 605) * 25 / 1000, "once, and from 600 ms on 25 times a second");
    assert!(fed(&mut f, &[(1300, 31, 1), (1310, 31, 0)]).ends_with(&[(1300, 31, 1), (1300, 31, 0)]));
}
#[test]
fn the_desktop_gets_no_half_written_letter_and_no_key_it_does_not_know_of() {
    let map = "xkb_keycodes \"x\" {\n<AC11> = 48;\n <AB01>=52;\n};\nxkb_symbols \"x\" {\nkey <AC11> {\t[ dead_acute, dead_diaeresis ] };\nkey <AB01> { [ z, Z ] };\n};";
    assert_eq!(waiting(map), [(40, 1)]);
    let mut f = Feed { waiting: waiting(map), ..feed() };
    fed(&mut f, &[(5, 40, 1), (6, 40, 0)]);
    let (acute, e) = ((1005, 40, 1), (1010, 18, 1));
    assert!(!f.proven([acute].iter()), "the accent alone");
    fed(&mut f, &[(10, 18, 1), (11, 18, 0)]);
    assert!(f.proven([acute].iter()) && f.proven([e].iter()) && !f.proven([(1500, 18, 1)].iter()));
    let r = fed(&mut f, &[(20, 42, 1), (30, 31, 1), (31, 31, 0)]);
    assert_eq!(r, [(20, 42, 1), (9999, 1, 9), (30, 31, 1), (30, 31, 0)]);
    assert!(!f.proven([e].iter()), "it would never say that shift comes up");
    f.held.push(42);
    assert!(f.proven([e].iter()))
}
#[test]
fn what_an_input_method_has_written_does_not_come_again_as_letters() {
    let told: VecDeque<Ev> = [(1000, 30, 0), (1040, TEXT, 1), (1050, TEXT, 1)].into();
    let (mark, texts) = last(&told);
    let mut f = Feed::new(mark.unwrap(), texts, &told, vec![], 1060);
    let r = fed(&mut f, &[(0, 30, 0), (10, 31, 1), (15, 31, 0), (20, 32, 1), (25, 32, 0), (55, 33, 1), (58, 33, 0)]);
    assert_eq!(r, [(55, 33, 1), (55, 33, 0)])
}
#[test]
fn the_right_x11_window_is_ended() {
    let w = |t: &str, c: &str| (t.to_string(), c.to_string());
    let l = [w("a", "xterm\0XTerm\0"), w("b", "xterm\0XTerm\0"), w("b", "steam\0Steam\0"), w("c", "gimp\0Gimp\0")];
    let pid = |k: usize| Some(k as i32 + 100);
    assert_eq!(x11::pick(&l, "b", "Steam", pid), Some(2));
    assert_eq!(x11::pick(&l, "a", "other", pid), Some(0));
    assert_eq!(x11::pick(&l, "b", "other", pid), None, "one of two, nobody knows which");
    assert_eq!(x11::pick(&l, "new title", "gimp", pid), Some(3));
    assert_eq!(x11::pick(&l, "new title", "xterm", pid), None);
    let l = [w("a", "xterm\0XTerm\0"), w("a", "xterm\0XTerm\0")];
    assert_eq!(x11::pick(&l, "a", "xterm", pid), None, "two terminals that are called the same");
    assert_eq!(x11::pick(&l, "a", "xterm", |_| None), None, "nobody knows whose they are");
    assert_eq!(x11::pick(&l, "a", "xterm", |_| Some(7)), Some(0), "two windows of one app")
}
#[test]
fn what_may_have_closed_a_prompt_keeps_all_of_it_from_the_app() {
    let new = || {
        let mut f = Feed::new(1000, 0, &VecDeque::new(), vec![], 1000);
        f.agree();
        assert!(f.take(), "a desktop that is waking up");
        f
    };
    let (mut l, mut o) = ((0, 0), vec![]);
    let mut f = new();
    assert!(f.stream((1010, 30, 1), &mut l, &mut o).is_some() && f.stream((1020, 30, 0), &mut l, &mut o).is_some());
    assert!(o.is_empty() && f.back().len() == 2);
    for k in [1, 15, 28, 96, 29, 97, 56, 125] {
        let mut f = new();
        f.stream((1010, 30, 1), &mut l, &mut o);
        assert!(f.stream((1020, k, 1), &mut l, &mut o).is_none(), "{k}");
    }
    let mut f = new();
    assert!(!f.hand(272), "a click while the desktop has the keyboard");
    let mut f = Feed::new(1000, 0, &VecDeque::new(), vec![], 1000);
    f.agree();
    assert!(f.hand(272) && !f.take(), "a menu opened with the mouse")
}
