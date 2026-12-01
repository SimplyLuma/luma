//! Input back-channel (protocol.md §9): receiver capture to `Input`, and
//! sender injection of `Input` through the RemoteDesktop portal.

use std::collections::HashSet;
use std::sync::Arc;

use beam_media::compose::View;
use beam_media::navigation::{Command, NavEvent, TouchPhase};
use beam_media::portal::{Action, Devices, Remote};
use beam_proto::{input_class, remote_key, Input, Mode};
use tokio::sync::mpsc;

use crate::session::sender::InputSink;

pub mod evdev {
    pub const KEY_ESC: u32 = 1;
    pub const KEY_ENTER: u32 = 28;
    pub const KEY_SPACE: u32 = 57;
    pub const KEY_B: u32 = 48;
    pub const KEY_HOME: u32 = 102;
    pub const KEY_UP: u32 = 103;
    pub const KEY_PAGEUP: u32 = 104;
    pub const KEY_LEFT: u32 = 105;
    pub const KEY_RIGHT: u32 = 106;
    pub const KEY_DOWN: u32 = 108;
    pub const KEY_PAGEDOWN: u32 = 109;
    pub const KEY_MUTE: u32 = 113;
    pub const KEY_VOLUMEDOWN: u32 = 114;
    pub const KEY_VOLUMEUP: u32 = 115;
    pub const KEY_MENU: u32 = 139;
    pub const KEY_BACK: u32 = 158;
    pub const KEY_NEXTSONG: u32 = 163;
    pub const KEY_PLAYPAUSE: u32 = 164;
    pub const KEY_PREVIOUSSONG: u32 = 165;
    pub const KEY_STOPCD: u32 = 166;
    pub const KEY_REWIND: u32 = 168;
    pub const KEY_HOMEPAGE: u32 = 172;
    pub const KEY_FASTFORWARD: u32 = 208;
    pub const BTN_LEFT: u32 = 0x110;
    pub const BTN_RIGHT: u32 = 0x111;
    pub const BTN_MIDDLE: u32 = 0x112;
    pub const BTN_SIDE: u32 = 0x113;
    pub const BTN_EXTRA: u32 = 0x114;
}

/// X keysym name (as window sinks report keys) to the Linux evdev key on a
/// US layout. Shifted symbols map to their key; the sender's layout applies.
pub fn keysym_to_evdev(name: &str) -> Option<u32> {
    const LETTERS: &[u8; 26] = b"abcdefghijklmnopqrstuvwxyz";
    const LETTER_CODES: [u32; 26] = [30, 48, 46, 32, 18, 33, 34, 35, 23, 36, 37, 38, 50, 49, 24, 25, 16, 19, 31, 20, 22, 47, 17, 45, 21, 44];
    if name.len() == 1 {
        let c = name.as_bytes()[0];
        if c.is_ascii_alphabetic() {
            let i = LETTERS.iter().position(|l| *l == c.to_ascii_lowercase())?;
            return Some(LETTER_CODES[i]);
        }
        if c.is_ascii_digit() {
            return Some(if c == b'0' { 11 } else { (c - b'1') as u32 + 2 });
        }
    }
    if let Some(n) = name.strip_prefix('F').and_then(|n| n.parse::<u32>().ok()) {
        return match n {
            1..=10 => Some(58 + n),
            11 => Some(87),
            12 => Some(88),
            _ => None,
        };
    }
    Some(match name {
        "Escape" => 1,
        "exclam" => 2,
        "at" => 3,
        "numbersign" => 4,
        "dollar" => 5,
        "percent" => 6,
        "asciicircum" => 7,
        "ampersand" => 8,
        "asterisk" => 9,
        "parenleft" => 10,
        "parenright" => 11,
        "minus" | "underscore" => 12,
        "equal" | "plus" => 13,
        "BackSpace" => 14,
        "Tab" | "ISO_Left_Tab" => 15,
        "bracketleft" | "braceleft" => 26,
        "bracketright" | "braceright" => 27,
        "Return" => 28,
        "Control_L" => 29,
        "semicolon" | "colon" => 39,
        "apostrophe" | "quotedbl" => 40,
        "grave" | "asciitilde" => 41,
        "Shift_L" => 42,
        "backslash" | "bar" => 43,
        "comma" | "less" => 51,
        "period" | "greater" => 52,
        "slash" | "question" => 53,
        "Shift_R" => 54,
        "Alt_L" => 56,
        "space" => 57,
        "Caps_Lock" => 58,
        "Num_Lock" => 69,
        "Scroll_Lock" => 70,
        "KP_Enter" => 96,
        "Control_R" => 97,
        "Print" => 99,
        "Alt_R" | "ISO_Level3_Shift" => 100,
        "Home" => 102,
        "Up" => 103,
        "Page_Up" | "Prior" => 104,
        "Left" => 105,
        "Right" => 106,
        "End" => 107,
        "Down" => 108,
        "Page_Down" | "Next" => 109,
        "Insert" => 110,
        "Delete" => 111,
        "XF86AudioMute" => 113,
        "XF86AudioLowerVolume" => 114,
        "XF86AudioRaiseVolume" => 115,
        "Pause" => 119,
        "Super_L" => 125,
        "Super_R" => 126,
        "Menu" => 127,
        "XF86Back" => 158,
        "XF86AudioNext" => 163,
        "XF86AudioPlay" | "XF86AudioPause" => 164,
        "XF86AudioPrev" => 165,
        "XF86AudioStop" => 166,
        "XF86AudioRewind" => 168,
        "XF86HomePage" => 172,
        "XF86AudioForward" => 208,
        _ => return None,
    })
}

