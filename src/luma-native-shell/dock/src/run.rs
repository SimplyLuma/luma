//! The Dock at work: its surfaces, the pointer, the finger, the keys, and what it tells the shell.
use crate::model::*;
use crate::view::{View, CARRY_ROOM, ROOM};
use luma_piece::link::Link;
use luma_piece::look::*;
use luma_piece::motion::{now_ms, Tween};
use luma_piece::paint::{Picture, Rect};
use luma_piece::wl::{ready, wait, Busy, Sheet};
use serde_json::{json, Value};
use std::os::fd::{AsFd, AsRawFd};
use std::sync::atomic::Ordering;
use luma_piece::wl::wayland_client::globals::{registry_queue_init, GlobalListContents};
use luma_piece::wl::wayland_client::protocol::{
    wl_buffer::{self, WlBuffer}, wl_callback::{self, WlCallback}, wl_compositor::WlCompositor, wl_display::WlDisplay, wl_keyboard::{self, WlKeyboard}, wl_output::{self, WlOutput}, wl_pointer::{self, WlPointer},
    wl_region::WlRegion, wl_registry, wl_seat::{self, WlSeat}, wl_shm::WlShm, wl_shm_pool::WlShmPool, wl_subcompositor::WlSubcompositor, wl_subsurface::WlSubsurface, wl_surface::WlSurface, wl_touch::{self, WlTouch},
};
use luma_piece::wl::wayland_client::{delegate_noop, Connection, Dispatch, QueueHandle, WEnum};
use luma_piece::wl::wayland_protocols::wp::fractional_scale::v1::client::{wp_fractional_scale_manager_v1::WpFractionalScaleManagerV1, wp_fractional_scale_v1::{self, WpFractionalScaleV1}};
use luma_piece::wl::wayland_protocols::wp::viewporter::client::{wp_viewport::WpViewport, wp_viewporter::WpViewporter};
use luma_piece::wl::wayland_protocols_wlr::layer_shell::v1::client::{zwlr_layer_shell_v1::{Layer, ZwlrLayerShellV1}, zwlr_layer_surface_v1::{self, Anchor, KeyboardInteractivity, ZwlrLayerSurfaceV1}};

const DRAG_START: f32 = 8.;
const LONG_PRESS: f64 = 500.;
const LABEL_SHOW: f32 = 150.;
const LABEL_HIDE: f32 = 100.;
const LAUNCH_SCALE: f32 = 3.;
const LAUNCH_TIME: f32 = 250.;

/// Something is held down on an app.
struct Press {
    id: String,
    at: (f32, f32),
    since: f64,
    touch: bool,
    carrying: bool,
}

struct Dock {
    qh: QueueHandle<Dock>,
    display: WlDisplay,
    compositor: WlCompositor,
    shm: WlShm,
    shell: ZwlrLayerShellV1,
    outputs: Vec<(WlOutput, String)>,
    root: Sheet,
    layer: Option<ZwlrLayerSurfaceV1>,
    apps: Sheet,
    label: Sheet,
    label_place: WlSubsurface,
    hand: Sheet,
    hand_place: WlSubsurface,
    pointer: Option<WlPointer>,
    touch: Option<WlTouch>,
    keyboard: Option<WlKeyboard>,

    model: Model,
    view: View,
    unpin: String,
    output: String,
    /// The island on its monitor: where it was, where it goes, how far it is.
    from: Rect,
    goal: Rect,
    way: Tween,
    /// The surfaces' box on the monitor: the island's way plus room for shadow.
    outside: Rect,
    shown: bool,
    placed: bool,
    configured: bool,
    drawn: bool,
    waiting: bool,
    dirty: bool,
    dirty_island: bool,

    at: Option<(f32, f32)>,
    press: Option<Press>,
    label_due: Option<f64>,
    label_of: Option<String>,
    /// The label's picture and how much of it is seen; the shell shows a preview in its stead (`quiet`).
    label_art: Option<(Vec<u32>, usize, usize)>,
    label_seen: Tween,
    label_warm: f64,
    /// An icon that grows and fades as its app starts.
    zoom: Option<(Vec<u32>, usize, Rect, Tween)>,
    screen: (f32, f32),
    floating: bool,
    told_length: f32,
    debug: bool,
}

