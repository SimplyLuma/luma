//! The Dock's pictures: the island with its shadow, the strip of apps on it, the label, the app in
//! the hand. Everything is asked for at one moment in time and drawn at the monitor's real pixels.
use crate::model::*;
use luma_piece::icon::{tiles, Tile, Wanted};
use luma_piece::look::*;
use luma_piece::motion::Tween;
use luma_piece::paint::*;
use luma_piece::text::{Line, Text};
use std::collections::HashMap;

/// The moving parts of one app on the Dock.
struct Item {
    app: App,
    at: Tween,
    size: Tween,
    lift: Tween,
    alpha: Tween,
    badge_since: f64,
    leaving: bool,
    tile: Option<Tile>,
    shadows: [Vec<u32>; 2],
}

pub struct View {
    pub edge: Edge,
    pub k: f32,
    pub rtl: bool,
    pub motion: bool,
    pub look: Treatment,
    /// Draws the island itself. Off where the shelf is one bar and the bar is the shell's.
    pub island: bool,
    pub radii: Radii,
    pub scroll: f32,
    /// From the island's edge to the tiles: what the island's thickness leaves on both sides.
    pub pad: f32,
    /// Room at the end of the island that is the shell's: the folders.
    pub tail: f32,
    pub hover: Option<String>,
    pub pressed: Option<String>,
    pub focus: Option<String>,
    items: Vec<Item>,
    divider: Tween,
    divider_shown: bool,
    lead: Option<f32>,
    text: Option<Text>,
    counts: HashMap<String, Line>,
}

/// Room around the island inside its surfaces: shadow, lifted icons, badges.
pub const ROOM: f32 = 40.;

/// Around an icon in the hand: its badge may stick out.
pub const CARRY_ROOM: f32 = 12.;

impl View {
    pub fn new() -> View {
        View {
            edge: Edge::Bottom, k: 1., rtl: false, motion: true, look: treatment("dark"), island: true, radii: [DOCK_RADIUS; 4], scroll: 0., tail: 0., pad: DOCK_PADDING, hover: None, pressed: None, focus: None,
            items: vec![], divider: Tween::at(0.), divider_shown: false, lead: None, text: None, counts: HashMap::new(),
        }
    }

    fn time(&self, ms: f32) -> f32 {
        if self.motion { ms } else { 0. }
    }

    fn text(&mut self) -> &mut Text {
        self.text.get_or_insert_with(|| Text::new(&std::env::var("LANG").unwrap_or("en-US".into()).split('.').next().unwrap_or("en-US").replace('_', "-")))
    }

    /// Takes over what the model says now; apps that moved, came or went start on their way.
    pub fn follow(&mut self, model: &Model, now: f64, first: bool) {
        let layout = model.layout();
        let (item_time, hover_time) = (if first { 0. } else { self.time(MOTION_ITEM) }, self.time(MOTION_HOVER));
        for item in &mut self.items {
            if !item.leaving && !model.apps.iter().any(|a| a.id == item.app.id) {
                item.leaving = true;
                item.size.go(0., item_time, now);
                item.alpha.go(0., item_time, now);
            }
        }
        for (app, place) in model.apps.iter().zip(&layout.apps) {
            let i = match self.items.iter().position(|i| i.app.id == app.id && !i.leaving) {
                Some(i) => i,
                None => {
                    let start = if item_time > 0. { 0. } else { 1. };
                    self.items.push(Item { app: app.clone(), at: Tween::at(place.at), size: Tween::at(start), lift: Tween::at(0.), alpha: Tween::at(start), badge_since: 0., leaving: false, tile: None, shadows: [vec![], vec![]] });
                    self.items.len() - 1
                }
            };
            let item = &mut self.items[i];
            item.at.go(place.at, item_time, now);
            item.size.go(1., item_time, now);
            if app.badge.is_some() && item.app.badge != app.badge && !first {
                item.badge_since = now;
            }
            if (&item.app.icon, item.app.plate) != (&app.icon, app.plate) {
                item.tile = None;
            }
            item.app = app.clone();
            let carried = model.carry.as_ref().is_some_and(|c| c.id == app.id);
            let up = self.hover.as_ref() == Some(&app.id) && !carried && !app.launcher;
            item.lift.go(if up { 1. } else { 0. }, hover_time, now);
            item.alpha.go(if carried { DOCK_DRAG_SOURCE_ALPHA } else { 1. }, item_time.max(hover_time), now);
        }
        self.lead = layout.lead;
        self.divider_shown = layout.divider.is_some();
        if let Some(at) = layout.divider {
            self.divider.go(at, if self.divider.to == 0. { 0. } else { item_time }, now);
        }
        self.load_tiles();
    }

