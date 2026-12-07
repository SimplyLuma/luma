// SPDX-License-Identifier: Apache-2.0
//! The outer edges of a screen layout: every side of every screen that no
//! other screen touches. Glide arms all of them on the picked side, so a
//! screen sitting lower or higher than its neighbours keeps its own top and
//! bottom. Sides: 0 left, 1 right, 2 top, 3 bottom (wire::edge_name).

/// x, y, width, height in layout pixels.
pub type Rect = (f64, f64, f64, f64);

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Edge {
    pub side: u8,
    /// x of a left or right edge, y of a top or bottom one: the screen's
    /// first pixel for left and top, one past its last for right and bottom.
    pub line: f64,
    /// The stretch along the edge, `to` exclusive.
    pub from: f64,
    pub to: f64,
}

fn sides(&(x, y, w, h): &Rect) -> [Edge; 4] {
    [
        Edge { side: 0, line: x, from: y, to: y + h },
        Edge { side: 1, line: x + w, from: y, to: y + h },
        Edge { side: 2, line: y, from: x, to: x + w },
        Edge { side: 3, line: y + h, from: x, to: x + w },
    ]
}

/// The sides no other screen shares any stretch of.
pub fn outer(rects: &[Rect]) -> Vec<Edge> {
    let mut edges = Vec::new();
    for (i, r) in rects.iter().enumerate() {
        for e in sides(r) {
            let shared = rects.iter().enumerate().filter(|&(j, _)| j != i).any(|(_, o)| {
                let f = sides(o)[(e.side ^ 1) as usize];
                f.line == e.line && f.from < e.to && f.to > e.from
            });
            if !shared { edges.push(e); }
        }
    }
    edges
}

/// The Mutter capture barrier on `e`: on the line, ends inclusive.
pub fn barrier(e: &Edge) -> (i32, i32, i32, i32) {
    let (line, from, last) = (e.line as i32, e.from as i32, e.to as i32 - 1);
    if e.side < 2 { (line, from, line, last) } else { (from, line, last, line) }
}

/// The point `inset` inside one of `edges` nearest to (x, y).
pub fn nearest(edges: &[Edge], x: f64, y: f64, inset: f64) -> Option<(f64, f64)> {
    edges.iter().map(|e| {
        let along = if e.side < 2 { y } else { x }.clamp(e.from, e.to - 1.0);
        let across = if e.side & 1 == 0 { e.line + inset } else { e.line - 1.0 - inset };
        if e.side < 2 { (across, along) } else { (along, across) }
    }).min_by(|a, b| {
        let d = |p: &(f64, f64)| (p.0 - x).powi(2) + (p.1 - y).powi(2);
        d(a).total_cmp(&d(b))
    })
}

