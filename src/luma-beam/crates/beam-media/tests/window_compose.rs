//! Window mode end to end at the sender: a window-shaped test source (one
//! colour inside a transparent shadow margin) composed on a wallpaper,
//! encoded, then decoded here and checked pixel by pixel against the
//! luma-cast geometry: wallpaper in the margin, the window at fit_window's
//! rectangle, rounded corners.

use std::time::{Duration, Instant};

use beam_media::codecs::Codec;
use beam_media::compose::{self, Scheme, Settings};
use beam_media::video_send::{VideoConfig, VideoSender, VideoSource, TEST_WINDOW, TEST_WINDOW_MARGIN, TEST_WINDOW_RGB};
use gst::prelude::*;
use gst_video::prelude::*;

const OUT: (u32, u32) = (1920, 1080);
const WALLPAPER_RGB: [u8; 3] = [0x20, 0x50, 0xc0];

fn usable() -> bool {
    beam_media::init().unwrap();
    let need = ["openh264enc", "openh264dec", "h264parse", "pngenc", "pngdec", "videotestsrc"];
    let ok = compose::available() && need.iter().all(|e| beam_media::has_element(e));
    if !ok && std::env::var_os("LUMA_BEAM_REQUIRE_GL").is_some() {
        panic!("LUMA_BEAM_REQUIRE_GL is set but GL compositing or a software H.264 pair is missing");
    }
    ok
}

fn run(desc: &str) {
    let p = gst::parse::launch(desc).unwrap();
    p.set_state(gst::State::Playing).unwrap();
    let bus = p.bus().unwrap();
    let msg = bus.timed_pop_filtered(gst::ClockTime::from_seconds(10), &[gst::MessageType::Eos, gst::MessageType::Error]);
    p.set_state(gst::State::Null).unwrap();
    assert!(matches!(msg.as_ref().map(|m| m.view()), Some(gst::MessageView::Eos(_))), "{desc}: {msg:?}");
}

/// Decode an Annex B H.264 access-unit sequence; the last picture as RGBA.
fn decode_last(units: &[Vec<u8>]) -> (usize, usize, Vec<u8>) {
    let p = gst::parse::launch(
        "appsrc name=src format=time caps=video/x-h264,stream-format=byte-stream,alignment=au ! h264parse ! openh264dec ! \
         videoconvert ! video/x-raw,format=RGBA ! appsink name=sink sync=false",
    )
    .unwrap()
    .downcast::<gst::Pipeline>()
    .unwrap();
    let src = p.by_name("src").unwrap().downcast::<gst_app::AppSrc>().unwrap();
    let sink = p.by_name("sink").unwrap().downcast::<gst_app::AppSink>().unwrap();
    p.set_state(gst::State::Playing).unwrap();
    for (i, u) in units.iter().enumerate() {
        let mut b = gst::Buffer::from_slice(u.clone());
        b.get_mut().unwrap().set_pts(gst::ClockTime::from_mseconds(i as u64 * 33));
        src.push_buffer(b).unwrap();
    }
    src.end_of_stream().unwrap();
    let mut last = None;
    while let Some(s) = sink.try_pull_sample(gst::ClockTime::from_seconds(5)) {
        last = Some(s);
    }
    p.set_state(gst::State::Null).unwrap();
    let s = last.expect("decoded pictures");
    let info = gst_video::VideoInfo::from_caps(s.caps().unwrap()).unwrap();
    let frame = gst_video::VideoFrameRef::from_buffer_ref_readable(s.buffer().unwrap(), &info).unwrap();
    let (w, h, stride) = (info.width() as usize, info.height() as usize, frame.plane_stride()[0] as usize);
    let data = frame.plane_data(0).unwrap();
    let mut out = Vec::with_capacity(w * h * 4);
    for r in 0..h {
        out.extend_from_slice(&data[r * stride..r * stride + w * 4]);
    }
    (w, h, out)
}

