//! Window mode: the window on the sender's wallpaper, composed at the sender.
//!
//! The same presentation as luma-cast (src/luma-cast/luma_cast/compose.py):
//! the window is cropped to its opaque bounds (dropping client-side shadow
//! margins), fitted with an even 4% margin and at most 1.5x enlargement,
//! clipped to Luma's window corner radius with the 1 px inner stroke and the
//! three-layer window elevation shadow, over the person's wallpaper, softened.
//! The window layer is one fragment shader on the GPU (WINDOW_SHADER, the text
//! of compose.py's); the wallpaper is rendered once per cast. Constants and the
//! shader are checked against compose.py by the tests below.

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use gst::prelude::*;
use gst_video::prelude::*;

use crate::{Error, Result};

pub const PADDING_FRACTION: f64 = 0.04;
pub const MAX_UPSCALE: f64 = 1.5;
/// design-tokens.json radius.window, logical px.
pub const WINDOW_RADIUS: f64 = 15.0;

/// design-tokens.json window_elevation for one colour scheme.
pub struct Elevation {
    /// Shadow colour as 0..255 channels.
    pub color: [u8; 3],
    /// (y offset, blur, spread, alpha) per layer.
    pub layers: [(i32, i32, i32, f64); 3],
    pub stroke: f64,
}

pub const ELEVATION_LIGHT: Elevation = Elevation {
    color: [25, 27, 31],
    layers: [(2, 5, 0, 0.18), (18, 42, -14, 0.42), (54, 110, -28, 0.56)],
    stroke: 0.82,
};

pub const ELEVATION_DARK: Elevation = Elevation {
    color: [9, 11, 14],
    layers: [(3, 8, 0, 0.38), (22, 52, -15, 0.72), (64, 120, -30, 0.82)],
    stroke: 0.045,
};

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Scheme {
    #[default]
    Light,
    Dark,
}

impl Scheme {
    pub fn elevation(self) -> &'static Elevation {
        match self {
            Self::Light => &ELEVATION_LIGHT,
            Self::Dark => &ELEVATION_DARK,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Rect {
    pub x: f64,
    pub y: f64,
    pub w: f64,
    pub h: f64,
}

/// Python's round(): halves go to the even neighbour.
fn pyround(v: f64) -> f64 {
    v.round_ties_even()
}

/// Where the window goes in the output: centred, an even margin of 4% of the
/// shorter side, never enlarged more than 1.5x. Returns (rect in output
/// pixels, scale from buffer pixels to output pixels). compose.fit_window.
pub fn fit_window(content_w: u32, content_h: u32, out_w: u32, out_h: u32) -> (Rect, f64) {
    if content_w == 0 || content_h == 0 {
        return (Rect::default(), 0.0);
    }
    let (cw, ch, ow, oh) = (content_w as f64, content_h as f64, out_w as f64, out_h as f64);
    let margin = pyround(ow.min(oh) * PADDING_FRACTION);
    let avail_w = (ow - 2.0 * margin).max(1.0);
    let avail_h = (oh - 2.0 * margin).max(1.0);
    let scale = (avail_w / cw).min(avail_h / ch).min(MAX_UPSCALE);
    let (w, h) = (pyround(cw * scale), pyround(ch * scale));
    (Rect { x: pyround((ow - w) / 2.0), y: pyround((oh - h) / 2.0), w, h }, scale)
}

/// The opaque window inside a captured RGBA buffer, dropping client-side
/// shadows and stream padding: (x, y, w, h), or None when no opaque window is
/// found (the whole buffer is used then). compose.content_bounds.
pub fn content_bounds(rgba: &[u8], width: usize, height: usize, stride: usize) -> Option<(u32, u32, u32, u32)> {
    if width < 4 || height < 4 {
        return None;
    }
    let alpha = |r: usize, c: usize| rgba[r * stride + c * 4 + 3];
    let opaque_run = |r: usize, from: usize, to: usize| (from..to).filter(|&c| alpha(r, c) == 255).count();
    let counts: Vec<usize> = (0..height).map(|r| opaque_run(r, 0, width)).collect();
    let peak = *counts.iter().max()?;
    if peak < 8 {
        return None;
    }
    // Horizontal extent from the widest rows: the first and last pair of opaque pixels.
    let (mut lefts, mut rights) = (Vec::new(), Vec::new());
    for (r, &count) in counts.iter().enumerate() {
        if count as f64 >= 0.8 * peak as f64 {
            let pair = |c: usize| alpha(r, c) == 255 && alpha(r, c + 1) == 255;
            if let Some(first) = (0..width - 1).find(|&c| pair(c)) {
                let last = (0..width - 1).rev().find(|&c| pair(c)).unwrap_or(first);
                lefts.push(first);
                rights.push(last + 2);
            }
        }
    }
    if lefts.is_empty() {
        return None;
    }
    lefts.sort_unstable();
    rights.sort_unstable();
    let (left, right) = (lefts[lefts.len() / 2], rights[rights.len() / 2]);
    if right < left + 8 {
        return None;
    }
    let span = right - left;
    let dense: Vec<usize> = (0..height).filter(|&r| opaque_run(r, left, right) as f64 >= 0.6 * span as f64).collect();
    let (mut top, mut bottom) = (*dense.first()?, *dense.last()?);
    // Rows at the rounded corners are narrower; keep rows opaque across the middle half.
    let (m0, m1) = (left + span / 4, right - span / 4);
    let full = |r: usize| opaque_run(r, m0, m1) == m1 - m0;
    while top > 0 && full(top - 1) {
        top -= 1;
    }
    while bottom < height - 1 && full(bottom + 1) {
        bottom += 1;
    }
    Some((left as u32, top as u32, span as u32, (bottom - top + 1) as u32))
}

/// glshader `uniforms` for WINDOW_SHADER. compose.shader_uniforms.
#[allow(clippy::too_many_arguments)]
pub fn shader_uniforms(
    out: (u32, u32),
    rect: Rect,
    crop: (f64, f64, f64, f64),
    tex: (u32, u32),
    window_scale: f64,
    monitor_scale: f64,
    scheme: Scheme,
    content_alpha: f64,
) -> gst::Structure {
    let tokens = scheme.elevation();
    // Output px per logical window px.
    let unit = (window_scale * monitor_scale).max(0.35);
    let radius = WINDOW_RADIUS * unit + 0.5;
    let mut s = gst::Structure::builder("uniforms")
        .field("out_w", out.0 as f32)
        .field("out_h", out.1 as f32)
        .field("rect_x", rect.x as f32)
        .field("rect_y", rect.y as f32)
        .field("rect_w", rect.w as f32)
        .field("rect_h", rect.h as f32)
        .field("crop_x", crop.0 as f32)
        .field("crop_y", crop.1 as f32)
        .field("crop_w", crop.2 as f32)
        .field("crop_h", crop.3 as f32)
        .field("tex_w", tex.0 as f32)
        .field("tex_h", tex.1 as f32)
        .field("radius", radius as f32)
        .field("unit", unit as f32)
        .field("stroke_alpha", tokens.stroke as f32)
        .field("content_alpha", content_alpha as f32)
        .field("shadow_r", tokens.color[0] as f32 / 255.0)
        .field("shadow_g", tokens.color[1] as f32 / 255.0)
        .field("shadow_b", tokens.color[2] as f32 / 255.0)
        .build();
    for (i, (dy, blur, spread, alpha)) in tokens.layers.iter().enumerate() {
        s.set(format!("l{i}_y"), *dy as f32);
        s.set(format!("l{i}_blur"), *blur as f32);
        s.set(format!("l{i}_spread"), *spread as f32);
        s.set(format!("l{i}_alpha"), *alpha as f32);
    }
    s
}

/// Where the window currently sits in the output, for mapping receiver input.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Placement {
    pub out: (u32, u32),
    pub rect: Rect,
    /// The window inside the captured buffer, buffer pixels.
    pub crop: (u32, u32, u32, u32),
    pub texture: (u32, u32),
}

/// The live placement, shared between the compositor and the input path.
#[derive(Debug, Default)]
pub struct View(Mutex<Option<Placement>>);

impl View {
    pub fn placement(&self) -> Option<Placement> {
        *self.0.lock().unwrap()
    }

