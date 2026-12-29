//! Drawing into plain memory: premultiplied ARGB, one `u32` a pixel, as Wayland's shared memory
//! wants it. Rounded boxes, their edges and shadows, and finished pictures: all a shell surface needs.

/// Red, green, blue 0..255 and alpha 0..1, not premultiplied: the way the design tokens say it.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Color(pub u8, pub u8, pub u8, pub f32);

impl Color {
    pub fn fade(self, by: f32) -> Color {
        Color(self.0, self.1, self.2, self.3 * by)
    }
    fn at(self, cover: f32) -> [f32; 4] {
        let a = (self.3 * cover).clamp(0., 1.);
        [self.0 as f32 * a, self.1 as f32 * a, self.2 as f32 * a, 255. * a]
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Rect {
    pub x: f32,
    pub y: f32,
    pub w: f32,
    pub h: f32,
}

impl Rect {
    pub fn new(x: f32, y: f32, w: f32, h: f32) -> Rect {
        Rect { x, y, w, h }
    }
    pub fn grow(self, by: f32) -> Rect {
        Rect::new(self.x - by, self.y - by, self.w + 2. * by, self.h + 2. * by)
    }
    pub fn shift(self, dx: f32, dy: f32) -> Rect {
        Rect::new(self.x + dx, self.y + dy, self.w, self.h)
    }
    pub fn scale(self, k: f32) -> Rect {
        Rect::new(self.x * k, self.y * k, self.w * k, self.h * k)
    }
    pub fn round(self) -> Rect {
        let (x, y) = (self.x.round(), self.y.round());
        Rect::new(x, y, (self.x + self.w).round() - x, (self.y + self.h).round() - y)
    }
    pub fn contains(self, x: f32, y: f32) -> bool {
        x >= self.x && y >= self.y && x < self.x + self.w && y < self.y + self.h
    }
    pub fn union(self, o: Rect) -> Rect {
        let (x, y) = (self.x.min(o.x), self.y.min(o.y));
        Rect::new(x, y, (self.x + self.w).max(o.x + o.w) - x, (self.y + self.h).max(o.y + o.h) - y)
    }
}

/// Corner radii: top left, top right, bottom right, bottom left.
pub type Radii = [f32; 4];

/// A picture that is ready to be put down: premultiplied, `w` by `h`.
#[derive(Clone, Copy)]
pub struct Picture<'a> {
    pub px: &'a [u32],
    pub w: usize,
    pub h: usize,
}

pub struct Canvas<'a> {
    pub px: &'a mut [u32],
    pub w: usize,
    pub h: usize,
}

fn blend(under: &mut u32, over: [f32; 4]) {
    let keep = 1. - over[3] / 255.;
    let one = |shift: u32, value: f32| (((*under >> shift & 255) as f32 * keep + value + 0.5) as u32).min(255) << shift;
    *under = one(24, over[3]) | one(16, over[0]) | one(8, over[1]) | one(0, over[2]);
}

/// Puts one premultiplied pixel over another in whole numbers.
fn blend_pixel(under: &mut u32, over: u32) {
    let keep = 255 - (over >> 24);
    if keep == 0 {
        *under = over;
    } else if over != 0 {
        let odd = (*under & 0x00ff_00ff) * keep + 0x0080_0080;
        let even = (*under >> 8 & 0x00ff_00ff) * keep + 0x0080_0080;
        let odd = (odd + (odd >> 8 & 0x00ff_00ff)) >> 8 & 0x00ff_00ff;
        let even = (even + (even >> 8 & 0x00ff_00ff)) & 0xff00_ff00;
        *under = over.wrapping_add(odd | even);
    }
}

fn fade_pixel(pixel: u32, by: u32) -> u32 {
    let odd = ((pixel & 0x00ff_00ff) * by) >> 8 & 0x00ff_00ff;
    let even = (pixel >> 8 & 0x00ff_00ff) * by & 0xff00_ff00;
    odd | even
}

/// How much of the pixel around (x, y) a rounded box covers, 0..1.
pub fn cover(x: f32, y: f32, b: Rect, radii: Radii) -> f32 {
    let (cx, cy) = (b.x + b.w / 2., b.y + b.h / 2.);
    let r = radii[match (x < cx, y < cy) {
        (true, true) => 0,
        (false, true) => 1,
        (false, false) => 2,
        (true, false) => 3,
    }];
    let (qx, qy) = ((x - cx).abs() - b.w / 2. + r, (y - cy).abs() - b.h / 2. + r);
    let distance = qx.max(0.).hypot(qy.max(0.)) + qx.max(qy).min(0.) - r;
    (0.5 - distance).clamp(0., 1.)
}

