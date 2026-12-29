//! Text: shaped, right to left where it should be, cut with an ellipsis, in Luma's own font.
//! Nothing is loaded before the first word is drawn. The system's other fonts are looked at only
//! when a word needs a letter Luma's font doesn't have.
use crate::paint::Color;
use cosmic_text::{Align, Attrs, Buffer, Ellipsize, EllipsizeHeightLimit, Family, FontSystem, Metrics, Shaping, SwashCache, Weight, Wrap};

const FONT_PATHS: [&str; 3] = [
    "/usr/share/fonts/google-figtree-fonts/Figtree[wght].ttf",
    "/usr/share/fonts/figtree/Figtree[wght].ttf",
    "/usr/share/fonts/google-figtree-fonts/Figtree-VariableFont_wght.ttf",
];

pub struct Text {
    fonts: FontSystem,
    glyphs: SwashCache,
    complete: bool,
}

/// A line of text as a picture, premultiplied, tightly around its letters' box.
pub struct Line {
    pub px: Vec<u32>,
    pub w: usize,
    pub h: usize,
}

impl Text {
    pub fn new(locale: &str) -> Text {
        let mut db = cosmic_text::fontdb::Database::new();
        let asked = std::env::var("LUMA_FONT").ok();
        for path in asked.iter().map(String::as_str).chain(FONT_PATHS) {
            if db.load_font_file(path).is_ok() {
                break;
            }
        }
        db.set_sans_serif_family("Figtree");
        let mut text = Text { fonts: FontSystem::new_with_locale_and_db(locale.into(), db), glyphs: SwashCache::new(), complete: false };
        if text.fonts.db().is_empty() {
            text.load_all();
        }
        text
    }

    fn load_all(&mut self) {
        self.complete = true;
        self.fonts.db_mut().load_system_fonts();
    }

    fn lay_out(&mut self, words: &str, size: f32, weight: u16, spacing: f32, max: Option<f32>) -> Buffer {
        loop {
            let mut buffer = Buffer::new(&mut self.fonts, Metrics::new(size, (size * 1.2).ceil()));
            buffer.set_wrap(Wrap::None);
            if max.is_some() {
                buffer.set_ellipsize(Ellipsize::End(EllipsizeHeightLimit::Lines(1)));
            }
            buffer.set_size(max, None);
            let attrs = Attrs::new().family(Family::Name("Figtree")).weight(Weight(weight)).letter_spacing(spacing / size);
            buffer.set_text(words, &attrs, Shaping::Advanced, Some(Align::Left));
            buffer.shape_until_scroll(&mut self.fonts, false);
            let missing = buffer.layout_runs().any(|run| run.glyphs.iter().any(|g| g.glyph_id == 0));
            if !missing || self.complete {
                return buffer;
            }
            self.load_all();
        }
    }

    /// `size` in real pixels. `max`: the width it may take before it is cut.
    pub fn line(&mut self, words: &str, size: f32, weight: u16, spacing: f32, max: Option<f32>, color: Color) -> Line {
        let mut buffer = self.lay_out(words, size, weight, spacing, max);
        let (width, height) = buffer.layout_runs().fold((0f32, 0f32), |(w, h), run| (w.max(run.line_w), h + run.line_height));
        let (w, h) = (width.ceil().max(1.) as usize, height.ceil().max(1.) as usize);
        // Words that run right to left are laid out against the right side of what they may take.
        let shift = buffer.layout_runs().flat_map(|run| run.glyphs.iter().map(|g| g.x)).fold(f32::MAX, f32::min);
        let shift = if shift == f32::MAX { 0 } else { shift.floor() as i32 };
        let mut px = vec![0u32; w * h];
        let ink = cosmic_text::Color::rgba(color.0, color.1, color.2, 255);
        buffer.draw(&mut self.fonts, &mut self.glyphs, ink, |x, y, gw, gh, c| {
            for (x, y) in (0..gh as i32).flat_map(|j| (0..gw as i32).map(move |i| (x + i - shift, y + j))) {
                if x >= 0 && y >= 0 && (x as usize) < w && (y as usize) < h {
                    let a = c.a() as f32 / 255. * color.3;
                    let one = |v: u8| (v as f32 * a + 0.5) as u32;
                    px[y as usize * w + x as usize] = ((255. * a + 0.5) as u32) << 24 | one(c.r()) << 16 | one(c.g()) << 8 | one(c.b());
                }
            }
        });
        Line { px, w, h }
    }
}
