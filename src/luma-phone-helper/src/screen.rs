// SPDX-License-Identifier: Apache-2.0
//! The picture on the phone: one headline, one bar, one line of text.

use crate::{log, sys};
use ab_glyph::{Font, FontRef, PxScale, ScaleFont, VariableFont, point};
use std::fs::{File, OpenOptions};
use std::os::unix::fs::FileExt;
use std::sync::{Arc, Mutex};
use std::time::Duration;

static FIGTREE: &[u8] = include_bytes!("../../../assets/fonts/figtree/Figtree.ttf");

// Luma's quiet start screen (scripts/boot/render-firmware-theme.py).
const GROUND: [u8; 3] = [0x21, 0x25, 0x2b];
const INK: [u8; 3] = [0xf2, 0xf3, 0xf4];
const MUTED: [u8; 3] = [0xbf, 0xc3, 0xc8];
const TRACK: [u8; 3] = [0x3a, 0x3f, 0x47];

#[derive(Clone, Debug, PartialEq)]
pub struct View {
    pub title: String,
    /// 0 to 1; no bar without it.
    pub progress: Option<f32>,
    pub text: String,
    pub foot: String,
}

/// A picture in memory, one byte per colour.
pub struct Canvas {
    pub width: usize,
    pub height: usize,
    pub pixels: Vec<[u8; 3]>,
}

struct Type {
    font: FontRef<'static>,
}

impl Type {
    fn new(weight: f32) -> Option<Type> {
        let mut font = FontRef::try_from_slice(FIGTREE).ok()?;
        font.set_variation(b"wght", weight);
        Some(Type { font })
    }

    fn width(&self, text: &str, size: f32) -> f32 {
        let font = self.font.as_scaled(PxScale::from(size));
        let mut last = None;
        text.chars()
            .map(|c| {
                let id = font.glyph_id(c);
                let kern = last.map_or(0.0, |l| font.kern(l, id));
                last = Some(id);
                kern + font.h_advance(id)
            })
            .sum()
    }

    /// Break into lines no wider than `most`.
    fn lines(&self, text: &str, size: f32, most: f32) -> Vec<String> {
        let mut lines = vec![String::new()];
        for word in text.split_whitespace() {
            let line = lines.last().cloned().unwrap_or_default();
            let longer = if line.is_empty() { word.to_string() } else { format!("{line} {word}") };
            if line.is_empty() || self.width(&longer, size) <= most {
                *lines.last_mut().unwrap() = longer;
            } else {
                lines.push(word.to_string());
            }
        }
        lines
    }
}

impl Canvas {
    pub fn new(width: usize, height: usize) -> Canvas {
        Canvas { width, height, pixels: vec![GROUND; width * height] }
    }

    fn mix(&mut self, x: i32, y: i32, colour: [u8; 3], amount: f32) {
        if x < 0 || y < 0 || x as usize >= self.width || y as usize >= self.height || amount <= 0.0 {
            return;
        }
        let pixel = &mut self.pixels[y as usize * self.width + x as usize];
        for (p, c) in pixel.iter_mut().zip(colour) {
            *p = (*p as f32 + (c as f32 - *p as f32) * amount.min(1.0)).round() as u8;
        }
    }

    /// Centred lines of text; returns where they end.
    fn write(&mut self, kind: &Type, text: &str, size: f32, top: f32, colour: [u8; 3]) -> f32 {
        let font = kind.font.as_scaled(PxScale::from(size));
        let mut base = top + font.ascent();
        for line in kind.lines(text, size, self.width as f32 * 0.8) {
            let mut x = (self.width as f32 - kind.width(&line, size)) / 2.0;
            let mut last = None;
            for c in line.chars() {
                let id = font.glyph_id(c);
                x += last.map_or(0.0, |l| font.kern(l, id));
                last = Some(id);
                let glyph = id.with_scale_and_position(PxScale::from(size), point(x, base));
                if let Some(shape) = kind.font.outline_glyph(glyph) {
                    let at = shape.px_bounds().min;
                    shape.draw(|dx, dy, amount| self.mix(at.x as i32 + dx as i32, at.y as i32 + dy as i32, colour, amount));
                }
                x += font.h_advance(id);
            }
            base += size * 1.35;
        }
        base - font.ascent()
    }

    /// A bar with round ends.
    fn bar(&mut self, left: f32, top: f32, width: f32, height: f32, colour: [u8; 3]) {
        let radius = height / 2.0;
        for y in top.floor() as i32..=(top + height).ceil() as i32 {
            for x in left.floor() as i32..=(left + width).ceil() as i32 {
                let (cx, cy) = (x as f32 + 0.5, y as f32 + 0.5);
                let near = cx.clamp(left + radius, (left + width - radius).max(left + radius));
                let distance = ((cx - near).powi(2) + (cy - top - radius).powi(2)).sqrt();
                self.mix(x, y, colour, radius - distance + 0.5);
            }
        }
    }