    /// Has the usual tiles made if they are not in the cache yet (at scale 1; others follow the monitor).
    pub fn warm(apps: &[App], k: f32) {
        let wanted: Vec<Wanted> = apps.iter().map(|a| Self::wanted(a, (DOCK_TILE * k).round() as usize)).collect();
        tiles(&wanted);
    }

    fn wanted(app: &App, px: usize) -> Wanted {
        Wanted { file: app.icon.clone(), plate: app.plate, bare: app.launcher, px }
    }

    /// The scale changed: every tile is asked for again at the new size.
    pub fn forget_tiles(&mut self) {
        self.counts.clear();
        self.items.iter_mut().for_each(|i| {
            i.tile = None;
            i.shadows = [vec![], vec![]];
        });
    }

    fn load_tiles(&mut self) {
        let px = (DOCK_TILE * self.k).round() as usize;
        let need: Vec<usize> = (0..self.items.len()).filter(|i| self.items[*i].tile.is_none() && !self.items[*i].app.icon.is_empty()).collect();
        let wanted: Vec<Wanted> = need.iter().map(|i| Self::wanted(&self.items[*i].app, px)).collect();
        for (i, tile) in need.into_iter().zip(tiles(&wanted)) {
            self.items[i].tile = tile;
            self.items[i].shadows = [vec![], vec![]];
        }
    }

    /// Is anything still moving? If not, no further picture is asked for.
    pub fn moving(&mut self, now: f64) -> bool {
        self.items.retain(|i| !(i.leaving && i.size.done(now)));
        !self.divider.done(now) || self.items.iter().any(|i| !i.at.done(now) || !i.size.done(now) || !i.lift.done(now) || !i.alpha.done(now) || now - i.badge_since < MOTION_BADGE_POP as f64)
    }

    /// An app's tile in logical pixels, relative to the island. `length`: the island's inner length.
    fn tile_box(&self, at: f32, size: f32, length: f32) -> Rect {
        let along = at - self.scroll;
        let along = if self.rtl && !self.edge.vertical() { length - along - DOCK_TILE + self.tail } else { along } + self.pad;
        let shrink = DOCK_TILE * (1. - size) / 2.;
        let side = DOCK_TILE * size;
        if self.edge.vertical() { Rect::new(self.pad + shrink, along + shrink, side, side) } else { Rect::new(along + shrink, self.pad + shrink, side, side) }
    }

    pub fn boxes(&self, model: &Model, length: f32) -> Vec<Rect> {
        model.layout().apps.iter().map(|p| self.tile_box(p.at, 1., length)).collect()
    }

    /// Where along the contents a point on the island lies.
    pub fn along(&self, x: f32, y: f32, length: f32) -> f32 {
        let at = if self.edge.vertical() { y } else if self.rtl { length + self.tail + 2. * self.pad - x } else { x };
        at - self.pad + self.scroll
    }

    /// The island and its shadow. `b`: the island on this canvas, in real pixels.
    pub fn draw_island(&self, c: &mut Canvas, b: Rect) {
        c.clear();
        if !self.island {
            return;
        }
        let k = self.k;
        let radii = self.radii.map(|r| r * k);
        for s in ISLAND_SHADOWS {
            c.shadow(b, radii, s.y * k, s.blur * k, s.spread * k, s.color);
        }
        c.fill(b, radii, self.look.island);
        c.edge(b, radii, k.round().max(1.), self.look.edge);
    }