pub fn run() {
    // The shell says everything as it starts the Dock, and is busy itself for a while after: hear it
    // first and have the tiles ready, so that nothing is left to do once the shell can answer.
    let debug = std::env::var_os("LUMA_PIECE_DEBUG").is_some();
    let mark = |what: &str| if debug { eprintln!("piece {:.0} {what}", now_ms()) };
    mark("born");
    let mut link = Link::default();
    let mut early = vec![];
    while !early.iter().any(|m: &Value| m["t"] == "items") && ready(0, 100) {
        match link.read() {
            Some(messages) => early.extend(messages),
            None => return,
        }
    }
    // The first picture is right at once on the monitor's own scale, the compositor says it only later.
    let k = early.iter().find_map(|m| m["scale"].as_f64()).unwrap_or(1.) as f32;
    early.iter().filter(|m| m["t"] == "items").for_each(|m| View::warm(&apps_of(m), k));
    mark("tiles");
    let Ok(connection) = Connection::connect_to_env() else { return eprintln!("luma-dock: no compositor") };
    let (globals, mut queue) = registry_queue_init::<Dock>(&connection).expect("a registry");
    mark("registry");
    let qh = queue.handle();
    let compositor: WlCompositor = globals.bind(&qh, 4..=6, ()).expect("wl_compositor");
    let subcompositor: WlSubcompositor = globals.bind(&qh, 1..=1, ()).expect("wl_subcompositor");
    let shm: WlShm = globals.bind(&qh, 1..=1, ()).expect("wl_shm");
    let Ok(shell) = globals.bind::<ZwlrLayerShellV1, _, _>(&qh, 3..=5, ()) else { return eprintln!("luma-dock: the compositor has no layer-shell") };
    let _seat: Result<WlSeat, _> = globals.bind(&qh, 5..=8, ());
    let viewporter: Option<WpViewporter> = globals.bind(&qh, 1..=1, ()).ok();
    let scales: Option<WpFractionalScaleManagerV1> = globals.bind(&qh, 1..=1, ()).ok();
    let outputs = globals.contents().with_list(|list| list.iter().filter(|g| g.interface == "wl_output").map(|g| (g.name, g.version)).collect::<Vec<_>>());
    let outputs = outputs.into_iter().map(|(name, version)| (globals.registry().bind::<WlOutput, _, _>(name, version.min(4), &qh, ()), String::new())).collect();

    let sheet = |lasting| {
        let surface = compositor.create_surface(&qh, ());
        let viewport = viewporter.as_ref().map(|v| v.get_viewport(&surface, &qh, ()));
        Sheet::new(surface, viewport, lasting)
    };
    let (root, apps, label, hand) = (sheet(false), sheet(true), sheet(false), sheet(false));
    if let Some(s) = &scales {
        s.get_fractional_scale(&root.surface, &qh, ());
    }
    let nothing = compositor.create_region(&qh, ());
    let [apps_place, label_place, hand_place] = [&apps, &label, &hand].map(|s| {
        let place = subcompositor.get_subsurface(&s.surface, &root.surface, &qh, ());
        place.set_desync();
        place
    });
    for s in [&root, &label, &hand] {
        s.surface.set_input_region(Some(&nothing));
    }
    let inner = (ROOM - 12.) as i32;
    apps_place.set_position(inner, inner);

    let mut dock = Dock {
        qh, display: connection.display(), compositor, shm, shell, outputs, root, layer: None, apps, label, label_place, hand, hand_place, pointer: None, touch: None, keyboard: None,
        model: Model::default(), view: View::new(), unpin: "Unpin".into(), output: String::new(),
        from: Rect::default(), goal: Rect::default(), way: Tween::at(1.), outside: Rect::default(), shown: true, placed: false, configured: false, drawn: false, waiting: false, dirty: false, dirty_island: true,
        at: None, press: None, label_due: None, label_of: None, label_art: None, label_seen: Tween::at(0.), label_warm: 0., zoom: None, screen: (0., 0.), floating: false, told_length: -1., debug,
    };
    // The monitors' names take another round trip: only worth it when there is a choice.
    if dock.outputs.len() > 1 {
        queue.roundtrip(&mut dock).ok();
    }
    dock.view.k = k;
    early.iter().for_each(|m| dock.hear(m));
    let fd = connection.as_fd().as_raw_fd();
    loop {
        if queue.dispatch_pending(&mut dock).is_err() {
            return;
        }
        dock.on_time();
        dock.paint();
        if queue.flush().is_err() {
            return;
        }
        let Some(guard) = queue.prepare_read() else { continue };
        let (wayland, shell) = wait(fd, dock.next_due());
        if wayland {
            if guard.read().is_err() {
                return;
            }
        } else {
            drop(guard);
        }
        if shell {
            match link.read() {
                Some(messages) => messages.iter().for_each(|m| dock.hear(m)),
                None => return,
            }
        }
    }
}

fn apps_of(m: &Value) -> Vec<App> {
    m["apps"].as_array().into_iter().flatten().filter_map(App::read).collect()
}

impl Dock {
    fn thickness(&self) -> f32 {
        DOCK_TILE + 2. * DOCK_PADDING
    }
    fn along_of(&self, r: Rect) -> f32 {
        if self.view.edge.vertical() { r.h } else { r.w }
    }
    fn inner(&self) -> f32 {
        self.along_of(self.goal) - 2. * self.view.pad
    }
    fn overflow(&self) -> f32 {
        (self.model.layout().length - self.inner()).max(0.)
    }

    // ---- what the shell says

