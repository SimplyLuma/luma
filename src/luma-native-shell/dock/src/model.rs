//! What is on the Dock and where: no pixels, no Wayland. Lengths are logical pixels along the
//! Dock's edge ("along") and across it, so one set of rules serves all four edges, and right to left.
use luma_piece::look::*;
use luma_piece::paint::Rect;
use serde_json::Value;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Edge {
    Top,
    Bottom,
    Left,
    Right,
}

impl Edge {
    pub fn read(name: &str) -> Edge {
        match name {
            "top" => Edge::Top,
            "left" => Edge::Left,
            "right" => Edge::Right,
            _ => Edge::Bottom,
        }
    }
    pub fn vertical(self) -> bool {
        matches!(self, Edge::Left | Edge::Right)
    }
    /// The way from the screen's edge into the screen.
    pub fn inward(self) -> (f32, f32) {
        match self {
            Edge::Top => (0., 1.),
            Edge::Bottom => (0., -1.),
            Edge::Left => (1., 0.),
            Edge::Right => (-1., 0.),
        }
    }
}

/// `place` at another length, held where it is anchored along its edge.
pub fn fitted(mut place: Rect, anchor: &str, length: f32, vertical: bool) -> Rect {
    let share = match anchor {
        "start" => 0.,
        "end" => 1.,
        _ => 0.5,
    };
    let (at, had) = if vertical { (&mut place.y, &mut place.h) } else { (&mut place.x, &mut place.w) };
    *at = (*at + (*had - length) * share).round();
    *had = length;
    place
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mark {
    Focused,
    Open,
    Minimized,
    More,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Badge {
    Dot,
    Count(String),
}

#[derive(Clone, Debug, PartialEq)]
pub struct App {
    pub id: String,
    pub name: String,
    pub icon: String,
    pub plate: Option<f32>,
    pub pinned: bool,
    /// The person may move or unpin it (a window without an app can't be pinned).
    pub movable: bool,
    /// The button for all apps: first, apart from the rest, not an app itself.
    pub launcher: bool,
    pub marks: Vec<Mark>,
    pub badge: Option<Badge>,
}

impl App {
    pub fn read(v: &Value) -> Option<App> {
        let text = |k: &str| v[k].as_str().unwrap_or_default().to_string();
        let windows: Vec<(bool, bool)> = v["windows"].as_array().into_iter().flatten().map(|w| (w["focused"] == true, w["minimized"] == true)).collect();
        let badge = match &v["badge"] {
            Value::String(count) => Some(Badge::Count(count.clone())),
            Value::Bool(true) => Some(Badge::Dot),
            _ => None,
        };
        let id = v["id"].as_str().filter(|id| !id.is_empty())?.to_string();
        Some(App { id, name: text("name"), icon: text("icon"), plate: v["plate"].as_f64().map(|p| p as f32), pinned: v["pinned"] == true, movable: v["movable"] != false, launcher: v["launcher"] == true, marks: marks(&windows), badge })
    }
}

/// The marks under an app: the window in use first, minimised ones last, three at most, and never
/// without a minimised one if there is any (shelfMetrics.js windowMarkKinds).
pub fn marks(windows: &[(bool, bool)]) -> Vec<Mark> {
    let mut all: Vec<Mark> = windows.iter().map(|w| if w.0 { Mark::Focused } else if w.1 { Mark::Minimized } else { Mark::Open }).collect();
    all.sort_by_key(|m| *m as u8);
    let most = DOCK_MARKS_MAX as usize;
    if all.len() > most {
        let hidden = all[most..].contains(&Mark::Minimized) && !all[..most].contains(&Mark::Minimized);
        all.truncate(most);
        if hidden {
            all[most - 1] = Mark::Minimized;
        }
        all.push(Mark::More);
    }
    all
}

pub fn mark_length(m: Mark) -> f32 {
    match m {
        Mark::Focused => DOCK_MARK_FOCUSED,
        Mark::More => DOCK_MARK_MORE,
        _ => DOCK_MARK_OPEN,
    }
}

/// An app being carried. `slot`: where among the pinned ones it would land, `None` for nowhere.
#[derive(Clone, Debug, PartialEq)]
pub struct Carry {
    pub id: String,
    pub slot: Option<usize>,
}

#[derive(Default)]
pub struct Model {
    pub apps: Vec<App>,
    pub carry: Option<Carry>,
}

/// A place along the Dock.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Place {
    pub at: f32,
    pub length: f32,
}

pub struct Layout {
    pub apps: Vec<Place>,
    pub divider: Option<f32>,
    /// The line after the launcher.
    pub lead: Option<f32>,
    pub length: f32,
}

impl Model {
    /// The pinned apps' places in the list: after the launcher, before the running ones.
    pub fn pinned(&self) -> std::ops::Range<usize> {
        let first = self.apps.iter().take_while(|a| a.launcher).count();
        first..first + self.apps.iter().filter(|a| a.pinned).count()
    }

    /// Every app's place, counted from the start of the Dock's contents. A gap half a tile long
    /// opens where the carried app would land, unless it would land where it is.
    pub fn layout(&self) -> Layout {
        let pinned = self.pinned();
        let gap = self.carry.as_ref().and_then(|c| {
            let own = self.apps.iter().position(|a| a.id == c.id && a.pinned);
            c.slot.filter(|s| own.is_none_or(|own| *s != own && *s != own + 1))
        });
        let mut at = 0f32;
        let mut apps = vec![];
        let (mut divider, mut lead) = (None, None);
        for i in 0..=self.apps.len() {
            if gap == Some(i) {
                at += DOCK_TILE / 2. + DOCK_GAP;
            }
            if i == pinned.end && !pinned.is_empty() && i < self.apps.len() {
                divider = Some(at);
                at += DOCK_DIVIDER_WIDTH + DOCK_GAP;
            }
            if i < self.apps.len() {
                apps.push(Place { at, length: DOCK_TILE });
                at += DOCK_TILE + DOCK_GAP;
                if self.apps[i].launcher {
                    lead = Some(at - DOCK_GAP + DOCK_LEAD_GAP);
                    at += 2. * DOCK_LEAD_GAP + DOCK_DIVIDER_WIDTH - DOCK_GAP;
                }
            }
        }
        Layout { apps, divider, lead, length: (at - DOCK_GAP).max(0.) }
    }

    /// Where among the pinned apps something let go at `at` lands. Over the open gap it stays.
    pub fn slot(&self, at: f32) -> usize {
        let layout = self.layout();
        let before = layout.apps.iter().filter(|p| at > p.at + p.length / 2.).count();
        before.clamp(self.pinned().start, self.pinned().end)
    }

    /// The place in the list without the carried app itself: what the shell stores.
    pub fn stored_slot(&self, id: &str, slot: usize) -> usize {
        let pinned = self.pinned();
        self.apps[pinned.start..slot.clamp(pinned.start, pinned.end)].iter().filter(|a| a.id != id).count()
    }

    pub fn hit(&self, at: f32) -> Option<usize> {
        // Half the gap belongs to each neighbour: no dead stripe between two apps.
        self.layout().apps.iter().position(|p| at >= p.at - DOCK_GAP / 2. && at < p.at + p.length + DOCK_GAP / 2.)
    }
}

/// The marks' boxes inside a tile's cell, the island's own edge at `thickness` or 0.
pub fn mark_boxes(edge: Edge, centre: f32, thickness: f32, pad: f32, marks: &[Mark], rtl: bool, k: f32) -> Vec<Rect> {
    let depth = DOCK_MARK_DEPTH * k;
    let total = marks.iter().map(|m| mark_length(*m)).sum::<f32>() * k + (marks.len().max(1) - 1) as f32 * DOCK_MARK_GAP * k;
    let start = (centre - total / 2.).round();
    let clear = (pad - 2.) * k;
    let across = match edge {
        Edge::Top | Edge::Left => clear - depth,
        _ => thickness - clear,
    }
    .round();
    let mut offset = 0.;
    marks
        .iter()
        .map(|m| {
            let length = mark_length(*m) * k;
            let thick = if *m == Mark::More { DOCK_MARK_MORE * k } else { depth };
            let inset = ((depth - thick) / 2.).round();
            let along = start + if rtl && !edge.vertical() { total - offset - length } else { offset };
            offset += length + DOCK_MARK_GAP * k;
            if edge.vertical() { Rect::new(across + inset, along, thick, length) } else { Rect::new(along, across + inset, length, thick) }
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn app(id: &str, pinned: bool) -> App {
        App { id: id.into(), name: id.into(), icon: String::new(), plate: None, pinned, movable: true, launcher: false, marks: vec![], badge: None }
    }
    fn dock(pinned: usize, running: usize) -> Model {
        let apps = (0..pinned + running).map(|i| app(&format!("app{i}"), i < pinned)).collect();
        Model { apps, carry: None }
    }

    #[test]
    fn length_is_tiles_gaps_and_the_divider() {
        assert_eq!(dock(3, 0).layout().length, 3. * 40. + 2. * 8.);
        assert_eq!(dock(3, 2).layout().length, 5. * 40. + 5. * 8. + 1.);
        assert_eq!(dock(3, 2).layout().divider, Some(3. * 48.));
        assert_eq!(dock(0, 2).layout().divider, None, "only running apps: nothing to divide");
        assert_eq!(dock(0, 0).layout().length, 0.);
    }

    #[test]
    fn marks_say_the_same_as_before() {
        use Mark::*;
        let (f, o, m) = ((true, false), (false, false), (false, true));
        assert_eq!(marks(&[o, f]), [Focused, Open]);
        assert_eq!(marks(&[o, o, o, o]), [Open, Open, Open, More]);
        assert_eq!(marks(&[f, o, o, m]), [Focused, Open, Minimized, More]);
        assert_eq!(marks(&[m, o]), [Open, Minimized]);
    }

    #[test]
    fn a_carried_app_opens_a_gap_only_where_it_would_move() {
        let mut d = dock(4, 1);
        let rest = d.layout().length;
        d.carry = Some(Carry { id: "app1".into(), slot: Some(1) });
        assert_eq!(d.layout().length, rest);
        d.carry = Some(Carry { id: "app1".into(), slot: Some(2) });
        assert_eq!(d.layout().length, rest);
        d.carry = Some(Carry { id: "app1".into(), slot: Some(3) });
        assert_eq!(d.layout().length, rest + 28.);
        d.carry = Some(Carry { id: "app4".into(), slot: Some(0) });
        assert_eq!(d.layout().apps[0].at, 28.);
        assert_eq!(d.stored_slot("app1", 3), 2, "its own place doesn't count");
        assert_eq!(d.stored_slot("app4", 3), 3);
    }

    #[test]
    fn the_launcher_stands_apart_and_nothing_lands_before_it() {
        let mut d = dock(2, 1);
        d.apps.insert(0, App { launcher: true, movable: false, ..app("all", false) });
        let l = d.layout();
        assert_eq!((l.apps[0].at, l.lead, l.apps[1].at), (0., Some(49.), 59.));
        assert_eq!(d.slot(-5.), 1);
        assert_eq!(d.stored_slot("app1", 1), 0);
        assert_eq!(l.length, 59. + dock(2, 1).layout().length);
    }

    #[test]
    fn nothing_lands_among_the_running_apps() {
        assert_eq!(dock(2, 3).slot(1000.), 2);
        assert_eq!(dock(2, 3).slot(-5.), 0);
    }

    #[test]
    fn marks_mirror_in_right_to_left_but_not_on_a_side() {
        let two = [Mark::Focused, Mark::Open];
        let (ltr, rtl) = (mark_boxes(Edge::Bottom, 30., 60., 10., &two, false, 1.), mark_boxes(Edge::Bottom, 30., 60., 10., &two, true, 1.));
        assert_eq!((ltr[0].x, ltr[0].y, ltr[0].w, ltr[0].h), (21., 52., 12., 4.));
        assert_eq!(rtl[0].x, 27.);
        let side = mark_boxes(Edge::Left, 30., 60., 10., &two, true, 1.);
        assert_eq!((side[0].x, side[0].y, side[0].w, side[0].h), (4., 21., 4., 12.));
    }

    #[test]
    fn half_a_gap_belongs_to_each_neighbour() {
        assert_eq!(dock(2, 0).hit(43.), Some(0));
        assert_eq!(dock(2, 0).hit(45.), Some(1));
        assert_eq!(dock(2, 0).hit(93.), None);
    }

    #[test]
    fn yesterdays_place_fits_todays_apps() {
        let place = |x, w| Rect::new(x, 1002., w, 62.);
        assert_eq!(fitted(place(626., 505.), "center", 457., false).x, 650.);
        assert_eq!(fitted(place(16., 505.), "start", 457., false).x, 16.);
        assert_eq!(fitted(place(1399., 505.), "end", 457., false).x + 457., 1904.);
        assert_eq!(fitted(Rect::new(16., 100., 62., 500.), "center", 400., true).y, 150.);
    }
}