    /// Everything on the island. `b`: the island on this canvas, in real pixels; `overflow`: the
    /// contents are longer than the island, and fade at its ends.
    pub fn draw_apps(&mut self, c: &mut Canvas, b: Rect, overflow: bool, now: f64) {
        c.clear();
        let k = self.k;
        let vertical = self.edge.vertical();
        let length = (if vertical { b.h } else { b.w }) / k - 2. * self.pad - self.tail;
        let thickness = if vertical { b.w } else { b.h };
        let rim = k.round().max(1.);
        // The rim answers the pointer: brighter under it, brighter still under a press.
        let dark = self.look.island.0 < 128;
        if self.island && dark && (self.hover.is_some() || self.pressed.is_some()) {
            let (edge, wash) = if self.pressed.is_some() { (DOCK_EDGE_PRESS, DOCK_WASH_PRESS) } else { (DOCK_EDGE_HOVER, DOCK_WASH_HOVER) };
            let radii = self.radii.map(|r| r * k);
            c.fill(b, radii, Color(255, 255, 255, wash));
            c.edge(b, radii, rim, Color(255, 255, 255, edge - self.look.edge.3));
        }
        let running = self.divider_shown.then(|| (self.divider.get(now), self.look.divider));
        for (at, ink) in running.into_iter().chain(self.lead.map(|at| (at, self.look.lead_divider))) {
            let at = at - self.scroll;
            let at = if self.rtl && !vertical { length - at - DOCK_DIVIDER_WIDTH + self.tail } else { at } + self.pad;
            let across = (self.pad * 2. + DOCK_TILE - DOCK_DIVIDER_LENGTH) / 2.;
            let line = if vertical { Rect::new(across, at, DOCK_DIVIDER_LENGTH, DOCK_DIVIDER_WIDTH) } else { Rect::new(at, across, DOCK_DIVIDER_WIDTH, DOCK_DIVIDER_LENGTH) };
            c.fill(line.scale(k).shift(b.x, b.y).round(), [0.; 4], ink);
        }
        let (dx, dy) = self.edge.inward();
        for i in 0..self.items.len() {
            let (size, alpha, lift) = { let i = &self.items[i]; (i.size.get(now), i.alpha.get(now), i.lift.get(now) * DOCK_HOVER_LIFT * k) };
            let rest = self.tile_box(self.items[i].at.get(now), size, length).scale(k).shift(b.x, b.y).round();
            let raised = rest.shift((dx * lift).round(), (dy * lift).round());
            let app = &self.items[i].app;
            let pressed = self.pressed.as_ref() == Some(&app.id);
            let kinds = app.marks.clone();
            let centre = if vertical { rest.y - b.y + rest.h / 2. } else { rest.x - b.x + rest.w / 2. };
            for (kind, m) in kinds.iter().zip(mark_boxes(self.edge, centre, thickness, self.pad, &kinds, self.rtl, k)) {
                let ink = self.look.ink.fade(size * if *kind == Mark::Focused { 1. } else { DOCK_MARK_ALPHA });
                let radius = m.w.min(m.h) / 2.;
                c.fill(m.shift(b.x, b.y), [radius; 4], ink);
            }
            if self.focus.as_ref() == Some(&app.id) {
                let ring = raised.grow(3. * k);
                c.edge(ring, [(DOCK_TILE * ICON_CORNER + 3.) * k; 4], (2. * k).round(), Color(49, 139, 213, 1.));
            }
            self.draw_tile(c, i, raised, size, alpha, if pressed { -DOCK_PRESS_DIM } else { 0. });
            if let Some(badge) = self.items[i].app.badge.clone() {
                let pop = pop_scale(((now - self.items[i].badge_since) / MOTION_BADGE_POP as f64) as f32) * size;
                self.draw_badge(c, &badge, raised, pop, alpha);
            }
        }
        if overflow {
            // The folders at the end stay whole.
            let tail = self.tail * k;
            let b = if vertical { Rect::new(b.x, b.y, b.w, b.h - tail) } else { Rect::new(b.x + if self.rtl { tail } else { 0. }, b.y, b.w - tail, b.h) };
            c.fade_ends(b, vertical, if self.scroll > 0. { DOCK_TILE * k } else { 0. }, DOCK_TILE * k);
        }
    }

    fn draw_tile(&self, c: &mut Canvas, i: usize, b: Rect, size: f32, alpha: f32, light: f32) {
        let Some(tile) = &self.items[i].tile else {
            // Art that can't be read still gets its place: a plain plate, never a hole.
            return c.fill(b, [b.w * ICON_CORNER; 4], self.look.ink.fade(0.12 * alpha));
        };
        if size >= 1. && b.w as usize == tile.px {
            c.picture(tile.picture(), b.x as i32, b.y as i32, alpha, light);
        } else {
            c.picture_in(tile.picture(), b, alpha);
        }
    }

    /// lumaDockBadgeModel.js badgeBox: on the art's upper corner, whole pixels, a ring in the island's colour.
    fn draw_badge(&mut self, c: &mut Canvas, badge: &Badge, art: Rect, pop: f32, alpha: f32) {
        let k = art.w / BADGE_TILE;
        let (width, height, offset) = match badge {
            Badge::Dot => (BADGE_DOT * k, BADGE_DOT * k, BADGE_DOT_OFFSET * k),
            Badge::Count(count) => {
                if !self.counts.contains_key(count) {
                    let line = self.text().line(count, BADGE_FONT * k, 700, -0.02 * BADGE_FONT * k, None, BADGE_INK);
                    self.counts.insert(count.clone(), line);
                }
                ((self.counts[count].w as f32 + 2. * BADGE_PILL_PADDING * k).max(BADGE_PILL * k), BADGE_PILL * k, BADGE_PILL_OFFSET * k)
            }
        };
        let (height, inset, ring) = (height.round(), (BADGE_TILE - BADGE_ICON) / 2. * k, (BADGE_RING * k).round());
        let width = width.round().max(height);
        let right = (art.x + art.w - inset + offset).round();
        let full = Rect::new(right - width - ring, (art.y + inset - offset).round() - ring, width + 2. * ring, height + 2. * ring);
        let b = full.grow((pop - 1.) * full.h / 2.);
        let r = b.h / 2.;
        c.fill(b, [r; 4], self.look.ring.fade(alpha));
        c.fill(b.grow(-ring), [r - ring; 4], BADGE_FILL.fade(alpha));
        if let (Badge::Count(count), true) = (badge, pop > 0.5) {
            let line = &self.counts[count];
            let (x, y) = (b.x + (b.w - line.w as f32) / 2., b.y + (b.h - line.h as f32) / 2.);
            c.picture(Picture { px: &line.px, w: line.w, h: line.h }, x.round() as i32, y.round() as i32, alpha, 0.);
        }
    }

