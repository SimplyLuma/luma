//! One app connection: objects, their recorded state, and the replay into a new compositor.
use crate::proto::{Iface, Protos, K};
use crate::record::Rec;
use crate::wire::{decode, encode, fds_of, Conn, R};
use std::cell::RefCell;
use std::collections::{BTreeMap, HashMap, VecDeque};
use std::os::fd::OwnedFd;
use std::rc::{Rc, Weak};
use std::time::Instant;
#[path = "state.rs"]
pub mod state;

pub type ORef = Rc<RefCell<Obj>>;

/// A recorded argument: objects are held, not numbered, so a destroyed one stays replayable.
#[derive(Clone)]
pub enum A {
    V(R),
    O(Option<ORef>),
    N,
}
#[derive(Clone)]
pub struct Req {
    pub op: u16,
    pub args: Vec<A>,
}
pub enum Ctor {
    Display,
    Global(usize),
    Req(ORef, Req),
    Server,
}

#[derive(Default)]
pub struct Surf {
    pub role: &'static str,
    pub xdg: Weak<RefCell<Obj>>,
    pub top: Weak<RefCell<Obj>>,
    pub attach: Option<ORef>,
    pub pend_attach: Option<Option<ORef>>,
    pub pending: Vec<(ORef, Req)>,
    pub frames: Vec<ORef>,
    pub pend_frames: Vec<ORef>,
    pub commits: u32,
    pub mapped: bool,
    pub needs_map: bool,
    pub refused: bool, // a menu this desktop never showed: its pictures stay here until the app closes it
    pub outputs: Vec<ORef>,
    pub kb_focus: bool,
    pub ptr_focus: bool,
    pub size: (i32, i32),
    pub float_size: (i32, i32),
    pub focus_at: Option<Instant>,
    pub stack: Vec<Option<ORef>>, // subsurfaces from the bottom up; None is this surface itself. Empty: as created
    pub sorted: bool,
    pub wants: (i32, i32),
    pub asked: Option<u32>,
    pub agreed: u32,   // a size the desktop asked for and the app has not shown yet; the last one it agreed to
    pub said: Vec<u8>, // how the desktop last wanted it: maximized, tiled, in use
    pub homes: Vec<(String, (i32, i32), Vec<u8>)>, // the size it had in each desktop it was in, for the way back
    pub hint: Option<((i32, i32), u32)>, // told ahead of the desktop: the size, and under which number
    pub kept: Option<(Vec<R>, u32, Instant)>, // the desktop asked for something else, maybe only until all windows are there: what, its number, when
    pub no_min: bool, // the desktop has not heard its smallest size: what it was in a narrow tile says nothing about the size it is getting
}
pub struct Obj {
    pub cid: u32,
    pub sid: u32,
    pub iface: &'static Iface,
    pub ver: u32,
    pub upver: u32,
    pub seq: u64,
    pub ctor: Ctor,
    pub state: Vec<Req>,
    pub dead: bool,
    pub surf: Option<Box<Surf>>,
    pub link: Option<ORef>,                          // the wl_surface this object belongs to
    pub cur: u32,                                    // wl_buffer: surfaces showing it
    pub held: bool,                                  // wl_buffer: release held back
    pub mimes: Vec<Vec<u8>>,                         // data sources
    pub offer_of: Option<(u64, Weak<RefCell<Obj>>)>, // broker made offer: (client, source)
    pub tiled: bool,
    pub loose: u8, // wl_data_source: 1 while it is dragged; wl_data_device: 1 while something is dragged over the app; xdg_popup: 1 closes on a click elsewhere, 2 no desktop watches for that click any more
    pub acks: u32, // seat: capabilities given; wl_buffer: given to the compositor; text input: commits
    pub table: Vec<u8>,
    pub remap: Vec<u16>, // dmabuf feedback: the one format table the app knows, and where the present desktop's formats are in it
    pub base: u32,       // text input: commits made before this compositor
    pub points: Vec<(ORef, u64, Weak<RefCell<Obj>>)>, // wl_buffer: points in time that say it is free, and who set them
}

pub struct Global {
    pub iface: &'static str,
    pub ver: u32,
    pub index: u32,
}
#[derive(Clone, Default)]
pub struct Selection {
    pub owner: Option<(u64, Weak<RefCell<Obj>>)>,
    pub mimes: Vec<Vec<u8>>,
    pub gen: u64,
}

pub struct Shared {
    pub protos: Protos,
    pub globals: Vec<Global>,
    pub epoch: u32,
    pub sel: [Selection; 2],                                         // clipboard, primary
    pub sends: Vec<(u64, Weak<RefCell<Obj>>, Vec<u8>, Rc<OwnedFd>)>, // paste requests between apps
    pub cancels: Vec<(u64, Weak<RefCell<Obj>>)>,
    pub sel_dirty: bool,
    pub focus_dirty: Option<u64>,
    pub debug: bool,
    pub record: Option<String>,
    pub feed: Option<Feed>,
    pub keys: VecDeque<(u32, u32, u32)>, // keys the desktop delivered
    pub border: Option<u32>,             // no key from before this moment comes from a desktop any more
    pub locks: (u32, u32),               // caps and number lock, and the layout in use
    pub gpu: Option<std::fs::File>,
    pub tiles: bool,                     // the desktop before gave every window the size of a tile
    pub at: String,                      // the desktop in use, by its socket
    pub leaving: Option<(i32, Instant)>, // the gallery the change was asked in: it closes, so the next desktop never sees it
    pub staying: Option<u64>,            // the gallery that goes on in the desktop before until the next one is on the screen
}
/// While the desktops change, the keyboard belongs to the app that had it: the controller reads the keys, that app gets them, and what the
/// desktops say about the same keys counts for nobody. The border on both sides is a time of the kernel's clock, so no key is lost or doubled.
/// `down`: held down as far as the app knows; `held`: the same as far as the new desktop knows.
pub struct Feed {
    pub client: u64,
    pub mods: u32,
    pub down: Vec<u32>,
    pub held: Vec<u32>,
    pub end: Option<u32>,
    pub count: u32,
}
pub fn modifier(k: u32) -> u32 {
    match k {
        42 | 54 => 1,
        29 | 97 => 4,
        56 => 8,
        100 => 128,
        125 | 126 => 64,
        _ => 0,
    }
}
impl Feed {
    pub fn new(c: &mut Client) -> Feed {
        let down = std::mem::take(&mut c.pressed);
        Feed { client: c.id, mods: down.iter().fold(0, |m, k| m | modifier(*k)), down, held: vec![], end: None, count: 0 }
    }
}
/// The kernel's time of a key, seen by two readers, may be rounded differently.
pub fn same(l: &VecDeque<(u32, u32, u32)>, t: u32, k: u32, v: u32) -> bool {
    l.iter().any(|x| x.1 == k && x.2 == v && x.0.abs_diff(t) <= 3)
}
pub fn note(l: &mut VecDeque<(u32, u32, u32)>, x: (u32, u32, u32)) {
    l.push_back(x);
    if l.len() > 128 {
        l.pop_front();
    }
}

/// The kernel's clock in milliseconds.
fn now() -> u32 {
    unsafe {
        let mut t: libc::timespec = std::mem::zeroed();
        libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut t);
        (t.tv_sec * 1000 + t.tv_nsec / 1_000_000) as u32
    }
}
/// What a window is in a desktop, without what changes by the moment: maximized, full screen, tiled.
fn shape(states: &[u8]) -> Vec<u8> {
    states.chunks_exact(4).filter(|c| matches!(u32::from_ne_bytes((*c).try_into().unwrap()), 1 | 2 | 5..=8)).flatten().copied().collect()
}
/// Nobody is told where the keyboard is: the desktops change and the window in use keeps it.
fn passing(sh: &Shared) -> bool {
    sh.feed.as_ref().map(|f| f.end.is_none()).unwrap_or(false)
}

pub struct Client {
    pub id: u64,
    pub pid: i32,
    pub comm: String,
    pub down: Conn,
    pub up: Option<Conn>,
    pub old: Option<Conn>, // kept open until the new desktop is on screen
    pub ready: bool,       // the compositor's globals are known and the replay is sent
    pub objs: HashMap<u32, ORef>,
    pub bysid: HashMap<u32, ORef>,
    pub live: BTreeMap<u64, ORef>,
    seq: u64,
    free: Vec<u32>,
    next: u32,
    sfree: Vec<u32>,
    snext: u32,
    upglob: Vec<(u32, String, u32)>,
    reg_sid: u32,
    probe_sid: u32,
    ghosts: Vec<ORef>,
    serial: u32,
    smap: HashMap<u32, (u32, u32, bool)>,
    sord: VecDeque<u32>,
    last_up_serial: u32,
    seen_sel: [u64; 2],
    pub buttons: Vec<u32>, // held down on the mouse
    pub kb_client_focus: bool,
    pub pressed: Vec<u32>, // what each wl_keyboard told the app last, the window with the keyboard, is the keyboard's link
    pub said_mods: Option<[u32; 4]>, // what the new desktop said while the keys went past it
    pub key_seen: bool,
    pub focus_at: Option<Instant>, // when the app last had the keyboard: the order windows come back in
    pub t_swap: Option<Instant>,
    pub unmapped: u32,
    pub t_mapped: Option<Instant>,
    pub dead: bool,
    pub asked_at: Option<Instant>,
    pub menus_at: Option<Instant>,
    pub keeps: bool,
    pub dismiss_at: Option<Instant>,
    rec: Option<Rec>,
    pub fence: Option<OwnedFd>,
    fenced: bool,           // the desktop knows no points in time: the hold waits for the app's picture, then hands it on
    owed: Vec<(ORef, u64)>, // points in time at which a desktop gives a picture back to the app
    fmts: Vec<(u32, u32, u32)>,
    fmt_sid: u32,
    fmt_ready: bool, // a desktop with an older dmabuf protocol: its formats, told the app the new way
}

pub fn comm(pid: i32) -> String {
    std::fs::read_to_string(format!("/proc/{pid}/comm")).unwrap_or_default().trim().into()
}

const TRANSIENT: &[(&str, &[&str])] = &[
    ("xdg_toplevel", &["move", "resize", "show_window_menu", "set_minimized"]),
    ("xdg_surface", &["ack_configure"]),
    ("xdg_popup", &["grab"]),
    ("xdg_wm_base", &["pong"]),
    ("wl_surface", &["damage", "damage_buffer", "commit", "attach", "offset"]),
    ("wl_pointer", &["set_cursor"]),
    ("wp_cursor_shape_device_v1", &["set_shape"]),
    ("wl_data_offer", &["accept", "receive", "finish", "set_actions"]),
    ("zwp_primary_selection_offer_v1", &["receive"]),
    ("wl_data_device", &["start_drag", "set_selection"]),
    ("zwp_primary_selection_device_v1", &["set_selection"]),
    ("xdg_activation_v1", &["activate"]),
    ("zwp_text_input_v3", &["enable", "disable", "commit"]),
    ("xdg_activation_token_v1", &["commit"]),
    ("wl_subsurface", &["place_above", "place_below"]),
    ("xdg_system_bell_v1", &["ring"]),
];
const APPEND: &[&str] =
    &["wl_region", "wl_data_source", "zwp_primary_selection_source_v1", "zwp_linux_buffer_params_v1", "xdg_toplevel_icon_v1"];

fn new_obj(cid: u32, iface: &'static Iface, ver: u32, seq: u64, ctor: Ctor) -> ORef {
    Rc::new(RefCell::new(Obj {
        cid,
        sid: 0,
        iface,
        ver,
        upver: 0,
        seq,
        ctor,
        state: vec![],
        dead: false,
        surf: if iface.name == "wl_surface" { Some(Default::default()) } else { None },
        link: None,
        cur: 0,
        held: false,
        mimes: vec![],
        offer_of: None,
        tiled: false,
        loose: 0,
        acks: 0,
        table: vec![],
        remap: vec![],
        base: 0,
        points: vec![],
    }))
}
fn i(v: u32) -> R {
    R::I(v)
}