    fn set(&self, p: Placement) {
        *self.0.lock().unwrap() = Some(p);
    }

    /// A point of the sent picture (0..65535 on each axis) as the same point
    /// of the captured window stream; points off the window clamp to its edge.
    pub fn map(&self, x: u64, y: u64) -> (u64, u64) {
        let Some(p) = self.placement() else { return (x, y) };
        if p.rect.w <= 0.0 || p.rect.h <= 0.0 || p.texture.0 == 0 || p.texture.1 == 0 {
            return (x, y);
        }
        let axis = |n: u64, out: u32, start: f64, len: f64, crop0: u32, crop_len: u32, tex: u32| {
            let px = n.min(65535) as f64 / 65535.0 * out as f64;
            let t = ((px - start) / len).clamp(0.0, 1.0);
            let texel = crop0 as f64 + t * crop_len as f64;
            ((texel / tex as f64).clamp(0.0, 1.0) * 65535.0).round() as u64
        };
        (
            axis(x, p.out.0, p.rect.x, p.rect.w, p.crop.0, p.crop.2, p.texture.0),
            axis(y, p.out.1, p.rect.y, p.rect.h, p.crop.1, p.crop.3, p.texture.1),
        )
    }
}

/// What window mode composes with: the sender's look at cast start.
#[derive(Clone)]
pub struct Settings {
    pub scheme: Scheme,
    /// The primary monitor's scale (buffer px per logical px).
    pub monitor_scale: f64,
    pub wallpaper: Option<PathBuf>,
    /// Background colour under (or instead of) the wallpaper, 0..1.
    pub color: [f64; 3],
    pub view: Arc<View>,
    background: Arc<Mutex<Option<(u32, u32, Arc<Vec<u8>>)>>>,
}

impl std::fmt::Debug for Settings {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Settings")
            .field("scheme", &self.scheme)
            .field("monitor_scale", &self.monitor_scale)
            .field("wallpaper", &self.wallpaper)
            .field("color", &self.color)
            .finish()
    }
}

const DEFAULT_COLOR: [f64; 3] = [0.16, 0.18, 0.21];

impl Settings {
    pub fn new(scheme: Scheme, monitor_scale: f64, wallpaper: Option<PathBuf>, color: [f64; 3]) -> Self {
        Self { scheme, monitor_scale, wallpaper, color, view: Arc::default(), background: Arc::default() }
    }

    /// The person's colour scheme, background and primary monitor scale now.
    pub async fn current() -> Self {
        let scheme = color_scheme();
        let (wallpaper, color) = wallpaper_path(scheme);
        let monitor_scale = match tokio::time::timeout(Duration::from_secs(2), primary_monitor_scale()).await {
            Ok(Some(s)) if s > 0.0 => s,
            _ => 1.0,
        };
        Self::new(scheme, monitor_scale, wallpaper, color)
    }

