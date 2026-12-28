//! App icons as finished tiles. Turning an SVG into a tile takes milliseconds and megabytes, so a
//! short run of the same program does it once and writes the bare pixels to the cache; the piece
//! maps that file. Mapped pages belong to the disk: the kernel can drop them at any time.
use crate::paint::Picture;
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};
use std::{fs, os::unix::fs::MetadataExt, process};

const VERSION: u32 = 1;

/// What one tile is made of. `plate`: how much larger than the tile the art is drawn, so that the
/// art's own plate fills it (the shell reads that out of the SVG).
#[derive(Clone, Debug, PartialEq)]
pub struct Wanted {
    pub file: String,
    pub plate: Option<f32>,
    pub px: usize,
}

impl Wanted {
    fn cached(&self) -> Option<PathBuf> {
        let meta = fs::metadata(&self.file).ok()?;
        let mut hash = 0xcbf2_9ce4_8422_2325u64;
        let plate = (self.plate.unwrap_or(0.) * 1000.) as u32;
        let key = format!("{VERSION}|{}|{}|{}|{}|{plate}", self.file, meta.mtime(), meta.mtime_nsec(), meta.len());
        for byte in key.bytes() {
            hash = (hash ^ byte as u64).wrapping_mul(0x100_0000_01b3);
        }
        Some(cache_dir()?.join(format!("{hash:016x}-{}", self.px)))
    }
}

fn cache_dir() -> Option<PathBuf> {
    let base = std::env::var_os("XDG_CACHE_HOME").map(PathBuf::from).filter(|p| p.is_absolute());
    Some(base.or_else(|| Some(PathBuf::from(std::env::var_os("HOME")?).join(".cache")))?.join("luma/shell-tiles"))
}

/// A tile's pixels, mapped from the cache.
pub struct Tile {
    at: *const u32,
    pub px: usize,
}

impl Tile {
    fn open(path: &Path, px: usize) -> Option<Tile> {
        use std::os::fd::AsRawFd;
        let file = fs::File::open(path).ok()?;
        let bytes = px * px * 4;
        if file.metadata().ok()?.len() != bytes as u64 {
            return None;
        }
        // The file is only ever replaced by a rename, never written in place or cut short.
        let at = unsafe { libc::mmap(std::ptr::null_mut(), bytes, libc::PROT_READ, libc::MAP_PRIVATE, file.as_raw_fd(), 0) };
        (at != libc::MAP_FAILED).then_some(Tile { at: at.cast(), px })
    }
    pub fn picture(&self) -> Picture<'_> {
        Picture { px: unsafe { std::slice::from_raw_parts(self.at, self.px * self.px) }, w: self.px, h: self.px }
    }
}

impl Drop for Tile {
    fn drop(&mut self) {
        unsafe { libc::munmap(self.at as *mut _, self.px * self.px * 4) };
    }
}

/// The tiles for `wanted`, in order; `None` where the file can't be read as a picture.
pub fn tiles(wanted: &[Wanted]) -> Vec<Option<Tile>> {
    let find = |w: &Wanted| Tile::open(&w.cached()?, w.px);
    let mut found: Vec<Option<Tile>> = wanted.iter().map(find).collect();
    let missing: Vec<usize> = (0..wanted.len()).filter(|i| found[*i].is_none() && !wanted[*i].file.is_empty()).collect();
    if !missing.is_empty() && render_apart(missing.iter().map(|i| &wanted[*i])).is_some() {
        for i in missing {
            found[i] = find(&wanted[i]);
        }
    }
    found
}

fn render_apart<'a>(wanted: impl Iterator<Item = &'a Wanted>) -> Option<()> {
    let mut helper = process::Command::new(std::env::current_exe().ok()?)
        .arg("--render-tiles")
        .stdin(process::Stdio::piped())
        .stdout(process::Stdio::null())
        .spawn()
        .ok()?;
    let mut to = helper.stdin.take()?;
    for w in wanted.filter(|w| !w.file.contains('\n')) {
        writeln!(to, "{}\t{}\t{}", w.px, w.plate.unwrap_or(0.), w.file).ok()?;
    }
    drop(to);
    helper.wait().ok().map(|_| ())
}

/// The helper's whole life: `--render-tiles`, one tile a line.
pub fn render_main() {
    if let Some(dir) = cache_dir() {
        let _ = fs::create_dir_all(&dir);
    }
    for line in std::io::stdin().lock().lines().map_while(Result::ok) {
        let mut parts = line.splitn(3, '\t');
        let (Some(px), Some(plate), Some(file)) = (parts.next().and_then(|v| v.parse().ok()), parts.next().and_then(|v| v.parse::<f32>().ok()), parts.next()) else { continue };
        let wanted = Wanted { file: file.into(), plate: (plate > 0.).then_some(plate), px };
        let (Some(target), Some(tile)) = (wanted.cached(), render(&wanted)) else { continue };
        let part = target.with_extension(process::id().to_string());
        let bytes: Vec<u8> = tile.iter().flat_map(|p| p.to_ne_bytes()).collect();
        if fs::write(&part, bytes).is_ok() {
            let _ = fs::rename(&part, &target);
        }
    }
}