impl Client {
    pub fn new(id: u64, fd: OwnedFd, pid: i32, sh: &Shared) -> Client {
        let d = new_obj(1, sh.protos.get("wl_display"), 1, 0, Ctor::Display);
        let mut c = Client {
            id,
            pid,
            comm: comm(pid),
            dismiss_at: None,
            fence: None,
            fenced: false,
            owed: vec![],
            fmts: vec![],
            fmt_sid: 0,
            fmt_ready: false,
            rec: sh.record.as_ref().and_then(|d| Rec::new(d, id, &comm(pid))),
            down: Conn::new(fd),
            up: None,
            old: None,
            ready: false,
            objs: HashMap::new(),
            bysid: HashMap::new(),
            live: BTreeMap::new(),
            seq: 1,
            free: vec![],
            next: 2,
            sfree: vec![],
            snext: 0xff000000,
            upglob: vec![],
            reg_sid: 0,
            probe_sid: 0,
            ghosts: vec![],
            serial: 1,
            smap: HashMap::new(),
            sord: VecDeque::new(),
            last_up_serial: 0,
            seen_sel: [0; 2],
            buttons: vec![],
            kb_client_focus: false,
            pressed: vec![],
            key_seen: false,
            said_mods: None,
            focus_at: None,
            t_swap: None,
            unmapped: 0,
            t_mapped: None,
            dead: false,
            asked_at: None,
            menus_at: None,
            keeps: false,
        };
        c.objs.insert(1, d.clone());
        c.live.insert(0, d);
        c
    }
    fn down_ev(&mut self, o: &ORef, name: &str, a: &[R]) {
        let (cid, op) = {
            let b = o.borrow();
            if b.dead {
                return;
            }
            (b.cid, b.iface.eop(name))
        };
        let (b, f) = encode(cid, op, a);
        if let Some(r) = &mut self.rec {
            r.put(1, &b, &f)
        }
        self.down.push(b, f);
    }
    fn up_req(&mut self, o: &ORef, name: &str, a: &[R]) {
        let op = o.borrow().iface.rop(name);
        self.up_op(o, op, a)
    }
    fn up_op(&mut self, o: &ORef, op: u16, a: &[R]) {
        let b = o.borrow();
        if b.sid == 0 || b.iface.req[op as usize].since > b.upver {
            return;
        }
        let (x, f) = encode(b.sid, op, a);
        if let Some(u) = &mut self.up {
            u.push(x, f)
        }
    }
    fn alloc(&mut self) -> u32 {
        self.free.pop().unwrap_or_else(|| {
            self.next += 1;
            self.next - 1
        })
    }
    fn alloc_down(&mut self) -> u32 {
        self.sfree.pop().unwrap_or_else(|| {
            self.snext += 1;
            self.snext - 1
        })
    }
    pub fn serial_down(&mut self, epoch: u32, up: u32) -> u32 {
        self.serial += 1;
        self.last_up_serial = up;
        self.smap.insert(self.serial, (epoch, up, false));
        self.sord.push_back(self.serial);
        if self.sord.len() > 8192 {
            let x = self.sord.pop_front().unwrap();
            self.smap.remove(&x);
        }
        self.serial
    }

    // ---- connection to a compositor ----
    pub fn connect(&mut self, fd: OwnedFd) {
        self.up = Some(Conn::new(fd));
        self.ready = false;
        self.free.clear();
        self.next = 2;
        self.bysid.clear();
        self.upglob.clear();
        self.ghosts.clear();
        self.fmts.clear();
        self.fmt_sid = 0;
        self.fmt_ready = false;
        let d = self.objs[&1].clone();
        d.borrow_mut().sid = 1;
        d.borrow_mut().upver = 1;
        self.bysid.insert(1, d.clone());
        self.reg_sid = self.alloc();
        self.probe_sid = self.alloc();
        let (r, p) = (self.reg_sid, self.probe_sid);
        self.up_req(&d, "get_registry", &[R::Id(r)]);
        self.up_req(&d, "sync", &[R::Id(p)]);
    }
    /// The compositor is about to go: tell the app what it needs to know, forget the compositor's ids.
    pub fn detach(&mut self, sh: &Shared) {
        self.said_mods = None;
        self.old = self.up.take();
        self.ready = false;
        self.t_swap = Some(Instant::now());
        self.key_seen = false;
        self.t_mapped = None;
        self.unmapped = 0;
        let objs: Vec<ORef> = self.live.values().cloned().collect();
        let mut kb = vec![];
        let mut pt = vec![];
        for o in &objs {
            let b = o.borrow();
            if let Some(s) = &b.surf {
                if s.kb_focus {
                    kb.push(o.clone())
                }
                if s.ptr_focus {
                    pt.push(o.clone())
                }
            }
        }
        self.serial += 1;
        let ser = self.serial;
        let held = std::mem::take(&mut self.buttons);
        let now = now();
        let keep = sh.feed.as_ref().map(|f| f.client == self.id).unwrap_or(false); // the window in use keeps the keyboard through a change
        for o in &objs {
            let (name, ver) = {
                let b = o.borrow();
                (b.iface.name, b.ver)
            };
            match name {
                "wl_keyboard" => {
                    if !keep {
                        self.told(o, None, ser);
                    }
                }
                // a button held down comes up before the pointer leaves, as when the screen is given to another session; something being dragged is let go
                "wl_data_source" => {
                    let d = std::mem::take(&mut o.borrow_mut().loose);
                    if d == 1 {
                        self.down_ev(o, "cancelled", &[])
                    }
                }
                "wl_data_device" => {
                    let d = std::mem::take(&mut o.borrow_mut().loose);
                    if d == 1 {
                        self.down_ev(o, "leave", &[])
                    }
                }
                "wl_pointer" => {
                    for s in &pt {
                        for b in &held {
                            self.down_ev(o, "button", &[i(ser), i(now), i(*b), i(0)])
                        }
                        if !held.is_empty() && ver >= 5 {
                            self.down_ev(o, "frame", &[])
                        }
                        let c = s.borrow().cid;
                        self.down_ev(o, "leave", &[i(ser), R::Id(c)]);
                        if ver >= 5 {
                            self.down_ev(o, "frame", &[])
                        }
                    }
                }
                "wl_touch" => self.down_ev(o, "cancel", &[]),
                "xdg_popup" => {
                    let mut b = o.borrow_mut();
                    if b.loose == 1 {
                        b.loose = 2
                    }
                }
                "zwp_text_input_v3" => {
                    {
                        let mut b = o.borrow_mut();
                        b.base = b.acks
                    }
                    for s in &kb {
                        let c = s.borrow().cid;
                        self.down_ev(o, "leave", &[R::Id(c)])
                    }
                }
                "wp_presentation_feedback" => {
                    self.down_ev(o, "discarded", &[]);
                    self.finish(o)
                }
                "wl_buffer" => {
                    // the old compositor will never release these; those on screen stay held
                    let (cur, busy) = {
                        let b = o.borrow();
                        (b.cur, b.acks)
                    };
                    if cur == 0 && busy > 0 {
                        self.down_ev(o, "release", &[]);
                        o.borrow_mut().acks = 0
                    }
                }
                "wl_surface" => {
                    let outs = {
                        let mut b = o.borrow_mut();
                        let s = b.surf.as_mut().unwrap();
                        if let Some(t) = s.top.upgrade() {
                            if !t.borrow().tiled && (!sh.tiles || s.float_size.0 == 0) {
                                s.float_size = s.size
                            }
                        }
                        if s.mapped
                            && s.role == "xdg_toplevel"
                            && s.size.0 > 0
                            && !(sh.leaving.is_some() && s.homes.iter().any(|h| h.0 == sh.at))
                        {
                            s.homes.retain(|h| h.0 != sh.at);
                            s.homes.push((sh.at.clone(), if s.wants.0 > 0 && s.wants.1 > 0 { s.wants } else { s.size }, shape(&s.said)))
                        }
                        s.hint = None;
                        s.kept = None;
                        s.wants = (0, 0);
                        s.asked = None;
                        s.no_min = false;
                        s.kb_focus = false;
                        s.ptr_focus = false;
                        s.refused = false;
                        std::mem::take(&mut s.outputs)
                    };
                    for x in outs {
                        let c = x.borrow().cid;
                        self.down_ev(o, "leave", &[R::Id(c)])
                    }
                }
                _ => {}
            }
        }
        self.kb_client_focus = false;
        self.settle(sh);
        for o in &objs {
            let mut b = o.borrow_mut();
            b.sid = 0;
            if b.iface.name == "wl_seat" {
                b.base = 0
            }
            if b.cur > 0 {
                b.held = true
            }
        }
        // objects the app destroyed whose number the compositor had not given back yet
        let z: Vec<u32> = self.objs.iter().filter(|(_, o)| o.borrow().dead).map(|(c, _)| *c).collect();
        for c in z {
            self.objs.remove(&c);
            self.free_cid(c)
        }
    }
    /// The next desktop needs a moment until it speaks to the windows, and they need one to draw themselves in another size. Both at once: what it will ask for is
    /// known from the last time, or from before the tiles. When it asks for something else after all, that counts.
    pub fn foresee(&mut self, sh: &Shared) {
        let l: Vec<ORef> = self
            .live
            .values()
            .filter(|o| o.borrow().surf.as_ref().map(|s| s.role == "xdg_toplevel" && s.mapped && s.size.0 > 0).unwrap_or(false))
            .cloned()
            .collect();
        for o in l {
            let deco = self.live.values().any(|d| {
                let d = d.borrow();
                d.iface.name == "zxdg_toplevel_decoration_v1" && d.link.as_ref().map(|x| Rc::ptr_eq(x, &o)).unwrap_or(false)
            });
            let (top, xdg, size, how) = {
                let b = o.borrow();
                let s = b.surf.as_ref().unwrap();
                let (Some(t), Some(x)) = (s.top.upgrade(), s.xdg.upgrade()) else { continue };
                let (z, how) = match s.homes.iter().find(|h| h.0 == sh.at) {
                    Some(h) => (h.1, h.2.clone()),
                    None if sh.tiles && s.float_size.0 > 0 && !deco => (s.float_size, vec![]),
                    None => continue,
                };
                if z == s.size && how == shape(&s.said) {
                    continue;
                }
                (t, x, z, [how, s.said.chunks_exact(4).filter(|c| c[..] == 4u32.to_ne_bytes()).flatten().copied().collect()].concat())
            };
            self.serial += 1;
            let n = self.serial;
            self.smap.insert(n, (0, 0, false));
            self.sord.push_back(n);
            self.down_ev(&top, "configure", &[i(size.0 as u32), i(size.1 as u32), R::A(how)]);
            self.down_ev(&xdg, "configure", &[i(n)]);
            // it may wait for the picture before to be seen
            let f = {
                let mut b = o.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.hint = Some((size, n));
                s.asked = Some(n);
                std::mem::take(&mut s.frames)
            };
            for f in f {
                self.down_ev(&f, "done", &[i(now())]);
                self.finish(&f)
            }
        }
    }
    /// What a desktop asked for and did not take back within a moment is what it wants.
    pub fn pass_on(&mut self) {
        if !self.keeps {
            return;
        }
        self.keeps = false;
        let mut l = vec![];
        for o in self.live.values() {
            if let Some(s) = o.borrow_mut().surf.as_mut() {
                match &s.kept {
                    Some(k) if k.2.elapsed().as_millis() >= 120 => {
                        let k = s.kept.take().unwrap();
                        s.hint = None;
                        if let (Some(t), Some(x)) = (s.top.upgrade(), s.xdg.upgrade()) {
                            l.push((t, x, k))
                        }
                    }
                    Some(_) => self.keeps = true,
                    None => {}
                }
            }
        }
        for (t, x, (a, n, _)) in l {
            self.down_ev(&t, "configure", &a);
            if n > 0 {
                self.down_ev(&x, "configure", &[i(n)])
            }
        }
    }
    /// A desktop that is gone gives no picture back any more, and an app would wait for that forever. The hold does it, except for the picture
    /// that stays: that one goes to the next desktop together with its points.
    fn settle(&mut self, sh: &Shared) {
        let keep: Vec<(ORef, u64)> = self
            .live
            .values()
            .filter(|o| {
                let o = o.borrow();
                o.iface.name == "wp_linux_drm_syncobj_surface_v1"
                    && o.link.as_ref().map(|l| l.borrow().surf.as_ref().unwrap().attach.is_some()).unwrap_or(false)
            })
            .flat_map(|o| {
                let st = o.borrow().state.clone();
                st.iter().filter_map(|r| release_point(o, r)).collect::<Vec<_>>()
            })
            .collect();
        let mut top: Vec<(ORef, u64)> = vec![];
        for (t, p) in self.owed.drain(..) {
            if keep.iter().any(|k| Rc::ptr_eq(&k.0, &t) && k.1 == p) {
                continue;
            }
            match top.iter_mut().find(|x| Rc::ptr_eq(&x.0, &t)) {
                Some(x) => x.1 = x.1.max(p),
                None => top.push((t, p)),
            }
        }
        for (t, p) in top {
            if let Some(f) = file_of(&t) {
                crate::sync::signal(sh.gpu.as_ref(), &f, p, &self.comm)
            }
        }
        self.owed = keep;
    }
    fn free_cid(&mut self, c: u32) {
        if c >= 0xff000000 {
            self.sfree.push(c)
        } else {
            let d = self.objs[&1].clone();
            self.down_ev(&d, "delete_id", &[i(c)])
        }
    }
    /// Server side end of an object (a callback fired, a feedback was given).
    fn finish(&mut self, o: &ORef) {
        let (cid, seq, sid) = {
            let mut b = o.borrow_mut();
            b.dead = true;
            (b.cid, b.seq, std::mem::take(&mut b.sid))
        };
        self.live.remove(&seq);
        if sid == 0 && self.objs.remove(&cid).is_some() {
            self.free_cid(cid)
        }
    }