    /// The softened wallpaper covering `w` x `h`, straight RGBA; rendered once per size.
    pub fn background(&self, w: u32, h: u32) -> Arc<Vec<u8>> {
        let mut cache = self.background.lock().unwrap();
        if let Some((cw, ch, data)) = cache.as_ref() {
            if (*cw, *ch) == (w, h) {
                return data.clone();
            }
        }
        let data = Arc::new(render_background(w, h, self.wallpaper.as_deref(), self.color));
        *cache = Some((w, h, data.clone()));
        data
    }
}

// -- the person's settings -----------------------------------------------------------------------

/// `gsettings get` as a plain string (GVariant string quoting removed).
fn gsetting(schema: &str, key: &str) -> Option<String> {
    let out = Command::new("gsettings").args(["get", schema, key]).output().ok()?;
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8(out.stdout).ok()?;
    let text = text.trim();
    let inner = text.strip_prefix('\'').and_then(|t| t.strip_suffix('\'')).unwrap_or(text);
    Some(inner.replace("\\'", "'").replace("\\\\", "\\"))
}

pub fn color_scheme() -> Scheme {
    match gsetting("org.gnome.desktop.interface", "color-scheme").as_deref() {
        Some("prefer-dark") => Scheme::Dark,
        _ => Scheme::Light,
    }
}

fn uri_to_path(uri: &str) -> Option<PathBuf> {
    if uri.starts_with('/') {
        return Some(PathBuf::from(uri));
    }
    let rest = uri.strip_prefix("file://")?;
    let path = rest.find('/').map(|i| &rest[i..])?;
    // Percent-decoding.
    let bytes = path.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(b) = u8::from_str_radix(std::str::from_utf8(&bytes[i + 1..i + 3]).ok()?, 16) {
                out.push(b);
                i += 3;
                continue;
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    use std::os::unix::ffi::OsStringExt;
    Some(PathBuf::from(std::ffi::OsString::from_vec(out)))
}

fn tag<'a>(text: &'a str, name: &str) -> Option<&'a str> {
    let open = format!("<{name}>");
    let start = text.find(&open)? + open.len();
    let end = text[start..].find(&format!("</{name}>"))? + start;
    Some(text[start..end].trim())
}

/// The current image of a GNOME time-of-day/slideshow background XML.
/// compose.resolve_slideshow.
pub fn resolve_slideshow(path: &Path, now: f64) -> Option<PathBuf> {
    let text = std::fs::read_to_string(path).ok()?;
    let begin = match tag(&text, "starttime") {
        Some(st) => {
            let num = |t: &str, d: i32| tag(st, t).and_then(|v| v.parse().ok()).unwrap_or(d);
            // SAFETY: mktime reads and normalises a zeroed, filled-in tm.
            unsafe {
                let mut tm: libc::tm = std::mem::zeroed();
                tm.tm_year = num("year", 2011) - 1900;
                tm.tm_mon = num("month", 1) - 1;
                tm.tm_mday = num("day", 1);
                tm.tm_hour = num("hour", 0);
                tm.tm_min = num("minute", 0);
                tm.tm_sec = num("second", 0);
                tm.tm_isdst = -1;
                libc::mktime(&mut tm) as f64
            }
        }
        None => 0.0,
    };
    // (duration, from, to) in document order.
    let mut items: Vec<(f64, Option<String>, Option<String>)> = Vec::new();
    let mut rest = text.as_str();
    loop {
        let s = rest.find("<static>");
        let t = rest.find("<transition");
        let (kind, at) = match (s, t) {
            (Some(s), Some(t)) if s < t => ("static", s),
            (Some(s), None) => ("static", s),
            (_, Some(t)) => ("transition", t),
            (None, None) => break,
        };
        let close = format!("</{kind}>");
        let Some(end) = rest[at..].find(&close).map(|e| e + at) else { break };
        let body = &rest[at..end];
        let duration = tag(body, "duration").and_then(|d| d.parse().ok()).unwrap_or(0.0);
        if kind == "static" {
            let f = tag(body, "file").map(str::to_string);
            items.push((duration, f.clone(), f));
        } else {
            items.push((duration, tag(body, "from").map(str::to_string), tag(body, "to").map(str::to_string)));
        }
        rest = &rest[end + close.len()..];
    }
    let total: f64 = items.iter().map(|i| i.0).sum();
    if items.is_empty() || total <= 0.0 {
        return items.iter().find_map(|i| i.1.clone()).map(PathBuf::from);
    }
    let mut offset = (now - begin).rem_euclid(total);
    for (duration, from, to) in &items {
        if offset < *duration {
            if from != to && offset > duration / 2.0 {
                return to.as_ref().map(PathBuf::from);
            }
            return from.as_ref().map(PathBuf::from);
        }
        offset -= duration;
    }
    items.last().and_then(|i| i.1.clone()).map(PathBuf::from)
}