    fn hear(&mut self, m: &Value) {
        let now = now_ms();
        if self.debug {
            eprintln!("piece {now:.0} hears {m}");
        }
        match m["t"].as_str() {
            Some("look") => {
                self.view.look = treatment(m["treatment"].as_str().unwrap_or("dark"));
                self.view.rtl = m["rtl"] == true;
                self.view.motion = m["motion"] != false;
                if let Some(words) = m["unpin"].as_str() {
                    self.unpin = words.into();
                }
                self.dirty = true;
                self.dirty_island = true;
            }
            Some("items") => {
                self.model.apps = apps_of(m);
                if self.press.as_ref().is_some_and(|p| !self.model.apps.iter().any(|a| a.id == p.id)) {
                    self.let_go();
                }
                self.follow(now);
            }
            Some("place") => self.place(m, now),
            Some("shown") => {
                self.shown = m["shown"] != false;
                if self.shown {
                    self.dirty = true;
                    self.dirty_island = true;
                } else {
                    self.hide_label();
                    self.apps.hide();
                    self.apps.free();
                    self.root.hide();
                    self.configured = false;
                    self.drawn = false;
                    self.layer.take().inspect(|l| l.destroy());
                }
                self.settle();
            }
            Some("over") => {
                // Something of the shell's own is dragged over the Dock (from the app grid).
                let slot = m["at"].as_f64().map(|at| self.model.slot(at as f32 - self.view.pad + self.view.scroll));
                self.model.carry = slot.map(|slot| Carry { id: m["id"].as_str().unwrap_or_default().into(), slot: Some(slot) });
                self.follow(now);
                if let (Some(slot), true) = (slot, m["drop"] == true) {
                    self.model.carry = None;
                    let id = m["id"].as_str().unwrap_or_default();
                    Link::send(json!({"t": "pin", "id": id, "pos": self.model.stored_slot(id, slot)}));
                    self.follow(now);
                }
            }
            Some("label") => {
                // An app with windows: the shell has no preview to show for it now.
                if self.view.hover.as_deref() == m["id"].as_str() && self.view.hover.is_some() && self.press.is_none() {
                    self.label_due = Some(if m["now"] == true || self.warm(now) { now } else { now + LABEL_DELAY as f64 });
                }
            }
            Some("quiet") => self.hide_label(),
            Some("launch") => self.launch(m["id"].as_str().unwrap_or_default(), now),
            Some("focus") => {
                let first = self.model.apps.first().map(|a| a.id.clone());
                self.focus(first);
            }
            _ => {}
        }
    }

    /// Takes the model over into the picture and tells the shell how long the Dock would like to be.
    fn follow(&mut self, now: f64) {
        self.view.follow(&self.model, now, !self.drawn);
        self.view.scroll = self.view.scroll.clamp(0., self.overflow());
        self.dirty = true;
        let length = self.model.layout().length + 2. * DOCK_PADDING;
        if length != self.told_length {
            self.told_length = length;
            Link::send(json!({"t": "size", "length": length, "thickness": self.thickness()}));
        }
    }

    fn place(&mut self, m: &Value, now: f64) {
        let n = |k: &str| m[k].as_f64().unwrap_or(0.) as f32;
        let mut goal = Rect::new(n("x"), n("y"), n("w"), n("h"));
        let edge = Edge::read(m["edge"].as_str().unwrap_or("bottom"));
        if m["fit"] == true {
            // The place of an earlier day: as long as today's apps need, held where it was anchored.
            let length = self.model.layout().length + 2. * DOCK_PADDING + 2.;
            let share = match m["anchor"].as_str() { Some("start") => 0., Some("end") => 1., _ => 0.5 };
            let (at, had) = if edge.vertical() { (&mut goal.y, &mut goal.h) } else { (&mut goal.x, &mut goal.w) };
            *at = (*at + (*had - length) * share).round();
            *had = length;
        }
        let output = m["output"].as_str().unwrap_or_default().to_string();
        if let Some(s) = m["screen"].as_array().filter(|s| s.len() == 2) {
            self.screen = (s[0].as_f64().unwrap_or(0.) as f32, s[1].as_f64().unwrap_or(0.) as f32);
        }
        let turned = edge != self.view.edge || output != self.output;
        self.view.edge = edge;
        self.view.island = m["island"] != false;
        if let Some(r) = m["radii"].as_array().filter(|r| r.len() == 4) {
            self.view.radii = std::array::from_fn(|i| r[i].as_f64().unwrap_or(0.) as f32);
        }
        if output != self.output {
            self.output = output;
            self.layer.take().inspect(|l| l.destroy());
            self.configured = false;
        }
        if goal.w < 1. || goal.h < 1. {
            return;
        }
        let here = self.island(now);
        let glide = self.placed && self.drawn && !turned && self.view.motion && m["animate"] != false;
        self.from = if glide { here } else { goal };
        self.goal = goal;
        self.view.pad = ((if edge.vertical() { goal.w } else { goal.h } - DOCK_TILE) / 2.).max(0.);
        self.way = Tween::at(if glide { 0. } else { 1. });
        self.way.go(1., MOTION_ITEM, now);
        self.placed = true;
        self.dirty_island = true;
        self.dirty = true;
        self.view.scroll = self.view.scroll.clamp(0., self.overflow());
        self.settle();
        self.tell_boxes();
    }

    /// Where the apps are, for windows that shrink into them.
    fn tell_boxes(&self) {
        let boxes: serde_json::Map<String, Value> = self.model.apps.iter().zip(self.view.boxes(&self.model, self.inner())).map(|(a, b)| (a.id.clone(), json!([b.x, b.y, b.w, b.h]))).collect();
        Link::send(json!({"t": "boxes", "boxes": boxes}));
    }