    fn make(&mut self, sh: &Shared, o: &ORef) -> bool {
        // create `o` in the new compositor, with everything its creation needs
        if o.borrow().sid != 0 {
            return true;
        }
        let (name, ver) = {
            let b = o.borrow();
            (b.iface.name, b.ver)
        };
        enum W {
            G(usize),
            Q(ORef, Req),
            No,
        }
        let w = match &o.borrow().ctor {
            Ctor::Global(g) => W::G(*g),
            Ctor::Req(p, r) => W::Q(p.clone(), r.clone()),
            _ => W::No,
        };
        match w {
            W::No => return false,
            W::G(g) => {
                let g = &sh.globals[g];
                let Some((gn, _, gv)) = self.upglob.iter().filter(|x| x.1 == g.iface).nth(g.index as usize).cloned() else { return false };
                let v = ver.min(gv);
                let id = self.alloc();
                {
                    let mut b = o.borrow_mut();
                    b.sid = id;
                    b.upver = v
                }
                self.bysid.insert(id, o.clone());
                let mut s = g.iface.as_bytes().to_vec();
                s.push(0);
                let (b, f) = encode(self.reg_sid, 0, &[i(gn), R::NewGen(s, v, id)]);
                self.up.as_mut().unwrap().push(b, f);
                if name == "zwp_linux_dmabuf_v1" && v < 4 && self.fmt_sid == 0 {
                    let p = self.alloc();
                    self.fmt_sid = p;
                    let d = self.objs[&1].clone();
                    self.up_req(&d, "sync", &[R::Id(p)])
                }
            }
            W::Q(p, r) => {
                if !self.make(sh, &p) {
                    return false;
                }
                // a device the seat does not have (yet): Mutter 50 crashes on get_keyboard without a keyboard
                let need = match name {
                    "wl_pointer" => 1,
                    "wl_keyboard" => 2,
                    "wl_touch" => 4,
                    _ => 0,
                };
                if need != 0 && (o.borrow().dead || p.borrow().base & need == 0) {
                    return false;
                }
                let m = &p.borrow().iface.req[r.op as usize];
                if m.since > p.borrow().upver {
                    return false;
                }
                let Some(args) = self.args_up(sh, &r) else { return false };
                let id = self.alloc();
                {
                    let mut b = o.borrow_mut();
                    b.sid = id;
                    b.upver = p.borrow().upver
                }
                self.bysid.insert(id, o.clone());
                let a: Vec<R> = args.into_iter().map(|x| x.unwrap_or(R::Id(id))).collect();
                self.up_op(&p, r.op, &a);
            }
        }
        if o.borrow().dead {
            self.ghosts.push(o.clone())
        }
        // accumulated state first for things whose creation is followed by content (regions, params, sources)
        if name == "xdg_surface" {
            return true;
        } // its state is valid only once it has a role
        if !matches!(name, "wl_surface" | "wp_linux_drm_syncobj_surface_v1") {
            self.send_state(sh, o)
        } // points in time belong to a picture: see put
        if name == "xdg_toplevel" || name == "xdg_popup" {
            let p = match &o.borrow().ctor {
                Ctor::Req(p, _) => Some(p.clone()),
                _ => None,
            };
            if let Some(p) = p {
                self.send_state(sh, &p)
            }
        }
        true
    }
    fn args_up(&mut self, sh: &Shared, r: &Req) -> Option<Vec<Option<R>>> {
        let mut v = vec![];
        for a in &r.args {
            v.push(match a {
                A::V(x) => Some(x.clone()),
                A::N => None,
                A::O(None) => Some(R::Id(0)),
                A::O(Some(o)) => {
                    if !self.make(sh, o) {
                        return None;
                    }
                    Some(R::Id(o.borrow().sid))
                }
            })
        }
        Some(v)
    }
    fn send_state(&mut self, sh: &Shared, o: &ORef) {
        let st = o.borrow().state.clone();
        let ifc = o.borrow().iface;
        let l = if ifc.name == "xdg_toplevel" { o.borrow().link.clone() } else { None };
        for r in st {
            if let Some(l) = &l {
                if ifc.req[r.op as usize].name == "set_min_size" {
                    let mut b = l.borrow_mut();
                    let s = b.surf.as_mut().unwrap();
                    if s.hint.is_some() && s.asked.is_some() {
                        s.no_min = true;
                        continue;
                    }
                }
            }
            if ifc.name == "zwp_linux_buffer_params_v1" && ifc.req[r.op as usize].name == "create" {
                continue;
            }
            if let Some(a) = self.args_up(sh, &r) {
                let a: Vec<R> = a.into_iter().flatten().collect();
                self.up_op(o, r.op, &a)
            }
        }
    }
    fn params_buffer(&mut self, sh: &Shared, o: &ORef) {
        let _ = self.make(sh, o);
    }