/// (image path or None, primary colour) for the person's background. compose.wallpaper_path.
pub fn wallpaper_path(scheme: Scheme) -> (Option<PathBuf>, [f64; 3]) {
    const SCHEMA: &str = "org.gnome.desktop.background";
    let mut color = DEFAULT_COLOR;
    let key = if scheme == Scheme::Dark { "picture-uri-dark" } else { "picture-uri" };
    let uri = gsetting(SCHEMA, key).filter(|u| !u.is_empty()).or_else(|| gsetting(SCHEMA, "picture-uri")).unwrap_or_default();
    if let Some(primary) = gsetting(SCHEMA, "primary-color") {
        if primary.len() == 7 && primary.starts_with('#') {
            let c = |i: usize| u8::from_str_radix(&primary[i..i + 2], 16).map(|v| v as f64 / 255.0);
            if let (Ok(r), Ok(g), Ok(b)) = (c(1), c(3), c(5)) {
                color = [r, g, b];
            }
        }
    }
    if gsetting(SCHEMA, "picture-options").as_deref() == Some("none") {
        return (None, color);
    }
    let mut path = uri_to_path(&uri);
    if path.as_ref().is_some_and(|p| p.extension().is_some_and(|e| e == "xml")) {
        let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
        path = path.and_then(|p| resolve_slideshow(&p, now));
    }
    if let Some(p) = path.filter(|p| p.exists()) {
        return (Some(p), color);
    }
    for fallback in ["/usr/share/backgrounds/luma/prism.png", "/usr/share/backgrounds/default.png"] {
        if Path::new(fallback).exists() {
            return (Some(fallback.into()), color);
        }
    }
    (None, color)
}

type DisplayState = (
    u32,
    Vec<(
        (String, String, String, String),
        Vec<(String, i32, i32, f64, f64, Vec<f64>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>)>,
        std::collections::HashMap<String, zbus::zvariant::OwnedValue>,
    )>,
    Vec<(i32, i32, f64, u32, bool, Vec<(String, String, String, String)>, std::collections::HashMap<String, zbus::zvariant::OwnedValue>)>,
    std::collections::HashMap<String, zbus::zvariant::OwnedValue>,
);

/// The primary logical monitor's scale from mutter's DisplayConfig (luma-cast uses the same).
pub async fn primary_monitor_scale() -> Option<f64> {
    let conn = zbus::Connection::session().await.ok()?;
    let proxy = zbus::Proxy::new(&conn, "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig")
        .await
        .ok()?;
    let reply = proxy.call_method("GetCurrentState", &()).await.ok()?;
    let (_serial, _monitors, logical, _props): DisplayState = reply.body().deserialize().ok()?;
    logical.iter().find(|l| l.4).or(logical.first()).map(|l| l.2)
}

// -- wallpaper -----------------------------------------------------------------------------------

/// Decode an image file to straight RGBA with GStreamer (pngdec, jpegdec, ...).
fn decode_image(path: &Path) -> Option<(usize, usize, Vec<u8>)> {
    let pipeline = gst::parse::launch("filesrc name=src ! decodebin ! videoconvert ! video/x-raw,format=RGBA ! appsink name=sink sync=false")
        .ok()?
        .downcast::<gst::Pipeline>()
        .ok()?;
    pipeline.by_name("src")?.set_property("location", path.to_str()?);
    let sink = pipeline.by_name("sink")?.downcast::<gst_app::AppSink>().ok()?;
    pipeline.set_state(gst::State::Playing).ok()?;
    let sample = sink.try_pull_sample(gst::ClockTime::from_seconds(10));
    let _ = pipeline.set_state(gst::State::Null);
    let sample = sample?;
    let info = gst_video::VideoInfo::from_caps(sample.caps()?).ok()?;
    let frame = gst_video::VideoFrameRef::from_buffer_ref_readable(sample.buffer()?, &info).ok()?;
    let (w, h) = (info.width() as usize, info.height() as usize);
    let stride = frame.plane_stride()[0] as usize;
    let data = frame.plane_data(0).ok()?;
    let mut out = Vec::with_capacity(w * h * 4);
    for r in 0..h {
        out.extend_from_slice(&data[r * stride..r * stride + w * 4]);
    }
    Some((w, h, out))
}

#[derive(Clone, Copy)]
enum Filter {
    /// Area average (gdk-pixbuf HYPER when shrinking).
    Area,
    Bilinear,
}

/// Taps (source index, weight) for each output index of one axis.
fn taps(src: usize, dst: usize, filter: Filter) -> Vec<Vec<(usize, f32)>> {
    let ratio = src as f64 / dst as f64;
    (0..dst)
        .map(|o| match filter {
            Filter::Area if ratio > 1.0 => {
                let (a, b) = (o as f64 * ratio, (o + 1) as f64 * ratio);
                let mut v = Vec::new();
                let mut i = a.floor() as usize;
                while (i as f64) < b && i < src {
                    let cover = (b.min(i as f64 + 1.0) - a.max(i as f64)) / ratio;
                    if cover > 0.0 {
                        v.push((i, cover as f32));
                    }
                    i += 1;
                }
                v
            }
            _ => {
                let c = ((o as f64 + 0.5) * ratio - 0.5).clamp(0.0, (src - 1) as f64);
                let i = c.floor() as usize;
                let f = (c - i as f64) as f32;
                if i + 1 < src && f > 0.0 {
                    vec![(i, 1.0 - f), (i + 1, f)]
                } else {
                    vec![(i, 1.0)]
                }
            }
        })
        .collect()
}

/// Resample premultiplied RGBA floats.
fn resize(src: &[f32], sw: usize, sh: usize, dw: usize, dh: usize, filter: Filter) -> Vec<f32> {
    let tx = taps(sw, dw, filter);
    let ty = taps(sh, dh, filter);
    let mut mid = vec![0f32; dw * sh * 4];
    for y in 0..sh {
        for (x, t) in tx.iter().enumerate() {
            let mut acc = [0f32; 4];
            for &(i, w) in t {
                let p = &src[(y * sw + i) * 4..(y * sw + i) * 4 + 4];
                for c in 0..4 {
                    acc[c] += p[c] * w;
                }
            }
            mid[(y * dw + x) * 4..(y * dw + x) * 4 + 4].copy_from_slice(&acc);
        }
    }
    let mut out = vec![0f32; dw * dh * 4];
    for (y, t) in ty.iter().enumerate() {
        for &(i, w) in t {
            let row = &mid[i * dw * 4..(i + 1) * dw * 4];
            let dst = &mut out[y * dw * 4..(y + 1) * dw * 4];
            for (d, s) in dst.iter_mut().zip(row) {
                *d += s * w;
            }
        }
    }
    out
}