fn near(a: [u8; 3], b: [u8; 3], tol: i32) -> bool {
    a.iter().zip(b).all(|(x, y)| (*x as i32 - y as i32).abs() <= tol)
}

#[test]
fn window_mode_composes_like_luma_cast() {
    if !usable() {
        eprintln!("skipped: no GL compositor or software H.264 pair");
        return;
    }
    let dir = std::env::temp_dir().join(format!("beam-window-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let png = dir.join("wallpaper.png");
    let [r, g, b] = WALLPAPER_RGB;
    run(&format!(
        "videotestsrc num-buffers=1 pattern=solid-color foreground-color={} ! video/x-raw,format=RGB,width=640,height=400 ! \
         pngenc ! filesink location={}",
        0xff00_0000u32 | (r as u32) << 16 | (g as u32) << 8 | b as u32,
        png.display()
    ));

    let settings = Settings::new(Scheme::Light, 1.0, Some(png), [0.0, 0.0, 0.0]);
    let view = settings.view.clone();
    let cfg = VideoConfig {
        codec: Codec::H264,
        encoder: Some("openh264enc".into()),
        allow_hw: false,
        allow_sw: true,
        width: OUT.0,
        height: OUT.1,
        fps: 30,
        bitrate: 20_000_000,
        screen: true,
        window: Some(settings),
    };
    let mut sender = VideoSender::new(VideoSource::Test { marks: false }, &cfg).unwrap();
    sender.start().unwrap();
    let mut units = Vec::new();
    let start = Instant::now();
    let mut placed_at = None;
    while start.elapsed() < Duration::from_secs(20) {
        let f = match sender.frames.try_recv() {
            Ok(f) => f,
            Err(tokio::sync::mpsc::error::TryRecvError::Empty) => {
                std::thread::sleep(Duration::from_millis(10));
                continue;
            }
            Err(e) => panic!("encoded frames: {e}"),
        };
        units.push(f.data);
        if placed_at.is_none() && view.placement().is_some() {
            placed_at = Some(units.len());
        }
        if placed_at.is_some_and(|n| units.len() >= n + 20) {
            break;
        }
    }
    sender.stop();
    assert!(!units.is_empty(), "no encoded frames in 20 s (headless GL needs GST_GL_WINDOW=surfaceless GST_GL_PLATFORM=egl)");
    let placement = view.placement().expect("the analysis placed the window");

    // Geometry: the window's opaque bounds, fitted as luma-cast fits them.
    let m = TEST_WINDOW_MARGIN;
    assert_eq!(placement.texture, (TEST_WINDOW.0 + 2 * m, TEST_WINDOW.1 + 2 * m));
    assert_eq!(placement.crop, (m, m, TEST_WINDOW.0, TEST_WINDOW.1));
    let (rect, _) = compose::fit_window(TEST_WINDOW.0, TEST_WINDOW.1, OUT.0, OUT.1);
    assert_eq!(placement.rect, rect);
    assert_eq!((rect.x, rect.y, rect.w, rect.h), (214.0, 43.0, 1491.0, 994.0));

    let (w, h, rgba) = decode_last(&units);
    assert_eq!((w, h), (OUT.0 as usize, OUT.1 as usize), "the encoded picture keeps the output size");
    let px = |x: f64, y: f64| {
        let i = (y as usize * w + x as usize) * 4;
        [rgba[i], rgba[i + 1], rgba[i + 2]]
    };
    if let Some(out) = std::env::var_os("BEAM_WINDOW_PNG") {
        // The decoded picture, for a person to look at.
        let p = gst::parse::launch(&format!(
            "appsrc name=src caps=video/x-raw,format=RGBA,width={w},height={h},framerate=1/1 ! videoconvert ! pngenc ! filesink location={}",
            std::path::Path::new(&out).display()
        ))
        .unwrap()
        .downcast::<gst::Pipeline>()
        .unwrap();
        let src = p.by_name("src").unwrap().downcast::<gst_app::AppSrc>().unwrap();
        p.set_state(gst::State::Playing).unwrap();
        src.push_buffer(gst::Buffer::from_slice(rgba.clone())).unwrap();
        src.end_of_stream().unwrap();
        p.bus().unwrap().timed_pop_filtered(gst::ClockTime::from_seconds(10), &[gst::MessageType::Eos, gst::MessageType::Error]);
        p.set_state(gst::State::Null).unwrap();
    }
    let green = TEST_WINDOW_RGB;
    let (cx, cy) = (rect.x + rect.w / 2.0, rect.y + rect.h / 2.0);
    eprintln!(
        "centre {:?} corner {:?} margin {:?} wallpaper-corner {:?}",
        px(cx, cy),
        px(rect.x + 1.0, rect.y + 1.0),
        px(rect.x - 8.0, cy),
        px(4.0, 4.0)
    );
    assert!(near(px(cx, cy), green, 16), "window centre {:?}", px(cx, cy));
    // Wallpaper where no shadow reaches (the shadow falls downwards).
    for (x, y) in [(4.0, 4.0), (OUT.0 as f64 - 5.0, 4.0), (cx, 8.0)] {
        assert!(near(px(x, y), WALLPAPER_RGB, 16), "wallpaper at {x},{y}: {:?}", px(x, y));
    }
    // The side margins are wallpaper under the shadow, never the window.
    for x in [8.0, rect.x - 8.0, rect.x + rect.w + 8.0, OUT.0 as f64 - 8.0] {
        let p = px(x, cy);
        assert!(!near(p, green, 40), "margin at x={x} shows the window: {p:?}");
        assert!(p[2] > p[1], "margin at x={x} is the blue wallpaper (shaded): {p:?}");
    }
    // The window's edges on the centre row and column (within the 1 px stroke and chroma blur).
    let row: Vec<bool> = (0..w).map(|x| near(px(x as f64, cy), green, 24)).collect();
    let first = row.iter().position(|g| *g).unwrap() as f64;
    let last = row.iter().rposition(|g| *g).unwrap() as f64;
    assert!((rect.x..=rect.x + 4.0).contains(&first), "left edge {first} vs {}", rect.x);
    assert!((rect.x + rect.w - 5.0..=rect.x + rect.w).contains(&last), "right edge {last} vs {}", rect.x + rect.w);
    let col: Vec<bool> = (0..h).map(|y| near(px(cx, y as f64), green, 24)).collect();
    let top = col.iter().position(|g| *g).unwrap() as f64;
    let bottom = col.iter().rposition(|g| *g).unwrap() as f64;
    assert!((rect.y..=rect.y + 4.0).contains(&top), "top edge {top} vs {}", rect.y);
    assert!((rect.y + rect.h - 5.0..=rect.y + rect.h).contains(&bottom), "bottom edge {bottom} vs {}", rect.y + rect.h);
    // Rounded corners (radius 15 logical px * 1.2425 + 0.5): the corner pixel is
    // outside the window, a pixel 10 px in on the diagonal inside.
    for (x, y) in [(rect.x + 1.0, rect.y + 1.0), (rect.x + rect.w - 2.0, rect.y + 1.0), (rect.x + 1.0, rect.y + rect.h - 2.0), (rect.x + rect.w - 2.0, rect.y + rect.h - 2.0)] {
        assert!(!near(px(x, y), green, 40), "corner {x},{y} is cut: {:?}", px(x, y));
    }
    for (x, y) in [(rect.x + 10.0, rect.y + 10.0), (rect.x + rect.w - 11.0, rect.y + rect.h - 11.0)] {
        assert!(near(px(x, y), green, 24), "inside the corner arc {x},{y}: {:?}", px(x, y));
    }
    std::fs::remove_dir_all(dir).ok();
}