/// Remote-control meaning of a key, for receivers granted remote keys only.
pub fn keysym_to_remote(name: &str) -> Option<u64> {
    Some(match name {
        "Up" => remote_key::UP,
        "Down" => remote_key::DOWN,
        "Left" => remote_key::LEFT,
        "Right" => remote_key::RIGHT,
        "Return" | "KP_Enter" | "Select" => remote_key::SELECT,
        "Escape" | "BackSpace" | "XF86Back" => remote_key::BACK,
        "XF86HomePage" => remote_key::HOME,
        "Menu" | "XF86MenuKB" => remote_key::MENU,
        "space" | "XF86AudioPlay" | "XF86AudioPause" => remote_key::PLAY_PAUSE,
        "XF86AudioStop" => remote_key::STOP,
        "XF86AudioNext" | "Page_Down" | "Next" => remote_key::NEXT,
        "XF86AudioPrev" | "Page_Up" | "Prior" => remote_key::PREVIOUS,
        "XF86AudioForward" => remote_key::FAST_FORWARD,
        "XF86AudioRewind" => remote_key::REWIND,
        "XF86AudioRaiseVolume" => remote_key::VOLUME_UP,
        "XF86AudioLowerVolume" => remote_key::VOLUME_DOWN,
        "XF86AudioMute" => remote_key::MUTE,
        _ => return None,
    })
}

fn x_button_to_evdev(b: i32) -> Option<u64> {
    Some(match b {
        1 => evdev::BTN_LEFT,
        2 => evdev::BTN_MIDDLE,
        3 => evdev::BTN_RIGHT,
        8 => evdev::BTN_SIDE,
        9 => evdev::BTN_EXTRA,
        _ => return None,
    } as u64)
}

fn frame(v: f64) -> u64 {
    (v.clamp(0.0, 1.0) * 65535.0).round() as u64
}