/// The wallpaper covering the output, softened like compose.render_background
/// (shrink to about 1/6 in two steps, grow back), straight opaque RGBA.
pub fn render_background(out_w: u32, out_h: u32, path: Option<&Path>, color: [f64; 3]) -> Vec<u8> {
    let (ow, oh) = (out_w as usize, out_h as usize);
    let base = [(color[0] * 255.0) as f32, (color[1] * 255.0) as f32, (color[2] * 255.0) as f32];
    let mut out = vec![0u8; ow * oh * 4];
    for px in out.chunks_exact_mut(4) {
        px.copy_from_slice(&[base[0].round() as u8, base[1].round() as u8, base[2].round() as u8, 255]);
    }
    let Some((iw, ih, rgba)) = path.and_then(decode_image) else { return out };
    if iw == 0 || ih == 0 {
        return out;
    }
    // Premultiplied floats.
    let mut img: Vec<f32> = rgba
        .chunks_exact(4)
        .flat_map(|p| {
            let a = p[3] as f32 / 255.0;
            [p[0] as f32 * a, p[1] as f32 * a, p[2] as f32 * a, p[3] as f32]
        })
        .collect();
    let (mut w, mut h) = (iw, ih);
    let scale = (ow as f64 / w as f64).max(oh as f64 / h as f64);
    if scale < 4.0 {
        let small_w = (pyround(w as f64 * scale / 6.0) as usize).max(8);
        let small_h = (pyround(h as f64 * scale / 6.0) as usize).max(8);
        for (nw, nh, f) in [(small_w * 2, small_h * 2, Filter::Area), (small_w, small_h, Filter::Area), (small_w * 3, small_h * 3, Filter::Bilinear)] {
            img = resize(&img, w, h, nw, nh, f);
            (w, h) = (nw, nh);
        }
    }
    let cover = (ow as f64 / w as f64).max(oh as f64 / h as f64);
    let (cw, ch) = ((pyround(w as f64 * cover) as usize).max(ow), (pyround(h as f64 * cover) as usize).max(oh));
    img = resize(&img, w, h, cw, ch, Filter::Bilinear);
    let (x0, y0) = ((cw - ow) / 2, (ch - oh) / 2);
    for y in 0..oh {
        for x in 0..ow {
            let s = &img[((y + y0) * cw + x + x0) * 4..((y + y0) * cw + x + x0) * 4 + 4];
            let rest = 1.0 - (s[3] / 255.0).clamp(0.0, 1.0);
            let d = &mut out[(y * ow + x) * 4..(y * ow + x) * 4 + 4];
            for c in 0..3 {
                d[c] = (s[c] + base[c] * rest).round().clamp(0.0, 255.0) as u8;
            }
        }
    }
    out
}

// -- the GStreamer part --------------------------------------------------------------------------

/// The compositor bin: RGBA window frames in (system memory), the composed
/// picture out as NV12 `w` x `h` at `fps` (system memory, for any encoder).
pub struct Compositor {
    pub bin: gst::Bin,
    background: gst_app::AppSrc,
    picture: Arc<Vec<u8>>,
}