    pub fn replay(&mut self, sh: &Shared) {
        let objs: Vec<ORef> = self.live.values().cloned().collect();
        for o in &objs {
            let (n, skip) = {
                let b = o.borrow();
                let n = b.iface.name;
                (
                    n,
                    matches!(b.ctor, Ctor::Server | Ctor::Display) && n != "wl_buffer"
                        || (n == "wl_callback" && b.link.is_some())
                        || n == "wp_presentation_feedback"
                        || n == "wl_registry",
                )
            };
            if skip {
                continue;
            }
            if n == "wl_buffer" {
                self.params_buffer(sh, o);
                continue;
            }
            if n == "xdg_popup" {
                let p = o.borrow().state.clone();
                let _ = p;
            }
            self.make(sh, o);
            self.stub(o);
        }
        for o in &objs {
            if o.borrow().surf.is_some() {
                self.send_state(sh, o)
            }
        }
        for o in &objs {
            // the order of subsurfaces, where the app changed it
            let st = {
                let b = o.borrow();
                match &b.surf {
                    Some(s) if s.sorted => s.stack.clone(),
                    _ => continue,
                }
            };
            let Some(me) = st.iter().position(|x| x.is_none()) else { continue };
            let surf = |x: &Option<ORef>| match x {
                Some(s) => s.borrow().link.as_ref().map(|l| l.borrow().sid).unwrap_or(0),
                None => o.borrow().sid,
            };
            for k in me + 1..st.len() {
                let r = surf(&st[k - 1]);
                self.up_req(st[k].as_ref().unwrap(), "place_above", &[R::Id(r)])
            }
            for k in (0..me).rev() {
                let r = surf(&st[k + 1]);
                self.up_req(st[k].as_ref().unwrap(), "place_below", &[R::Id(r)])
            }
        }
        // contents: subsurfaces and plain surfaces now, windows after their first configure
        let mut order: Vec<ORef> = objs.iter().rev().cloned().collect();
        order.sort_by_key(|o| o.borrow().surf.as_ref().and_then(|s| s.focus_at)); // stable: never focused first, last used last
        for o in &order {
            if o.borrow().surf.is_none() {
                continue;
            }
            let (role, commits, has) = {
                let b = o.borrow();
                let s = b.surf.as_ref().unwrap();
                (s.role, s.commits, s.attach.is_some())
            };
            if commits == 0 {
                continue;
            }
            {
                let mut b = o.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.mapped = false;
                s.needs_map = has && matches!(role, "xdg_toplevel" | "xdg_popup")
            }
            match role {
                "xdg_popup" | "xdg_toplevel" => {
                    if has {
                        self.unmapped += 1
                    }
                    if role == "xdg_toplevel" {
                        self.up_req(o, "commit", &[])
                    }
                }
                _ => self.put(sh, o),
            }
        }
        self.start_popups(sh);
        self.drop_ghosts();
        // requests the app had made but not committed
        for o in &objs {
            let p = {
                let mut b = o.borrow_mut();
                match b.surf.as_mut() {
                    Some(s) => std::mem::take(&mut s.pending),
                    None => continue,
                }
            };
            for (t, r) in &p {
                if let Some(a) = self.args_up(sh, r) {
                    let a: Vec<R> = a.into_iter().flatten().collect();
                    self.up_op(t, r.op, &a)
                }
            }
            let pf = o.borrow().surf.as_ref().unwrap().pend_frames.clone();
            for f in &pf {
                self.make(sh, f);
            }
            let pa = {
                let mut b = o.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.pending = p;
                s.pend_attach.clone()
            };
            if let Some(a) = pa {
                let id = a
                    .map(|x| {
                        self.make(sh, &x);
                        let i = x.borrow().sid;
                        i
                    })
                    .unwrap_or(0);
                self.up_req(o, "attach", &[R::Id(id), i(0), i(0)])
            }
        }
        self.drop_ghosts();
        self.ready = true;
        if self.unmapped == 0 {
            self.t_mapped = Some(Instant::now())
        }
    }
    fn drop_ghosts(&mut self) {
        let g = std::mem::take(&mut self.ghosts);
        for o in g {
            let op = {
                let b = o.borrow();
                b.iface.req.iter().position(|m| m.destructor)
            };
            if let Some(op) = op {
                self.up_op(&o, op as u16, &[])
            }
            o.borrow_mut().sid = 0; // its number returns with delete_id
        }
    }
    /// Only menus are missing: every window is there.
    pub fn only_menus(&self) -> bool {
        self.live.values().all(|o| o.borrow().surf.as_ref().map(|s| !s.needs_map || s.role == "xdg_popup").unwrap_or(true))
    }
    /// A menu the new desktop does not show (Hyprland): tell the app it closed.
    pub fn give_up_popups(&mut self) {
        let l: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "xdg_popup").cloned().collect();
        for p in l {
            let s = p.borrow().link.clone().unwrap();
            let w = std::mem::take(&mut s.borrow_mut().surf.as_mut().unwrap().needs_map);
            if w {
                s.borrow_mut().surf.as_mut().unwrap().refused = true;
                self.down_ev(&p, "popup_done", &[]);
                self.unmapped = self.unmapped.saturating_sub(1);
                if self.unmapped == 0 {
                    self.t_mapped = Some(Instant::now())
                }
            }
        }
    }
    fn start_popups(&mut self, _sh: &Shared) {
        // a popup may be shown only after the window it hangs on
        let objs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "xdg_popup").cloned().collect();
        for p in objs {
            let (sf, parent) = {
                let b = p.borrow();
                let par = match &b.ctor {
                    Ctor::Req(_, r) => r.args.iter().find_map(|a| {
                        if let A::O(Some(o)) = a {
                            if o.borrow().iface.name == "xdg_surface" {
                                Some(o.clone())
                            } else {
                                None
                            }
                        } else {
                            None
                        }
                    }),
                    _ => None,
                };
                (b.link.clone().unwrap(), par)
            };
            let ok = parent.map(|x| x.borrow().link.as_ref().unwrap().borrow().surf.as_ref().unwrap().mapped).unwrap_or(true);
            let mut go = false;
            {
                let mut b = sf.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                if ok && s.needs_map && !b.tiled {
                    go = true
                }
                if go {
                    b.tiled = true
                }
            }
            if go {
                self.up_req(&sf, "commit", &[])
            }
        }
    }
    /// Show the surface's last committed picture.
    fn put(&mut self, sh: &Shared, o: &ORef) {
        let (b, fr) = {
            let b = o.borrow();
            let s = b.surf.as_ref().unwrap();
            (s.attach.clone(), s.frames.clone())
        };
        if let Some(b) = &b {
            if self.make(sh, b) {
                let id = b.borrow().sid;
                b.borrow_mut().acks = 1;
                let t = self
                    .live
                    .values()
                    .find(|x| {
                        let x = x.borrow();
                        x.iface.name == "wp_linux_drm_syncobj_surface_v1"
                            && x.sid != 0
                            && x.link.as_ref().map(|l| Rc::ptr_eq(l, o)).unwrap_or(false)
                    })
                    .cloned();
                if let Some(t) = t {
                    self.send_state(sh, &t)
                }
                self.up_req(o, "attach", &[R::Id(id), i(0), i(0)]);
                if o.borrow().upver >= 4 {
                    self.up_req(o, "damage_buffer", &[i(0), i(0), i(0x3fffffff), i(0x3fffffff)])
                } else {
                    self.up_req(o, "damage", &[i(0), i(0), i(0x3fffffff), i(0x3fffffff)])
                }
            }
        }
        for f in fr {
            self.make(sh, &f);
        }
        self.up_req(o, "commit", &[]);
        let mut x = o.borrow_mut();
        let s = x.surf.as_mut().unwrap();
        s.mapped = b.is_some();
        s.needs_map = false;
        x.tiled = false;
    }
    /// Answers for things this compositor does not have.
    fn stub(&mut self, o: &ORef) {
        let (n, sid, dead) = {
            let b = o.borrow();
            (b.iface.name, b.sid, b.dead)
        };
        if sid != 0 || dead {
            return;
        }
        match n {
            "xdg_toplevel_icon_manager_v1" => self.down_ev(o, "done", &[]),
            "zwp_linux_dmabuf_feedback_v1" => {
                if self.fmt_ready || !self.upglob.iter().any(|g| g.1 == "zwp_linux_dmabuf_v1") {
                    self.formats(o)
                }
            }
            "zxdg_toplevel_decoration_v1" => self.down_ev(o, "configure", &[i(1)]),
            "wp_presentation_feedback" => {
                self.down_ev(o, "discarded", &[]);
                self.finish(o)
            }
            _ => {}
        }
    }

    /// An app gets its format table once. GTK up to 4.22 unmaps the wrong memory when a second one comes and crashes now and then
    /// (gdkdmabuf-wayland.c, linux_dmabuf_format_table); desktops on one GPU have the same formats anyway, so theirs are found in the first.
    fn table(&mut self, o: &ORef, t: Vec<u8>) {
        use std::io::Write;
        use std::os::fd::FromRawFd;
        let key = |c: &[u8]| (u32::from_ne_bytes(c[0..4].try_into().unwrap()), u64::from_ne_bytes(c[8..16].try_into().unwrap()));
        let known: HashMap<_, u16> = o.borrow().table.chunks_exact(16).enumerate().map(|(k, c)| (key(c), k as u16)).collect();
        let map: Vec<u16> = t.chunks_exact(16).map(|c| known.get(&key(c)).copied().unwrap_or(u16::MAX)).collect();
        if !known.is_empty() && (map.is_empty() || map.iter().any(|k| *k != u16::MAX)) {
            o.borrow_mut().remap = map;
            return;
        }
        let fd = unsafe { libc::memfd_create(c"formats".as_ptr(), libc::MFD_CLOEXEC) };
        if fd < 0 {
            return;
        }
        let mut m = std::fs::File::from(unsafe { OwnedFd::from_raw_fd(fd) });
        if m.write_all(&t).is_err() {
            return;
        }
        self.down_ev(o, "format_table", &[R::F(Rc::new(OwnedFd::from(m))), i(t.len() as u32)]);
        let mut b = o.borrow_mut();
        b.remap = (0..(t.len() / 16) as u16).collect();
        b.table = t;
    }
    /// What the desktop can show, for an app that asked in the newer way than this desktop speaks.
    fn formats(&mut self, o: &ORef) {
        let mut t = vec![];
        for (f, h, l) in &self.fmts {
            t.extend(f.to_ne_bytes());
            t.extend([0; 4]);
            t.extend((((*h as u64) << 32) | *l as u64).to_ne_bytes())
        }
        let dev = 0u64.to_ne_bytes().to_vec();
        self.table(o, t);
        let ix: Vec<u8> = o.borrow().remap.iter().filter(|k| **k != u16::MAX).flat_map(|k| k.to_ne_bytes()).collect();
        self.down_ev(o, "main_device", &[R::A(dev.clone())]);
        self.down_ev(o, "tranche_target_device", &[R::A(dev)]);
        self.down_ev(o, "tranche_flags", &[i(0)]);
        self.down_ev(o, "tranche_formats", &[R::A(ix)]);
        self.down_ev(o, "tranche_done", &[]);
        self.down_ev(o, "done", &[]);
    }
    /// Windows that still have to draw themselves in the size the desktop asked for.
    pub fn late(&self) -> String {
        self.live
            .values()
            .filter_map(|o| {
                o.borrow()
                    .surf
                    .as_ref()
                    .filter(|s| s.asked.is_some() && s.mapped)
                    .map(|s| format!("{} has {:?} wants {:?} told {:?}\n", self.comm, s.size, s.wants, s.hint))
            })
            .collect()
    }
    pub fn behind(&self) -> usize {
        self.live.values().filter(|o| o.borrow().surf.as_ref().map(|s| s.asked.is_some() && s.mapped).unwrap_or(false)).count()
    }
    /// Its windows, for the tests: app, title, size, shown or not.
    pub fn windows(&self) -> String {
        let mut r = String::new();
        for o in self.live.values() {
            let b = o.borrow();
            if b.iface.name != "xdg_toplevel" {
                continue;
            }
            let txt = |n: &str| {
                b.state
                    .iter()
                    .find(|r| b.iface.req[r.op as usize].name == n)
                    .and_then(|r| match &r.args[..] {
                        [A::V(R::S(Some(s)))] => Some(String::from_utf8_lossy(&s[..s.len() - 1]).to_string()),
                        _ => None,
                    })
                    .filter(|s| !s.is_empty())
                    .unwrap_or("-".into())
            };
            if let Some(l) = &b.link {
                let l = l.borrow();
                let s = l.surf.as_ref().unwrap();
                r += &format!(
                    "win {} {} {}x{} {} n={} | {}\n",
                    self.id,
                    txt("set_app_id").replace(' ', "_"),
                    s.size.0,
                    s.size.1,
                    if s.mapped { "shown" } else { "not-shown" },
                    s.commits,
                    txt("set_title")
                )
            }
        }
        r
    }
    /// The window the desktop itself gives the keyboard to; during a change the app may not have heard of it.
    pub fn given(&self) -> Option<ORef> {
        self.live.values().find(|o| o.borrow().surf.as_ref().map(|s| s.kb_focus).unwrap_or(false)).cloned().filter(|_| self.kb_client_focus)
    }
    /// The window with the keyboard (k = 0) or under the pointer (k = 1): app and title. Closed by now, it is nobody's; for a menu it is the window it hangs on.
    pub fn in_use(&self, k: usize) -> Option<String> {
        let mut o = if k == 0 {
            self.typed_into()?
        } else {
            self.live.values().find(|o| o.borrow().surf.as_ref().map(|s| s.ptr_focus).unwrap_or(false)).cloned()?
        };
        for _ in 0..16 {
            let up = {
                let b = o.borrow();
                let s = b.surf.as_ref()?;
                if let Some(t) = s.top.upgrade() {
                    let t = t.borrow();
                    return Some(format!("{}\t{}", word(&t, "set_app_id"), word(&t, "set_title")));
                }
                let l = self
                    .live
                    .values()
                    .find(|x| {
                        let x = x.borrow();
                        matches!(x.iface.name, "xdg_popup" | "wl_subsurface") && x.link.as_ref().map(|l| Rc::ptr_eq(l, &o)).unwrap_or(false)
                    })
                    .cloned()?;
                if l.borrow().iface.name == "wl_subsurface" {
                    parent_of(&l)
                } else {
                    let l = l.borrow();
                    match &l.ctor {
                        Ctor::Req(_, r) => r.args.iter().find_map(|a| {
                            if let A::O(Some(x)) = a {
                                let x = x.borrow();
                                if x.iface.name == "xdg_surface" {
                                    return x.link.clone();
                                }
                                None
                            } else {
                                None
                            }
                        }),
                        _ => None,
                    }
                }
            }?;
            o = up
        }
        None
    }
    /// The app broke the rules of the protocol: it is told so and let go, as a compositor does.
    fn broken(&mut self, why: &str) {
        eprintln!("[{} {}] BROKEN: {why}", self.id, self.comm);
        let d = self.objs[&1].clone();
        self.down_ev(&d, "error", &[R::Id(1), i(1), R::S(Some(format!("{why}\0").into_bytes()))]);
        self.down.flush();
        self.dead = true;
    }
    /// A menu from before the change closes when one goes elsewhere: its grab ended with the old desktop.
    pub fn tick(&mut self, _sh: &Shared) {
        if self.dismiss_at.map(|t| t.elapsed().as_millis() < 60).unwrap_or(true) {
            return;
        }
        self.dismiss_at = None;
        let l: Vec<ORef> = self.live.values().rev().filter(|o| o.borrow().loose == 2).cloned().collect();
        for p in l {
            p.borrow_mut().loose = 0;
            self.down_ev(&p, "popup_done", &[])
        }
    }

    // ---- app -> compositor ----
    pub fn from_app(&mut self, sh: &mut Shared) {
        loop {
            if !self.ready || self.dead || self.fence.is_some() {
                return;
            }
            if self.down.inb.len() < 8 {
                return;
            }
            let id = u32::from_ne_bytes(self.down.inb[0..4].try_into().unwrap());
            let w = u32::from_ne_bytes(self.down.inb[4..8].try_into().unwrap());
            let (len, op) = ((w >> 16) as usize, (w & 0xffff) as u16);
            if len < 8 {
                self.broken("message too short");
                return;
            }
            if self.down.inb.len() < len {
                return;
            }
            let Some(o) = self.objs.get(&id).cloned() else {
                self.broken(&format!("request to unknown object {id}"));
                return;
            };
            let ifc = o.borrow().iface;
            let Some(m) = ifc.req.get(op as usize) else {
                self.broken("unknown request");
                return;
            };
            if self.down.infd.len() < fds_of(m) {
                self.broken("file descriptor missing");
                return;
            }
            if m.name == "commit" && !self.fenced && ifc.name == "wl_surface" {
                if let Some(f) = unfinished(sh, &o) {
                    self.fence = Some(f);
                    return;
                }
            }
            self.fenced = false;
            let body: Vec<u8> = self.down.inb[8..len].to_vec();
            let Some(a) = decode(m, &body, &mut self.down.infd) else {
                self.broken("malformed request");
                return;
            };
            if let Some(r) = &mut self.rec {
                let f: Vec<Rc<OwnedFd>> = a.iter().filter_map(|x| if let R::F(f) = x { Some(f.clone()) } else { None }).collect();
                r.put(0, &self.down.inb[..len], &f)
            }
            self.down.inb.drain(..len);
            if sh.debug {
                eprintln!("[{} {}] -> {}#{}.{} {:?}", self.id, self.comm, ifc.name, id, m.name, a)
            }
            self.request(sh, &o, op, a);
        }
    }
    /// The picture is finished: the message that waited for it goes on.
    pub fn go_on(&mut self, sh: &mut Shared) {
        self.fence = None;
        self.fenced = true;
        self.from_app(sh)
    }
    /// The desktop is done with a picture.
    fn give_back(&mut self, sh: &Shared, b: &ORef) {
        let l = std::mem::take(&mut b.borrow_mut().points);
        if l.is_empty() {
            return;
        }
        let pic = dmabuf(b);
        for (t, p, by) in l {
            if by.upgrade().map(|s| s.borrow().sid != 0 && !s.borrow().dead).unwrap_or(false) {
                continue;
            }
            if let Some(f) = file_of(&t) {
                crate::sync::free(sh.gpu.as_ref(), &f, p, pic.as_deref(), &self.comm)
            }
        }
    }
    fn request(&mut self, sh: &mut Shared, o: &ORef, op: u16, a: Vec<R>) {
        let ifc = o.borrow().iface;
        let m = &ifc.req[op as usize];
        let (iname, name) = (ifc.name, m.name);
        // requests the broker answers itself
        match (iname, name) {
            ("xdg_surface", "ack_configure") => {
                if let (R::I(s), Some(l)) = (&a[0], o.borrow().link.clone()) {
                    l.borrow_mut().surf.as_mut().unwrap().agreed = *s
                }
            }
            ("wl_display", "get_registry") => {
                let R::Id(n) = a[0] else { return };
                let r = self.add(new_obj(n, sh.protos.get("wl_registry"), 1, 0, Ctor::Server));
                for (k, g) in sh.globals.iter().enumerate() {
                    let mut s = g.iface.as_bytes().to_vec();
                    s.push(0);
                    self.down_ev(&r, "global", &[i(k as u32 + 1), R::S(Some(s)), i(g.ver)])
                }
                return;
            }
            ("wl_registry", "bind") => {
                let (R::I(n), R::NewGen(_, v, id)) = (&a[0], &a[1]) else { return };
                let Some(g) = sh.globals.get(*n as usize - 1) else {
                    self.dead = true;
                    return;
                };
                let x = self.add(new_obj(*id, sh.protos.get(g.iface), *v, 0, Ctor::Global(*n as usize - 1)));
                self.make(sh, &x);
                return;
            }
            ("wl_data_device" | "zwp_primary_selection_device_v1", "set_selection") => {
                let k = (iname != "wl_data_device") as usize;
                let R::Id(s) = a[0] else { return };
                let src = self.objs.get(&s).cloned();
                if let Some((c, w)) = sh.sel[k].owner.take() {
                    sh.cancels.push((c, w))
                }
                let g = sh.sel[k].gen + 1;
                sh.sel[k] = Selection {
                    mimes: src.as_ref().map(|s| s.borrow().mimes.clone()).unwrap_or_default(),
                    owner: src.map(|s| (self.id, Rc::downgrade(&s))),
                    gen: g,
                };
                sh.sel_dirty = true;
                return;
            }
            ("wl_data_offer" | "zwp_primary_selection_offer_v1", "receive") if o.borrow().offer_of.is_some() => {
                let (R::S(Some(mt)), R::F(fd)) = (&a[0], &a[1]) else { return };
                let (c, w) = o.borrow().offer_of.clone().unwrap();
                sh.sends.push((c, w, mt.clone(), fd.clone()));
                return;
            }
            ("wl_data_source" | "zwp_primary_selection_source_v1", "offer") => {
                if let R::S(Some(s)) = &a[0] {
                    o.borrow_mut().mimes.push(s.clone())
                }
            }
            _ => {}
        }
        // hold the arguments
        let mut stale = false;
        let mut newobj = None;
        let mut held = vec![];
        let mut up = vec![];
        let mut link = o.borrow().link.clone();
        if iname == "wl_surface" {
            link = Some(o.clone())
        }
        for (x, (k, ifn, _)) in a.into_iter().zip(&m.args) {
            match (k, x) {
                (K::New, R::Id(n)) => {
                    newobj = Some((n, sh.protos.get(ifn.unwrap())));
                    held.push(A::N);
                    up.push(R::Id(0))
                }
                (K::Obj, R::Id(n)) => {
                    let t = if n == 0 { None } else { self.objs.get(&n).cloned() };
                    if let Some(t) = &t {
                        let b = t.borrow();
                        if b.sid == 0 {
                            stale = true
                        }
                        if link.is_none() {
                            link = if b.iface.name == "wl_surface" {
                                Some(t.clone())
                            } else if b.iface.name == "xdg_toplevel" {
                                b.link.clone()
                            } else {
                                None
                            }
                        }
                    }
                    up.push(R::Id(t.as_ref().map(|t| t.borrow().sid).unwrap_or(0)));
                    held.push(A::O(t));
                }
                (K::Serial, R::I(s)) => {
                    let e = self.smap.get(&s).copied();
                    match e {
                        Some((ep, u, acked)) if ep == sh.epoch => {
                            if acked && name == "ack_configure" {
                                stale = true
                            }
                            up.push(i(u))
                        }
                        _ if name == "set_serial" => up.push(i(self.last_up_serial)),
                        _ => {
                            stale = true;
                            up.push(i(0))
                        }
                    }
                    held.push(A::V(i(0)));
                }
                (_, x) => {
                    up.push(x.clone());
                    held.push(A::V(x))
                }
            }
        }
        let req = Req { op, args: held };
        // a new object
        if let Some((n, ni)) = newobj {
            let ver = o.borrow().ver;
            let x = self.add(new_obj(n, ni, ver, 0, Ctor::Req(o.clone(), req.clone())));
            if name == "create_params" || iname == "wl_shm" || iname == "wl_shm_pool" || ni.name == "wl_buffer" {
                link = None
            }
            x.borrow_mut().link = link.clone();
            match (iname, name) {
                ("xdg_wm_base", "get_xdg_surface") => {
                    let s = link.clone().unwrap();
                    s.borrow_mut().surf.as_mut().unwrap().xdg = Rc::downgrade(&x);
                }
                ("xdg_surface", _) => {
                    let s = link.clone().unwrap();
                    let mut b = s.borrow_mut();
                    let f = b.surf.as_mut().unwrap();
                    f.role = ni.name;
                    f.top = Rc::downgrade(&x);
                    drop(b)
                }
                ("wl_subcompositor", _) => {
                    link.as_ref().unwrap().borrow_mut().surf.as_mut().unwrap().role = "wl_subsurface";
                    if let Some(A::O(Some(p))) = req.args.get(2) {
                        let mut b = p.borrow_mut();
                        if let Some(s) = b.surf.as_mut() {
                            if s.stack.is_empty() {
                                s.stack.push(None)
                            }
                            s.stack.push(Some(x.clone()))
                        }
                    }
                }
                ("wl_surface", "frame") => o.borrow_mut().surf.as_mut().unwrap().pend_frames.push(x.clone()),
                _ => {}
            }
            let _ = up;
            self.make(sh, &x);
            self.stub(&x);
            return;
        }
        // state
        let transient = TRANSIENT.iter().any(|(n, l)| *n == iname && l.contains(&name));
        if m.destructor {
            if iname == "wl_surface" {
                {
                    let mut x = o.borrow_mut();
                    let s = x.surf.as_mut().unwrap();
                    s.frames.clear();
                    s.pend_frames.clear();
                    s.pending.clear();
                    s.pend_attach = None;
                }
                if let Some(b) = {
                    let mut x = o.borrow_mut();
                    x.surf.as_mut().unwrap().attach.take()
                } {
                    self.uncover(sh, &b)
                }
            }
            if iname == "xdg_toplevel" || iname == "xdg_popup" {
                if let Some(l) = &link {
                    let mut b = l.borrow_mut();
                    let s = b.surf.as_mut().unwrap();
                    s.mapped = false;
                    s.commits = 0;
                    s.refused = false;
                    if s.needs_map {
                        s.needs_map = false;
                        self.unmapped = self.unmapped.saturating_sub(1)
                    }
                }
            }
            if iname == "wl_subsurface" {
                if let Some(p) = parent_of(o) {
                    if let Some(s) = p.borrow_mut().surf.as_mut() {
                        s.stack.retain(|x| !x.as_ref().map(|x| Rc::ptr_eq(x, o)).unwrap_or(false))
                    }
                }
            }
            let (cid, seq, sid) = {
                let mut b = o.borrow_mut();
                b.dead = true;
                (b.cid, b.seq, b.sid)
            };
            self.live.remove(&seq);
            if sid == 0 {
                self.objs.remove(&cid);
                self.free_cid(cid)
            } else {
                self.up_op(o, op, &up);
                o.borrow_mut().sid = 0;
                if cid >= 0xff000000 {
                    self.objs.remove(&cid);
                    self.sfree.push(cid)
                }
            }
            return;
        }
        if !transient {
            let own = link.is_some()
                && !matches!(
                    name,
                    "set_title" | "set_app_id" | "set_parent" | "set_maximized" | "unset_maximized" | "set_fullscreen" | "unset_fullscreen"
                );
            if own {
                let l = link.clone().unwrap();
                l.borrow_mut().surf.as_mut().unwrap().pending.push((o.clone(), req.clone()));
            } else {
                fold(o, &req)
            }
        }
        match (iname, name) {
            ("wl_surface", "attach") => {
                let A::O(b) = &req.args[0] else { return };
                o.borrow_mut().surf.as_mut().unwrap().pend_attach = Some(b.clone());
            }
            ("wl_surface", "commit") => {
                {
                    let mut b = o.borrow_mut();
                    let s = b.surf.as_mut().unwrap();
                    if s.asked.map(|a| s.agreed >= a).unwrap_or(false) {
                        s.asked = None
                    }
                }
                self.commit(sh, o);
                let top = {
                    let mut b = o.borrow_mut();
                    let s = b.surf.as_mut().unwrap();
                    if s.no_min && (s.asked.is_none() || !self.t_swap.map(|t| t.elapsed().as_secs() < 3).unwrap_or(false)) {
                        s.no_min = false;
                        s.top.upgrade()
                    } else {
                        None
                    }
                };
                if let Some(t) = top {
                    let q = {
                        let b = t.borrow();
                        b.state.iter().find(|r| b.iface.req[r.op as usize].name == "set_min_size").cloned()
                    };
                    if let Some(q) = q {
                        let a: Vec<R> = q.args.iter().filter_map(|a| if let A::V(x) = a { Some(x.clone()) } else { None }).collect();
                        self.up_op(&t, q.op, &a)
                    }
                }
            }
            ("zwp_text_input_v3", "commit") => o.borrow_mut().acks += 1,
            ("xdg_popup", "grab") => o.borrow_mut().loose = 1,
            ("wl_data_device", "start_drag") => {
                if let A::O(Some(x)) = &req.args[0] {
                    x.borrow_mut().loose = 1
                }
            }
            ("wl_subsurface", "place_above" | "place_below") => {
                if let A::O(Some(sib)) = &req.args[0] {
                    restack(o, sib, name == "place_above")
                }
            }
            _ => {}
        }
        // a window the new desktop has not said yes to: what it shows meanwhile is kept here and goes with its first picture there
        let refused = matches!((iname, name), ("wl_surface", "attach" | "commit"))
            && o.borrow().surf.as_ref().map(|s| s.refused || s.needs_map).unwrap_or(false);
        if refused && name == "commit" {
            let gone = {
                let mut b = o.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.needs_map && s.attach.is_none() && {
                    s.needs_map = false;
                    true
                }
            };
            if gone {
                self.unmapped = self.unmapped.saturating_sub(1);
                if self.unmapped == 0 {
                    self.t_mapped = Some(Instant::now())
                }
            }
        }
        // on its way to another size it says what it would need at the old width; the desktop hears it with the picture in the new size
        if name == "set_min_size" && self.t_swap.map(|t| t.elapsed().as_secs() < 3).unwrap_or(false) {
            if let Some(l) = &link {
                let mut b = l.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                if s.asked.is_some() {
                    s.no_min = true;
                    return;
                }
            }
        }
        if !stale && !refused {
            self.up_op(o, op, &up)
        }
    }
    fn uncover(&mut self, sh: &Shared, b: &ORef) {
        let rel = {
            let mut x = b.borrow_mut();
            x.cur = x.cur.saturating_sub(1);
            let r = x.cur == 0 && x.held;
            if r {
                x.held = false;
                x.acks = 0
            }
            r
        };
        if rel {
            self.down_ev(b, "release", &[]);
            self.give_back(sh, b)
        }
    }
    fn commit(&mut self, sh: &Shared, o: &ORef) {
        let (pend, att, old) = {
            let mut b = o.borrow_mut();
            let s = b.surf.as_mut().unwrap();
            s.commits += 1;
            let f = std::mem::take(&mut s.pend_frames);
            s.frames.extend(f);
            let a = s.pend_attach.take();
            let old = if a.is_some() { s.attach.take() } else { None };
            (std::mem::take(&mut s.pending), a, old)
        };
        for (t, r) in pend {
            if let Some(x) = release_point(&t, &r) {
                if let Some(Some(b)) = &att {
                    let mut b = b.borrow_mut();
                    if t.borrow().sid != 0 {
                        b.points.clear()
                    }
                    b.points.push((x.0.clone(), x.1, Rc::downgrade(&t)))
                }
                self.owed.push(x);
                if self.owed.len() > 512 {
                    self.owed.drain(..256);
                }
            }
            fold(&t, &r)
        }
        if let Some(a) = att {
            if let Some(n) = &a {
                let mut b = n.borrow_mut();
                b.cur += 1;
                b.acks = 1;
                b.held = false
            }
            if let Some(x) = old {
                self.uncover(sh, &x)
            }
            let mut b = o.borrow_mut();
            let s = b.surf.as_mut().unwrap();
            s.mapped = a.is_some() && !s.needs_map;
            if a.is_none() {
                s.commits = 0
            }
            s.attach = a;
        }
    }
    fn add(&mut self, o: ORef) -> ORef {
        self.seq += 1;
        let cid = {
            let mut b = o.borrow_mut();
            b.seq = self.seq;
            b.cid
        };
        if self.objs.contains_key(&cid) || cid == 0 {
            self.broken("object number in use")
        }
        self.objs.insert(cid, o.clone());
        self.live.insert(self.seq, o.clone());
        o
    }

    // ---- compositor -> app ----
    pub fn from_comp(&mut self, sh: &mut Shared) {
        loop {
            let Some(u) = &mut self.up else { return };
            if u.inb.len() < 8 {
                return;
            }
            let sid = u32::from_ne_bytes(u.inb[0..4].try_into().unwrap());
            let w = u32::from_ne_bytes(u.inb[4..8].try_into().unwrap());
            let (len, op) = ((w >> 16) as usize, (w & 0xffff) as u16);
            if len < 8 {
                u.eof = true;
                return;
            }
            if u.inb.len() < len {
                return;
            }
            let body: Vec<u8> = u.inb[8..len].to_vec();
            let reg = sid == self.reg_sid;
            let ifc = if reg {
                sh.protos.get("wl_registry")
            } else if sid == self.probe_sid {
                sh.protos.get("wl_callback")
            } else if sid == self.fmt_sid {
                sh.protos.get("wl_callback")
            } else {
                match self.bysid.get(&sid) {
                    Some(o) => o.borrow().iface,
                    None => {
                        eprintln!("[{} {}] event for unknown {sid}", self.id, self.comm);
                        u.inb.drain(..len);
                        continue;
                    }
                }
            };
            // a compositor that talks nonsense is as good as gone: the app waits for the next one
            let Some(ev) = ifc.ev.get(op as usize).filter(|e| u.infd.len() >= fds_of(e)) else {
                eprintln!("[{} {}] compositor: bad event {}.{op}", self.id, self.comm, ifc.name);
                u.eof = true;
                return;
            };
            let Some(a) = decode(ev, &body, &mut u.infd) else {
                eprintln!("[{} {}] compositor: malformed {}.{}", self.id, self.comm, ifc.name, ev.name);
                u.eof = true;
                return;
            };
            u.inb.drain(..len);
            if sh.debug {
                eprintln!("[{} {}] <- {}#{}.{} {:?}", self.id, self.comm, ifc.name, sid, ifc.ev[op as usize].name, a)
            }
            if reg {
                if op == 0 {
                    if let (R::I(n), R::S(Some(s)), R::I(v)) = (&a[0], &a[1], &a[2]) {
                        self.upglob.push((*n, String::from_utf8_lossy(&s[..s.len() - 1]).into(), *v))
                    }
                }
                continue;
            }
            if sid == self.fmt_sid {
                self.fmt_sid = u32::MAX;
                self.fmt_ready = true;
                self.fmts.sort();
                self.fmts.dedup();
                let l: Vec<ORef> = self
                    .live
                    .values()
                    .filter(|o| {
                        let o = o.borrow();
                        o.iface.name == "zwp_linux_dmabuf_feedback_v1" && o.sid == 0
                    })
                    .cloned()
                    .collect();
                for o in l {
                    self.formats(&o)
                }
                continue;
            }
            if sid == self.probe_sid {
                self.probe_sid = u32::MAX;
                self.replay(sh);
                continue;
            }
            let o = self.bysid[&sid].clone();
            self.event(sh, &o, op, a);
        }
    }
    fn event(&mut self, sh: &mut Shared, o: &ORef, op: u16, mut a: Vec<R>) {
        let ifc = o.borrow().iface;
        let m = &ifc.ev[op as usize];
        let (iname, name) = (ifc.name, m.name);
        if iname == "wl_display" {
            if op == 0 {
                let (R::Id(t), R::I(c), R::S(s)) = (&a[0], &a[1], &a[2]) else { return };
                let on = self.bysid.get(t).map(|o| (o.borrow().iface.name, o.borrow().cid));
                eprintln!(
                    "[{} {}] COMPOSITOR ERROR on {on:?} code {c}: {}",
                    self.id,
                    self.comm,
                    String::from_utf8_lossy(s.as_deref().unwrap_or(b""))
                );
                let d = self.objs[&1].clone();
                let cid = on.map(|x| x.1).unwrap_or(1);
                a[0] = R::Id(cid);
                self.down_ev(&d, "error", &a);
                self.down.flush();
                self.dead = true;
                return;
            }
            let R::I(x) = a[0] else { return };
            self.free.push(x);
            if let Some(o) = self.bysid.remove(&x) {
                let (c, dead) = {
                    let b = o.borrow();
                    (b.cid, b.dead)
                };
                if dead && self.objs.get(&c).map(|p| Rc::ptr_eq(p, &o)).unwrap_or(false) {
                    self.objs.remove(&c);
                    self.free_cid(c)
                }
            }
            return;
        }
        if iname == "wl_keyboard" {
            if let ("key", R::I(k), R::I(v)) = (name, a.get(2).unwrap_or(&R::I(0)).clone(), a.get(3).unwrap_or(&R::I(0)).clone()) {
                self.pressed.retain(|x| *x != k);
                if v == 1 {
                    self.pressed.push(k)
                }
            } else if name == "leave" {
                self.pressed.clear()
            }
        }
        // translate
        for (x, (k, ifn, _)) in a.iter_mut().zip(&m.args) {
            match (k, &*x) {
                (K::Obj, R::Id(s)) if *s != 0 => {
                    let t = self.bysid.get(s).filter(|t| !t.borrow().dead).map(|t| t.borrow().cid);
                    match t {
                        Some(c) => *x = R::Id(c),
                        None => return,
                    }
                }
                (K::Serial, R::I(s)) => {
                    let s = *s;
                    *x = i(self.serial_down(sh.epoch, s))
                }
                (K::New, R::Id(s)) => {
                    let s = *s;
                    let c = self.alloc_down();
                    let n = new_obj(c, sh.protos.get(ifn.unwrap()), o.borrow().ver, 0, Ctor::Server);
                    {
                        let mut b = n.borrow_mut();
                        b.sid = s;
                        b.upver = o.borrow().upver;
                        if ifn.unwrap() == "wl_buffer" {
                            // zwp_linux_buffer_params_v1.created: replay as create_immed
                            let r = o.borrow().state.iter().find(|r| ifc.req[r.op as usize].name == "create").cloned();
                            if let Some(mut r) = r {
                                r.op = ifc.rop("create_immed");
                                r.args.insert(0, A::N);
                                b.ctor = Ctor::Req(o.clone(), r)
                            }
                        }
                    }
                    self.add(n.clone());
                    self.bysid.insert(s, n);
                    *x = R::Id(c);
                }
                _ => {}
            }
        }
        if o.borrow().dead {
            return;
        }
        let obj = |c: &Client, x: &R| if let R::Id(n) = x { c.objs.get(n).cloned() } else { None };
        match (iname, name) {
            ("zwp_linux_dmabuf_v1", _) if o.borrow().upver < 4 => {
                // an app of version 4 hears about formats through its feedback object only
                if let (R::I(f), h, l) = (&a[0], a.get(1), a.get(2)) {
                    self.fmts.push((
                        *f,
                        if let Some(R::I(h)) = h { *h } else { 0xffffff },
                        if let Some(R::I(l)) = l { *l } else { u32::MAX },
                    ))
                }
                if o.borrow().ver >= 4 {
                    return;
                }
            }
            ("zwp_linux_dmabuf_feedback_v1", "format_table") => {
                use std::os::unix::fs::FileExt;
                let (R::F(f), R::I(n)) = (&a[0], &a[1]) else { return };
                let mut t = vec![0; (*n as usize).min(1 << 20)];
                let Ok(f) = f.try_clone().map(std::fs::File::from) else { return };
                if f.read_exact_at(&mut t, 0).is_ok() {
                    self.table(o, t)
                }
                return;
            }
            ("zwp_linux_dmabuf_feedback_v1", "tranche_formats") => {
                let R::A(x) = &a[0] else { return };
                let b = o.borrow();
                let y: Vec<u8> = x
                    .chunks_exact(2)
                    .filter_map(|c| b.remap.get(u16::from_ne_bytes([c[0], c[1]]) as usize).copied())
                    .filter(|k| *k != u16::MAX)
                    .flat_map(|k| k.to_ne_bytes())
                    .collect();
                drop(b);
                a[0] = R::A(y)
            }
            ("wl_buffer", "release") => {
                {
                    let mut b = o.borrow_mut();
                    if b.cur > 0 {
                        b.held = true;
                        return;
                    }
                    b.acks = 0
                }
                self.give_back(sh, o)
            }
            ("wl_callback", "done") => {
                let l = o.borrow().link.clone();
                if let Some(l) = l {
                    l.borrow_mut().surf.as_mut().unwrap().frames.retain(|f| !Rc::ptr_eq(f, o))
                }
                self.down_ev(o, name, &a);
                self.finish(o);
                return;
            }
            ("wp_presentation_feedback", "presented" | "discarded") => {
                self.down_ev(o, name, &a);
                self.finish(o);
                return;
            }
            ("wl_surface", "enter") => {
                if let Some(x) = obj(self, &a[0]) {
                    o.borrow_mut().surf.as_mut().unwrap().outputs.push(x)
                }
            }
            ("wl_surface", "leave") => {
                if let Some(x) = obj(self, &a[0]) {
                    o.borrow_mut().surf.as_mut().unwrap().outputs.retain(|y| !Rc::ptr_eq(&x, y))
                }
            }
            ("wl_keyboard", "enter") => {
                let x = obj(self, &a[1]);
                if let Some(x) = &x {
                    x.borrow_mut().surf.as_mut().unwrap().kb_focus = true
                }
                self.kb_client_focus = true;
                if passing(sh) {
                    return;
                } // while the desktops change nobody is told: see settle_focus
                self.now_in_use(sh, x.as_ref());
                let z = if let R::I(z) = a[0] { z } else { 0 };
                if let Some(x) = &x {
                    if self.told(o, Some(x), z) {
                        return;
                    }
                }
            }
            ("wl_keyboard", "keymap") => {
                self.down_ev(o, name, &a);
                if let Some(f) = sh.feed.as_ref().filter(|f| f.client == self.id) {
                    let z = self.serial;
                    self.down_ev(o, "modifiers", &[i(z), i(f.mods), i(0), i(sh.locks.0), i(sh.locks.1)])
                }
                return;
            } // with a new one an app forgets what is held down
            ("wl_keyboard", "key") => {
                let (R::I(t), R::I(k), R::I(v)) = (&a[1], &a[2], &a[3]) else { return };
                if let Some(f) = &mut sh.feed {
                    f.held.retain(|x| x != k);
                    if *v == 1 {
                        f.held.push(*k)
                    }
                }
                if sh.border.map(|e| (*t as i32).wrapping_sub(e as i32) <= 0).unwrap_or(false) {
                    return;
                } // from before the change was over: it has been given already, a slow desktop tells it late
                if let Some(f) = &mut sh.feed {
                    if f.end.map(|e| *t as i32 - e as i32 <= 0).unwrap_or(true) {
                        return;
                    }
                    if *v == 0 && f.client == self.id {
                        f.down.retain(|x| x != k)
                    }
                }
                note(&mut sh.keys, (*t, *k, *v));
                if let Some(t) = self.t_swap {
                    if !self.key_seen {
                        self.key_seen = true;
                        eprintln!("[{} {}] first key {} ms after the apps moved", self.id, self.comm, t.elapsed().as_millis())
                    }
                }
            }
            ("wl_keyboard", "modifiers") => {
                if sh.feed.as_ref().map(|f| f.end.map(|_| f.client == self.id).unwrap_or(false)).unwrap_or(true) {
                    if let (R::I(l), R::I(g)) = (&a[3], &a[4]) {
                        sh.locks = (*l, *g)
                    }
                }
                if sh.feed.as_ref().map(|f| f.client == self.id && f.end.is_none()).unwrap_or(false) {
                    let q = |k: usize| if let R::I(x) = &a[k] { *x } else { 0 };
                    sh.locks.1 = q(4);
                    self.said_mods = Some([q(1), q(2), q(3), q(4)]);
                    return;
                }
                self.said_mods = None
            } // of keys from before the change: what is held down now is known here
            ("wl_keyboard", "leave") => {
                let x = obj(self, &a[1]);
                if let Some(x) = &x {
                    x.borrow_mut().surf.as_mut().unwrap().kb_focus = false
                }
                self.kb_client_focus = false;
                if passing(sh) {
                    return;
                }
                if self.live.values().any(|o| o.borrow().loose == 2) {
                    self.dismiss_at = Some(Instant::now())
                }
                let was = o.borrow_mut().link.take();
                match (&was, &x) {
                    (Some(w), Some(x)) if Rc::ptr_eq(w, x) => {}
                    (None, _) | (Some(_), Some(_)) => return,
                    _ => {}
                }
            }
            ("wl_pointer", "button") => {
                if let (R::I(b), R::I(v)) = (&a[2], &a[3]) {
                    self.buttons.retain(|x| x != b);
                    if *v == 1 {
                        self.buttons.push(*b)
                    }
                }
            }
            ("wl_data_device", "enter") => o.borrow_mut().loose = 1,
            ("wl_data_device", "leave" | "drop") => o.borrow_mut().loose = 0,
            ("wl_data_source", "cancelled" | "dnd_finished") => o.borrow_mut().loose = 0,
            ("wl_pointer", "enter") => {
                if let Some(x) = obj(self, &a[1]) {
                    x.borrow_mut().surf.as_mut().unwrap().ptr_focus = true
                }
            }
            ("wl_pointer", "leave") => {
                if let Some(x) = obj(self, &a[1]) {
                    x.borrow_mut().surf.as_mut().unwrap().ptr_focus = false
                }
            }
            ("wl_seat", "capabilities") => {
                // never take a device away while a desktop is still starting
                let R::I(c) = a[0] else { return };
                o.borrow_mut().base = c;
                let l: Vec<ORef> = self
                    .live
                    .values()
                    .filter(|x| {
                        x.borrow().sid == 0
                            && !matches!(x.borrow().ctor, Ctor::Server | Ctor::Display)
                            && x.borrow().iface.name != "wl_callback"
                    })
                    .cloned()
                    .collect();
                if self.ready {
                    for x in l {
                        self.make(sh, &x);
                    }
                }
                let mut b = o.borrow_mut();
                let was = b.acks;
                if self.t_swap.map(|t| t.elapsed().as_secs() < 5).unwrap_or(false) && c & was != was {
                    return;
                }
                b.acks = c;
                drop(b);
            }
            ("wl_data_device" | "zwp_primary_selection_device_v1", "selection") => {
                let k = (iname != "wl_data_device") as usize;
                if let R::Id(0) = a[0] {
                    return;
                } // nothing copied in the shell: the broker's clipboard stands
                if let Some((c, w)) = sh.sel[k].owner.take() {
                    sh.cancels.push((c, w))
                }
            }
            ("xdg_toplevel", "configure") => {
                let (R::I(w), R::I(h), R::A(st)) = (&a[0], &a[1], &a[2]) else { return };
                let l = o.borrow().link.clone().unwrap();
                let t = st.chunks(4).any(|c| matches!(u32::from_ne_bytes(c.try_into().unwrap()), 1 | 2 | 5..=8));
                o.borrow_mut().tiled = t;
                let b = l.borrow();
                let s = b.surf.as_ref().unwrap();
                let deco = self.live.values().any(|d| {
                    let d = d.borrow();
                    d.iface.name == "zxdg_toplevel_decoration_v1" && d.link.as_ref().map(|x| Rc::ptr_eq(x, &l)).unwrap_or(false)
                }); // its size includes a title bar or not, depending on the desktop: let the app choose
                if s.needs_map && !deco && *w == 0 && *h == 0 && s.size.0 > 0 {
                    let (w, h) = if let Some(h) = s.hint {
                        h.0
                    } else if s.float_size.0 > 0 {
                        s.float_size
                    } else {
                        s.size
                    };
                    a[0] = i(w as u32);
                    a[1] = i(h as u32)
                }
                let want = match (&a[0], &a[1]) {
                    (R::I(w), R::I(h)) => (*w as i32, *h as i32),
                    _ => (0, 0),
                };
                drop(b);
                let mut b = l.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.wants = want;
                if let R::A(x) = &a[2] {
                    s.said = x.clone()
                }
                // a tiling desktop gives the first window the whole screen and takes it back piece by piece; every size would be drawn. The one it had here last time is waited for
                s.kept = None;
                if s.hint.map(|h| h.0 != want).unwrap_or(false)
                    && want.0 > 0
                    && self.t_swap.map(|t| t.elapsed().as_millis() < 1500).unwrap_or(false)
                {
                    s.kept = Some((a, 0, Instant::now()));
                    return;
                }
            }
            ("xdg_surface", "configure") => {
                let l = o.borrow().link.clone().unwrap();
                if let R::I(s) = a[0] {
                    let mut b = l.borrow_mut();
                    let f = b.surf.as_mut().unwrap();
                    if f.role == "xdg_toplevel" {
                        let other = f.wants.0 > 0 && f.wants.1 > 0 && f.wants != f.size;
                        let known = f.hint.filter(|h| h.0 == f.wants).map(|h| h.1);
                        if known.is_none() && f.kept.is_none() {
                            f.hint = None
                        }
                        if let Some(k) = &mut f.kept {
                            k.1 = s
                        }
                        f.asked = other.then_some(known.unwrap_or(s));
                        if other && known.is_none() {
                            self.asked_at = Some(Instant::now())
                        }
                    }
                }
                if l.borrow().surf.as_ref().unwrap().kept.is_none() {
                    self.down_ev(o, name, &a)
                } else {
                    self.keeps = true
                }
                if l.borrow().surf.as_ref().unwrap().needs_map {
                    let R::I(s) = a[0] else { return };
                    let e = self.smap.get_mut(&s).unwrap();
                    e.2 = true;
                    let u = e.1;
                    self.up_req(o, "ack_configure", &[i(u)]);
                    self.put(sh, &l);
                    self.start_popups(sh);
                    let me = l.borrow().surf.as_ref().unwrap().top.upgrade();
                    let kids: Vec<ORef> = self
                        .live
                        .values()
                        .filter(|k| {
                            k.borrow().iface.name == "xdg_toplevel"
                                && k.borrow()
                                    .state
                                    .iter()
                                    .any(|r| matches!((&r.args[..], &me), ([A::O(Some(p))], Some(m)) if Rc::ptr_eq(p, m)))
                        })
                        .cloned()
                        .collect();
                    for k in kids {
                        let id = me.as_ref().unwrap().borrow().sid;
                        self.up_req(&k, "set_parent", &[R::Id(id)])
                    }
                    self.unmapped = self.unmapped.saturating_sub(1);
                    if self.unmapped == 0 {
                        self.t_mapped = Some(Instant::now())
                    }
                }
                return;
            }
            ("xdg_popup", "popup_done") => {
                let l = o.borrow().link.clone().unwrap();
                let mut b = l.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                if s.needs_map {
                    s.needs_map = false;
                    self.unmapped = self.unmapped.saturating_sub(1);
                    if self.unmapped == 0 {
                        self.t_mapped = Some(Instant::now())
                    }
                }
                drop(b);
            }
            ("zwp_text_input_v3", "done") => {
                let n = o.borrow().base;
                if let R::I(s) = a[0] {
                    a[0] = i(n + s)
                }
            }
            _ => {}
        }
        self.down_ev(o, name, &a);
    }
    /// Tell the focused app what is on the clipboard.
    pub fn give_selection(&mut self, sh: &Shared) {
        if !self.kb_client_focus {
            return;
        }
        for (k, dn, on) in
            [(0, "wl_data_device", "wl_data_offer"), (1, "zwp_primary_selection_device_v1", "zwp_primary_selection_offer_v1")]
        {
            let s = &sh.sel[k];
            if s.gen == 0 || self.seen_sel[k] == s.gen {
                continue;
            }
            self.seen_sel[k] = s.gen;
            let devs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == dn).cloned().collect();
            for d in devs {
                let Some(ow) = &s.owner else {
                    self.down_ev(&d, "selection", &[R::Id(0)]);
                    continue;
                };
                let c = self.alloc_down();
                let ver = d.borrow().ver;
                let f = self.add(new_obj(c, sh.protos.get(on), ver, 0, Ctor::Server));
                f.borrow_mut().offer_of = Some(ow.clone());
                self.down_ev(&d, "data_offer", &[R::Id(c)]);
                for m in &s.mimes {
                    self.down_ev(&f, "offer", &[R::S(Some(m.clone()))])
                }
                self.down_ev(&d, "selection", &[R::Id(c)]);
            }
        }
    }
    fn keyboards(&self) -> Vec<ORef> {
        self.live.values().filter(|o| o.borrow().iface.name == "wl_keyboard").cloned().collect()
    }
    /// The window the app believes to have the keyboard.
    pub fn typed_into(&self) -> Option<ORef> {
        self.keyboards().iter().find_map(|k| k.borrow().link.clone()).filter(|s| !s.borrow().dead)
    }
    /// This wl_keyboard belongs to window `w` from now on; true if the app knew. The one before hears that it lost it.
    fn told(&mut self, k: &ORef, w: Option<&ORef>, ser: u32) -> bool {
        let was = k.borrow().link.clone().filter(|s| !s.borrow().dead);
        if let (Some(a), Some(b)) = (&was, w) {
            if Rc::ptr_eq(a, b) {
                return true;
            }
        }
        k.borrow_mut().link = w.cloned();
        if let Some(o) = was {
            let c = o.borrow().cid;
            self.down_ev(k, "leave", &[i(ser), R::Id(c)])
        }
        false
    }
    fn now_in_use(&mut self, sh: &mut Shared, w: Option<&ORef>) {
        let t = Some(Instant::now());
        if let Some(w) = w {
            w.borrow_mut().surf.as_mut().unwrap().focus_at = t
        }
        self.focus_at = t;
        self.dismiss_at = None;
        sh.focus_dirty = Some(self.id);
        self.give_selection(sh)
    }
    /// The desktop is in charge again: whatever it did with the keyboard while nobody was told counts now. Usually that is nothing.
    pub fn settle_focus(&mut self, sh: &mut Shared) {
        let real = self.given();
        if real.is_some() {
            self.now_in_use(sh, real.as_ref())
        }
        for k in self.keyboards() {
            self.serial += 1;
            let z = self.serial;
            if self.told(&k, real.as_ref(), z) {
                continue;
            }
            let Some(w) = &real else { continue };
            let c = w.borrow().cid;
            self.down_ev(&k, "enter", &[i(z), R::Id(c), R::A(vec![])]);
            let m = self.said_mods.unwrap_or([0, 0, sh.locks.0, sh.locks.1]);
            self.down_ev(&k, "modifiers", &[i(z), i(m[0]), i(m[1]), i(m[2]), i(m[3])])
        }
    }
    /// The window it was last used in.
    fn lately(&self) -> Option<ORef> {
        self.live
            .values()
            .filter(|o| o.borrow().surf.as_ref().map(|s| s.role == "xdg_toplevel" && s.mapped && s.focus_at.is_some()).unwrap_or(false))
            .max_by_key(|o| o.borrow().surf.as_ref().unwrap().focus_at)
            .cloned()
    }
    pub fn named(&self, o: &ORef) -> String {
        let t = o.borrow().surf.as_ref().and_then(|s| s.top.upgrade());
        format!("{} {}", self.comm, t.map(|t| word(&t.borrow(), "set_title")).unwrap_or_default())
    }
    pub fn used_last(&self) -> Option<(Instant, String)> {
        let o = self.lately()?;
        let b = o.borrow();
        let s = b.surf.as_ref()?;
        let t = s.top.upgrade()?;
        let t = t.borrow();
        Some((s.focus_at?, format!("{}\t{}", word(&t, "set_app_id"), word(&t, "set_title"))))
    }
    /// Has this app a window with that name for itself?
    pub fn is_app(&self, name: &str) -> bool {
        self.live.values().any(|o| {
            let b = o.borrow();
            b.iface.name == "xdg_toplevel" && word(&b, "set_app_id") == name
        })
    }
    /// The window with the keyboard closes with this change: the one before it has it from now on.
    pub fn take_over(&mut self, sh: &Shared) {
        let Some(w) = self.lately() else { return };
        let c = w.borrow().cid;
        for k in self.keyboards() {
            self.serial += 1;
            let z = self.serial;
            if self.told(&k, Some(&w), z) {
                continue;
            }
            self.down_ev(&k, "enter", &[i(z), R::Id(c), R::A(vec![])]);
            self.down_ev(&k, "modifiers", &[i(z), i(0), i(0), i(sh.locks.0), i(sh.locks.1)])
        }
    }
    /// A key read by the controller.
    pub fn fed_key(&mut self, t: u32, k: u32, v: u32, mods: Option<(u32, u32, u32)>) {
        for o in self.keyboards() {
            if o.borrow().link.as_ref().map(|s| s.borrow().dead).unwrap_or(true) {
                continue;
            }
            self.serial += 1;
            let s = self.serial;
            self.down_ev(&o, "key", &[i(s), i(t), i(k), i(v)]);
            if let Some((m, l, g)) = mods {
                self.down_ev(&o, "modifiers", &[i(s), i(m), i(0), i(l), i(g)])
            }
        }
    }
    /// The change is over. A key still held down stays so if the desktop knows of it, for then it will say when it comes up.
    pub fn end_feed(&mut self, f: &Feed, t: u32, (l, g): (u32, u32)) {
        for k in &f.down {
            if f.held.contains(k) {
                if !self.pressed.contains(k) {
                    self.pressed.push(*k)
                }
            } else {
                self.fed_key(t, *k, 0, Some((0, l, g)))
            }
        }
        if let Some(m) = self.said_mods.take() {
            for o in self.keyboards() {
                if o.borrow().link.is_none() {
                    continue;
                }
                self.serial += 1;
                let s = self.serial;
                self.down_ev(&o, "modifiers", &[i(s), i(m[0]), i(m[1]), i(m[2]), i(m[3])])
            }
        }
    }
    pub fn source_ev(&mut self, w: &Weak<RefCell<Obj>>, name: &str, a: &[R]) {
        if let Some(o) = w.upgrade() {
            self.down_ev(&o, name, a)
        }
    }
}