/// Receiver side: turn captured events into the input classes granted.
pub fn from_nav(ev: &NavEvent, granted: u64) -> Vec<Input> {
    let pointer = granted & input_class::POINTER != 0;
    let keyboard = granted & input_class::KEYBOARD != 0;
    let remote = granted & input_class::REMOTE_KEYS != 0;
    let touch = granted & input_class::TOUCH != 0;
    match ev {
        NavEvent::Motion { x, y } if pointer => vec![Input::PointerMotion { x: frame(*x), y: frame(*y) }],
        NavEvent::Button { button, pressed, x, y } if pointer => match x_button_to_evdev(*button) {
            // The position travels reliably with the click, so a click never
            // lands where an older datagram left the pointer.
            Some(b) => vec![Input::PointerMotion { x: frame(*x), y: frame(*y) }, Input::PointerButton { button: b, pressed: *pressed }],
            None => vec![],
        },
        NavEvent::Scroll { dx, dy } if pointer => vec![Input::Scroll { dx: *dx, dy: *dy, discrete: true }],
        NavEvent::Key { name, pressed } => {
            if keyboard {
                if let Some(k) = keysym_to_evdev(name) {
                    return vec![Input::Key { keycode: k as u64, pressed: *pressed }];
                }
            }
            match keysym_to_remote(name) {
                Some(k) if remote => vec![Input::RemoteKey { key: k, pressed: *pressed }],
                _ => vec![],
            }
        }
        NavEvent::Touch { id, phase, x, y } if touch => {
            let phase = match phase {
                TouchPhase::Down => 0,
                TouchPhase::Motion => 1,
                TouchPhase::Up => 2,
                TouchPhase::Cancel => 3,
            };
            vec![Input::Touch { id: *id as u64, phase, x: frame(*x), y: frame(*y) }]
        }
        NavEvent::Command(c) if remote => {
            let key = match c {
                Command::Up => remote_key::UP,
                Command::Down => remote_key::DOWN,
                Command::Left => remote_key::LEFT,
                Command::Right => remote_key::RIGHT,
                Command::Activate => remote_key::SELECT,
                Command::Menu => remote_key::MENU,
            };
            vec![Input::RemoteKey { key, pressed: true }, Input::RemoteKey { key, pressed: false }]
        }
        _ => vec![],
    }
}

/// Input classes a set of portal devices can carry.
pub fn classes_for(d: Devices) -> u64 {
    let mut c = 0;
    if d.pointer {
        c |= input_class::POINTER;
    }
    if d.keyboard {
        c |= input_class::KEYBOARD | input_class::REMOTE_KEYS | input_class::TEXT;
    }
    if d.touch {
        c |= input_class::TOUCH;
    }
    c
}

/// Portal devices the offered classes need.
pub fn devices_for(classes: u64) -> Devices {
    Devices {
        pointer: classes & input_class::POINTER != 0,
        keyboard: classes & (input_class::KEYBOARD | input_class::REMOTE_KEYS | input_class::TEXT) != 0,
        touch: classes & input_class::TOUCH != 0,
    }
}

fn remote_to_evdev(key: u64, mode: Mode) -> Option<u32> {
    use evdev::*;
    // Presenter remotes in Stage drive the slides: page keys and blank.
    if mode == Mode::Stage {
        match key {
            remote_key::NEXT => return Some(KEY_PAGEDOWN),
            remote_key::PREVIOUS => return Some(KEY_PAGEUP),
            remote_key::PLAY_PAUSE => return Some(KEY_B),
            _ => {}
        }
    }
    Some(match key {
        remote_key::UP => KEY_UP,
        remote_key::DOWN => KEY_DOWN,
        remote_key::LEFT => KEY_LEFT,
        remote_key::RIGHT => KEY_RIGHT,
        remote_key::SELECT => KEY_ENTER,
        remote_key::BACK => KEY_ESC,
        remote_key::HOME => KEY_HOMEPAGE,
        remote_key::MENU => KEY_MENU,
        remote_key::PLAY_PAUSE => KEY_PLAYPAUSE,
        remote_key::STOP => KEY_STOPCD,
        remote_key::NEXT => KEY_NEXTSONG,
        remote_key::PREVIOUS => KEY_PREVIOUSSONG,
        remote_key::FAST_FORWARD => KEY_FASTFORWARD,
        remote_key::REWIND => KEY_REWIND,
        remote_key::VOLUME_UP => KEY_VOLUMEUP,
        remote_key::VOLUME_DOWN => KEY_VOLUMEDOWN,
        remote_key::MUTE => KEY_MUTE,
        _ => return None,
    })
}