    fn island(&self, now: f64) -> Rect {
        let t = self.way.get(now);
        let mix = |a: f32, b: f32| a + (b - a) * t;
        Rect::new(mix(self.from.x, self.goal.x), mix(self.from.y, self.goal.y), mix(self.from.w, self.goal.w), mix(self.from.h, self.goal.h))
    }

    /// Gives the surfaces the box the island needs on its way, or at rest.
    fn settle(&mut self) {
        if !self.shown || !self.placed {
            return;
        }
        let way = if self.way.done(now_ms()) { self.goal } else { self.from.union(self.goal) };
        let outside = way.grow(ROOM).round();
        if self.layer.is_none() {
            let output = self.outputs.iter().find(|o| o.1 == self.output).map(|o| &o.0);
            let layer = self.shell.get_layer_surface(&self.root.surface, output, Layer::Overlay, "luma-dock".into(), &self.qh, ());
            layer.set_anchor(Anchor::Top | Anchor::Left);
            layer.set_exclusive_zone(-1);
            self.layer = Some(layer);
        } else if outside == self.outside {
            return;
        }
        self.outside = outside;
        if let Some(layer) = &self.layer {
            layer.set_size(outside.w as u32, outside.h as u32);
            layer.set_margin(outside.y as i32, 0, 0, outside.x as i32);
        }
        self.configured = false;
        self.root.surface.commit();
    }

    // ---- pictures

    fn paint(&mut self) {
        self.root.tidy();
        self.label.tidy();
        self.hand.tidy();
        if self.floating && !self.dirty && !self.waiting && self.configured && self.shown {
            // Only what floats beside the island changes: the island and its apps stay as they are.
            let now = now_ms();
            self.waiting = self.float(now);
            if self.waiting {
                self.apps.surface.frame(&self.qh, ());
                self.apps.surface.commit();
            }
            self.root.surface.commit();
        }
        if !self.dirty || self.waiting || !self.configured || !self.shown {
            return;
        }
        let now = now_ms();
        self.dirty = false;
        let k = self.view.k;
        let island = self.island(now);
        let arrived = self.way.done(now);
        let inside = |origin: f32| island.shift(-self.outside.x - origin, -self.outside.y - origin).scale(k).round();
        let whole = (self.outside.w as i32, self.outside.h as i32);
        if self.dirty_island || !arrived {
            let b = inside(0.);
            self.root.draw(&self.shm, &self.qh, whole, k, None, |c| self.view.draw_island(c, b));
            let region = self.compositor.create_region(&self.qh, ());
            let r = island.shift(-self.outside.x - ROOM + 12., -self.outside.y - ROOM + 12.);
            region.add(r.x as i32, r.y as i32, r.w.ceil() as i32, r.h.ceil() as i32);
            self.apps.surface.set_input_region(Some(&region));
            region.destroy();
            self.dirty_island = !arrived;
        }
        let margin = 2 * (ROOM as i32 - 12);
        let b = inside(ROOM - 12.);
        let overflow = self.overflow() > 0.;
        let view = &mut self.view;
        self.apps.draw(&self.shm, &self.qh, (whole.0 - margin, whole.1 - margin), k, None, |c| view.draw_apps(c, b, overflow, now));
        let moving = self.view.moving(now) || !arrived;
        let floats = self.floating && self.float(now);
        if moving || floats {
            self.dirty = moving;
            self.waiting = true;
            self.apps.surface.frame(&self.qh, ());
        }
        if !moving && self.from != self.goal {
            self.from = self.goal;
            self.settle();
        }
        self.apps.surface.commit();
        self.root.surface.commit();
        if !self.drawn {
            self.drawn = true;
            self.display.sync(&self.qh, Seen);
        }
    }

    /// Puts the label beside the island, centred on `anchor` (in the island), never off the screen's
    /// way: the shell's own rule is centred, this one ends with the island at its ends.
    fn show_label(&mut self, words: &str, anchor: Rect) {
        let k = self.view.k;
        let (px, w, h, pill) = self.view.label(words);
        let (size, pill) = ((w as f32 / k, h as f32 / k), pill.scale(1. / k));
        let island = self.goal.shift(-self.outside.x, -self.outside.y);
        let (cx, cy) = (island.x + anchor.x + anchor.w / 2., island.y + anchor.y + anchor.h / 2.);
        let gap = DOCK_SURFACE_GAP;
        let (x, y) = match self.view.edge {
            Edge::Bottom => (cx - pill.w / 2., island.y - gap - pill.h),
            Edge::Top => (cx - pill.w / 2., island.y + island.h + gap),
            Edge::Left => (island.x + island.w + gap, cy - pill.h / 2.),
            Edge::Right => (island.x - gap - pill.w, cy - pill.h / 2.),
        };
        self.label_place.set_position((x - pill.x).round() as i32, (y - pill.y).round() as i32);
        let _ = size;
        let now = now_ms();
        self.label_art = Some((px, w, h));
        self.label_seen = Tween::at(if self.view.motion { 0. } else { 1. });
        self.label_seen.go(1., LABEL_SHOW, now);
        self.floating = true;
    }

