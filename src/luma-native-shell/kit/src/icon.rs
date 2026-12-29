//! App icons as finished tiles. Turning an SVG into a tile takes milliseconds and megabytes, so a
//! short run of the same program does it once and writes the bare pixels to the cache; the piece
//! maps that file. Mapped pages belong to the disk: the kernel can drop them at any time.
use crate::paint::Picture;
use std::io::{BufRead, Write};
use std::path::{Path, PathBuf};
use std::{fs, os::unix::fs::MetadataExt, process};

const VERSION: u32 = 4;
/// Tiles are drawn this many times larger and averaged down: slanted edges and corners come out even.
const FINE: usize = 4;

/// What one tile is made of. `plate`: how much larger than the tile the art is drawn, so that the
/// art's own plate fills it (the shell reads that out of the SVG).
#[derive(Clone, Debug, PartialEq)]
pub struct Wanted {
    pub file: String,
    pub plate: Option<f32>,
    /// Drawn as it is: no tile, no light.
    pub bare: bool,
    pub px: usize,
}

impl Wanted {
    fn cached(&self) -> Option<PathBuf> {
        let meta = fs::metadata(&self.file).ok()?;
        let mut hash = 0xcbf2_9ce4_8422_2325u64;
        let plate = (self.plate.unwrap_or(0.) * 1000.) as u32;
        let key = format!("{VERSION}|{}|{}|{}|{}|{plate}|{}", self.file, meta.mtime(), meta.mtime_nsec(), meta.len(), self.bare);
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
        writeln!(to, "{}\t{}\t{}", w.px, if w.bare { -1. } else { w.plate.unwrap_or(0.) }, w.file).ok()?;
    }
    drop(to);
    helper.wait().ok().map(|_| ())
}

/// The helper's whole life: `--render-tiles`, one tile a line, several at a time: at the very
/// first start the desktop waits for them.
pub fn render_main() {
    if let Some(dir) = cache_dir() {
        let _ = fs::create_dir_all(&dir);
    }
    let lines: Vec<String> = std::io::stdin().lock().lines().map_while(Result::ok).collect();
    let turn = std::sync::atomic::AtomicUsize::new(0);
    std::thread::scope(|scope| {
        for _ in 0..std::thread::available_parallelism().map_or(1, |n| n.get().min(4)) {
            scope.spawn(|| {
                while let Some(line) = lines.get(turn.fetch_add(1, std::sync::atomic::Ordering::Relaxed)) {
                    render_line(line);
                }
            });
        }
    });
}

fn render_line(line: &str) -> Option<()> {
    let mut parts = line.splitn(3, '\t');
    let (px, plate) = (parts.next()?.parse().ok()?, parts.next()?.parse::<f32>().ok()?);
    let wanted = Wanted { file: parts.next()?.into(), plate: (plate > 0.).then_some(plate), bare: plate < 0., px };
    let target = wanted.cached()?;
    let part = target.with_extension(process::id().to_string());
    let bytes: Vec<u8> = render(&wanted)?.iter().flat_map(|p| p.to_ne_bytes()).collect();
    fs::write(&part, bytes).and_then(|_| fs::rename(&part, &target)).ok()
}