/// Whether a move from (x, y) to (nx, ny) pushes out through one of `edges`.
pub fn leaves(edges: &[Edge], x: f64, y: f64, nx: f64, ny: f64) -> bool {
    edges.iter().any(|e| {
        let (along, at, to) = if e.side < 2 { (y, x, nx) } else { (x, y, ny) };
        along >= e.from && along < e.to && match e.side & 1 {
            0 => at >= e.line && to < e.line,
            _ => at <= e.line - 1.0 && to > e.line - 1.0,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn names(edges: &[Edge], rects: &[Rect]) -> Vec<String> {
        let mut v: Vec<String> = edges.iter().map(|e| {
            let i = rects.iter().position(|r| sides(r).contains(e)).unwrap();
            format!("{i}:{}", crate::wire::edge_name(e.side))
        }).collect();
        v.sort();
        v
    }

    fn expect(rects: &[Rect], want: &[&str]) {
        let mut want: Vec<String> = want.iter().map(|s| s.to_string()).collect();
        want.sort();
        assert_eq!(names(&outer(rects), rects), want);
    }

    /// Logical layout of a mode at a scale.
    fn at(x: f64, y: f64, w: f64, h: f64, scale: f64) -> Rect { (x, y, (w / scale).round(), (h / scale).round()) }

    // Left 2560x1440 at 1.0, middle 3840x2160 at 2.0 (primary), right the
    // 2880x1800 panel at 1.5, centred on each other: no top or bottom is on
    // the layout's bounding box but the left screen's.
    #[test]
    fn three_screens_mixed_scales() {
        let rects = [at(0.0, 0.0, 2560.0, 1440.0, 1.0), at(2560.0, 180.0, 3840.0, 2160.0, 2.0), at(4480.0, 120.0, 2880.0, 1800.0, 1.5)];
        expect(&rects, &["0:left", "0:top", "0:bottom", "1:top", "1:bottom", "2:top", "2:bottom", "2:right"]);
    }

    #[test]
    fn three_screens_fractional_and_double() {
        // 1.0 / 1.25 / 2.0, bottoms aligned on the first two only.
        let rects = [at(0.0, 360.0, 1920.0, 1080.0, 1.0), at(1920.0, 0.0, 3200.0, 1800.0, 1.25), at(4480.0, 660.0, 2880.0, 1800.0, 2.0)];
        expect(&rects, &["0:left", "0:top", "0:bottom", "1:top", "1:bottom", "2:top", "2:bottom", "2:right"]);
    }

    #[test]
    fn one_screen() {
        expect(&[(0.0, 0.0, 1920.0, 1200.0)], &["0:left", "0:right", "0:top", "0:bottom"]);
    }

    #[test]
    fn stacked_offset() {
        // A panel below an external, half under it: both of the facing sides are shared.
        let rects = [(0.0, 0.0, 2560.0, 1440.0), (1280.0, 1440.0, 1920.0, 1200.0)];
        expect(&rects, &["0:left", "0:right", "0:top", "1:left", "1:right", "1:bottom"]);
    }

    #[test]
    fn barriers_pass_mutter_rules() {
        // Mutter refuses a barrier touching a second screen's edge or region,
        // ends inclusive: the middle top must stop short of the right screen.
        let rects = [at(0.0, 0.0, 2560.0, 1440.0, 1.0), at(2560.0, 180.0, 3840.0, 2160.0, 2.0), at(4480.0, 120.0, 2880.0, 1800.0, 1.5)];
        let tops: Vec<_> = outer(&rects).into_iter().filter(|e| e.side == 2).map(|e| barrier(&e)).collect();
        assert_eq!(tops, vec![(0, 0, 2559, 0), (2560, 180, 4479, 180), (4480, 120, 6399, 120)]);
        let right: Vec<_> = outer(&rects).into_iter().filter(|e| e.side == 1).map(|e| barrier(&e)).collect();
        assert_eq!(right, vec![(6400, 120, 6400, 1319)]);
    }

    #[test]
    fn home_and_leaving() {
        let rects = [at(0.0, 0.0, 2560.0, 1440.0, 1.0), at(2560.0, 180.0, 3840.0, 2160.0, 2.0), at(4480.0, 120.0, 2880.0, 1800.0, 1.5)];
        let tops: Vec<_> = outer(&rects).into_iter().filter(|e| e.side == 2).collect();
        // Back home at the top above the middle screen: on the middle screen's top.
        assert_eq!(nearest(&tops, 3000.0, 0.0, 2.0), Some((3000.0, 182.0)));
        // Up from the middle screen's top row leaves; up inside the left screen does not.
        assert!(leaves(&tops, 3000.0, 180.0, 3000.0, 179.0));
        assert!(!leaves(&tops, 1000.0, 500.0, 1000.0, 499.0));
        let bottoms: Vec<_> = outer(&rects).into_iter().filter(|e| e.side == 3).collect();
        assert!(leaves(&bottoms, 5000.0, 1319.0, 5000.0, 1320.5));
        assert!(!leaves(&bottoms, 3000.0, 1259.0, 3000.0, 1258.0));
    }
}