impl Compositor {
    pub fn new(settings: &Settings, w: u32, h: u32, fps: u32) -> Result<Self> {
        let latency = 1_000_000_000u64 / fps.max(1) as u64;
        let desc = format!(
            "glupload ! glcolorconvert ! video/x-raw(memory:GLMemory),format=RGBA ! tee name=windowtee \
             glvideomixerelement name=mixer background=transparent latency={latency} force-live=true ! \
             video/x-raw(memory:GLMemory),format=RGBA,width={w},height={h},framerate={fps}/1 ! \
             glcolorconvert ! video/x-raw(memory:GLMemory),format=NV12 ! gldownload ! capsfilter caps=video/x-raw,format=NV12 \
             appsrc name=background is-live=true format=time do-timestamp=true \
             caps=\"video/x-raw,format=RGBA,width={w},height={h},framerate=0/1\" ! glupload ! glcolorconvert ! mixer.sink_0 \
             windowtee. ! queue leaky=downstream max-size-buffers=2 ! glshader name=windowshader ! \
             video/x-raw(memory:GLMemory),format=RGBA,width={w},height={h} ! mixer.sink_1 \
             windowtee. ! queue leaky=downstream max-size-buffers=1 ! videorate drop-only=true max-rate=3 ! \
             gldownload ! video/x-raw,format=RGBA ! appsink name=analysis sync=false max-buffers=1 drop=true"
        );
        let bin = gst::parse::bin_from_description(&desc, true).map_err(|e| Error::Gst(e.to_string()))?;
        let get = |n: &str| bin.by_name(n).ok_or_else(|| Error::Gst(format!("compose: no {n}")));
        let mixer = get("mixer")?;
        for (pad, z) in [("sink_0", 0u32), ("sink_1", 5)] {
            if let Some(p) = mixer.static_pad(pad) {
                p.set_property("zorder", z);
            }
        }
        let shader = get("windowshader")?;
        shader.set_property("fragment", WINDOW_SHADER);
        // Until the first analysis: the wallpaper alone, not a stretched guess.
        let none = Rect { x: 0.0, y: 0.0, w: 1.0, h: 1.0 };
        shader.set_property("uniforms", shader_uniforms((w, h), none, (0.0, 0.0, 1.0, 1.0), (1, 1), 1.0, settings.monitor_scale, settings.scheme, 0.0));
        let analysis = get("analysis")?.downcast::<gst_app::AppSink>().map_err(|_| Error::Gst("compose: analysis".into()))?;
        let background = get("background")?.downcast::<gst_app::AppSrc>().map_err(|_| Error::Gst("compose: background".into()))?;

        let (view, scheme, monitor_scale) = (settings.view.clone(), settings.scheme, settings.monitor_scale);
        let last: Mutex<Option<((u32, u32, u32, u32), (u32, u32))>> = Mutex::new(None);
        analysis.set_callbacks(
            gst_app::AppSinkCallbacks::builder()
                .new_sample(move |s| {
                    let sample = s.pull_sample().map_err(|_| gst::FlowError::Eos)?;
                    let (Some(buffer), Some(caps)) = (sample.buffer(), sample.caps()) else { return Ok(gst::FlowSuccess::Ok) };
                    let Ok(info) = gst_video::VideoInfo::from_caps(caps) else { return Ok(gst::FlowSuccess::Ok) };
                    let Ok(frame) = gst_video::VideoFrameRef::from_buffer_ref_readable(buffer, &info) else { return Ok(gst::FlowSuccess::Ok) };
                    let (tw, th) = (info.width(), info.height());
                    let stride = frame.plane_stride()[0] as usize;
                    let bounds = frame
                        .plane_data(0)
                        .ok()
                        .and_then(|d| content_bounds(d, tw as usize, th as usize, stride))
                        .unwrap_or((0, 0, tw, th));
                    let mut last = last.lock().unwrap();
                    if *last == Some((bounds, (tw, th))) {
                        return Ok(gst::FlowSuccess::Ok);
                    }
                    *last = Some((bounds, (tw, th)));
                    let (x, y, cw, ch) = bounds;
                    let (rect, scale) = fit_window(cw, ch, w, h);
                    let crop = (x as f64 / tw as f64, y as f64 / th as f64, cw as f64 / tw as f64, ch as f64 / th as f64);
                    shader.set_property("uniforms", shader_uniforms((w, h), rect, crop, (tw, th), scale, monitor_scale, scheme, 1.0));
                    view.set(Placement { out: (w, h), rect, crop: bounds, texture: (tw, th) });
                    log::info!("window {cw}x{ch}+{x}+{y} of {tw}x{th} at {}x{}+{}+{}", rect.w, rect.h, rect.x, rect.y);
                    Ok(gst::FlowSuccess::Ok)
                })
                .build(),
        );
        Ok(Self { bin, background, picture: settings.background(w, h) })
    }

    /// Feed the wallpaper (once; the mixer keeps showing it).
    pub fn push_background(&self) {
        let buffer = gst::Buffer::from_slice(self.picture.as_ref().clone());
        if let Err(e) = self.background.push_buffer(buffer) {
            log::warn!("compose: wallpaper: {e}");
        }
    }
}

/// Whether this system has what window composition needs.
pub fn available() -> bool {
    ["glupload", "glcolorconvert", "glshader", "glvideomixerelement", "gldownload", "videorate"]
        .iter()
        .all(|f| crate::has_element(f))
}

// -- the window shader (compose.py WINDOW_SHADER, verbatim) --------------------------------------

pub const WINDOW_SHADER: &str = r#"
#ifdef GL_ES
precision highp float;
#endif
varying vec2 v_texcoord;
uniform sampler2D tex;

uniform float out_w;
uniform float out_h;
uniform float rect_x;
uniform float rect_y;
uniform float rect_w;
uniform float rect_h;
uniform float crop_x;
uniform float crop_y;
uniform float crop_w;
uniform float crop_h;
uniform float tex_w;
uniform float tex_h;
uniform float radius;
uniform float unit;
uniform float stroke_alpha;
uniform float content_alpha;
uniform float shadow_r;
uniform float shadow_g;
uniform float shadow_b;
uniform float l0_y;
uniform float l0_blur;
uniform float l0_spread;
uniform float l0_alpha;
uniform float l1_y;
uniform float l1_blur;
uniform float l1_spread;
uniform float l1_alpha;
uniform float l2_y;
uniform float l2_blur;
uniform float l2_spread;
uniform float l2_alpha;