/// X keysym for a Unicode character.
fn char_keysym(c: char) -> i32 {
    let cp = c as u32;
    match cp {
        0x0a | 0x0d => 0xff0d,
        0x09 => 0xff09,
        0x20..=0x7e | 0xa0..=0xff => cp as i32,
        _ => (0x0100_0000 + cp) as i32,
    }
}

/// Sender side: one input event as portal actions over a stream of `size`
/// logical pixels.
pub fn to_actions(input: &Input, size: (f64, f64), mode: Mode) -> Vec<Action> {
    let at = |x: u64, y: u64| (x.min(65535) as f64 / 65535.0 * size.0, y.min(65535) as f64 / 65535.0 * size.1);
    match input {
        Input::PointerMotion { x, y } => {
            let (x, y) = at(*x, *y);
            vec![Action::MotionAbsolute { x, y }]
        }
        Input::PointerButton { button, pressed } => vec![Action::Button { code: *button as i32, pressed: *pressed }],
        Input::Scroll { dx, dy, discrete: true } => {
            let mut v = Vec::new();
            if dy.round() != 0.0 {
                v.push(Action::AxisDiscrete { vertical: true, steps: dy.round() as i32 });
            }
            if dx.round() != 0.0 {
                v.push(Action::AxisDiscrete { vertical: false, steps: dx.round() as i32 });
            }
            v
        }
        Input::Scroll { dx, dy, discrete: false } => vec![Action::Axis { dx: *dx, dy: *dy }],
        Input::Key { keycode, pressed } => vec![Action::Key { code: *keycode as i32, pressed: *pressed }],
        Input::Touch { id, phase, x, y } => {
            let slot = *id as u32;
            let (x, y) = at(*x, *y);
            match phase {
                0 => vec![Action::TouchDown { slot, x, y }],
                1 => vec![Action::TouchMotion { slot, x, y }],
                _ => vec![Action::TouchUp { slot }],
            }
        }
        Input::RemoteKey { key, pressed } => {
            remote_to_evdev(*key, mode).map(|code| vec![Action::Key { code: code as i32, pressed: *pressed }]).unwrap_or_default()
        }
        Input::Text { text } => text
            .chars()
            .take(256)
            .flat_map(|c| {
                let keysym = char_keysym(c);
                [Action::Keysym { keysym, pressed: true }, Action::Keysym { keysym, pressed: false }]
            })
            .collect(),
    }
}

/// Tracks what is held down so a session that ends (or a grant that is
/// withdrawn) never leaves a key, button or finger stuck on the sender.
#[derive(Default)]
pub struct Held {
    keys: HashSet<i32>,
    buttons: HashSet<i32>,
    touches: HashSet<u32>,
}

impl Held {
    pub fn note(&mut self, a: &Action) {
        match *a {
            Action::Key { code, pressed: true } => {
                self.keys.insert(code);
            }
            Action::Key { code, pressed: false } => {
                self.keys.remove(&code);
            }
            Action::Button { code, pressed: true } => {
                self.buttons.insert(code);
            }
            Action::Button { code, pressed: false } => {
                self.buttons.remove(&code);
            }
            Action::TouchDown { slot, .. } => {
                self.touches.insert(slot);
            }
            Action::TouchUp { slot } => {
                self.touches.remove(&slot);
            }
            _ => {}
        }
    }

    pub fn release_all(&mut self) -> Vec<Action> {
        let mut v: Vec<Action> = self.keys.drain().map(|code| Action::Key { code, pressed: false }).collect();
        v.extend(self.buttons.drain().map(|code| Action::Button { code, pressed: false }));
        v.extend(self.touches.drain().map(|slot| Action::TouchUp { slot }));
        v
    }
}