/// The art large, cut to the tile, lit, then averaged down: iconMask.js, once instead of every frame.
fn render(w: &Wanted) -> Option<Vec<u32>> {
    use resvg::{tiny_skia, usvg};
    let data = fs::read(&w.file).ok()?;
    let large = w.px * FINE;
    let side = large as f32;
    let mut art = tiny_skia::Pixmap::new(large as u32, large as u32)?;
    if data.starts_with(b"\x89PNG") {
        let source = halve(tiny_skia::Pixmap::decode_png(&data).ok()?, large as u32);
        let fit = side / source.width().max(source.height()) as f32;
        let (dx, dy) = ((side - source.width() as f32 * fit) / 2., (side - source.height() as f32 * fit) / 2.);
        let paint = tiny_skia::PixmapPaint { quality: tiny_skia::FilterQuality::Bicubic, ..Default::default() };
        art.draw_pixmap(0, 0, source.as_ref(), &paint, tiny_skia::Transform::from_row(fit, 0., 0., fit, dx, dy), None);
    } else {
        let tree = usvg::Tree::from_data(&data, &usvg::Options { resources_dir: Path::new(&w.file).parent().map(Path::to_path_buf), ..Default::default() }, &usvg::Resolvers::default()).ok()?;
        let size = tree.size();
        let fit = side * w.plate.unwrap_or(1.) / size.width().max(size.height());
        let (dx, dy) = ((side - size.width() * fit) / 2., (side - size.height() * fit) / 2.);
        resvg::render(&tree, tiny_skia::Transform::from_row(fit, 0., 0., fit, dx, dy), &mut art.as_mut());
    }
    if !w.bare && w.plate.is_none() {
        shade(&mut art, side / crate::look::DOCK_TILE);
    }
    let radius = crate::look::ICON_CORNER * w.px as f32;
    let mut out = vec![0u32; w.px * w.px];
    for (i, pixel) in out.iter_mut().enumerate() {
        let (x, y) = (i % w.px, i / w.px);
        let mut sum = [0f32; 4];
        for fy in 0..FINE {
            for fx in 0..FINE {
                let p = art.pixels()[(y * FINE + fy) * large + x * FINE + fx];
                let at = |v: usize, f: usize| v as f32 + (f as f32 + 0.5) / FINE as f32;
                let keep = if w.bare { 1. } else { inside(at(x, fx), at(y, fy), w.px as f32, radius) };
                for (s, c) in sum.iter_mut().zip([p.red(), p.green(), p.blue(), p.alpha()]) {
                    *s += c as f32 * keep;
                }
            }
        }
        let p = sum.map(|v| v / (FINE * FINE) as f32);
        *pixel = if w.bare { pack(p) } else { lit(p, x as f32 + 0.5, y as f32 + 0.5, w.px as f32, radius) };
    }
    Some(out)
}

fn pack(p: [f32; 4]) -> u32 {
    let one = |v: f32| (v + 0.5) as u32;
    one(p[3]) << 24 | one(p[0]) << 16 | one(p[1]) << 8 | one(p[2])
}

/// Is this point on the tile? A corner is a superellipse (CSS `corner-shape: squircle`).
fn inside(x: f32, y: f32, side: f32, r: f32) -> f32 {
    let (ix, iy) = ((r - x.min(side - x)).max(0.), (r - y.min(side - y)).max(0.));
    if ix.powi(4) + iy.powi(4) <= r.powi(4) { 1. } else { 0. }
}

/// Art without a plate of its own stands on the island: its outline's shadow goes under it.
fn shade(art: &mut resvg::tiny_skia::Pixmap, k: f32) {
    let s = crate::look::ICON_SHADOW;
    let side = art.width() as i32;
    let alpha: Vec<f32> = art.pixels().iter().map(|p| p.alpha() as f32 / 255.).collect();
    let sigma = s.blur * k / 2.;
    let reach = (sigma * 3.).ceil() as i32;
    let weights: Vec<f32> = (-reach..=reach).map(|d| (-(d * d) as f32 / (2. * sigma * sigma)).exp()).collect();
    let sum: f32 = weights.iter().sum();
    let blur = |from: &[f32], dx: i32, dy: i32, shift: i32| -> Vec<f32> {
        (0..side * side)
            .map(|i| {
                let one = |(n, w): (usize, &f32)| {
                    let d = n as i32 - reach;
                    let (x, y) = (i % side + dx * d, i / side + dy * d - shift);
                    if x < 0 || y < 0 || x >= side || y >= side { 0. } else { from[(y * side + x) as usize] * w }
                };
                weights.iter().enumerate().map(one).sum::<f32>() / sum
            })
            .collect()
    };
    let soft = blur(&blur(&alpha, 1, 0, 0), 0, 1, (s.y * k).round() as i32);
    for (p, under) in art.data_mut().chunks_exact_mut(4).zip(soft) {
        let a = under * s.color.3 * (1. - p[3] as f32 / 255.);
        for (channel, ink) in p.iter_mut().zip([s.color.0 as f32, s.color.1 as f32, s.color.2 as f32, 255.]) {
            *channel = (*channel as f32 + ink * a + 0.5).min(255.) as u8;
        }
    }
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

/// How much of a pixel the tile covers: for its light, which follows the edge.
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
    // The corner is already cut out of p; only its light is added here.
    let one = |v: f32| {
        let mut v = (v * (1. - sheen) + sheen * a) * (1. - shade) * (1. - bottom);
        v = v * (1. - ring) + ring * a;
        v = v * (1. - top) + top * a;
        v
    };
    pack([one(p[0]), one(p[1]), one(p[2]), a])
}