    fn warm(&self, now: f64) -> bool {
        self.label_of.is_some() || now < self.label_warm
    }

    /// Draws the label and the growing icon; true while one of them is on its way.
    fn float(&mut self, now: f64) -> bool {
        let k = self.view.k;
        let mut moving = false;
        if let Some((px, w, h)) = &self.label_art {
            let seen = self.label_seen.get(now);
            if seen <= 0. && self.label_seen.to == 0. {
                self.label_art = None;
                self.label.hide();
            } else {
                let logical = ((*w as f32 / k).round() as i32, (*h as f32 / k).round() as i32);
                self.label.draw(&self.shm, &self.qh, logical, k, None, |c| {
                    c.clear();
                    c.picture(Picture { px, w: *w, h: *h }, 0, 0, seen, 0.);
                });
                self.label.surface.commit();
                moving |= !self.label_seen.done(now) || self.label_seen.to == 0.;
            }
        }
        if let Some((px, side, at, way)) = &self.zoom {
            let t = way.get(now);
            if way.done(now) {
                self.zoom = None;
                self.hand.hide();
            } else {
                // Three times its size, and never over the monitor's edge.
                let whole = (at.w * LAUNCH_SCALE).round();
                let (sx, sy) = (at.x + (at.w - whole) / 2., at.y + (at.h - whole) / 2.);
                let kept = |v: f32, room: f32| if room > whole { v.clamp(0., room - whole) } else { v };
                let (x, y) = (sx + (kept(sx, self.screen.0) - sx) * t, sy + (kept(sy, self.screen.1) - sy) * t);
                self.hand_place.set_position((x - self.outside.x).round() as i32, (y - self.outside.y).round() as i32);
                let now_side = (at.w + (whole - at.w) * t) * k;
                let b = Rect::new((whole * k - now_side) / 2., (whole * k - now_side) / 2., now_side, now_side);
                self.hand.draw(&self.shm, &self.qh, (whole as i32, whole as i32), k, None, |c| {
                    c.clear();
                    c.picture_in(Picture { px, w: *side, h: *side }, b, 1. - t);
                });
                self.hand.surface.commit();
                moving = true;
            }
        }
        self.floating = moving;
        moving
    }

    fn launch(&mut self, id: &str, now: f64) {
        if !self.view.motion || self.press.as_ref().is_some_and(|p| p.carrying) {
            return;
        }
        let at = self.app_box(id).shift(self.goal.x, self.goal.y);
        if let (Some((px, side)), true) = (self.view.carried(id, 1.), at.w > 0.) {
            let mut way = Tween::at(0.);
            way.go(1., LAUNCH_TIME, now);
            let room = CARRY_ROOM;
            self.zoom = Some((px, side, at.grow(room), way));
            self.floating = true;
        }
    }

    fn hide_label(&mut self) {
        self.label_due = None;
        if self.label_of.take().is_some() {
            let now = now_ms();
            self.label_warm = now + LABEL_DELAY as f64;
            self.label_seen.go(0., if self.view.motion { LABEL_HIDE } else { 0. }, now);
            self.floating = true;
        }
    }

    // ---- the hand

    fn on_island(&self, at: (f32, f32)) -> (f32, f32) {
        // Pointer places come relative to the strip of apps; the island starts inside it.
        (at.0 - self.goal.x + self.outside.x + ROOM - 12., at.1 - self.goal.y + self.outside.y + ROOM - 12.)
    }

    fn under(&self) -> Option<usize> {
        let (x, y) = self.on_island(self.at?);
        let inside = Rect::new(0., 0., self.goal.w, self.goal.h).contains(x, y);
        inside.then(|| self.model.hit(self.view.along(x, y, self.inner()))).flatten()
    }

    fn app_box(&self, id: &str) -> Rect {
        let i = self.model.apps.iter().position(|a| a.id == id);
        i.and_then(|i| self.view.boxes(&self.model, self.inner()).get(i).copied()).unwrap_or_default()
    }

    fn ask(&self, what: &str, id: &str, how: &str) {
        let b = self.app_box(id);
        Link::send(json!({"t": what, "id": id, "how": how, "box": [b.x, b.y, b.w, b.h]}));
    }

    fn moved(&mut self) {
        let now = now_ms();
        let Some(at) = self.at else { return };
        let (room, vertical) = (self.overflow(), self.view.edge.vertical());
        let too_long = room > 0.;
        if let Some(p) = &mut self.press {
            if !p.carrying && (at.0 - p.at.0).hypot(at.1 - p.at.1) > DRAG_START {
                let movable = self.model.apps.iter().any(|a| a.id == p.id && a.movable);
                if p.touch && too_long {
                    // A finger on a Dock that is too long moves it along.
                    let by = if vertical { p.at.1 - at.1 } else { p.at.0 - at.0 };
                    p.at = at;
                    self.view.scroll = (self.view.scroll + if self.view.rtl && !vertical { -by } else { by }).clamp(0., room);
                    self.dirty = true;
                    return;
                }
                p.carrying = movable;
                if movable {
                    self.view.pressed = None;
                    self.hide_label();
                    self.take_up();
                }
            }
        }
        if self.press.as_ref().is_some_and(|p| p.carrying) {
            return self.carry(at, now);
        }
        self.hover(self.under().map(|i| self.model.apps[i].id.clone()), now);
    }