float rounded_box_distance(vec2 p, vec2 center, vec2 half_size, float r) {
    vec2 q = abs(p - center) - (half_size - vec2(r));
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

vec2 erf2(vec2 x) {
    vec2 s = sign(x);
    vec2 a = abs(x);
    vec2 t = 1.0 + (0.278393 + (0.230389 + 0.078108 * (a * a)) * a) * a;
    t = t * t;
    return s - s / (t * t);
}

float gaussian(float x, float sigma) {
    return exp(-(x * x) / (2.0 * sigma * sigma)) / (2.5066282746 * sigma);
}

/* Coverage of a Gaussian-blurred rounded rectangle at p (0..1). */
float rounded_box_shadow(vec2 p, vec2 center, vec2 half_size, float r, float sigma) {
    vec2 q = p - center;
    r = min(r, min(half_size.x, half_size.y));
    float low = q.y - half_size.y;
    float high = q.y + half_size.y;
    float start = clamp(-3.0 * sigma, low, high);
    float end = clamp(3.0 * sigma, low, high);
    float step_size = (end - start) / 6.0;
    float y = start + step_size * 0.5;
    float value = 0.0;
    for (int i = 0; i < 6; i++) {
        float row = q.y - y;
        float d = min(half_size.y - r - abs(row), 0.0);
        float half_w = half_size.x - r + sqrt(max(0.0, r * r - d * d));
        vec2 edges = erf2((vec2(q.x) + vec2(half_w, -half_w)) * (0.7071067812 / sigma));
        value += 0.5 * (edges.x - edges.y) * gaussian(y, sigma) * step_size;
        y += step_size;
    }
    return value;
}

float layer(vec2 p, vec2 center, vec2 half_size, float r, float dy, float blur, float spread, float a) {
    if (a <= 0.0)
        return 0.0;
    vec2 hs = max(half_size + vec2(spread), vec2(1.0));
    float sigma = max(blur * 0.5, 0.5);
    vec2 c = center + vec2(0.0, dy);
    /* Skip pixels the blurred shape cannot reach. */
    if (rounded_box_distance(p, c, hs, max(r + spread, 0.0)) > 3.0 * sigma)
        return 0.0;
    return a * rounded_box_shadow(p, c, hs, max(r + spread, 0.0), sigma);
}

vec4 sample_window(vec2 p) {
    vec2 uv = (p - vec2(rect_x, rect_y)) / vec2(rect_w, rect_h);
    vec2 tuv = vec2(crop_x, crop_y) + uv * vec2(crop_w, crop_h);
    /* Footprint of one output pixel in texels; average 4 taps when shrinking. */
    vec2 footprint = vec2(crop_w * tex_w / rect_w, crop_h * tex_h / rect_h);
    if (footprint.x > 1.4 || footprint.y > 1.4) {
        vec2 o = (footprint * 0.25) / vec2(tex_w, tex_h);
        return 0.25 * (texture2D(tex, tuv + vec2(-o.x, -o.y)) + texture2D(tex, tuv + vec2(o.x, -o.y)) +
                       texture2D(tex, tuv + vec2(-o.x, o.y)) + texture2D(tex, tuv + vec2(o.x, o.y)));
    }
    return texture2D(tex, tuv);
}

void main() {
    vec2 p = v_texcoord * vec2(out_w, out_h);
    vec2 half_size = vec2(rect_w, rect_h) * 0.5;
    vec2 center = vec2(rect_x, rect_y) + half_size;
    float d = rounded_box_distance(p, center, half_size, radius);
    float coverage = clamp(0.5 - d, 0.0, 1.0) * content_alpha;

    float shadow = 0.0;
    if (coverage < 1.0) {
        float s0 = layer(p, center, half_size, radius, l0_y * unit, l0_blur * unit, l0_spread * unit, l0_alpha);
        float s1 = layer(p, center, half_size, radius, l1_y * unit, l1_blur * unit, l1_spread * unit, l1_alpha);
        float s2 = layer(p, center, half_size, radius, l2_y * unit, l2_blur * unit, l2_spread * unit, l2_alpha);
        shadow = (1.0 - (1.0 - s0) * (1.0 - s1) * (1.0 - s2)) * content_alpha;
    }

    vec3 color = vec3(0.0);
    if (coverage > 0.0) {
        vec4 c = sample_window(p);
        color = c.rgb;
        float inner = clamp(0.5 - (d + unit), 0.0, 1.0);
        float stroke = clamp(coverage - inner, 0.0, 1.0) * stroke_alpha;
        color = mix(color, vec3(1.0), stroke);
    }
    float alpha = coverage + shadow * (1.0 - coverage);
    vec3 shadow_color = vec3(shadow_r, shadow_g, shadow_b);
    vec3 straight = alpha > 0.0 ? (color * coverage + shadow_color * shadow * (1.0 - coverage)) / alpha : vec3(0.0);
    gl_FragColor = vec4(straight, alpha);
}
"#;

#[cfg(test)]
mod tests {
    use super::*;

    /// compose.py from the repository; absent in a crate-only source tree.
    fn python_source() -> Option<String> {
        let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../luma-cast/luma_cast/compose.py");
        std::fs::read_to_string(path).ok()
    }

    #[test]
    fn shader_and_tokens_match_luma_cast() {
        let Some(py) = python_source() else {
            eprintln!("skipped: src/luma-cast/luma_cast/compose.py is not in this tree");
            return;
        };
        let start = py.find("WINDOW_SHADER = \"\"\"").expect("WINDOW_SHADER in compose.py") + "WINDOW_SHADER = \"\"\"".len();
        let end = py[start..].find("\"\"\"").unwrap() + start;
        assert_eq!(&py[start..end], WINDOW_SHADER, "WINDOW_SHADER differs from compose.py");
        for line in [
            format!("PADDING_FRACTION = {PADDING_FRACTION}"),
            format!("MAX_UPSCALE = {MAX_UPSCALE}"),
            format!("WINDOW_RADIUS = {}", WINDOW_RADIUS as i32),
        ] {
            assert!(py.contains(&line), "compose.py lacks {line:?}");
        }
        for (name, e) in [("light", &ELEVATION_LIGHT), ("dark", &ELEVATION_DARK)] {
            let [r, g, b] = e.color;
            let layers: Vec<String> = e.layers.iter().map(|(y, bl, sp, a)| format!("({y}, {bl}, {sp}, {a})")).collect();
            for text in [
                format!("\"{name}\": {{\"color\": ({r} / 255, {g} / 255, {b} / 255)"),
                format!("\"layers\": [{}]", layers.join(", ")),
                format!("\"stroke\": {}}}", e.stroke),
            ] {
                assert!(py.contains(&text), "compose.py lacks {text:?} ({name})");
            }
        }
    }

    #[test]
    fn fit_window_matches_python() {
        // Values from luma_cast.compose.fit_window (Python rounds halves to even).
        let cases = [
            ((1200, 800, 1920, 1080), (214.0, 43.0, 1491.0, 994.0), 1.2425),
            ((1280, 720, 1920, 1080), (76.0, 43.0, 1767.0, 994.0), 1.380556),
            ((500, 300, 1920, 1080), (585.0, 315.0, 750.0, 450.0), 1.5),
            ((2560, 1600, 1920, 1080), (165.0, 43.0, 1590.0, 994.0), 0.62125),
            ((1001, 999, 1280, 720), (308.0, 29.0, 663.0, 662.0), 0.662663),
        ];
        for ((cw, ch, ow, oh), (x, y, w, h), scale) in cases {
            let (r, s) = fit_window(cw, ch, ow, oh);
            assert_eq!((r.x, r.y, r.w, r.h), (x, y, w, h), "fit_window({cw}, {ch}, {ow}, {oh})");
            assert!((s - scale).abs() < 1e-6, "scale {s} vs {scale}");
        }
        assert_eq!(fit_window(0, 10, 1920, 1080), (Rect::default(), 0.0));
    }

    #[test]
    fn content_bounds_drops_shadow_and_corners() {
        // 200x150: shadow (alpha 80) around a 160x100 window at (20, 25) with
        // radius-6 corners; luma_cast.compose.content_bounds gives (20, 25, 160, 100).
        let (w, h) = (200usize, 150usize);
        let mut buf = vec![0u8; w * h * 4];
        for y in 0..h {
            for x in 0..w {
                let mut a = 0;
                if (10..190).contains(&x) && (15..140).contains(&y) {
                    a = 80;
                }
                if (20..180).contains(&x) && (25..125).contains(&y) {
                    let cx = (x - 20).min(179 - x) as i32;
                    let cy = (y - 25).min(124 - y) as i32;
                    a = 255;
                    if cx < 6 && cy < 6 && (6 - cx).pow(2) + (6 - cy).pow(2) > 36 {
                        a = 80;
                    }
                }
                buf[(y * w + x) * 4 + 3] = a;
            }
        }
        assert_eq!(content_bounds(&buf, w, h, w * 4), Some((20, 25, 160, 100)));
        assert_eq!(content_bounds(&vec![0u8; w * h * 4], w, h, w * 4), None);
    }

    #[test]
    fn view_maps_the_picture_onto_the_window() {
        let view = View::default();
        assert_eq!(view.map(100, 200), (100, 200));
        let (rect, _) = fit_window(1200, 800, 1920, 1080);
        view.set(Placement { out: (1920, 1080), rect, crop: (24, 24, 1200, 800), texture: (1248, 848) });
        // The window's centre maps to the stream's window centre.
        let n = |px: f64, out: f64| (px / out * 65535.0).round() as u64;
        let (x, y) = view.map(n(rect.x + rect.w / 2.0, 1920.0), n(rect.y + rect.h / 2.0, 1080.0));
        assert!((x as f64 / 65535.0 * 1248.0 - 624.0).abs() < 1.0, "{x}");
        assert!((y as f64 / 65535.0 * 848.0 - 424.0).abs() < 1.0, "{y}");
        // Off the window (the wallpaper) clamps to its edge.
        assert_eq!(view.map(0, 0), (n(24.0, 1248.0), n(24.0, 848.0)));
    }

    #[test]
    fn uniforms_carry_the_tokens() {
        gst::init().unwrap();
        let s = shader_uniforms((1920, 1080), Rect { x: 1.0, y: 2.0, w: 3.0, h: 4.0 }, (0.0, 0.0, 1.0, 1.0), (10, 10), 1.0, 2.0, Scheme::Dark, 1.0);
        assert_eq!(s.get::<f32>("unit").unwrap(), 2.0);
        assert_eq!(s.get::<f32>("radius").unwrap(), 30.5);
        assert_eq!(s.get::<f32>("l2_blur").unwrap(), 120.0);
        assert_eq!(s.get::<f32>("stroke_alpha").unwrap(), 0.045);
        assert_eq!(s.n_fields(), 31);
    }

    #[test]
    fn slideshow_follows_the_clock() {
        let dir = std::env::temp_dir().join(format!("beam-compose-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let xml = dir.join("bg.xml");
        std::fs::write(
            &xml,
            "<background><static><duration>100.0</duration><file>/a.png</file></static>\
             <transition type=\"overlay\"><duration>50.0</duration><from>/a.png</from><to>/b.png</to></transition>\
             <static><duration>100.0</duration><file>/b.png</file></static></background>",
        )
        .unwrap();
        assert_eq!(resolve_slideshow(&xml, 10.0), Some("/a.png".into()));
        assert_eq!(resolve_slideshow(&xml, 140.0), Some("/b.png".into()));
        assert_eq!(resolve_slideshow(&xml, 200.0), Some("/b.png".into()));
        assert_eq!(resolve_slideshow(&xml, 260.0), Some("/a.png".into()));
        std::fs::remove_dir_all(dir).ok();
    }

    #[test]
    fn background_without_an_image_is_the_colour() {
        let bg = render_background(16, 8, None, [1.0, 0.5, 0.0]);
        assert_eq!(bg.len(), 16 * 8 * 4);
        assert_eq!(&bg[..4], &[255, 128, 0, 255]);
    }
}