    pub fn draw(&mut self, view: &View) {
        self.pixels.fill(GROUND);
        let (Some(bold), Some(plain)) = (Type::new(650.0), Type::new(450.0)) else { return };
        let unit = self.width.min(self.height) as f32 / 360.0;
        let mut y = self.height as f32 * 0.40;
        y = self.write(&bold, &view.title, 29.0 * unit, y, INK) + 26.0 * unit;
        if let Some(progress) = view.progress {
            let (width, height) = (220.0 * unit, 6.0 * unit);
            let left = (self.width as f32 - width) / 2.0;
            self.bar(left, y, width, height, TRACK);
            let filled = width * progress.clamp(0.0, 1.0);
            if filled > 0.0 {
                self.bar(left, y, filled.max(height), height, INK);
            }
            y += height + 20.0 * unit;
        }
        self.write(&plain, &view.text, 15.0 * unit, y, MUTED);
        self.write(&plain, &view.foot, 15.0 * unit, self.height as f32 * 0.86, MUTED);
    }
}

struct Panel {
    device: File,
    frame: sys::Frame,
}

impl Panel {
    fn open() -> Option<Panel> {
        let device = OpenOptions::new().read(true).write(true).open("/dev/fb0").ok()?;
        let frame = sys::frame(&device).ok()?;
        if !matches!(frame.depth, 16 | 24 | 32) || frame.width == 0 || frame.stride * 8 < frame.width * frame.depth {
            return None;
        }
        if let Ok(console) = OpenOptions::new().read(true).write(true).open("/dev/tty0") {
            sys::quiet_console(&console);
        }
        sys::light_up(&device);
        Some(Panel { device, frame })
    }

    fn show(&self, canvas: &Canvas) {
        let f = &self.frame;
        let bytes = f.depth / 8;
        let mut out = vec![0u8; f.stride * f.height];
        for (row, line) in canvas.pixels.chunks_exact(f.width).zip(out.chunks_exact_mut(f.stride)) {
            for (pixel, place) in row.iter().zip(line.chunks_exact_mut(bytes)) {
                let [r, g, b] = pixel.map(u32::from);
                let value = if f.depth == 16 {
                    (r >> 3) << f.shift[0] | (g >> 2) << f.shift[1] | (b >> 3) << f.shift[2]
                } else {
                    r << f.shift[0] | g << f.shift[1] | b << f.shift[2] | if bytes == 4 { 0xff << 24 } else { 0 }
                };
                place.copy_from_slice(&value.to_le_bytes()[..bytes]);
            }
        }
        let _ = self.device.write_all_at(&out, 0);
    }
}

/// Shared with the thread that draws.
#[derive(Clone)]
pub struct Screen(Arc<Mutex<View>>);

impl Screen {
    pub fn start(first: View) -> Screen {
        let screen = Screen(Arc::new(Mutex::new(first)));
        let shared = screen.clone();
        std::thread::spawn(move || shared.run());
        screen
    }

    pub fn show(&self, change: impl FnOnce(&mut View)) {
        if let Ok(mut view) = self.0.lock() {
            change(&mut view);
        }
    }

    fn run(&self) {
        let mut panel = None;
        let mut drawn = None;
        let mut waited = 0;
        loop {
            if panel.is_none() {
                panel = Panel::open();
                match &panel {
                    Some(p) => log::line(&format!("screen: {}x{}, {} bits", p.frame.width, p.frame.height, p.frame.depth)),
                    None if waited == 100 => log::line("screen: none"),
                    None => {}
                }
                waited += 1;
            }
            let view = self.0.lock().map(|v| v.clone()).ok();
            if let (Some(p), Some(view)) = (&panel, view)
                && drawn.as_ref() != Some(&view)
            {
                let mut canvas = Canvas::new(p.frame.width, p.frame.height);
                canvas.draw(&view);
                p.show(&canvas);
                drawn = Some(view);
            }
            std::thread::sleep(Duration::from_millis(200));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_size_can_be_drawn() {
        let view = View {
            title: "Installing Luma".into(),
            progress: Some(0.4),
            text: "42%".into(),
            foot: "Keep the cable connected".into(),
        };
        for (w, h) in [(1080, 2424), (2424, 1080), (240, 240), (1, 1), (7, 3)] {
            let mut c = Canvas::new(w, h);
            c.draw(&view);
            assert!(w < 200 || c.pixels.contains(&INK));
        }
        if let Ok(path) = std::env::var("SCREEN_PPM") {
            let mut c = Canvas::new(1080, 2424);
            c.draw(&view);
            let mut out = format!("P6 {} {} 255\n", c.width, c.height).into_bytes();
            out.extend(c.pixels.iter().flatten());
            std::fs::write(path, out).unwrap();
        }
    }
}