    fn hover(&mut self, id: Option<String>, now: f64) {
        if self.view.hover == id {
            return;
        }
        let warm = self.warm(now);
        self.view.hover = id.clone();
        self.view.follow(&self.model, now, !self.drawn);
        self.dirty = true;
        match &id {
            Some(id) => {
                self.ask("hover", id, if warm { "warm" } else { "" });
                // An app with windows shows them; the shell says so when it can't.
                let bare = self.model.apps.iter().any(|a| a.id == *id && a.marks.is_empty());
                self.label_due = bare.then(|| if warm { now } else { now + LABEL_DELAY as f64 });
                if !bare {
                    self.hide_label();
                }
            }
            None => {
                Link::send(json!({"t": "hover", "id": null}));
                self.hide_label();
            }
        }
    }

    /// The app leaves its place and hangs on the pointer.
    fn take_up(&mut self) {
        let Some(id) = self.press.as_ref().map(|p| p.id.clone()) else { return };
        if let Some((px, side)) = self.view.carried(&id, DOCK_DRAG_SCALE) {
            let logical = (side as f32 / self.view.k).round() as i32;
            self.hand.draw(&self.shm, &self.qh, (logical, logical), self.view.k, None, |c| {
                c.clear();
                c.picture(Picture { px: &px, w: side, h: side }, 0, 0, 1., 0.);
            });
            self.hand.surface.commit();
        }
        if self.model.apps.iter().any(|a| a.id == id && a.pinned) {
            self.label_of = Some(String::new());
            let words = self.unpin.clone();
            self.show_label(&words, Rect::new(0., 0., self.goal.w, self.goal.h));
        }
    }

    fn carry(&mut self, at: (f32, f32), now: f64) {
        let Some(id) = self.press.as_ref().map(|p| p.id.clone()) else { return };
        let (x, y) = self.on_island(at);
        let over = Rect::new(0., 0., self.goal.w, self.goal.h).contains(x, y);
        let along = self.view.along(x, y, self.inner());
        let held = self.model.carry.as_ref().and_then(|c| c.slot);
        // Over the open gap nothing changes, or the gap would run away from the hand.
        let slot = over.then(|| match held {
            Some(s) if self.over_gap(s, along) => s,
            _ => self.model.slot(along),
        });
        let carry = Some(Carry { id, slot });
        if self.model.carry != carry {
            self.model.carry = carry;
            self.follow(now);
        }
        let half = DOCK_TILE * DOCK_DRAG_SCALE / 2. + 12.;
        let origin = ROOM - 12.;
        self.hand_place.set_position((at.0 + origin - half).round() as i32, (at.1 + origin - half).round() as i32);
        self.root.surface.commit();
    }

    fn over_gap(&self, slot: usize, along: f32) -> bool {
        let layout = self.model.layout();
        let start = if slot == 0 { 0. } else { layout.apps[slot - 1].at + DOCK_TILE };
        let end = layout.apps.get(slot).map_or(layout.length, |p| p.at);
        along >= start && along <= end
    }

    fn pressed(&mut self, touch: bool) {
        if let (Some(i), Some(at)) = (self.under(), self.at) {
            let id = self.model.apps[i].id.clone();
            self.view.pressed = Some(id.clone());
            self.press = Some(Press { id, at, since: now_ms(), touch, carrying: false });
            self.dirty = true;
        }
    }

    fn released(&mut self, how: &str) {
        let Some(p) = self.press.take() else { return };
        self.view.pressed = None;
        self.dirty = true;
        if !p.carrying {
            if self.under().is_some_and(|i| self.model.apps[i].id == p.id) {
                self.ask("open", &p.id, how);
            }
            return;
        }
        let slot = self.model.carry.as_ref().and_then(|c| c.slot);
        let (pinned, over_unpin) = (self.model.apps.iter().any(|a| a.id == p.id && a.pinned), self.at.is_some_and(|at| self.over_unpin(at)));
        if let Some(slot) = slot {
            let pos = self.model.stored_slot(&p.id, slot);
            // Shown at once; the shell's answer says the same.
            if let Some(from) = self.model.apps.iter().position(|a| a.id == p.id) {
                let mut app = self.model.apps.remove(from);
                app.pinned = true;
                self.model.apps.insert(pos.min(self.model.apps.len()), app);
            }
            Link::send(json!({"t": "pin", "id": p.id, "pos": pos}));
        } else if pinned && over_unpin {
            Link::send(json!({"t": "unpin", "id": p.id}));
        }
        self.let_go();
    }

    fn over_unpin(&self, at: (f32, f32)) -> bool {
        let (x, y) = self.on_island(at);
        let (dx, dy) = self.view.edge.inward();
        let reach = 44.;
        let (cx, cy) = (self.goal.w / 2., self.goal.h / 2.);
        let zone = if dx == 0. { Rect::new(cx - 60., if dy < 0. { -reach } else { self.goal.h }, 120., reach) } else { Rect::new(if dx < 0. { -120. } else { self.goal.w }, cy - 22., 120., reach) };
        zone.contains(x, y)
    }