/// Receiver coordinates are on the sent picture; with a composed window,
/// move them onto the window stream.
pub fn on_window(input: Input, view: Option<&View>) -> Input {
    let Some(view) = view else { return input };
    match input {
        Input::PointerMotion { x, y } => {
            let (x, y) = view.map(x, y);
            Input::PointerMotion { x, y }
        }
        Input::Touch { id, phase, x, y } => {
            let (x, y) = view.map(x, y);
            Input::Touch { id, phase, x, y }
        }
        other => other,
    }
}

enum Cmd {
    Input(Input),
    Release,
}

/// InputSink that injects through a RemoteDesktop portal session.
pub struct PortalInput {
    tx: mpsc::UnboundedSender<Cmd>,
}

impl PortalInput {
    /// `fallback` is the stream size to use when the portal reports none;
    /// `view` places a composed window in the sent picture (window mode).
    pub fn spawn(remote: Remote, mode: Mode, fallback: (u32, u32), view: Option<Arc<View>>) -> Self {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let size = remote.size.map(|(w, h)| (w as f64, h as f64)).unwrap_or((fallback.0 as f64, fallback.1 as f64));
        tokio::spawn(async move {
            let mut held = Held::default();
            let mut failed = 0u64;
            while let Some(cmd) = rx.recv().await {
                let actions = match cmd {
                    Cmd::Input(i) => to_actions(&on_window(i, view.as_deref()), size, mode),
                    Cmd::Release => held.release_all(),
                };
                for a in actions {
                    held.note(&a);
                    if let Err(e) = remote.apply(a).await {
                        failed += 1;
                        if failed == 1 || failed % 100 == 0 {
                            log::warn!("input injection: {e} ({failed} failed)");
                        }
                    }
                }
            }
            for a in held.release_all() {
                let _ = remote.apply(a).await;
            }
            remote.close().await;
        });
        Self { tx }
    }
}

impl InputSink for PortalInput {
    fn input(&mut self, input: &Input) {
        let _ = self.tx.send(Cmd::Input(input.clone()));
    }