    /// The name of an app, as a finished picture with room for its shadow, and the pill's size.
    pub fn label(&mut self, name: &str) -> (Vec<u32>, usize, usize, Rect) {
        let k = self.k;
        let ink = self.look.label_ink;
        let line = self.text().line(name, LABEL_FONT * k, LABEL_WEIGHT as u16, 0., Some(320. * k), ink);
        let room = 20. * k;
        let pill = Rect::new(room, room, line.w as f32 + 2. * LABEL_PADDING_X * k, line.h as f32 + 2. * LABEL_PADDING_Y * k).round();
        let (w, h) = ((pill.w + 2. * room) as usize, (pill.h + 2. * room) as usize);
        let mut px = vec![0; w * h];
        let mut c = Canvas { px: &mut px, w, h };
        let s = LABEL_SHADOW;
        c.shadow(pill, [LABEL_RADIUS * k; 4], s.y * k, s.blur * k, s.spread, s.color);
        c.fill(pill, [LABEL_RADIUS * k; 4], self.look.label);
        c.picture(Picture { px: &line.px, w: line.w, h: line.h }, (pill.x + LABEL_PADDING_X * k) as i32, (pill.y + LABEL_PADDING_Y * k) as i32, 1., 0.);
        (px, w, h, pill)
    }

    /// The app in the hand: a little larger, its badge with it.
    pub fn carried(&mut self, id: &str, scale: f32) -> Option<(Vec<u32>, usize)> {
        let i = self.items.iter().position(|i| i.app.id == id)?;
        let side = (DOCK_TILE * scale * self.k).round();
        let room = (CARRY_ROOM * self.k).round();
        let whole = (side + 2. * room) as usize;
        let mut px = vec![0; whole * whole];
        let mut c = Canvas { px: &mut px, w: whole, h: whole };
        let b = Rect::new(room, room, side, side);
        self.draw_tile(&mut c, i, b, 0.9, 1., 0.);
        if let Some(badge) = self.items[i].app.badge.clone() {
            self.draw_badge(&mut c, &badge, b, 1., 1.);
        }
        Some((px, whole))
    }
}

/// The badge's little jump: .6, 1.18, 1 (lumaDockBadgeModel.js), on cubic-bezier(.2,.8,.25,1).
fn pop_scale(progress: f32) -> f32 {
    let curve = |x: f32| {
        let bezier = |a: f32, b: f32, t: f32| 3. * (1. - t) * (1. - t) * t * a + 3. * (1. - t) * t * t * b + t * t * t;
        let (mut low, mut high) = (0f32, 1f32);
        for _ in 0..20 {
            let t = (low + high) / 2.;
            if bezier(0.2, 0.25, t) < x { low = t } else { high = t }
        }
        bezier(0.8, 1., low)
    };
    match progress {
        p if p >= 1. => 1.,
        p if p <= 0.55 => 0.6 + 0.58 * curve(p.max(0.) / 0.55),
        p => 1.18 - 0.18 * curve((p - 0.55) / 0.45),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_badge_jumps_and_comes_to_rest() {
        assert_eq!(pop_scale(0.), 0.6);
        assert!((pop_scale(0.55) - 1.18).abs() < 0.001);
        assert_eq!(pop_scale(1.), 1.);
    }

    #[test]
    fn right_to_left_puts_the_first_app_on_the_right() {
        let mut v = View::new();
        assert_eq!(v.tile_box(0., 1., 136.).x, 10.);
        v.rtl = true;
        assert_eq!(v.tile_box(0., 1., 136.).x, 106.);
        assert_eq!(v.along(106. + 40., 0., 136.), 0.);
        // The folders stand at the far end: on the left then.
        v.tail = 50.;
        assert_eq!(v.tile_box(0., 1., 136.).x, 156.);
        assert_eq!(v.along(156. + 40., 0., 136.), 0.);
    }
}
