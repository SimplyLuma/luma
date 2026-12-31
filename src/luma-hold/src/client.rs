//! One app connection: objects, their recorded state, and the replay into a new compositor.
use crate::keys::*;
use crate::proto::{Iface, Protos, K};
use crate::record::Rec;
use crate::talk::{from, W};
use crate::who::Who;
use crate::wire::{decode, encode, fds_of, log, Conn, R};
use std::cell::RefCell;
use std::collections::{BTreeMap, HashMap, VecDeque};
use std::os::fd::OwnedFd;
use std::rc::{Rc, Weak};
use std::time::Instant;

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
    pub acked: u32, // the number up to which the desktop has its answers: one it has already, or passed over, it does not take again
    pub agreed: u32, // a size the desktop asked for and the app has not shown yet; the last one it agreed to
    pub said: Vec<u8>, // how the desktop last wanted it: maximized, tiled, in use
    pub homes: Vec<(String, (i32, i32), Vec<u8>)>, // the size it had in each desktop it was in, for the way back
    pub hint: Option<((i32, i32), u32)>, // told ahead of the desktop: the size, and under which number
    pub kept: Option<(Vec<R>, u32, Instant)>, // the desktop asked for something else, maybe only until all windows are there: what, its number, when
    pub early: Vec<(ORef, Req)>,              // committed before the desktop said yes to the window: goes with its first picture there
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
    pub link: Option<ORef>,             // the wl_surface this object belongs to
    pub cur: u32,                       // wl_buffer: surfaces showing it
    pub held: bool,                     // wl_buffer: release held back
    pub mimes: Vec<Vec<u8>>,            // data sources
    pub offer_of: Option<(usize, u64)>, // an offer the hold made: which clipboard, which generation
    pub tiled: bool,
    pub loose: u8, // wl_data_source: 1 while it is dragged; wl_data_device: 1 while something is dragged over the app; xdg_popup: 1 closes on a click elsewhere, 2 no desktop watches for that click any more
    pub acks: u32, // seat: capabilities given; wl_buffer: given to the compositor; text input: commits; wl_registry: what of OFFERED it has heard of, a bit each; xdg-foreign: 1 once it was answered
    pub batch: Vec<(String, Vec<R>)>, // what an input method has said and not finished
    pub buttons: Vec<u32>, // a pen's, that are down
    pub half: Vec<u8>, // what is being composed, as the app shows it
    pub table: Vec<u8>,
    pub remap: Vec<u16>, // dmabuf feedback: the one format table the app knows, and where the present desktop's formats are in it
    pub base: u32,       // text input: commits made before this compositor
    pub points: Vec<(ORef, u64, Weak<RefCell<Obj>>)>, // wl_buffer: points in time that say it is free, and who set them
}

pub struct Global {
    pub iface: &'static str,
    pub ver: u32,
    pub index: u32,
    pub gone: bool,
}
/// What is on the clipboard, as the keeper tells every app. `foreign`: the desktop itself owns it and gives it to the apps.
#[derive(Clone, Default)]
pub struct Selection {
    pub is: bool,
    pub foreign: bool,
    pub mimes: Vec<Vec<u8>>,
    pub gen: u64,
}
pub type Said = (u8, W, Option<Rc<OwnedFd>>);

pub struct Shared {
    pub protos: Protos,
    pub globals: Vec<Global>,
    pub epoch: u32,
    pub sel: [Selection; 2], // clipboard, primary
    pub out: Vec<Said>,      // for the keeper
    pub debug: bool,
    pub record: Option<String>,
    pub feed: Option<Feed>,
    pub new: bool,                     // this app came while the keys went past the desktops: a question, for a password maybe
    pub passing: Option<Instant>,      // the desktops change, nobody is told where the keyboard is, since when
    pub until: Option<(u32, Instant)>, // the person has clicked elsewhere, then
    pub arrived: Option<Instant>,      // all apps are in the new desktop: from now on what it does with the keyboard is meant
    pub told: VecDeque<Ev>,            // keys the desktop delivered in the last seconds
    pub told_at: Option<u32>,          // when the last of them arrived
    pub came: Option<u32>,             // when the desktop last gave or took the keyboard: what was typed before was for somebody else
    pub seen: VecDeque<Ev>,            // keys the app had from the stream; the desktop may still bring them
    pub seen_at: Option<Instant>,      // since when they are the desktop's again
    pub taps: Option<Instant>,         // a change is about to begin: letters go down and up at once
    pub locks: (u32, u32),             // caps and number lock, and the layout in use
    pub gpu: Option<std::fs::File>,
    pub tiles: bool,   // the desktop before gave every window the size of a tile
    pub at: String,    // the desktop in use, by its socket
    pub stays: bool,   // this is the gallery that goes on in the desktop before
    pub leaving: bool, // the gallery the change was asked in closes with it
    pub ordered: bool, // the keeper says whose turn it is
}
/// What the new desktop says about the keyboard while the stream has it.
pub enum Held {
    Key(ORef, Vec<R>, Ev),
    Mods(ORef, Vec<R>),
}
/// The feed's own end, should nobody say it.
pub const FEED: u128 = 8000;
/// The same for a change of which nothing is heard any more.
const PASSING: u128 = 14000;
const TAKEN: u128 = 4000;
const ASKS: u32 = 300;
/// The kernel's clock in milliseconds.
pub fn now() -> u32 {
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
    sh.passing.is_some()
}

pub struct Client {
    pub id: u64,
    pub pid: i32,
    /// Who the app is; nothing when nobody knows for certain.
    pub who: Option<Who>,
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
    pub desk: Vec<Held>,
    pub mods: u32,                       // what the app was last told is held down with the letters
    pub said_mods: Option<[u32; 4]>,     // what the desktop says is held down, while keys the app has had already are still coming from it
    pub copied: Option<(u32, Ev, bool)>, // an app may have two keyboards, and hears everything twice
    pub repeat: (u32, u32),
    pub waiting: Vec<(u32, u8)>,
    pub many: bool,                             // these are the windows of many apps: xwayland-satellite
    pub hit: Option<ORef>,                      // the window the desktop has ended this connection for
    pub close_at: Option<(ORef, Instant, (u32, usize))>, // the window it last wanted closed, and what was drawn and open by then
    pub key_seen: bool,
    pub focus_at: Option<Instant>, // when the app last had the keyboard: the order windows come back in
    blink: Option<(Instant, Option<Instant>)>, // when a window was given it, and what the app's time was before
    pub t_swap: Option<Instant>,
    pub unmapped: u32,
    pub t_mapped: Option<Instant>,
    pub dead: bool,
    pub asked_at: Option<Instant>,
    pub menus_at: Option<Instant>,
    pub keeps: bool,
    pub replay_at: Option<Instant>, // the desktop has said what it can do; waits for its turn
    pub maps: Vec<(ORef, u32)>,     // windows the desktop said yes to, waiting for their turn, with the number of its word
    pub maps_at: Option<Instant>,
    pub free_to_map: bool,
    pub said_mapped: bool,
    pub owns: [(u64, Vec<Vec<u8>>); 2], // what of this app is on the clipboards: its number and kinds
    pub saving: Vec<Saving>,            // what was copied is read at once, so that it is there when the app is not
    depth: u32,
    pub dismiss_at: Option<Instant>,
    rec: Option<Rec>,
    pub fence: Option<OwnedFd>,
    fenced: bool,           // the desktop knows no points in time: the hold waits for the app's picture, then hands it on
    owed: Vec<(ORef, u64)>, // points in time at which a desktop gives a picture back to the app
    fmts: Vec<(u32, u32, u32)>,
    fmt_sid: u32,
    fmt_ready: bool, // a desktop with an older dmabuf protocol: its formats, told the app the new way
}

pub struct Saving {
    pub file: std::fs::File,
    pub mime: Vec<u8>,
    pub from: u64,
    pub got: Vec<u8>,
    pub since: Instant,
}
/// The most that is kept of what an app copied.
const SAVED: usize = 8 << 20;
/// Windows on windows on windows: deeper than this nobody means it.
const DEPTH: u32 = 200;