    fn revoked(&mut self) {
        let _ = self.tx.send(Cmd::Release);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn keysyms_map_to_evdev() {
        assert_eq!(keysym_to_evdev("a"), Some(30));
        assert_eq!(keysym_to_evdev("A"), Some(30));
        assert_eq!(keysym_to_evdev("z"), Some(44));
        assert_eq!(keysym_to_evdev("1"), Some(2));
        assert_eq!(keysym_to_evdev("0"), Some(11));
        assert_eq!(keysym_to_evdev("F1"), Some(59));
        assert_eq!(keysym_to_evdev("F12"), Some(88));
        assert_eq!(keysym_to_evdev("Return"), Some(28));
        assert_eq!(keysym_to_evdev("question"), Some(53));
        assert_eq!(keysym_to_evdev("XF86AudioPlay"), Some(164));
        assert_eq!(keysym_to_evdev("F13"), None);
        assert_eq!(keysym_to_evdev("dead_acute"), None);
    }

    #[test]
    fn receiver_capture_respects_grant() {
        let click = NavEvent::Button { button: 1, pressed: true, x: 0.5, y: 1.0 };
        assert!(from_nav(&click, input_class::KEYBOARD).is_empty());
        assert_eq!(
            from_nav(&click, input_class::POINTER),
            vec![Input::PointerMotion { x: 32768, y: 65535 }, Input::PointerButton { button: 0x110, pressed: true }]
        );
        let enter = NavEvent::Key { name: "Return".into(), pressed: true };
        assert_eq!(from_nav(&enter, input_class::KEYBOARD | input_class::REMOTE_KEYS), vec![Input::Key { keycode: 28, pressed: true }]);
        assert_eq!(from_nav(&enter, input_class::REMOTE_KEYS), vec![Input::RemoteKey { key: remote_key::SELECT, pressed: true }]);
        assert!(from_nav(&NavEvent::Key { name: "a".into(), pressed: true }, input_class::REMOTE_KEYS).is_empty());
        let touch = NavEvent::Touch { id: 2, phase: TouchPhase::Down, x: 0.0, y: 0.25 };
        assert!(from_nav(&touch, input_class::POINTER).is_empty());
        assert_eq!(from_nav(&touch, input_class::TOUCH), vec![Input::Touch { id: 2, phase: 0, x: 0, y: 16384 }]);
        assert_eq!(from_nav(&NavEvent::Command(Command::Activate), input_class::REMOTE_KEYS).len(), 2);
        assert_eq!(from_nav(&NavEvent::Scroll { dx: 0.0, dy: 1.0 }, input_class::POINTER), vec![Input::Scroll { dx: 0.0, dy: 1.0, discrete: true }]);
    }

    #[test]
    fn sender_actions_scale_to_the_stream() {
        let size = (2560.0, 1440.0);
        assert_eq!(to_actions(&Input::PointerMotion { x: 65535, y: 0 }, size, Mode::Mirror), vec![Action::MotionAbsolute { x: 2560.0, y: 0.0 }]);
        assert_eq!(to_actions(&Input::PointerMotion { x: 99999, y: 32768 }, size, Mode::Mirror)[0], Action::MotionAbsolute { x: 2560.0, y: 32768.0 / 65535.0 * 1440.0 });
        assert_eq!(
            to_actions(&Input::Scroll { dx: 0.0, dy: -2.0, discrete: true }, size, Mode::Mirror),
            vec![Action::AxisDiscrete { vertical: true, steps: -2 }]
        );
        assert_eq!(to_actions(&Input::Touch { id: 1, phase: 3, x: 0, y: 0 }, size, Mode::Mirror), vec![Action::TouchUp { slot: 1 }]);
        let next = Input::RemoteKey { key: remote_key::NEXT, pressed: true };
        assert_eq!(to_actions(&next, size, Mode::Stage), vec![Action::Key { code: evdev::KEY_PAGEDOWN as i32, pressed: true }]);
        assert_eq!(to_actions(&next, size, Mode::Mirror), vec![Action::Key { code: evdev::KEY_NEXTSONG as i32, pressed: true }]);
        let text = to_actions(&Input::Text { text: "aé€".into() }, size, Mode::Mirror);
        assert_eq!(text.len(), 6);
        assert_eq!(text[0], Action::Keysym { keysym: 0x61, pressed: true });
        assert_eq!(text[2], Action::Keysym { keysym: 0xe9, pressed: true });
        assert_eq!(text[4], Action::Keysym { keysym: 0x0100_20ac, pressed: true });
    }

    #[test]
    fn held_input_is_released() {
        let mut h = Held::default();
        for a in [
            Action::Key { code: 42, pressed: true },
            Action::Key { code: 30, pressed: true },
            Action::Key { code: 30, pressed: false },
            Action::Button { code: 0x110, pressed: true },
            Action::TouchDown { slot: 3, x: 1.0, y: 1.0 },
        ] {
            h.note(&a);
        }
        let mut r = h.release_all();
        r.sort_by_key(|a| format!("{a:?}"));
        assert_eq!(r, vec![Action::Button { code: 0x110, pressed: false }, Action::Key { code: 42, pressed: false }, Action::TouchUp { slot: 3 }]);
        assert!(h.release_all().is_empty());
    }

    #[test]
    fn devices_and_classes_round_trip() {
        let d = devices_for(input_class::POINTER | input_class::REMOTE_KEYS);
        assert_eq!(d, Devices { pointer: true, keyboard: true, touch: false });
        assert_eq!(classes_for(d) & (input_class::POINTER | input_class::REMOTE_KEYS), input_class::POINTER | input_class::REMOTE_KEYS);
        assert!(!devices_for(0).any());
    }
}