    fn let_go(&mut self) {
        self.press = None;
        self.view.pressed = None;
        self.model.carry = None;
        self.hand.hide();
        self.hide_label();
        self.follow(now_ms());
    }

    fn left(&mut self) {
        self.at = None;
        if self.press.as_ref().is_none_or(|p| !p.carrying) {
            self.press = None;
            self.view.pressed = None;
            self.hover(None, now_ms());
        }
    }

    fn menu(&mut self, id: &str) {
        self.hide_label();
        self.press = None;
        self.view.pressed = None;
        self.dirty = true;
        self.ask("menu", id, "");
    }

    fn focus(&mut self, id: Option<String>) {
        if let Some(layer) = &self.layer {
            layer.set_keyboard_interactivity(if id.is_some() { KeyboardInteractivity::Exclusive } else { KeyboardInteractivity::None });
            self.root.surface.commit();
        }
        if let Some(id) = &id {
            let name = self.model.apps.iter().find(|a| a.id == *id).map(|a| a.name.clone()).unwrap_or_default();
            self.label_of = Some(id.clone());
            self.show_label(&name, self.app_box(id));
            self.ask("focused", id, "");
        } else {
            self.hide_label();
        }
        self.view.focus = id;
        self.dirty = true;
    }

    fn key(&mut self, code: u32) {
        const ESC: u32 = 1;
        const ENTER: u32 = 28;
        const SPACE: u32 = 57;
        let Some(i) = self.view.focus.as_ref().and_then(|f| self.model.apps.iter().position(|a| a.id == *f)) else { return };
        let last = self.model.apps.len() - 1;
        let step = |by: isize| Some((i as isize + by).clamp(0, last as isize) as usize);
        let mirrored = self.view.rtl && !self.view.edge.vertical();
        let to = match code {
            105 | 103 => step(if mirrored && code == 105 { 1 } else { -1 }),
            106 | 108 => step(if mirrored && code == 106 { -1 } else { 1 }),
            102 => Some(0),
            107 => Some(last),
            _ => None,
        };
        let id = self.model.apps[i].id.clone();
        if let Some(to) = to {
            self.focus(Some(self.model.apps[to].id.clone()));
        } else if code == ENTER || code == SPACE {
            self.focus(None);
            self.ask("open", &id, "key");
        } else if code == 127 {
            self.focus(None);
            self.menu(&id);
        } else if code == ESC {
            self.focus(None);
        }
    }

    // ---- time

    fn next_due(&self) -> Option<f64> {
        let hold = self.press.as_ref().filter(|p| p.touch && !p.carrying).map(|p| p.since + LONG_PRESS);
        [self.label_due, hold].into_iter().flatten().reduce(f64::min)
    }

    fn on_time(&mut self) {
        let now = now_ms();
        if self.label_due.is_some_and(|t| now >= t) {
            self.label_due = None;
            if let Some(app) = self.view.hover.as_ref().and_then(|h| self.model.apps.iter().find(|a| a.id == *h)).cloned() {
                self.label_of = Some(app.id.clone());
                self.show_label(&app.name, self.app_box(&app.id));
            }
        }
        if let Some(id) = self.press.as_ref().filter(|p| p.touch && !p.carrying && now >= p.since + LONG_PRESS).map(|p| p.id.clone()) {
            self.menu(&id);
        }
    }
}

// ---- Wayland's events

impl Dispatch<ZwlrLayerSurfaceV1, ()> for Dock {
    fn event(d: &mut Self, layer: &ZwlrLayerSurfaceV1, e: zwlr_layer_surface_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        match e {
            zwlr_layer_surface_v1::Event::Configure { serial, .. } => {
                layer.ack_configure(serial);
                if d.debug && !d.drawn {
                    eprintln!("piece {:.0} configured", now_ms());
                }
                d.configured = true;
                d.dirty = true;
                d.dirty_island = true;
            }
            zwlr_layer_surface_v1::Event::Closed => {
                // The monitor went away: the shell says where to stand next.
                d.layer.take().inspect(|l| l.destroy());
                d.configured = false;
                d.drawn = false;
            }
            _ => {}
        }
    }
}

impl Dispatch<WpFractionalScaleV1, ()> for Dock {
    fn event(d: &mut Self, _: &WpFractionalScaleV1, e: wp_fractional_scale_v1::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wp_fractional_scale_v1::Event::PreferredScale { scale } = e {
            let k = scale as f32 / 120.;
            if k != d.view.k {
                d.view.k = k;
                d.view.forget_tiles();
                d.view.follow(&d.model, now_ms(), true);
                d.dirty = true;
                d.dirty_island = true;
            }
        }
    }
}

impl Dispatch<WlCallback, ()> for Dock {
    fn event(d: &mut Self, _: &WlCallback, e: wl_callback::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wl_callback::Event::Done { .. } = e {
            d.waiting = false;
        }
    }
}

/// The compositor has taken the first picture: it is in the next frame.
struct Seen;
impl Dispatch<WlCallback, Seen> for Dock {
    fn event(_: &mut Self, _: &WlCallback, _: wl_callback::Event, _: &Seen, _: &Connection, _: &QueueHandle<Self>) {
        Link::send(json!({"t": "ready", "ms": now_ms()}));
    }
}