/// What a window says about itself, the last time it said it.
fn word(b: &Obj, n: &str) -> String {
    b.state
        .iter()
        .rev()
        .find(|r| b.iface.req[r.op as usize].name == n)
        .and_then(|r| match &r.args[..] {
            [A::V(R::S(Some(s)))] => Some(String::from_utf8_lossy(&s[..s.len().saturating_sub(1)]).replace(['\t', '\n'], " ")),
            _ => None,
        })
        .unwrap_or_default()
}
fn parent_of(sub: &ORef) -> Option<ORef> {
    match &sub.borrow().ctor {
        Ctor::Req(_, r) => match r.args.get(2) {
            Some(A::O(Some(p))) => Some(p.clone()),
            _ => None,
        },
        _ => None,
    }
}
fn restack(o: &ORef, sib: &ORef, above: bool) {
    let Some(p) = parent_of(o) else { return };
    let me = Rc::ptr_eq(&p, sib);
    let mut b = p.borrow_mut();
    let Some(s) = b.surf.as_mut() else { return };
    let Some(from) = s.stack.iter().position(|x| x.as_ref().map(|x| Rc::ptr_eq(x, o)).unwrap_or(false)) else { return };
    let it = s.stack.remove(from);
    let to = s
        .stack
        .iter()
        .position(|x| match x {
            None => me,
            Some(x) => x.borrow().link.as_ref().map(|l| Rc::ptr_eq(l, sib)).unwrap_or(false),
        })
        .unwrap_or(from);
    s.stack.insert(if above { (to + 1).min(s.stack.len()) } else { to }, it);
    s.sorted = true;
}
/// The file an object was made from.
fn file_of(o: &ORef) -> Option<Rc<OwnedFd>> {
    match &o.borrow().ctor {
        Ctor::Req(_, r) => r.args.iter().find_map(|a| if let A::V(R::F(f)) = a { Some(f.clone()) } else { None }),
        _ => None,
    }
}
/// The memory of a picture on the graphics card.
fn dmabuf(b: &ORef) -> Option<Rc<OwnedFd>> {
    match &b.borrow().ctor {
        Ctor::Req(p, _) if p.borrow().iface.name == "zwp_linux_buffer_params_v1" => {
            p.borrow().state.iter().find_map(|r| r.args.iter().find_map(|a| if let A::V(R::F(f)) = a { Some(f.clone()) } else { None }))
        }
        _ => None,
    }
}
/// The app says when its next picture is finished and the desktop does not know that language: what to wait for, unless it is finished.
fn unfinished(sh: &Shared, o: &ORef) -> Option<OwnedFd> {
    let b = o.borrow();
    let s = b.surf.as_ref()?;
    let (t, p) = s.pending.iter().rev().find_map(|(t, r)| {
        let t = t.borrow();
        if t.iface.name != "wp_linux_drm_syncobj_surface_v1" || t.sid != 0 || t.iface.req[r.op as usize].name != "set_acquire_point" {
            return None;
        }
        if let [A::O(Some(l)), A::V(R::I(h)), A::V(R::I(n))] = &r.args[..] {
            Some((l.clone(), (*h as u64) << 32 | *n as u64))
        } else {
            None
        }
    })?;
    let f = file_of(&t)?;
    crate::sync::wait(sh.gpu.as_ref()?, &f, p)
}
/// Record a request as state: the last one of its kind counts, except where they add up.
/// wp_linux_drm_syncobj_surface_v1.set_release_point(timeline, high, low)
fn release_point(o: &ORef, r: &Req) -> Option<(ORef, u64)> {
    let b = o.borrow();
    if b.iface.name != "wp_linux_drm_syncobj_surface_v1" || b.iface.req[r.op as usize].name != "set_release_point" {
        return None;
    }
    if let [A::O(Some(t)), A::V(R::I(h)), A::V(R::I(l))] = &r.args[..] {
        Some((t.clone(), (*h as u64) << 32 | *l as u64))
    } else {
        None
    }
}
fn fold(o: &ORef, r: &Req) {
    let mut b = o.borrow_mut();
    let ifc = b.iface;
    let n = ifc.req[r.op as usize].name;
    let gone: &[&str] = match n {
        "unset_maximized" | "set_maximized" => &["set_maximized", "unset_maximized"],
        "set_fullscreen" | "unset_fullscreen" => &["set_fullscreen", "unset_fullscreen"],
        "set_mode" | "unset_mode" => &["set_mode", "unset_mode"],
        "set_sync" | "set_desync" => &["set_sync", "set_desync"],
        _ => &[],
    };
    if !APPEND.contains(&ifc.name) {
        let per = matches!(n, "set_icon" | "set_toplevel_tag" | "set_toplevel_description"); // a manager's word about one window
        let same = |x: &Req| {
            !per || matches!((x.args.first(), r.args.first()), (Some(A::O(Some(a))), Some(A::O(Some(b)))) if Rc::ptr_eq(a, b) || a.borrow().dead)
        };
        b.state.retain(|x| (x.op != r.op || !same(x)) && !gone.contains(&ifc.req[x.op as usize].name))
    }
    b.state.push(r.clone());
    if n == "set_window_geometry" {
        let l = b.link.clone();
        drop(b);
        if let (Some(l), [_, _, A::V(R::I(w)), A::V(R::I(h))]) = (l, &r.args[..]) {
            l.borrow_mut().surf.as_mut().unwrap().size = (*w as i32, *h as i32)
        }
    }
}