/// The art at its size, cut to the tile, lit: iconMask.js, once instead of every frame.
fn render(w: &Wanted) -> Option<Vec<u32>> {
    use resvg::{tiny_skia, usvg};
    let data = fs::read(&w.file).ok()?;
    let side = w.px as f32;
    let mut art = tiny_skia::Pixmap::new(w.px as u32, w.px as u32)?;
    let scale = w.plate.unwrap_or(1.);
    if data.starts_with(b"\x89PNG") {
        let source = tiny_skia::Pixmap::decode_png(&data).ok()?;
        let fit = side / source.width().max(source.height()) as f32;
        let (dx, dy) = ((side - source.width() as f32 * fit) / 2., (side - source.height() as f32 * fit) / 2.);
        let paint = tiny_skia::PixmapPaint { quality: tiny_skia::FilterQuality::Bicubic, ..Default::default() };
        let source = halve(source, side as u32);
        let fit = side / source.width().max(source.height()) as f32;
        art.draw_pixmap(0, 0, source.as_ref(), &paint, tiny_skia::Transform::from_row(fit, 0., 0., fit, dx, dy), None);
    } else {
        let tree = usvg::Tree::from_data(&data, &usvg::Options { resources_dir: Path::new(&w.file).parent().map(Path::to_path_buf), ..Default::default() }, &usvg::Resolvers::default()).ok()?;
        let size = tree.size();
        let fit = side * scale / size.width().max(size.height());
        let (dx, dy) = ((side - size.width() * fit) / 2., (side - size.height() * fit) / 2.);
        resvg::render(&tree, tiny_skia::Transform::from_row(fit, 0., 0., fit, dx, dy), &mut art.as_mut());
    }
    let radius = crate::look::ICON_CORNER * side;
    let mut out = vec![0u32; w.px * w.px];
    for (i, p) in art.pixels().iter().enumerate() {
        let (x, y) = ((i % w.px) as f32 + 0.5, (i / w.px) as f32 + 0.5);
        out[i] = lit([p.red() as f32, p.green() as f32, p.blue() as f32, p.alpha() as f32], x, y, side, radius);
    }
    Some(out)
}

/// Halves a large picture until one step of filtering is enough: no speckles from skipped pixels.
fn halve(mut p: resvg::tiny_skia::Pixmap, side: u32) -> resvg::tiny_skia::Pixmap {
    while p.width() >= side * 2 && p.height() >= side * 2 {
        let (w, h) = (p.width() / 2, p.height() / 2);
        let Some(mut half) = resvg::tiny_skia::Pixmap::new(w, h) else { return p };
        let wide = p.width() as usize * 4;
        for y in 0..h as usize {
            for x in 0..w as usize * 4 {
                let (sx, sy) = (x / 4 * 8 + x % 4, y * 2 * wide);
                let sum: u32 = [sy + sx, sy + sx + 4, sy + wide + sx, sy + wide + sx + 4].iter().map(|i| p.data()[*i] as u32).sum();
                half.data_mut()[y * w as usize * 4 + x] = ((sum + 2) / 4) as u8;
            }
        }
        p = half;
    }
    p
}

/// A corner drawn as a superellipse (CSS `corner-shape: squircle`).
fn squircle(x: f32, y: f32, side: f32, r: f32) -> f32 {
    let (ex, ey) = (x.min(side - x), y.min(side - y));
    let (ix, iy) = ((r - ex).max(0.), (r - ey).max(0.));
    let corner = (ix.powi(4) + iy.powi(4)).powf(0.25);
    let t = (corner - r + 0.5).clamp(0., 1.);
    (1. - t * t * (3. - 2. * t)) * (ex.min(ey) + 0.5).clamp(0., 1.)
}

fn lit(p: [f32; 4], x: f32, y: f32, side: f32, r: f32) -> u32 {
    let cover = squircle(x, y, side, r);
    let t = y / side;
    let sheen = 0.17 * (1. - t / 0.44).clamp(0., 1.);
    let shade = 0.09 * ((t - 0.72) / 0.28).clamp(0., 1.);
    let bottom = 0.14 * cover * (1. - squircle(x, y + 1., side, r));
    let ring = 0.18 * cover * (1. - squircle(x - 0.5, y - 0.5, side - 1., (r - 0.5).max(0.)));
    let top = 0.34 * cover * (1. - squircle(x, y - 1., side, r));
    let a = p[3];
    let one = |v: f32| {
        let mut v = (v * (1. - sheen) + sheen * a) * (1. - shade) * (1. - bottom);
        v = v * (1. - ring) + ring * a;
        v = v * (1. - top) + top * a;
        (v * cover + 0.5) as u32
    };
    ((a * cover + 0.5) as u32) << 24 | one(p[0]) << 16 | one(p[1]) << 8 | one(p[2])
}