impl Dispatch<WlBuffer, Busy> for Dock {
    fn event(_: &mut Self, _: &WlBuffer, e: wl_buffer::Event, busy: &Busy, _: &Connection, _: &QueueHandle<Self>) {
        if let wl_buffer::Event::Release = e {
            busy.store(false, Ordering::Relaxed);
        }
    }
}

impl Dispatch<WlOutput, ()> for Dock {
    fn event(d: &mut Self, o: &WlOutput, e: wl_output::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        if let wl_output::Event::Name { name } = e {
            d.outputs.iter_mut().filter(|(output, _)| output == o).for_each(|(_, n)| *n = name.clone());
        }
    }
}

impl Dispatch<WlSeat, ()> for Dock {
    fn event(d: &mut Self, seat: &WlSeat, e: wl_seat::Event, _: &(), _: &Connection, qh: &QueueHandle<Self>) {
        if let wl_seat::Event::Capabilities { capabilities: WEnum::Value(has) } = e {
            if has.contains(wl_seat::Capability::Pointer) && d.pointer.is_none() {
                d.pointer = Some(seat.get_pointer(qh, ()));
            }
            if has.contains(wl_seat::Capability::Touch) && d.touch.is_none() {
                d.touch = Some(seat.get_touch(qh, ()));
            }
            if has.contains(wl_seat::Capability::Keyboard) && d.keyboard.is_none() {
                d.keyboard = Some(seat.get_keyboard(qh, ()));
            }
        }
    }
}

impl Dispatch<WlPointer, ()> for Dock {
    fn event(d: &mut Self, _: &WlPointer, e: wl_pointer::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wl_pointer::{ButtonState, Event::*};
        if d.debug {
            eprintln!("piece {:.0} pointer {e:?}", now_ms());
        }
        match e {
            Enter { surface_x, surface_y, .. } | Motion { surface_x, surface_y, .. } => {
                d.at = Some((surface_x as f32, surface_y as f32));
                d.moved();
            }
            Leave { .. } => d.left(),
            Button { button: 0x110, state: WEnum::Value(ButtonState::Pressed), .. } => d.pressed(false),
            Button { button: 0x110, .. } => d.released("click"),
            Button { button: 0x112, state: WEnum::Value(ButtonState::Pressed), .. } => d.pressed(false),
            Button { button: 0x112, .. } => d.released("middle"),
            Button { button: 0x111, state: WEnum::Value(ButtonState::Pressed), .. } => {
                if let Some(i) = d.under() {
                    let id = d.model.apps[i].id.clone();
                    d.menu(&id);
                }
            }
            Axis { value, .. } if d.overflow() > 0. => {
                d.view.scroll = (d.view.scroll + value as f32 * 2.).clamp(0., d.overflow());
                d.dirty = true;
                d.moved();
            }
            _ => {}
        }
    }
}

impl Dispatch<WlTouch, ()> for Dock {
    fn event(d: &mut Self, _: &WlTouch, e: wl_touch::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        use wl_touch::Event::*;
        match e {
            Down { id: 0, x, y, .. } => {
                d.at = Some((x as f32, y as f32));
                d.pressed(true);
            }
            Motion { id: 0, x, y, .. } => {
                d.at = Some((x as f32, y as f32));
                if d.press.is_some() {
                    d.moved();
                }
            }
            Up { id: 0, .. } => {
                d.released("touch");
                d.at = None;
            }
            Cancel => d.let_go(),
            _ => {}
        }
    }
}

impl Dispatch<WlKeyboard, ()> for Dock {
    fn event(d: &mut Self, _: &WlKeyboard, e: wl_keyboard::Event, _: &(), _: &Connection, _: &QueueHandle<Self>) {
        match e {
            wl_keyboard::Event::Key { key, state: WEnum::Value(wl_keyboard::KeyState::Pressed), .. } => d.key(key),
            wl_keyboard::Event::Leave { .. } if d.view.focus.is_some() => d.focus(None),
            _ => {}
        }
    }
}

impl Dispatch<wl_registry::WlRegistry, GlobalListContents> for Dock {
    fn event(d: &mut Self, registry: &wl_registry::WlRegistry, e: wl_registry::Event, _: &GlobalListContents, _: &Connection, qh: &QueueHandle<Self>) {
        if let wl_registry::Event::Global { name, interface, version } = e {
            if interface == "wl_output" {
                d.outputs.push((registry.bind(name, version.min(4), qh, ()), String::new()));
            }
        }
    }
}

delegate_noop!(Dock: ignore WlShm);
delegate_noop!(Dock: ignore WlSurface);
delegate_noop!(Dock: WlShmPool);
delegate_noop!(Dock: WlCompositor);
delegate_noop!(Dock: WlSubcompositor);
delegate_noop!(Dock: WlSubsurface);
delegate_noop!(Dock: WlRegion);
delegate_noop!(Dock: ZwlrLayerShellV1);
delegate_noop!(Dock: WpViewporter);
delegate_noop!(Dock: WpViewport);
delegate_noop!(Dock: WpFractionalScaleManagerV1);
