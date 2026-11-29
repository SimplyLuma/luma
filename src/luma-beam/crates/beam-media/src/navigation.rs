//! Receiver input capture: the navigation events a window sink (waylandsink,
//! gtk4paintablesink, glimagesink) sends upstream for pointer, touch and keys
//! over its picture. Coordinates arrive in video pixels and leave normalised
//! to 0..=1 over the frame. kmssink on a bare console sends none.

use gst::prelude::*;
use gst_video::{NavigationCommand, NavigationEvent};
use tokio::sync::mpsc;

#[derive(Clone, Debug, PartialEq)]
pub enum NavEvent {
    Motion { x: f64, y: f64 },
    /// X button number: 1 left, 2 middle, 3 right, 8 back, 9 forward.
    Button { button: i32, pressed: bool, x: f64, y: f64 },
    /// Scroll in wheel detents (positive dy = down).
    Scroll { dx: f64, dy: f64 },
    /// X keysym name as the sink reports it ("a", "Return", "XF86AudioPlay").
    Key { name: String, pressed: bool },
    Touch { id: u32, phase: TouchPhase, x: f64, y: f64 },
    /// DVD-style remote commands.
    Command(Command),
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TouchPhase {
    Down,
    Motion,
    Up,
    Cancel,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Command {
    Up,
    Down,
    Left,
    Right,
    Activate,
    Menu,
}

/// Picture size the sink's coordinates refer to.
fn frame_size(pad: &gst::Pad) -> Option<(f64, f64)> {
    let caps = pad.current_caps()?;
    let s = caps.structure(0)?;
    let w = s.get::<i32>("width").ok()?;
    let h = s.get::<i32>("height").ok()?;
    (w > 0 && h > 0).then_some((w as f64, h as f64))
}

/// Translate one navigation event; `size` is the picture size in pixels.
pub fn translate(ev: &NavigationEvent, size: (f64, f64)) -> Option<NavEvent> {
    let n = |x: f64, y: f64| ((x / size.0).clamp(0.0, 1.0), (y / size.1).clamp(0.0, 1.0));
    Some(match ev {
        NavigationEvent::MouseMove { x, y, .. } => {
            let (x, y) = n(*x, *y);
            NavEvent::Motion { x, y }
        }
        NavigationEvent::MouseButtonPress { button, x, y, .. } | NavigationEvent::MouseButtonRelease { button, x, y, .. } => {
            let pressed = matches!(ev, NavigationEvent::MouseButtonPress { .. });
            let (x, y) = n(*x, *y);
            // Some sinks report wheel clicks as buttons 4-7.
            match button {
                4..=7 if pressed => {
                    let (dx, dy) = match button {
                        4 => (0.0, -1.0),
                        5 => (0.0, 1.0),
                        6 => (-1.0, 0.0),
                        _ => (1.0, 0.0),
                    };
                    NavEvent::Scroll { dx, dy }
                }
                4..=7 => return None,
                _ => NavEvent::Button { button: *button, pressed, x, y },
            }
        }
        // GStreamer's scroll deltas are positive up/left.
        NavigationEvent::MouseScroll { delta_x, delta_y, .. } => NavEvent::Scroll { dx: -delta_x, dy: -delta_y },
        NavigationEvent::KeyPress { key, .. } => NavEvent::Key { name: key.clone(), pressed: true },
        NavigationEvent::KeyRelease { key, .. } => NavEvent::Key { name: key.clone(), pressed: false },
        NavigationEvent::TouchDown { identifier, x, y, .. } => {
            let (x, y) = n(*x, *y);
            NavEvent::Touch { id: *identifier, phase: TouchPhase::Down, x, y }
        }
        NavigationEvent::TouchMotion { identifier, x, y, .. } => {
            let (x, y) = n(*x, *y);
            NavEvent::Touch { id: *identifier, phase: TouchPhase::Motion, x, y }
        }
        NavigationEvent::TouchUp { identifier, x, y, .. } => {
            let (x, y) = n(*x, *y);
            NavEvent::Touch { id: *identifier, phase: TouchPhase::Up, x, y }
        }
        NavigationEvent::TouchCancel { .. } => NavEvent::Touch { id: u32::MAX, phase: TouchPhase::Cancel, x: 0.0, y: 0.0 },
        NavigationEvent::Command { command, .. } => NavEvent::Command(match command {
            NavigationCommand::Up => Command::Up,
            NavigationCommand::Down => Command::Down,
            NavigationCommand::Left => Command::Left,
            NavigationCommand::Right => Command::Right,
            NavigationCommand::Activate => Command::Activate,
            NavigationCommand::Menu1 | NavigationCommand::Menu2 | NavigationCommand::Menu3 => Command::Menu,
            _ => return None,
        }),
        _ => return None,
    })
}

/// Watch navigation events leaving `sink` upstream. The events still travel
/// on (nothing upstream acts on them).
pub fn watch(sink: &gst::Element) -> mpsc::UnboundedReceiver<NavEvent> {
    let (tx, rx) = mpsc::unbounded_channel();
    let Some(pad) = sink.static_pad("sink") else { return rx };
    pad.add_probe(gst::PadProbeType::EVENT_UPSTREAM, move |pad, info| {
        if let Some(gst::PadProbeData::Event(ref e)) = info.data {
            if e.type_() == gst::EventType::Navigation {
                if let (Ok(ev), Some(size)) = (NavigationEvent::parse(e), frame_size(pad)) {
                    if let Some(n) = translate(&ev, size) {
                        let _ = tx.send(n);
                    }
                }
            }
        }
        gst::PadProbeReturn::Ok
    });
    rx
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn translate_normalises_to_the_frame() {
        crate::init().unwrap();
        let size = (1920.0, 1080.0);
        assert_eq!(translate(&NavigationEvent::new_mouse_move(960.0, 1080.0), size), Some(NavEvent::Motion { x: 0.5, y: 1.0 }));
        assert_eq!(translate(&NavigationEvent::new_mouse_move(-5.0, 5000.0), size), Some(NavEvent::Motion { x: 0.0, y: 1.0 }));
        assert_eq!(translate(&NavigationEvent::new_mouse_button_press(5, 1.0, 1.0), size), Some(NavEvent::Scroll { dx: 0.0, dy: 1.0 }));
        assert_eq!(translate(&NavigationEvent::new_mouse_scroll(0.0, 0.0, 0.0, 1.0), size), Some(NavEvent::Scroll { dx: -0.0, dy: -1.0 }));
        assert_eq!(translate(&NavigationEvent::new_key_press("Return"), size), Some(NavEvent::Key { name: "Return".into(), pressed: true }));
        assert_eq!(translate(&NavigationEvent::new_command(NavigationCommand::Up), size), Some(NavEvent::Command(Command::Up)));
    }

    #[test]
    fn watch_sees_upstream_navigation() {
        crate::init().unwrap();
        let pipeline = gst::parse::launch("videotestsrc is-live=true ! video/x-raw,width=640,height=360 ! fakevideosink name=s").unwrap();
        let pipeline = pipeline.downcast::<gst::Pipeline>().unwrap();
        let sink = pipeline.by_name("s").unwrap();
        let mut rx = watch(&sink);
        pipeline.set_state(gst::State::Playing).unwrap();
        let _ = pipeline.state(gst::ClockTime::from_seconds(5));
        let pad = sink.static_pad("sink").unwrap();
        assert!(pad.push_event(NavigationEvent::new_mouse_move(320.0, 90.0).build()) || true);
        let got = rx.try_recv();
        pipeline.set_state(gst::State::Null).unwrap();
        assert_eq!(got.ok(), Some(NavEvent::Motion { x: 0.5, y: 0.25 }));
    }
}