/// The share of a blurred edge at `x` from it (positive is inside): the normal distribution's integral.
fn soft_edge(x: f32, sigma: f32) -> f32 {
    let t = x / (sigma * std::f32::consts::SQRT_2);
    // Abramowitz and Stegun 7.1.27, good to 5e-4: finer than one step of 8 bits.
    let a = t.abs();
    let p = 1. + a * (0.278393 + a * (0.230389 + a * (0.000972 + a * 0.078108)));
    let erf = 1. - 1. / (p * p * p * p);
    0.5 + 0.5 * if t < 0. { -erf } else { erf }
}

impl Canvas<'_> {
    pub fn clear(&mut self) {
        self.px.fill(0);
    }

    /// The whole pixels a box touches, inside the canvas.
    fn span(&self, b: Rect) -> (usize, usize, usize, usize) {
        let x = |v: f32| v.clamp(0., self.w as f32) as usize;
        let y = |v: f32| v.clamp(0., self.h as f32) as usize;
        (x(b.x.floor()), y(b.y.floor()), x((b.x + b.w).ceil()), y((b.y + b.h).ceil()))
    }

    pub fn erase(&mut self, b: Rect) {
        let (x0, y0, x1, y1) = self.span(b);
        for y in y0..y1 {
            self.px[y * self.w + x0..y * self.w + x1].fill(0);
        }
    }

    pub fn fill(&mut self, b: Rect, radii: Radii, color: Color) {
        let (x0, y0, x1, y1) = self.span(b);
        let widest = radii.iter().fold(0f32, |a, r| a.max(*r)).ceil() + 1.;
        for y in y0..y1 {
            let py = y as f32 + 0.5;
            let middle = py > b.y + widest && py < b.y + b.h - widest;
            for x in x0..x1 {
                let px = x as f32 + 0.5;
                let inside = middle && px > b.x + 1. && px < b.x + b.w - 1.
                    || py > b.y + 1. && py < b.y + b.h - 1. && px > b.x + widest && px < b.x + b.w - widest;
                let c = if inside { 1. } else { cover(px, py, b, radii) };
                if c > 0. {
                    blend(&mut self.px[y * self.w + x], color.at(c));
                }
            }
        }
    }

    /// A line of `width` just inside the box's edge.
    pub fn edge(&mut self, b: Rect, radii: Radii, width: f32, color: Color) {
        let (x0, y0, x1, y1) = self.span(b);
        let inner = b.grow(-width);
        let inner_radii = radii.map(|r| (r - width).max(0.));
        let deep = radii.iter().fold(width, |a, r| a.max(*r)).ceil() + 1.;
        for y in y0..y1 {
            let py = y as f32 + 0.5;
            let side_only = py > b.y + deep && py < b.y + b.h - deep;
            let mut x = x0;
            while x < x1 {
                let px = x as f32 + 0.5;
                if side_only && px > b.x + width + 1. && px < b.x + b.w - width - 2. {
                    x = ((b.x + b.w - width - 1.) as usize).max(x + 1);
                    continue;
                }
                let c = cover(px, py, b, radii) - cover(px, py, inner, inner_radii);
                if c > 0. {
                    blend(&mut self.px[y * self.w + x], color.at(c));
                }
                x += 1;
            }
        }
    }

    /// CSS `box-shadow` of a box, left out under the box itself: a rounded box, blurred. Along x the
    /// blur of each row is exact; along y it is summed over a few rows, which know the corner's curve.
    pub fn shadow(&mut self, b: Rect, radii: Radii, dy: f32, blur: f32, spread: f32, color: Color) {
        const ROWS: usize = 12;
        let s = b.shift(0., dy).grow(spread);
        if s.w <= 0. || s.h <= 0. {
            return;
        }
        let sigma = (blur / 2.).max(0.1);
        let r = (radii[0] + spread).clamp(0., s.w.min(s.h) / 2.);
        let (x0, y0, x1, y1) = self.span(s.grow(sigma * 3.));
        for y in y0..y1 {
            let py = y as f32 + 0.5;
            let (top, bottom) = ((py - 3. * sigma).max(s.y), (py + 3. * sigma).min(s.y + s.h));
            if top >= bottom {
                continue;
            }
            let step = (bottom - top) / ROWS as f32;
            let rows: [(f32, f32); ROWS] = std::array::from_fn(|i| {
                let (from, at) = (top + step * i as f32, top + step * (i as f32 + 0.5));
                let weight = soft_edge(py - from, sigma) - soft_edge(py - from - step, sigma);
                let into = (r - (at - s.y).min(s.y + s.h - at)).max(0.);
                (weight, r - (r * r - into * into).max(0.).sqrt())
            });
            for x in x0..x1 {
                let px = x as f32 + 0.5;
                let open = 1. - cover(px, py, b, radii);
                if open <= 0. {
                    continue;
                }
                let strength: f32 = rows.iter().map(|(weight, inset)| weight * (soft_edge(px - s.x - inset, sigma) - soft_edge(px - s.x - s.w + inset, sigma))).sum();
                if strength > 0.002 {
                    blend(&mut self.px[y * self.w + x], color.at(strength * open));
                }
            }
        }
    }

    /// A finished picture at a whole pixel. `light` below 0 darkens it by that share.
    pub fn picture(&mut self, p: Picture, x: i32, y: i32, alpha: f32, light: f32) {
        let fade = (alpha.clamp(0., 1.) * 256.) as u32;
        let dark = ((1. + light.min(0.)) * 256.) as u32;
        for row in 0..p.h as i32 {
            let ty = y + row;
            if ty < 0 || ty >= self.h as i32 {
                continue;
            }
            let from = (-x).max(0) as usize;
            let to = (self.w as i32 - x).clamp(0, p.w as i32) as usize;
            if from >= to {
                continue;
            }
            let source = &p.px[row as usize * p.w + from..row as usize * p.w + to];
            let start = ty as usize * self.w + (x + from as i32) as usize;
            for (under, over) in self.px[start..].iter_mut().zip(source) {
                let mut over = *over;
                if dark < 256 {
                    over = over & 0xff00_0000 | fade_pixel(over, dark) & 0x00ff_ffff;
                }
                blend_pixel(under, if fade < 256 { fade_pixel(over, fade) } else { over });
            }
        }
    }

    /// A picture drawn into any box: for the moments something grows, shrinks or is carried.
    pub fn picture_in(&mut self, p: Picture, b: Rect, alpha: f32) {
        if b.w < 0.5 || b.h < 0.5 {
            return;
        }
        let (x0, y0, x1, y1) = self.span(b);
        let (sx, sy) = (p.w as f32 / b.w, p.h as f32 / b.h);
        let texel = |x: i32, y: i32| -> [f32; 4] {
            if x < 0 || y < 0 || x >= p.w as i32 || y >= p.h as i32 {
                return [0.; 4];
            }
            let v = p.px[y as usize * p.w + x as usize];
            [(v >> 16 & 255) as f32, (v >> 8 & 255) as f32, (v & 255) as f32, (v >> 24) as f32]
        };
        for y in y0..y1 {
            let v = (y as f32 + 0.5 - b.y) * sy - 0.5;
            for x in x0..x1 {
                let u = (x as f32 + 0.5 - b.x) * sx - 0.5;
                let (fx, fy) = (u - u.floor(), v - v.floor());
                let (ix, iy) = (u.floor() as i32, v.floor() as i32);
                let (a, b2, c, d) = (texel(ix, iy), texel(ix + 1, iy), texel(ix, iy + 1), texel(ix + 1, iy + 1));
                let mix = std::array::from_fn(|i| {
                    ((a[i] * (1. - fx) + b2[i] * fx) * (1. - fy) + (c[i] * (1. - fx) + d[i] * fx) * fy) * alpha
                });
                blend(&mut self.px[y * self.w + x], mix);
            }
        }
    }

    /// Fades the picture out towards the canvas' ends: a strip that scrolls.
    pub fn fade_ends(&mut self, b: Rect, vertical: bool, start: f32, end: f32) {
        let (x0, y0, x1, y1) = self.span(b);
        for y in y0..y1 {
            for x in x0..x1 {
                let (at, length) = if vertical { (y as f32 + 0.5 - b.y, b.h) } else { (x as f32 + 0.5 - b.x, b.w) };
                let mut keep = 1f32;
                if start > 0. {
                    keep = keep.min(at / start);
                }
                if end > 0. {
                    keep = keep.min((length - at) / end);
                }
                if keep < 1. {
                    let p = &mut self.px[y * self.w + x];
                    *p = fade_pixel(*p, (keep.max(0.) * 256.) as u32);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_box_is_full_inside_and_empty_outside() {
        let mut px = vec![0; 40 * 40];
        let mut c = Canvas { px: &mut px, w: 40, h: 40 };
        c.fill(Rect::new(5., 5., 30., 30.), [8.; 4], Color(255, 0, 0, 1.));
        assert_eq!(c.px[20 * 40 + 20], 0xffff0000);
        assert_eq!(c.px[5 * 40 + 5], 0, "the corner is round");
        assert_eq!(c.px[5 * 40 + 20], 0xffff0000);
    }

    #[test]
    fn whole_number_blending_is_exact_at_the_ends() {
        let mut under = 0xff102030;
        blend_pixel(&mut under, 0);
        assert_eq!(under, 0xff102030);
        blend_pixel(&mut under, 0xff445566);
        assert_eq!(under, 0xff445566);
        let mut white = 0xffffffff;
        blend_pixel(&mut white, 0x80000000);
        assert_eq!(white, 0xff7f7f7f);
    }

    #[test]
    fn a_shadow_never_lies_under_its_box() {
        let mut px = vec![0; 100 * 100];
        let mut c = Canvas { px: &mut px, w: 100, h: 100 };
        c.shadow(Rect::new(30., 30., 40., 40.), [10.; 4], 4., 16., 0., Color(0, 0, 0, 1.));
        assert_eq!(c.px[50 * 100 + 50], 0);
        assert!(c.px[75 * 100 + 50] >> 24 > 30);
    }
}