pub fn comm(pid: i32) -> String {
    std::fs::read_to_string(format!("/proc/{pid}/comm")).unwrap_or_default().trim().replace(|c: char| c.is_control(), "?")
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
    ("xdg_toplevel_drag_v1", &["attach"]),
    ("wp_pointer_warp_v1", &["warp_pointer"]),
    (LAYER, &["ack_configure", "get_popup"]),
    ("zwp_tablet_tool_v2", &["set_cursor"]),
    ("zwp_tablet_pad_v2", &["set_feedback"]),
    ("zwp_tablet_pad_ring_v2", &["set_feedback"]),
    ("zwp_tablet_pad_strip_v2", &["set_feedback"]),
    ("zwp_tablet_pad_dial_v2", &["set_feedback"]),
    ("gtk_shell1", &["set_startup_id", "system_bell", "notify_launch"]),
    ("gtk_surface1", &["present", "request_focus", "titlebar_gesture"]),
];
/// A pen: over a window of this app, and its tip on it (`Obj::base`); its buttons that are down are in `Obj::buttons`.
const NEAR: u32 = 1;
const DOWN: u32 = 2;
const PEN: &str = "zwp_tablet_tool_v2";
/// A bar, a note on the desktop, a call that comes in: a window with a place of its own in front of or behind the others.
const LAYER: &str = "zwlr_layer_surface_v1";
pub const LAYERS: &str = "zwlr_layer_shell_v1";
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
        batch: vec![],
        half: vec![],
        buttons: vec![],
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
    pub fn new(id: u64, fd: OwnedFd, pid: i32, who: Option<Who>, sh: &Shared) -> Client {
        let d = new_obj(1, sh.protos.get("wl_display"), 1, 0, Ctor::Display);
        let mut c = Client {
            id,
            pid,
            who,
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
            mods: 0,
            said_mods: None,
            desk: vec![],
            copied: None,
            repeat: (25, 600),
            waiting: vec![],
            many: false,
            hit: None,
            close_at: None,
            focus_at: None,
            blink: None,
            t_swap: None,
            unmapped: 0,
            t_mapped: None,
            dead: false,
            asked_at: None,
            menus_at: None,
            keeps: false,
            replay_at: None,
            maps: vec![],
            maps_at: None,
            free_to_map: true,
            said_mapped: true,
            owns: Default::default(),
            saving: vec![],
            depth: 0,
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
        match (name, a) {
            ("modifiers", [_, R::I(m), ..]) => self.mods = *m,
            ("enter", [_, _, R::A(_)]) => self.mods = 0, // it hears about them next
            _ => {}
        }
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
        self.desk.clear();
        for g in self.ghosts.drain(..) {
            g.borrow_mut().sid = 0
        }
        self.old = self.up.take();
        self.ready = false;
        self.t_swap = Some(Instant::now());
        self.key_seen = false;
        self.t_mapped = None;
        self.unmapped = 0;
        self.said_mapped = false;
        self.replay_at = None;
        self.maps.clear();
        self.maps_at = None;
        self.free_to_map = !sh.ordered;
        self.fence = None;
        self.fenced = false;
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
        let keep = sh.feed.is_some(); // the window in use keeps the keyboard through a change
        // Tablets are the desktop's, and the next one names its own: a pen goes up and away before its tablet does
        for o in &objs {
            let (name, was, held) = {
                let mut b = o.borrow_mut();
                (b.iface.name, std::mem::take(&mut b.base), if b.iface.name == PEN { std::mem::take(&mut b.buttons) } else { vec![] })
            };
            match name {
                PEN => {
                    if was & NEAR != 0 {
                        for b in held {
                            self.down_ev(o, "button", &[i(ser), i(b), i(0)])
                        }
                        if was & DOWN != 0 {
                            self.down_ev(o, "up", &[])
                        }
                        self.down_ev(o, "proximity_out", &[]);
                        self.down_ev(o, "frame", &[i(now)])
                    }
                    self.down_ev(o, "removed", &[])
                }
                "zwp_tablet_pad_v2" => {
                    let l = o.borrow_mut().link.take();
                    if let Some(c) = l.map(|l| l.borrow().cid).filter(|_| was & NEAR != 0) {
                        self.down_ev(o, "leave", &[i(ser), R::Id(c)])
                    }
                    self.down_ev(o, "removed", &[])
                }
                _ => o.borrow_mut().base = was,
            }
        }
        for o in &objs {
            let (name, ver) = {
                let b = o.borrow();
                (b.iface.name, b.ver)
            };
            match name {
                "zwp_tablet_v2" => self.down_ev(o, "removed", &[]),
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
                    // what is half composed stays as it stands there
                    let (half, n) = {
                        let mut b = o.borrow_mut();
                        let n = b.base;
                        {
                            b.batch.clear();
                            (std::mem::take(&mut b.half), n)
                        }
                    };
                    if half.len() > 1 && !kb.is_empty() {
                        self.down_ev(o, "preedit_string", &[R::S(None), i(0), i(0)]);
                        self.down_ev(o, "commit_string", &[R::S(Some(half))]);
                        self.down_ev(o, "done", &[i(n)])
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
                        if s.mapped && s.role == "xdg_toplevel" && s.size.0 > 0 && !(sh.leaving && s.homes.iter().any(|h| h.0 == sh.at)) {
                            s.homes.retain(|h| h.0 != sh.at);
                            if s.homes.len() > 16 {
                                s.homes.remove(0);
                            }
                            s.homes.push((sh.at.clone(), if s.wants.0 > 0 && s.wants.1 > 0 { s.wants } else { s.size }, shape(&s.said)))
                        }
                        s.hint = None;
                        s.kept = None;
                        s.early.clear();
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
        if self.depth > DEPTH {
            return false;
        }
        self.depth += 1;
        let r = self.make_it(sh, o);
        self.depth -= 1;
        r
    }
    fn make_it(&mut self, sh: &Shared, o: &ORef) -> bool {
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
                if name == "wl_output" {
                    o.borrow_mut().acks = gn
                }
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
                // a desktop ends an app that names a surface without a window, and this one had its window when it was asked. Since then it may have been
                // closed or hidden: that desktop let the name go without a word, so the next one doesn't hear of it. One that is there comes first
                if name == "zxdg_exported_v2" {
                    let t = o.borrow().link.as_ref().and_then(|l| l.borrow().surf.as_ref()?.top.upgrade());
                    let Some(t) = t.filter(|t| !t.borrow().dead && t.borrow().iface.name == "xdg_toplevel") else { return false };
                    if !self.make(sh, &t) {
                        return false;
                    }
                }
                if name == "zxdg_imported_v2" && o.borrow().acks != 0 {
                    return false; // the app knows that this tie is gone
                }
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
                let Some(args) = self.args_up(sh, m.name, &r) else { return false };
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
    fn args_up(&mut self, sh: &Shared, req: &str, r: &Req) -> Option<Vec<Option<R>>> {
        let mut v = vec![];
        for a in &r.args {
            v.push(match a {
                A::V(x) => Some(x.clone()),
                A::N => None,
                A::O(None) => Some(R::Id(0)),
                A::O(Some(o)) => {
                    // a screen that is not there any more: the desktop chooses one
                    if !self.make(sh, o) && !(o.borrow().iface.name == "wl_output" && matches!(req, "set_fullscreen" | "set_maximized" | "get_layer_surface")) {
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
            if let Some(a) = self.args_up(sh, ifc.req[r.op as usize].name, &r) {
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
            if n == "zxdg_imported_v2" && o.borrow().acks == 0 {
                o.borrow_mut().acks = 1;
                self.down_ev(o, "destroyed", &[]) // the name another app gave means nothing in the next desktop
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
            // a desktop that knows no such place shows nothing of it, and the change waits for nothing
            let layer = role == LAYER && self.live.values().any(|l| {
                let l = l.borrow();
                l.iface.name == LAYER && l.sid != 0 && l.link.as_ref().is_some_and(|s| Rc::ptr_eq(s, o))
            });
            {
                let mut b = o.borrow_mut();
                let s = b.surf.as_mut().unwrap();
                s.mapped = false;
                s.needs_map = has && (matches!(role, "xdg_toplevel" | "xdg_popup") || role == LAYER && layer)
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
                LAYER if layer => {
                    self.unmapped += has as u32;
                    self.up_req(o, "commit", &[])
                }
                LAYER => {}
                _ => self.put(sh, o),
            }
        }
        self.start_popups(sh);
        self.drop_ghosts();
        // requests the app had made but not committed; those of a window the desktop has not said yes to wait for that
        for o in &objs {
            if o.borrow().surf.as_ref().map(|s| !s.needs_map).unwrap_or(false) {
                self.uncommitted(sh, o)
            }
        }
        self.drop_ghosts();
        self.ready = true;
        self.offer(sh);
        if self.unmapped == 0 {
            self.t_mapped = Some(Instant::now())
        }
    }
    /// Requests as they were made, for a compositor that has not heard them.
    fn again(&mut self, sh: &Shared, l: &[(ORef, Req)]) {
        for (t, r) in l {
            if t.borrow().dead {
                continue;
            }
            let ifc = t.borrow().iface;
            if let Some(a) = self.args_up(sh, ifc.req[r.op as usize].name, r) {
                let a: Vec<R> = a.into_iter().flatten().collect();
                self.up_op(t, r.op, &a)
            }
        }
    }
    fn uncommitted(&mut self, sh: &Shared, o: &ORef) {
        let (p, f, a) = {
            let b = o.borrow();
            let s = b.surf.as_ref().unwrap();
            (s.pending.clone(), s.pend_frames.clone(), s.pend_attach.clone())
        };
        self.again(sh, &p);
        for f in &f {
            self.make(sh, f);
        }
        if let Some(a) = a {
            let id = a.map(|x| if self.make(sh, &x) { x.borrow().sid } else { 0 }).unwrap_or(0);
            self.up_req(o, "attach", &[R::Id(id), i(0), i(0)])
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
            let Some(s) = p.borrow().link.clone() else { continue };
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
                (b.link.clone(), par)
            };
            let Some(sf) = sf else { continue };
            // one that hangs on a bar has none here: it was said once, and showing it without is an error. The app hears that it closed
            let ok = parent.is_some_and(|x| x.borrow().link.as_ref().and_then(|l| l.borrow().surf.as_ref().map(|s| s.mapped)).unwrap_or(true));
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
        let e = std::mem::take(&mut o.borrow_mut().surf.as_mut().unwrap().early);
        self.again(sh, &e);
        self.up_req(o, "commit", &[]);
        let waited = {
            let mut x = o.borrow_mut();
            let s = x.surf.as_mut().unwrap();
            s.mapped = b.is_some();
            let w = std::mem::take(&mut s.needs_map);
            x.tiled = false;
            w
        };
        if waited {
            self.uncommitted(sh, o)
        }
    }
    /// Tells every registry what this desktop has besides the promised, once.
    fn offer(&mut self, sh: &Shared) {
        let regs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "wl_registry").cloned().collect();
        self.offer_to(sh, &regs)
    }
    /// An app may have thousands of registries (graphics drivers ask for a new one again and again): a new one costs nothing for those before it.
    fn offer_to(&mut self, sh: &Shared, regs: &[ORef]) {
        for (n, (name, _)) in crate::OFFERED.iter().enumerate() {
            let Some(k) = sh.globals.iter().position(|g| g.iface == *name) else { continue };
            if !self.upglob.iter().any(|u| u.1 == *name) {
                continue;
            }
            // to a desktop every app looks like the hold: what it keeps from sandboxed ones is kept from them here
            if *name == LAYERS && !self.who.as_ref().is_some_and(unconfined) {
                continue;
            }
            for r in regs.iter().filter(|r| r.borrow().acks & 1 << n == 0) {
                r.borrow_mut().acks |= 1 << n;
                let s = [name.as_bytes(), b"\0"].concat();
                self.down_ev(r, "global", &[i(k as u32 + 1), R::S(Some(s)), i(sh.globals[k].ver)])
            }
        }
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
            "ext_background_effect_manager_v1" => self.down_ev(o, "capabilities", &[i(0)]),
            // GTK keeps what it was told last, and without a word it can't be resized at any edge: in no tile, and every edge can
            "gtk_surface1" => {
                self.down_ev(o, "configure", &[R::A(vec![])]);
                if o.borrow().ver >= 2 {
                    self.down_ev(o, "configure_edges", &[R::A((1..=4u32).flat_map(|e| e.to_ne_bytes()).collect())])
                }
            }
            // a file dialog waits for the name of the window it belongs to: one that means nothing, and it opens by itself
            "zxdg_exported_v2" if o.borrow().acks == 0 => {
                o.borrow_mut().acks = 1;
                self.down_ev(o, "handle", &[R::S(Some(b"none\0".to_vec()))])
            }
            "zxdg_imported_v2" if o.borrow().acks == 0 => {
                o.borrow_mut().acks = 1;
                self.down_ev(o, "destroyed", &[])
            }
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
                        [A::V(R::S(Some(s)))] => Some(String::from_utf8_lossy(&s[..s.len() - 1]).replace(|c: char| c.is_control(), " ")),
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
        log(format_args!("[{} {}] BROKEN: {why}", self.id, self.comm));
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
        let mut at = 0;
        while self.app_says(sh, &mut at) {}
        self.down.inb.drain(..at.min(self.down.inb.len()));
        if self.down.flood && !self.dead {
            self.broken("too many files at once")
        }
        self.drop_ghosts()
    }
    /// One message, from `at` on; false when there is none that can be handled now.
    fn app_says(&mut self, sh: &mut Shared, at: &mut usize) -> bool {
        if !self.ready || self.dead || self.fence.is_some() {
            return false;
        }
        let b = &self.down.inb[*at..];
        if b.len() < 8 {
            return false;
        }
        let id = u32::from_ne_bytes(b[0..4].try_into().unwrap());
        let w = u32::from_ne_bytes(b[4..8].try_into().unwrap());
        let (len, op) = ((w >> 16) as usize, (w & 0xffff) as u16);
        if len < 8 || len % 4 != 0 {
            self.broken("message too short");
            return false;
        }
        if b.len() < len {
            return false;
        }
        let Some(o) = self.objs.get(&id).cloned() else {
            self.broken(&format!("request to unknown object {id}"));
            return false;
        };
        let ifc = o.borrow().iface;
        let Some(m) = ifc.req.get(op as usize) else {
            self.broken("unknown request");
            return false;
        };
        if o.borrow().dead {
            self.broken(&format!("request to {} {id}, which is gone", ifc.name));
            return false;
        }
        if self.down.infd.len() < fds_of(m) {
            self.broken("file descriptor missing");
            return false;
        }
        if m.name == "commit" && !self.fenced && ifc.name == "wl_surface" {
            if let Some(f) = unfinished(sh, &o) {
                self.fence = Some(f);
                return false;
            }
        }
        self.fenced = false;
        let body: Vec<u8> = b[8..len].to_vec();
        let Some(a) = decode(m, &body, &mut self.down.infd) else {
            self.broken("malformed request");
            return false;
        };
        if let Some(r) = &mut self.rec {
            let f: Vec<Rc<OwnedFd>> = a.iter().filter_map(|x| if let R::F(f) = x { Some(f.clone()) } else { None }).collect();
            r.put(0, &self.down.inb[*at..*at + len], &f)
        }
        *at += len;
        if sh.debug {
            log(format_args!("[{} {}] -> {}#{}.{} {:?}", self.id, self.comm, ifc.name, id, m.name, a))
        }
        // objects must be what the protocol says they are
        for ((x, (k, ifn, an)), must) in a.iter().zip(&m.args).zip(&m.must) {
            let R::Id(n) = x else { continue };
            if *k == K::New {
                let ok = *n != 0 && *n < 0xff00_0000 && !self.objs.contains_key(n);
                if !ok {
                    self.broken("object number in use");
                    return false;
                }
            } else if *n == 0 {
                if *must {
                    self.broken(&format!("{}.{}: {an} is missing", ifc.name, m.name));
                    return false;
                }
            } else {
                let ok = self.objs.get(n).map(|t| !t.borrow().dead && ifn.map(|i| i == t.borrow().iface.name).unwrap_or(true));
                if ok != Some(true) {
                    self.broken(&format!("{}.{}: {an} is not what it has to be", ifc.name, m.name));
                    return false;
                }
            }
        }
        self.request(sh, &o, op, a);
        true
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
                    if let Some(f) = l.borrow_mut().surf.as_mut() {
                        f.agreed = *s
                    }
                }
            }
            // GTK leaves clicks on a title bar to a desktop that once knew them. In one that doesn't, the double click does here what it does everywhere
            ("gtk_surface1", "titlebar_gesture") if o.borrow().sid == 0 => {
                let top = o.borrow().link.as_ref().and_then(|l| {
                    let l = l.borrow();
                    let s = l.surf.as_ref()?;
                    Some((s.top.upgrade()?, s.said.chunks_exact(4).any(|c| c == 1u32.to_ne_bytes())))
                });
                if let (R::I(1), Some((t, max))) = (&a[2], top.filter(|t| t.0.borrow().iface.name == "xdg_toplevel")) {
                    let op = t.borrow().iface.rop(if max { "unset_maximized" } else { "set_maximized" });
                    self.request(sh, &t, op, vec![])
                }
                return;
            }
            ("wl_display", "get_registry") => {
                let R::Id(n) = a[0] else { return };
                self.screens(sh);
                let r = self.add(new_obj(n, sh.protos.get("wl_registry"), 1, 0, Ctor::Server));
                for (k, g) in sh.globals.iter().enumerate().filter(|g| !g.1.gone) {
                    if crate::OFFERED.iter().any(|o| o.0 == g.iface) {
                        continue; // by offer()
                    }
                    let mut s = g.iface.as_bytes().to_vec();
                    s.push(0);
                    self.down_ev(&r, "global", &[i(k as u32 + 1), R::S(Some(s)), i(g.ver)])
                }
                self.offer_to(sh, &[r]);
                return;
            }
            ("wl_registry", "bind") => {
                let (R::I(n), R::NewGen(name, v, id)) = (&a[0], &a[1]) else { return };
                let k = (*n as usize).wrapping_sub(1);
                let Some(g) = sh.globals.get(k) else {
                    self.broken("no such global");
                    return;
                };
                if name.split_last().map(|n| n.1) != Some(g.iface.as_bytes()) || *v == 0 || *v > g.ver {
                    self.broken("the global is another one");
                    return;
                }
                if *id == 0 || *id >= 0xff00_0000 || self.objs.contains_key(id) {
                    self.broken("object number in use");
                    return;
                }
                let x = self.add(new_obj(*id, sh.protos.get(g.iface), *v, 0, Ctor::Global(k)));
                self.make(sh, &x);
                return;
            }
            ("wl_data_device" | "zwp_primary_selection_device_v1", "set_selection") => {
                let k = (iname != "wl_data_device") as usize;
                let (R::Id(s), Some(R::I(ser))) = (&a[0], a.get(1)) else { return };
                let src = self.objs.get(s).cloned();
                // only the app in use may, or the one whose it is already; one that was in use a moment ago needs a number it was given then
                let lately = self.focus_at.map(|t| t.elapsed().as_secs() < 10).unwrap_or(false) || self.under_pointer();
                let here = self.kb_client_focus || self.typed_into().is_some() || self.owns[k].0 != 0;
                if !here && !(lately && self.smap.contains_key(ser)) {
                    if let Some(s) = src {
                        self.down_ev(&s, "cancelled", &[])
                    }
                    return;
                }
                let (seq, mimes) = src.as_ref().map(|s| (s.borrow().seq, s.borrow().mimes.clone())).unwrap_or_default();
                sh.out.push((from::COPIED, W::new().n(k as u64).n(seq).l(&mimes, |w, m| w.s(m)), None));
                self.saving.clear();
                self.owns[k] = (seq, mimes.clone());
                if let (0, Some(s)) = (k, src) {
                    self.save(&s, &mimes)
                }
                return;
            }
            ("wl_data_offer" | "zwp_primary_selection_offer_v1", "receive") if o.borrow().offer_of.is_some() => {
                let (R::S(Some(mt)), R::F(fd)) = (&a[0], &a[1]) else { return };
                if let Some((k, g)) = o.borrow().offer_of {
                    sh.out.push((from::WANTS, W::new().n(k as u64).n(g).s(mt), Some(fd.clone())))
                }
                return;
            }
            ("wl_data_source" | "zwp_primary_selection_source_v1", "offer") => {
                if let R::S(Some(s)) = &a[0] {
                    let mut b = o.borrow_mut();
                    if b.mimes.len() < 256 && s.len() < 256 {
                        b.mimes.push(s.clone())
                    }
                }
            }
            _ => {}
        }
        // hold the arguments
        let mut stale = false;
        let mut newobj = None;
        let mut held = vec![];
        let mut up = vec![];
        if let ("ack_configure", Some(R::I(s)), Some(l)) = (name, a.first(), o.borrow().link.clone()) {
            if let Some(f) = l.borrow_mut().surf.as_mut().filter(|_| self.smap.contains_key(s)) {
                // while the window waits for its turn the hold says yes for it
                stale = *s <= f.acked || f.needs_map;
                f.acked = f.acked.max(*s)
            }
        }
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
                        if b.sid == 0 && b.iface.name != "wl_output" {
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
                    let Some(s) = link.clone() else { return };
                    s.borrow_mut().surf.as_mut().unwrap().xdg = Rc::downgrade(&x);
                }
                (LAYERS, _) => {
                    let Some(s) = link.clone() else { return };
                    s.borrow_mut().surf.as_mut().unwrap().role = LAYER;
                }
                ("xdg_surface", _) => {
                    let Some(s) = link.clone() else { return };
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
        // what counts only with the next picture waits here with it, as long as the desktop has not said yes to the window
        let waits = link.as_ref().map(|l| l.borrow().surf.as_ref().map(|s| s.needs_map || s.refused).unwrap_or(false)).unwrap_or(false);
        let mut own = false;
        let transient = TRANSIENT.iter().any(|(n, l)| *n == iname && l.contains(&name));
        if m.destructor {
            if iname == "wl_surface" {
                {
                    let mut x = o.borrow_mut();
                    let s = x.surf.as_mut().unwrap();
                    s.frames.clear();
                    s.pend_frames.clear();
                    s.pending.clear();
                    s.early.clear();
                    s.pend_attach = None;
                }
                if let Some(b) = {
                    let mut x = o.borrow_mut();
                    x.surf.as_mut().unwrap().attach.take()
                } {
                    self.uncover(sh, &b)
                }
            }
            if iname == "xdg_toplevel" || iname == "xdg_popup" || iname == LAYER {
                if let Some(l) = &link {
                    let mut b = l.borrow_mut();
                    let s = b.surf.as_mut().unwrap();
                    s.mapped = false;
                    s.commits = 0;
                    s.refused = false;
                    s.early.clear();
                    if s.needs_map {
                        s.needs_map = false;
                        self.unmapped = self.unmapped.saturating_sub(1)
                    }
                }
            }
            if matches!(iname, "wl_data_source" | "zwp_primary_selection_source_v1") {
                let n = o.borrow().seq;
                for k in 0..2 {
                    if self.owns[k].0 == n {
                        self.owns[k] = Default::default();
                        sh.out.push((from::GIVES_UP, W::new().n(k as u64).n(n), None))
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
            own = link.is_some()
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
        if !stale && !refused && !(own && waits) {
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
            fold(&t, &r);
            let adds = APPEND.contains(&t.borrow().iface.name);
            let mut b = o.borrow_mut(); // may be `t` itself
            let s = b.surf.as_mut().unwrap();
            if s.needs_map {
                s.early.retain(|(x, q)| q.op != r.op || !Rc::ptr_eq(x, &t) || adds);
                s.early.push((t, r))
            }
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
        let mut at = 0;
        while self.comp_says(sh, &mut at) {}
        if let Some(u) = &mut self.up {
            u.inb.drain(..at.min(u.inb.len()));
            u.eof |= u.flood
        }
        self.drop_ghosts()
    }
    fn comp_says(&mut self, sh: &mut Shared, at: &mut usize) -> bool {
        // what comes before the replay is of no use yet
        if self.replay_at.is_some() || self.dead {
            return false;
        }
        let Some(u) = &mut self.up else { return false };
        if u.eof && u.inb.is_empty() || u.inb.len() < *at + 8 {
            return false;
        }
        let sid = u32::from_ne_bytes(u.inb[*at..*at + 4].try_into().unwrap());
        let w = u32::from_ne_bytes(u.inb[*at + 4..*at + 8].try_into().unwrap());
        let (len, op) = ((w >> 16) as usize, (w & 0xffff) as u16);
        if len < 8 || len % 4 != 0 {
            u.inb.clear();
            *at = 0;
            u.eof = true;
            return false;
        }
        if u.inb.len() < *at + len {
            return false;
        }
        let body: Vec<u8> = u.inb[*at + 8..*at + len].to_vec();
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
                    log(format_args!("[{} {}] event for unknown {sid}", self.id, self.comm));
                    *at += len;
                    return true;
                }
            }
        };
        // a compositor that talks nonsense is as good as gone: the app waits for the next one
        let Some(ev) = ifc.ev.get(op as usize).filter(|e| u.infd.len() >= fds_of(e)) else {
            log(format_args!("[{} {}] compositor: bad event {}.{op}", self.id, self.comm, ifc.name));
            u.eof = true;
            return false;
        };
        let Some(a) = decode(ev, &body, &mut u.infd) else {
            log(format_args!("[{} {}] compositor: malformed {}.{}", self.id, self.comm, ifc.name, ev.name));
            u.eof = true;
            return false;
        };
        *at += len;
        if sh.debug {
            log(format_args!("[{} {}] <- {}#{}.{} {:?}", self.id, self.comm, ifc.name, sid, ifc.ev[op as usize].name, a))
        }
        if reg {
            if op == 1 {
                if let R::I(n) = &a[0] {
                    self.upglob.retain(|g| g.0 != *n);
                    if self.ready {
                        self.screens(sh)
                    }
                }
            } else if op == 0 {
                if let (R::I(n), R::S(Some(s)), R::I(v)) = (&a[0], &a[1], &a[2]) {
                    self.upglob.push((*n, String::from_utf8_lossy(&s[..s.len() - 1]).into(), *v));
                    if self.ready {
                        self.screens(sh)
                    }
                }
            }
            return true;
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
            return true;
        }
        if sid == self.probe_sid {
            self.probe_sid = u32::MAX;
            if sh.ordered {
                sh.out.push((from::WANT, W::new().n(0), None));
                self.replay_at = Some(Instant::now());
                return false;
            }
            self.replay(sh);
            self.screens(sh);
            return true;
        }
        let o = self.bysid[&sid].clone();
        self.event(sh, &o, op, a);
        true
    }
    fn event(&mut self, sh: &mut Shared, o: &ORef, op: u16, mut a: Vec<R>) {
        let ifc = o.borrow().iface;
        let m = &ifc.ev[op as usize];
        let (iname, name) = (ifc.name, m.name);
        if iname == "wl_display" {
            if op == 0 {
                let (R::Id(t), R::I(c), R::S(s)) = (&a[0], &a[1], &a[2]) else { return };
                let on = self.bysid.get(t).map(|o| (o.borrow().iface.name, o.borrow().cid));
                log(format_args!(
                    "[{} {}] COMPOSITOR ERROR on {on:?} code {c}: {}",
                    self.id,
                    self.comm,
                    String::from_utf8_lossy(s.as_deref().unwrap_or(b""))
                ));
                if self.many && *c == 2 {
                    // Mutter ends one window's connection with "no memory", said of that window
                    self.hit = self.bysid.get(t).cloned();
                    if let Some(u) = &mut self.up {
                        u.eof = true
                    }
                    return;
                }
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
            // An app chooses once, and its pictures have to be good in every desktop: COSMIC takes ABGR8888, KWin ends an app that
            // comes with it. So apps hear only of the two that every desktop must take: ARGB8888 and XRGB8888.
            ("wl_shm", "format") if !matches!(a[0], R::I(0 | 1)) => return,
            // each desktop has a name of its own for the window; apps expect one, once
            ("zxdg_exported_v2", "handle") => {
                if o.borrow().acks != 0 {
                    return;
                }
                o.borrow_mut().acks = 1
            }
            ("zxdg_imported_v2", "destroyed") => {
                if o.borrow().acks != 0 {
                    return;
                }
                o.borrow_mut().acks = 1
            }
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
                sh.came = Some(now());
                self.blink = Some((Instant::now(), self.focus_at));
                // two seconds after a change it is the person who goes from window to window, also while the app isn't told yet: the next change
                // and the gallery give the keyboard back to the last one
                if let Some(x) = x.as_ref().filter(|_| self.t_swap.map(|t| t.elapsed().as_secs() > 1).unwrap_or(true)) {
                    self.focus_at = Some(Instant::now());
                    x.borrow_mut().surf.as_mut().unwrap().focus_at = self.focus_at
                }
                let keys: Vec<u32> = match a.get(2) {
                    Some(R::A(b)) => b.chunks_exact(4).map(|c| u32::from_ne_bytes(c.try_into().unwrap())).collect(),
                    _ => vec![],
                };
                if passing(sh) {
                    if let (Some(f), Some(_)) = (&mut sh.feed, sh.arrived) {
                        f.held = keys;
                        let mine = |k: &ORef| k.borrow().link.as_ref().zip(x.as_ref()).map(|(a, b)| Rc::ptr_eq(a, b)).unwrap_or(false);
                        if mine(o) {
                            let all = f.back();
                            // only what it delivers from here on shows that nothing is missing: between leaving and coming back it told nobody
                            self.desk.clear();
                            for k in all {
                                self.feed(sh, k)
                            }
                        } else if f.agreed && !f.take() {
                            self.end_feed(sh)
                        }
                    }
                    return;
                } // while the desktops change nobody is told: see settle_focus
                self.pressed = keys;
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
                if let R::F(f) = &a[1] {
                    let mut b = vec![0; if let R::I(n) = a[2] { n.min(1 << 20) as usize } else { 0 }];
                    if std::os::unix::fs::FileExt::read_exact_at(&std::fs::File::from(f.try_clone().unwrap()), &mut b, 0).is_ok() {
                        self.waiting = waiting(&String::from_utf8_lossy(&b))
                    }
                }
                if let Some(f) = &mut sh.feed {
                    f.waiting = self.waiting.clone();
                    let (z, m) = (self.serial, f.down.iter().fold(0, |m, k| m | modifier(*k)));
                    self.down_ev(o, "modifiers", &[i(z), i(m), i(0), i(sh.locks.0), i(sh.locks.1)])
                }
                return;
            } // with a new one an app forgets what is held down
            ("wl_keyboard", "key") => {
                let (R::I(t), R::I(k), R::I(v)) = (&a[1], &a[2], &a[3]) else { return };
                let x = (*t, *k, *v);
                if !passing(sh) {
                    return self.desk_key(sh, o, &a, x);
                }
                if let Some(f) = &mut sh.feed {
                    f.held.retain(|x| x != k);
                    if *v == 1 {
                        f.held.push(*k)
                    }
                }
                self.hold_back(Held::Key(o.clone(), a, x));
                return self.proven(sh);
            }
            ("wl_keyboard", "modifiers") => {
                if passing(sh) {
                    if let R::I(g) = a[4] {
                        sh.locks.1 = g
                    }
                    return self.hold_back(Held::Mods(o.clone(), a));
                }
                return self.desk_mods(sh, o, &a);
            }
            ("wl_keyboard", "repeat_info") => {
                if let (R::I(r), R::I(d)) = (&a[0], &a[1]) {
                    self.repeat = (*r, *d)
                }
            }
            ("wl_keyboard", "leave") => {
                let x = obj(self, &a[1]);
                // KWin's Alt+Tab gives the keyboard to the window before for no time at all, and then to the chosen one: another app, which may hear
                // of it first. That was no use of the window.
                if let Some((_, was)) = self.blink.take().filter(|b| b.0.elapsed().as_millis() < 40) {
                    self.focus_at = was
                }
                if let Some(x) = &x {
                    x.borrow_mut().surf.as_mut().unwrap().kb_focus = false
                }
                self.kb_client_focus = false;
                sh.came = Some(now());
                if passing(sh) {
                    if sh.arrived.is_some() && sh.feed.as_mut().map(|f| f.agreed && !f.take()).unwrap_or(false) {
                        self.end_feed(sh)
                    }
                    return;
                }
                self.pressed.clear();
                if self.live.values().any(|o| o.borrow().iface.name != "zwp_text_input_v3" && o.borrow().loose == 2) {
                    self.dismiss_at = Some(Instant::now())
                }
                let was = o.borrow_mut().link.take();
                match (&was, &x) {
                    (Some(w), Some(x)) if Rc::ptr_eq(w, x) => {}
                    (None, _) | (Some(_), Some(_)) => return,
                    _ => {}
                }
            }
            ("xdg_toplevel", "close") if self.many => self.close_at = Some((o.clone(), Instant::now(), self.drawn(o))),
            ("wl_pointer", "button") => {
                if let (R::I(t), R::I(1)) = (&a[1], &a[3]) {
                    self.elsewhere(sh, *t, |s| s.ptr_focus)
                }
                if let (R::I(b), R::I(v)) = (&a[2], &a[3]) {
                    self.buttons.retain(|x| x != b);
                    if *v == 1 {
                        self.buttons.push(*b)
                    }
                }
            }
            ("wl_touch", "down") => {
                if let R::I(t) = &a[1] {
                    self.elsewhere(sh, *t, |_| false)
                }
            }
            (PEN, "type" | "hardware_serial" | "hardware_id_wacom" | "capability" | "done" | "removed") => {}
            (PEN, "proximity_in") => o.borrow_mut().base = NEAR,
            // over a window the app has closed, which it wasn't told of
            (PEN, _) if o.borrow().base & NEAR == 0 => {
                if !(name == "frame" && std::mem::take(&mut o.borrow_mut().loose) == 1) {
                    return;
                }
            }
            (PEN, "proximity_out") => {
                let mut b = o.borrow_mut();
                b.base = 0;
                b.buttons.clear();
                b.loose = 1 // the frame that ends this is the app's
            }
            (PEN, "down") => {
                o.borrow_mut().base |= DOWN;
                self.elsewhere(sh, now(), |_| false)
            }
            (PEN, "up") => o.borrow_mut().base &= !DOWN,
            (PEN, "button") => {
                if let (R::I(b), R::I(v)) = (&a[1], &a[2]) {
                    let mut o = o.borrow_mut();
                    o.buttons.retain(|x| x != b);
                    if *v == 1 {
                        o.buttons.push(*b)
                    }
                }
            }
            ("zwp_tablet_pad_v2", "enter") => {
                let l = obj(self, &a[2]);
                let mut b = o.borrow_mut();
                b.base = NEAR;
                b.link = l
            }
            ("zwp_tablet_pad_v2", "leave") => o.borrow_mut().base = 0,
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
                return self.tell_seat(sh, o);
            }
            ("wl_data_device" | "zwp_primary_selection_device_v1", "selection") => {
                let k = (iname != "wl_data_device") as usize;
                if let R::Id(0) = a[0] {
                    return;
                } // nothing copied in the shell: the broker's clipboard stands
                if !sh.sel[k].foreign {
                    sh.sel[k] = Selection { is: false, foreign: true, mimes: vec![], gen: sh.sel[k].gen };
                    sh.out.push((from::FOREIGN, W::new().n(k as u64), None))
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
                    self.maps.retain(|m| !Rc::ptr_eq(&m.0, o));
                    self.maps.push((o.clone(), s));
                    if self.free_to_map {
                        self.map(sh)
                    } else if self.maps_at.is_none() {
                        self.maps_at = Some(Instant::now());
                        sh.out.push((from::WANT, W::new().n(1), None))
                    }
                }
                return;
            }
            (LAYER, "configure") => {
                let Some(l) = o.borrow().link.clone() else { return };
                self.down_ev(o, name, &a);
                if let (R::I(s), true) = (&a[0], l.borrow().surf.as_ref().unwrap().needs_map) {
                    self.maps.retain(|m| !Rc::ptr_eq(&m.0, o));
                    self.maps.push((o.clone(), *s));
                    if self.free_to_map {
                        self.map(sh)
                    } else if self.maps_at.is_none() {
                        self.maps_at = Some(Instant::now());
                        sh.out.push((from::WANT, W::new().n(1), None))
                    }
                }
                return;
            }
            // this desktop has no room for it: the change does not wait for its picture
            (LAYER, "closed") => {
                if let Some(l) = o.borrow().link.clone() {
                    if std::mem::take(&mut l.borrow_mut().surf.as_mut().unwrap().needs_map) {
                        self.unmapped = self.unmapped.saturating_sub(1);
                        if self.unmapped == 0 {
                            self.t_mapped = Some(Instant::now())
                        }
                    }
                }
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
            // while the stream has the keys an app's input method must stay asleep, or the desktop would make text of the same keys
            ("zwp_text_input_v3", n) if passing(sh) || o.borrow().loose == 1 => {
                match n {
                    "enter" => o.borrow_mut().loose = 1,
                    "leave" => o.borrow_mut().loose = 0,
                    _ => {}
                }
                return;
            }
            // all of it goes with "done", or a change in between would leave half of it with the app
            ("zwp_text_input_v3", "preedit_string" | "commit_string" | "delete_surrounding_text") => {
                return o.borrow_mut().batch.push((name.to_string(), a));
            }
            ("zwp_text_input_v3", "done") => {
                let all = std::mem::take(&mut o.borrow_mut().batch);
                if !all.is_empty() {
                    sh.told_at = Some(now());
                    note(&mut sh.told, (now(), TEXT, 1))
                }
                let half =
                    all.iter().rev().find(|e| e.0 == "preedit_string").and_then(|e| if let R::S(t) = &e.1[0] { t.clone() } else { None });
                o.borrow_mut().half = half.unwrap_or_default();
                for (n, a) in all {
                    self.down_ev(o, &n, &a)
                }
                let n = o.borrow().base;
                if let R::I(s) = a[0] {
                    a[0] = i(n + s)
                }
            }
            _ => {}
        }
        self.down_ev(o, name, &a);
    }
    /// Windows the desktop said yes to get their picture.
    pub fn map(&mut self, sh: &Shared) {
        self.free_to_map = true;
        self.maps_at = None;
        for (o, s) in std::mem::take(&mut self.maps) {
            let Some(l) = o.borrow().link.clone() else { continue };
            if o.borrow().dead || o.borrow().sid == 0 || !l.borrow().surf.as_ref().map(|s| s.needs_map).unwrap_or(false) {
                continue;
            }
            let Some(e) = self.smap.get_mut(&s) else { continue };
            e.2 = true;
            let u = e.1;
            l.borrow_mut().surf.as_mut().unwrap().acked = s;
            self.up_req(&o, "ack_configure", &[i(u)]);
            self.put(sh, &l);
            self.start_popups(sh);
            let Some(me) = l.borrow().surf.as_ref().and_then(|s| s.top.upgrade()) else { continue };
            let kids: Vec<ORef> = self
                .live
                .values()
                .filter(|k| {
                    k.borrow().iface.name == "xdg_toplevel"
                        && k.borrow().state.iter().any(|r| matches!(&r.args[..], [A::O(Some(p))] if Rc::ptr_eq(p, &me)))
                })
                .cloned()
                .collect();
            for k in kids {
                let id = me.borrow().sid;
                if me.borrow().iface.name == "xdg_toplevel" {
                    self.up_req(&k, "set_parent", &[R::Id(id)])
                }
            }
            self.unmapped = self.unmapped.saturating_sub(1);
            if self.unmapped == 0 {
                self.t_mapped = Some(Instant::now())
            }
        }
        self.drop_ghosts()
    }
    /// Screens come and go. Apps see the first one always and the others as long as they are there; which one of the desktop's it is may change.
    pub fn screens(&mut self, sh: &mut Shared) {
        if !self.ready {
            return;
        }
        let there: Vec<u32> = self.upglob.iter().filter(|g| g.1 == "wl_output").map(|g| g.0).collect();
        let regs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "wl_registry").cloned().collect();
        let known = sh.globals.iter().filter(|g| g.iface == "wl_output").count();
        for k in known..there.len().min(32) {
            sh.globals.push(Global { iface: "wl_output", ver: 4, index: k as u32, gone: true })
        }
        let mut news = vec![];
        for (n, g) in sh.globals.iter_mut().enumerate().filter(|g| g.1.iface == "wl_output") {
            let is = g.index == 0 || (g.index as usize) < there.len();
            if g.gone == is {
                g.gone = !is;
                news.push((n as u32 + 1, is, g.ver))
            }
        }
        for (n, is, ver) in news {
            for r in &regs {
                if is {
                    self.down_ev(r, "global", &[i(n), R::S(Some(b"wl_output\0".to_vec())), i(ver)])
                } else {
                    self.down_ev(r, "global_remove", &[i(n)])
                }
            }
        }
        // what the app has of a screen belongs to the one that is in its place now
        let outs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "wl_output").cloned().collect();
        for o in outs {
            let k = match &o.borrow().ctor {
                Ctor::Global(g) => sh.globals.get(*g).map(|g| g.index as usize).unwrap_or(0),
                _ => continue,
            };
            let want = there.get(k).copied().unwrap_or(0);
            if o.borrow().acks == want && o.borrow().sid != 0 {
                continue;
            }
            let on: Vec<ORef> = self
                .live
                .values()
                .filter(|x| match &x.borrow().ctor {
                    Ctor::Req(_, r) => {
                        x.borrow().iface.name == "zxdg_output_v1" && r.args.iter().any(|a| matches!(a, A::O(Some(p)) if Rc::ptr_eq(p, &o)))
                    }
                    _ => false,
                })
                .cloned()
                .collect();
            if o.borrow().sid != 0 {
                for x in on.iter().filter(|x| x.borrow().sid != 0) {
                    self.up_req(x, "destroy", &[]);
                    let s = std::mem::take(&mut x.borrow_mut().sid);
                    self.bysid.remove(&s);
                }
                self.up_req(&o, "release", &[]);
                let s = std::mem::take(&mut o.borrow_mut().sid);
                self.bysid.remove(&s);
                let was: Vec<ORef> = self
                    .live
                    .values()
                    .filter(|s| s.borrow().surf.as_ref().map(|s| s.outputs.iter().any(|x| Rc::ptr_eq(x, &o))).unwrap_or(false))
                    .cloned()
                    .collect();
                for s in was {
                    s.borrow_mut().surf.as_mut().unwrap().outputs.retain(|x| !Rc::ptr_eq(x, &o));
                    let c = o.borrow().cid;
                    self.down_ev(&s, "leave", &[R::Id(c)])
                }
            }
            if want != 0 {
                self.make(sh, &o);
                for x in &on {
                    self.make(sh, x);
                }
            }
        }
    }
    /// Reads what was copied, one text and one picture, so that it can still be pasted when the app is gone. Passwords are left alone.
    fn save(&mut self, s: &ORef, mimes: &[Vec<u8>]) {
        let has = |m: &str| mimes.iter().find(|x| x.strip_suffix(b"\0").unwrap_or(x).eq_ignore_ascii_case(m.as_bytes())).cloned();
        if mimes.iter().any(|m| {
            let m = String::from_utf8_lossy(m).to_lowercase();
            m.contains("password") || m.contains("secret")
        }) {
            return;
        }
        let text = ["text/plain;charset=utf-8", "utf8_string", "text/plain"].iter().find_map(|m| has(m));
        for m in [text, has("image/png")].into_iter().flatten() {
            use std::os::fd::FromRawFd;
            let mut p = [0i32; 2];
            if unsafe { libc::pipe2(p.as_mut_ptr(), libc::O_CLOEXEC) } != 0 {
                return;
            }
            let [r, w] = p.map(|p| unsafe { OwnedFd::from_raw_fd(p) });
            unsafe { libc::fcntl(p[0], libc::F_SETFL, libc::O_NONBLOCK) };
            self.down_ev(s, "send", &[R::S(Some(m.clone())), R::F(Rc::new(w))]);
            let from = s.borrow().seq;
            self.saving.push(Saving { file: r.into(), mime: m, from, got: vec![], since: Instant::now() })
        }
    }
    pub fn save_on(&mut self, sh: &mut Shared) {
        use std::io::{Read, Write};
        use std::os::fd::FromRawFd;
        self.saving.retain_mut(|s| {
            let mut b = [0u8; 65536];
            for _ in 0..16 {
                match s.file.read(&mut b) {
                    Ok(0) => {
                        let m = unsafe { libc::memfd_create(c"copied".as_ptr(), libc::MFD_CLOEXEC) };
                        if m >= 0 && !s.got.is_empty() {
                            let mut m = std::fs::File::from(unsafe { OwnedFd::from_raw_fd(m) });
                            if m.write_all(&s.got).is_ok() {
                                sh.out.push((from::SAVED, W::new().n(s.from).s(&s.mime), Some(Rc::new(m.into()))))
                            }
                        }
                        return false;
                    }
                    Ok(n) => s.got.extend(&b[..n]),
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => break,
                    Err(_) => return false,
                }
                if s.got.len() > SAVED {
                    return false;
                }
            }
            s.since.elapsed().as_secs() < 10
        })
    }
    fn under_pointer(&self) -> bool {
        self.live.values().any(|o| o.borrow().surf.as_ref().map(|s| s.ptr_focus).unwrap_or(false))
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
            if s.foreign {
                continue;
            }
            let devs: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == dn).cloned().collect();
            for d in devs {
                if !s.is {
                    self.down_ev(&d, "selection", &[R::Id(0)]);
                    continue;
                }
                let c = self.alloc_down();
                let ver = d.borrow().ver;
                let f = self.add(new_obj(c, sh.protos.get(on), ver, 0, Ctor::Server));
                f.borrow_mut().offer_of = Some((k, s.gen));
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
        self.give_selection(sh)
    }
    /// Chromium throws its keyboard away and asks for a new one with every word about the devices, also when nothing is new, and hears no key
    /// until the desktop gives that one the keyboard. So an app hears only of what it doesn't know, never in the middle of a change, and nothing
    /// is taken back: a desktop that goes or comes has no devices for a moment. One that is really gone just says nothing any more.
    fn tell_seat(&mut self, sh: &Shared, o: &ORef) {
        let (was, is) = (o.borrow().acks, o.borrow().acks | o.borrow().base);
        if is == was || was != 0 && passing(sh) {
            return;
        }
        o.borrow_mut().acks = is;
        self.down_ev(o, "capabilities", &[i(is)])
    }
    /// The desktop is in charge again: whatever it did with the keyboard while nobody was told counts now. Usually that is nothing.
    fn settle_focus(&mut self, sh: &mut Shared) {
        let seats: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "wl_seat").cloned().collect();
        seats.iter().for_each(|o| self.tell_seat(sh, o));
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
            self.pressed.clear();
            let Some(w) = &real else { continue };
            let c = w.borrow().cid;
            self.down_ev(&k, "enter", &[i(z), R::Id(c), R::A(vec![])]);
            let m = self.desk.iter().find_map(|h| if let Held::Mods(_, a) = h { Some(a[1..].to_vec()) } else { None });
            let m = m.unwrap_or(vec![i(0), i(0), i(sh.locks.0), i(sh.locks.1)]);
            self.down_ev(&k, "modifiers", &[vec![i(z)], m].concat())
        }
        if sh.seen.is_empty() {
            self.wake(sh)
        }
    }
    /// The desktop brings nothing more that the app has had already. Only now may its input method make text of what is typed.
    fn wake(&mut self, sh: &mut Shared) {
        self.mods_now(sh);
        let all: Vec<ORef> = self.live.values().filter(|o| o.borrow().iface.name == "zwp_text_input_v3").cloned().collect();
        for o in all {
            let there = std::mem::take(&mut o.borrow_mut().loose) == 1;
            if let (true, Some(w)) = (there, self.given()) {
                let c = w.borrow().cid;
                self.down_ev(&o, "enter", &[R::Id(c)])
            }
        }
    }
    fn hold_back(&mut self, h: Held) {
        if self.desk.len() < 4096 {
            self.desk.push(h)
        }
    }
    /// A key the desktop delivers, and nothing stands between it and the app.
    fn desk_key(&mut self, sh: &mut Shared, o: &ORef, a: &[R], x: Ev) {
        let (t, k, v) = x;
        let c = o.borrow().cid;
        if let Some((_, _, gone)) = self.copied.filter(|l| l.0 != c && l.1 == x) {
            if !gone {
                self.down_ev(o, "key", a);
                self.tap(sh, o, a, x)
            }
            return;
        }
        note(&mut sh.told, x);
        sh.told_at = Some(now());
        let was = !sh.seen.is_empty();
        let mut gone = was && had(&mut sh.seen, x);
        if was && sh.seen.is_empty() {
            self.wake(sh)
        }
        // one that came up already
        gone |= v == 0 && !self.pressed.contains(&k);
        self.copied = Some((c, x, gone));
        if sh.debug && gone {
            log(format_args!("[{} {}] not again: {x:?}", self.id, self.comm))
        }
        if gone {
            return;
        }
        self.pressed.retain(|x| *x != k);
        if v == 1 && !self.tapped(sh, x) {
            self.pressed.push(k)
        }
        if let Some(t) = self.t_swap.filter(|_| !self.key_seen) {
            self.key_seen = true;
            log(format_args!("[{} {}] first key {} ms after the apps moved", self.id, self.comm, t.elapsed().as_millis()))
        }
        let _ = t;
        self.down_ev(o, "key", a);
        self.tap(sh, o, a, x)
    }
    /// Does this letter go down and up at once? While a change is about to begin; and, soon after one, when the desktop brings it a third of a
    /// second after it was typed or later: it is behind, its next word may take just as long, and the app would repeat the letter by itself until
    /// then. Only then: a key that is held down in a game has to stay down.
    fn tapped(&self, sh: &Shared, x: Ev) -> bool {
        let soon = self.t_swap.map(|t| t.elapsed().as_secs() < 30).unwrap_or(false);
        x.2 == 1 && modifier(x.1) == 0 && (sh.taps.is_some() || soon && (300..5000).contains(&now().wrapping_sub(x.0)))
    }
    fn tap(&mut self, sh: &Shared, o: &ORef, a: &[R], x: Ev) {
        if self.tapped(sh, x) {
            self.down_ev(o, "key", &[a[0].clone(), a[1].clone(), a[2].clone(), i(0)])
        }
    }
    fn desk_mods(&mut self, sh: &mut Shared, o: &ORef, a: &[R]) {
        let q = |k: usize| if let R::I(x) = &a[k] { *x } else { 0 };
        if !sh.seen.is_empty() {
            self.said_mods = Some([q(1), q(2), q(3), q(4)]);
            return;
        }
        sh.locks = (q(3), q(4));
        self.said_mods = None;
        self.down_ev(o, "modifiers", a)
    }
    fn mods_now(&mut self, sh: &mut Shared) {
        let Some(m) = self.said_mods.take() else { return };
        sh.locks = (m[2], m[3]);
        for o in self.keyboards().into_iter().filter(|o| o.borrow().link.is_some()) {
            self.serial += 1;
            let s = self.serial;
            self.down_ev(&o, "modifiers", &[i(s), i(m[0]), i(m[1]), i(m[2]), i(m[3])])
        }
    }
    /// A change is about to begin: no letter stays down, for nobody may say when it comes up, and the app would repeat it for ever.
    pub fn taps(&mut self, sh: &mut Shared) {
        sh.taps = Some(Instant::now());
        let (up, down) = std::mem::take(&mut self.pressed).into_iter().partition(|k| modifier(*k) == 0);
        self.pressed = down;
        let up: Vec<u32> = up;
        for k in up {
            self.give(Give::Key((now(), k, 0)))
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
    /// How often this window has drawn, and how many windows are open at all: an app that asks "Save?" in a window of its own has answered, though the one
    /// that was to close stands still.
    fn drawn(&self, top: &ORef) -> (u32, usize) {
        let (mut n, mut open) = (0, 0);
        for o in self.live.values() {
            let o = o.borrow();
            let Some((s, t)) = o.surf.as_ref().and_then(|s| Some((s, s.top.upgrade()?))) else { continue };
            open += s.mapped as usize;
            if Rc::ptr_eq(&t, top) {
                n = s.commits
            }
        }
        (n, open)
    }
    /// The desktop has ended the connection of many apps because of one window. That window is asked to close, and its name and class are told for ending
    /// the app, but only when it is certain which one it was: the desktop has said so; there is no other; or it was just asked to close and has not even
    /// drawn since. Else nothing happens to any window (a terminal closes at once when it is asked to), and the person hears of it: two empty words.
    pub fn meant(&mut self) -> Option<(String, String)> {
        let of = |s: &ORef| s.borrow().surf.as_ref().and_then(|s| s.top.upgrade());
        let hit = self.hit.take().and_then(|o| if o.borrow().surf.is_some() { of(&o) } else { Some(o) });
        let mut tops = self.live.values().filter(|o| o.borrow().surf.as_ref().is_some_and(|s| s.mapped)).filter_map(of);
        let only = tops.next().filter(|_| tops.next().is_none());
        drop(tops);
        let asked = self.close_at.take().filter(|c| c.1.elapsed().as_secs() < 90);
        let hung = asked.as_ref().is_some_and(|c| c.1.elapsed().as_secs() < 15 && self.drawn(&c.0).0 == c.2.0 && self.drawn(&c.0).1 <= c.2.1);
        let t = hit.or(only).or(asked.filter(|_| hung).map(|c| c.0)).filter(|t| !t.borrow().dead && t.borrow().iface.name == "xdg_toplevel");
        let Some(t) = t else {
            log(format_args!("[{} {}] nobody knows which window's app was to end: nothing is done", self.id, self.comm));
            return Some(Default::default());
        };
        self.down_ev(&t, "close", &[]);
        let b = t.borrow();
        Some((word(&b, "set_title"), word(&b, "set_app_id")))
    }
    pub fn used_last(&self) -> Option<(Instant, String)> {
        let o = self.lately()?;
        let b = o.borrow();
        let s = b.surf.as_ref()?;
        let t = s.top.upgrade()?;
        let t = t.borrow();
        // the app's own time: a window that had the keyboard for no time at all has a newer one, and was not used
        Some((self.focus_at?, format!("{}\t{}", word(&t, "set_app_id"), word(&t, "set_title"))))
    }
    /// The names its windows have for themselves.
    pub fn apps(&self) -> Vec<String> {
        let mut v: Vec<String> =
            self.live.values().filter(|o| o.borrow().iface.name == "xdg_toplevel").map(|o| word(&o.borrow(), "set_app_id")).collect();
        v.sort();
        v.dedup();
        v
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
    /// A key of the stream, for the window that had the keyboard before the change.
    pub fn stream(&mut self, sh: &mut Shared, x: Ev) {
        self.feed(sh, x);
        self.proven(sh)
    }
    fn feed(&mut self, sh: &mut Shared, x: Ev) {
        let Some(f) = &mut sh.feed else { return };
        if x.1 >= HAND {
            // before the new desktop is there it was for the one before
            if x.2 == 1 && sh.arrived.is_some() && !f.hand(x.1) {
                self.end_feed(sh)
            }
            return;
        }
        if sh.until.map(|u| later(x.0, u.0)).unwrap_or(false) {
            return self.end_feed(sh);
        }
        let mut out = vec![];
        let on = f.stream(x, &mut sh.locks, &mut out);
        for g in out {
            self.give(g)
        }
        if on.is_none() {
            self.end_feed(sh)
        }
    }
    /// The new desktop has shown that it reads the keyboard: from that key on it is the one.
    fn proven(&mut self, sh: &mut Shared) {
        let keys = self.desk.iter().filter_map(|h| if let Held::Key(_, _, x) = h { Some(x) } else { None });
        if sh.arrived.is_some() && sh.feed.as_ref().map(|f| f.proven(keys)).unwrap_or(false) {
            self.end_feed(sh)
        }
    }
    /// The stream ends here, and what waited from the desktop counts, but for what the app has had. What was typed while the desktop had taken the
    /// keyboard is for nobody: it may have been typed into the desktop itself.
    pub fn end_feed(&mut self, sh: &mut Shared) {
        if let Some(f) = &mut sh.feed {
            f.kept.clear()
        }
        self.feed_ends(sh)
    }
    /// The same, but that goes to the window that has the keyboard now.
    fn feed_ends(&mut self, sh: &mut Shared) {
        let Some(f) = sh.feed.take() else { return };
        log(format_args!("[{} {}] {} keys came past the desktops", self.id, self.comm, f.count));
        let end = f.end();
        self.pressed.clear();
        for k in &f.down {
            if f.held.contains(k) {
                self.pressed.push(*k)
            } else {
                self.give(Give::Key((now(), *k, 0)))
            }
        }
        if !f.down.is_empty() {
            let m = self.pressed.iter().fold(0, |m, k| m | modifier(*k));
            self.give(Give::Mods(m, sh.locks))
        }
        sh.seen = f.seen;
        sh.told_at = Some(now());
        sh.seen_at = Some(Instant::now());
        self.desktop_again(sh);
        // what was typed while no window had the keyboard goes to the one that has it now
        let w = W::new().n(end as u64).l(&f.kept, |w, k| w.n(k.0 as u64).n(k.1 as u64).n(k.2 as u64));
        sh.out.push((from::STOP_KEYS, w, None))
    }
    /// A program that came after the change asks something: what was typed since the desktop took the keyboard away is for that one.
    pub fn asked(&mut self, sh: &mut Shared) {
        if sh.feed.as_ref().is_some_and(|f| f.taken.is_some()) {
            self.feed_ends(sh)
        }
    }
    /// Another app had the stream, up to that key.
    pub fn over(&mut self, sh: &mut Shared, end: u32, kept: Vec<Ev>) {
        if !passing(sh) {
            return;
        }
        self.desk.retain(|h| !matches!(h, Held::Key(_, _, x) if !later(x.0, end)));
        if self.given().is_none() || sh.stays {
            // a window that had the keyboard for a moment in between: the app is told of no keyboard, so it gets no key either
            self.desk.clear();
            return self.desktop_again(sh);
        }
        // the desktop took the keyboard from the one before and gave it to this one: what it told nobody in between, in the order it was typed
        let desk = std::mem::take(&mut self.desk);
        self.desktop_again(sh);
        let mut f = Feed::new(end, 0, &Default::default(), std::mem::take(&mut self.pressed), now());
        f.said = self.mods;
        let first = desk.iter().find_map(|h| if let Held::Key(_, _, x) = h { Some(*x) } else { None });
        let mut out = vec![];
        for x in kept.into_iter().take_while(|x| first.map(|y| *x != y && !later(x.0, y.0)).unwrap_or(true)) {
            if f.stream(x, &mut sh.locks, &mut out).is_none() {
                break;
            }
        }
        for g in out {
            self.give(g)
        }
        self.pressed = f.down;
        // what the desktop may still bring of them has been given
        if first.is_none() {
            sh.seen = f.seen;
            sh.seen_at = Some(Instant::now())
        }
        self.told_late(sh, desk)
    }
    fn desktop_again(&mut self, sh: &mut Shared) {
        sh.passing = None;
        sh.taps = None;
        sh.until = None;
        self.settle_focus(sh);
        let desk = std::mem::take(&mut self.desk);
        self.told_late(sh, desk)
    }
    fn told_late(&mut self, sh: &mut Shared, desk: Vec<Held>) {
        for h in desk {
            match h {
                _ if sh.stays => {}
                Held::Key(o, a, x) => self.desk_key(sh, &o, &a, x),
                Held::Mods(o, a) => self.desk_mods(sh, &o, &a),
            }
        }
    }
    /// A click or a touch in the new desktop: the person has chosen where they are.
    fn elsewhere(&mut self, sh: &mut Shared, t: u32, here: fn(&Surf) -> bool) {
        if !passing(sh) || sh.stays || sh.arrived.is_none() {
            return;
        }
        if sh.feed.is_none() {
            return sh.out.push((from::STOP_KEYS, W::new().n(t as u64).n(0), None));
        }
        if !self.typed_into().and_then(|w| w.borrow().surf.as_ref().map(|s| here(s))).unwrap_or(false) {
            self.until(sh, t)
        }
    }
    /// What was typed until then is this app's.
    pub fn until(&mut self, sh: &mut Shared, t: u32) {
        match &sh.feed {
            Some(f) if later(f.end(), t) => self.end_feed(sh),
            Some(_) if sh.until.is_none() => sh.until = Some((t, Instant::now())),
            _ => {}
        }
    }
    /// Limits of its own, whatever happened to the keeper or the controller.
    pub fn overdue(&mut self, sh: &mut Shared) {
        self.proven(sh);
        // the controller takes the keyboard back from a window that only comes late, at once: who still has it is to keep it
        let long = sh.came.map(|t| (ASKS..PASSING as u32).contains(&now().wrapping_sub(t))).unwrap_or(false);
        if sh.new && passing(sh) && sh.feed.is_none() && long && self.given().is_some() {
            sh.out.push((from::ASKS, W::new(), None))
        }
        let ms = |t: &Option<Instant>| t.map(|t| t.elapsed().as_millis()).unwrap_or(0);
        // the person sees the new desktop by now, and it has not given the keyboard to the window
        if let Some(f) = sh.feed.as_mut().filter(|f| !f.agreed && f.taken.is_none() && ms(&sh.arrived) > CALM) {
            f.take();
        }
        if sh.feed.as_ref().map(|f| ms(&f.taken) > TAKEN).unwrap_or(false) {
            self.feed_ends(sh)
        }
        if sh.until.map(|u| u.1.elapsed().as_millis() > TAKEN).unwrap_or(false) {
            self.end_feed(sh)
        }
        if ms(&sh.arrived) > if sh.feed.is_some() { FEED } else { FEED + 3000 } || ms(&sh.passing) > PASSING {
            sh.arrived = None;
            self.end_feed(sh);
            if passing(sh) {
                self.over(sh, now(), vec![])
            }
        }
        if ms(&sh.taps) > PASSING {
            sh.taps = None
        }
        if ms(&sh.seen_at) > KEYS as u128 {
            sh.seen_at = None;
            sh.seen.clear();
            self.wake(sh)
        }
        forget(&mut sh.told, now())
    }
    fn give(&mut self, g: Give) {
        for o in self.keyboards() {
            if o.borrow().link.as_ref().map(|s| s.borrow().dead).unwrap_or(true) {
                continue;
            }
            self.serial += 1;
            let s = self.serial;
            match g {
                Give::Key((t, k, v)) => self.down_ev(&o, "key", &[i(s), i(t), i(k), i(v)]),
                Give::Mods(m, (l, g)) => self.down_ev(&o, "modifiers", &[i(s), i(m), i(0), i(l), i(g)]),
            }
        }
    }
    /// To the source of something copied, by the number the keeper knows it under.
    pub fn source_ev(&mut self, n: u64, name: &str, a: &[R]) {
        if name == "cancelled" {
            self.owns.iter_mut().filter(|w| w.0 == n).for_each(|w| *w = Default::default())
        }
        let Some(o) = self.live.get(&n).cloned() else { return };
        if matches!(o.borrow().iface.name, "wl_data_source" | "zwp_primary_selection_source_v1") {
            self.down_ev(&o, name, a)
        }
    }
}

/// Is this process in no sandbox? Only a clear answer counts: what can't be read is in one. Flatpak, Snap, Luma's own kinds, and whatever has another root.
/// Mutter asks the same (meta-wayland-client-process.c); the other desktops see only this program and go by its answer.
pub fn unconfined(w: &Who) -> bool {
    // read between two looks at the process: a number alone may be another's by now
    w.process().is_some() && host(w.pid) && w.process().is_some()
}
fn host(pid: i32) -> bool {
    use std::os::unix::fs::MetadataExt;
    let at = |n: &str| format!("/proc/{pid}/{n}");
    let none = |p: String| matches!(std::fs::symlink_metadata(p), Err(e) if e.kind() == std::io::ErrorKind::NotFound);
    let Ok(label) = std::fs::read_to_string(at("attr/current")).or_else(|e| if e.raw_os_error() == Some(libc::EINVAL) { Ok(String::new()) } else { Err(e) })
    else {
        return false;
    };
    let Ok(group) = std::fs::read_to_string(at("cgroup")) else { return false };
    let Ok(exe) = std::fs::read_link(at("exe")) else { return false };
    // the D-Bus proxy of an app in a box runs on the host
    let proxy = exe.file_name().is_none_or(|n| n.to_string_lossy().contains("-dbus-proxy"));
    let boxed = label.starts_with("snap.") || label.contains(":luma_application.process:") || group.contains("/app-luma-") || group.contains("/app-flatpak-");
    // the second look at the root: a program whose first thread has ended has none any more, and would have no .flatpak-info either
    let ours = || match (std::fs::metadata(at("root/")), std::fs::metadata("/")) {
        (Ok(a), Ok(b)) => (a.dev(), a.ino()) == (b.dev(), b.ino()),
        _ => false,
    };
    !boxed && !proxy && ours() && none(at("root/.flatpak-info")) && ours()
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
        "set_modal" | "unset_modal" => &["set_modal", "unset_modal"],
        "set_aspect_ratio" | "unset_aspect_ratio" => &["set_aspect_ratio", "unset_aspect_ratio"],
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
