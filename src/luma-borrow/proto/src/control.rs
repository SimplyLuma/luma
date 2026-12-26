// SPDX-License-Identifier: Apache-2.0
//! The control lane.

use crate::{wire_enum, wire_messages, wire_struct, List, Secret, Text};

/// A session: one running app of a host. Random, made by the host, unique for that host.
pub type SessionId = [u8; 16];

wire_enum! {
    /// Who draws. Only Luma exists; the field is there so an icon can name another one later.
    Engine { Luma = 0, Moonlight = 1 }
    /// How the session came to be on this viewer.
    Way { Taken = 0, Opened = 1, Resumed = 2 }
    State { Here = 0, Shown = 1, Waiting = 2, Ended = 3 }
    Form { Desktop = 0, Tablet = 1, Phone = 2, Tv = 3 }
    Kind { Toplevel = 0, Dialog = 1, Popup = 2 }
    /// What an app asks its window manager for (luma_borrow_window_v1.ask).
    Ask { Move = 0, Resize = 1, Menu = 2, Minimize = 3, Maximize = 4, Unmaximize = 5, Fullscreen = 6,
          Unfullscreen = 7, ToggleMaximize = 8, Activate = 9 }
    /// The viewer's own screen lock.
    ScreenLock { /// It has none.
        None = 0, Locked = 1, Unlocked = 2 }
    /// Why a session waits.
    Why { Unsaid = 0, Line = 1, Asleep = 2, Locked = 3, PutAway = 4 }
    Lane { Pixels = 0, Scene = 1, Video = 2 }
    Problem {
        /// The message broke the protocol. The connection closes.
        Protocol = 0,
        /// No common version.
        Version = 1,
        /// Not a device of this account, or removed from it.
        NotMine = 2,
        /// The password of the host is needed first (Prove).
        NeedPassword = 3,
        WrongPassword = 4,
        LockedOut = 5,
        /// The viewer has no screen lock, or is locked.
        ViewerLocked = 6,
        /// Borrow is off on the host.
        Off = 7,
        NotFound = 8,
        /// An X11 app, or a window that must stay on the host.
        CantLeave = 9,
        /// The window or session is on another device; Take with force moves it.
        Busy = 10,
        TooMany = 11,
        /// The host's compositor or app is gone.
        HostFailed = 12,
    }
}

wire_struct! {
    /// First message of both sides. Nothing else is read before it.
    Hello {
        min_version: u16,
        max_version: u16,
        /// Feature bits both must have to use them (FEATURE_*). Unknown bits are ignored.
        features: u64,
        /// Connect device id.
        device: Text<64>,
        name: Text<128>,
    }
    /// The viewer: password of the host's owner, once per pair. Only inside the tunnel, never logged.
    Prove { password: Secret<1024> }
    /// The host: this pair may borrow.
    Granted { version: u16 }

    /// What the viewer is. Sent before the first Take and whenever something changes.
    Environment {
        form: Form,
        /// 1 pointer, 2 touch, 4 pen, 8 hardware keyboard, 16 remote control.
        input: u32,
        dark: bool,
        reduced_motion: bool,
        high_contrast: bool,
        /// 100 is normal.
        text_percent: u16,
        /// 0xRRGGBB.
        accent: u32,
        /// left, top, right, bottom, in logical pixels.
        safe_area: Insets,
        /// Height the on-screen keyboard covers now.
        keyboard_height: u16,
        locale: Text<32>,
        keymap: Keymap,
        /// 1 H.264, 2 H.265, 4 VP9, 8 AV1: what this side decodes in hardware.
        decodes: u32,
        /// Only an unlocked viewer sees anything. Sent again when that changes.
        lock: ScreenLock,
    }
    Insets { left: u16, top: u16, right: u16, bottom: u16 }
    /// Names of xkeyboard-config; the host compiles them itself.
    Keymap { rules: Text<32>, model: Text<32>, layout: Text<128>, variant: Text<128>, options: Text<256>,
             repeat_rate: u16, repeat_delay: u16 }

    /// Viewer to host: what runs there.
    ListSessions { }
    Sessions { sessions: List<Session, 256> }
    Session {
        id: SessionId,
        app_id: Text<255>,
        title: Text<512>,
        engine: Engine,
        state: State,
        /// Device id, when shown elsewhere.
        shown_on: Text<64>,
    }
    /// To the device that should show it ("Show on"): borrow this window of mine. The sender is the host; it may say
    /// this before Granted. Answered by Shown (it starts to, over a connection of its own) or Failed.
    Invite { request: u32, window: u64 }
    /// Viewer to host: show it here. `window` 0 takes the session's windows, else one window by
    /// the host's number (the drag out of Hop and Glide know it). Answered by Shown or Failed.
    Take {
        request: u32,
        session: SessionId,
        window: u64,
        way: Way,
        engine: Engine,
        /// Which viewer of the session this is. Always 0 in version 1; the host refuses others.
        viewer: u16,
        /// Take it from another device.
        force: bool,
        width: u32,
        height: u32,
        scale120: u32,
        refresh_mhz: u32,
    }
    Shown { request: u32, session: SessionId, viewer: u16 }
    Failed { request: u32, problem: Problem, detail: Text<256> }

    /// Host to viewer. Window ids are the host's, 32 bit, never used twice in a connection.
    WindowOpen {
        session: SessionId,
        viewer: u16,
        window: u32,
        kind: Kind,
        /// 0 for a toplevel.
        parent: u32,
        app_id: Text<255>,
        title: Text<512>,
    }
    WindowTitle { window: u32, title: Text<512> }
    WindowLimits { window: u32, min_width: u32, min_height: u32, max_width: u32, max_height: u32 }
    WindowAsk { window: u32, ask: Ask, value: u32 }
    WindowClosed { window: u32 }
    /// A consistent state: valid once every listed surface has the frame it names.
    WindowState {
        window: u32,
        frame: u32,
        x: i32, y: i32,
        width: u32, height: u32,
        geometry_x: i32, geometry_y: i32,
        surfaces: List<Surface, 256>,
    }
    /// Bottom first.
    Surface { surface: u32, lane: Lane, frame: u32, x: i32, y: i32, width: u32, height: u32 }
    Cursor { shape: u32 }
    /// A pointer the app drew itself, in place of Cursor: premultiplied BGRA rows without padding.
    /// The hotspot is in its pixels, `scale120` says how many make a logical one.
    CursorPicture { width: u16, height: u16, hotspot_x: i16, hotspot_y: i16, scale120: u16, pixels: List<u8, 57600> }
    /// FEATURE_TEXT_INPUT. A text field wants the viewer's input method (hint and purpose of
    /// text-input-v3) or not; the place is its cursor's, in the window geometry.
    TextInput { window: u32, active: bool, hint: u32, purpose: u32, x: i32, y: i32, width: i32, height: i32 }
    /// FEATURE_TEXT_INPUT. Cursor and anchor in bytes of the text.
    TextAround { text: Text<4000>, cursor: u32, anchor: u32 }
    /// The app wants the screen to stay on, as for a film.
    WindowAwake { window: u32, awake: bool }
    Drag { active: bool }

    /// Viewer to host.
    WindowConfigure { window: u32, width: u32, height: u32, states: u32, scale120: u32, refresh_mhz: u32 }
    WorkArea { window: u32, x: i32, y: i32, width: u32, height: u32 }
    WindowClose { window: u32 }
    /// Flow control: this frame is on the screen, the next may come.
    FrameShown { window: u32, frame: u32 }
    /// A surface has to be sent in full, with a new history.
    Refresh { surface: u32 }
    /// The window goes back to the host's screen.
    GiveBack { session: SessionId }
    /// Leave it running and waiting on the host.
    PutAway { session: SessionId }

    /// Which windows could be shown here. Answered by Windows or Failed.
    ListWindows { request: u32 }
    /// The person pulls something over the edge of Hop: is it a window? Answered by DragWindow. Allowed before Granted: the
    /// host decides by its own live Hop session (wire.md, "The drag").
    DragOut { request: u32 }
    /// Is a window being moved there now? Changes nothing, answered by HeldNow under the rule of DragOut.
    Held { request: u32 }
    /// It stays there; `moving`: the pointer is over it again, with the button down.
    DragBack { window: u64, moving: bool }

    /// Host to viewer.
    SessionState { session: SessionId, state: State, shown_on: Text<64>, why: Why }
    Windows { request: u32, windows: List<Lendable, 128> }
    /// In the host's stage coordinates. `session` is zero unless it is out already.
    Lendable { window: u64, session: SessionId, app_id: Text<128>, title: Text<128>, x: i32, y: i32, width: u32, height: u32 }
    HeldNow { request: u32, held: bool }
    /// The host's computer asks something in front of this window (a permission, a password). The
    /// question stays there, the viewer only learns that somebody has to answer.
    WindowAsking { window: u32, asking: bool }
    /// `window` 0: nothing is being moved. Else its picture follows by itself, on a stream PictureStream. x and y are where it
    /// went back to, the size is as it was in the hand, grab the pointer's place in it (65535 is the right or lower edge),
    /// `scale120` the screen's pixels for one unit.
    DragWindow { request: u32, window: u64, app_id: Text<255>, title: Text<512>, x: i32, y: i32, width: u32, height: u32,
                 grab_x: u16, grab_y: u16, radius: u16, scale120: u32 }
    /// Either side, before it closes the connection.
    Goodbye { problem: Problem, detail: Text<256> }
}

pub const FEATURE_SCENE: u64 = 1;
pub const FEATURE_VIDEO: u64 = 2;
pub const FEATURE_SOUND: u64 = 4;
pub const FEATURE_TEXT_INPUT: u64 = 8;

wire_messages! {
    /// Numbers are never used again. 0x01xx both ways, 0x02xx viewer to host, 0x03xx host to viewer.
    Control {
        0x0101 => Hello, 0x0102 => Goodbye,
        0x0201 => Prove, 0x0202 => Environment, 0x0203 => ListSessions, 0x0204 => Take,
        0x0205 => WindowConfigure, 0x0206 => WorkArea, 0x0207 => WindowClose, 0x0208 => FrameShown,
        0x0209 => Refresh, 0x020a => GiveBack, 0x020b => PutAway, 0x020c => Invite,
        0x020d => ListWindows, 0x020e => DragOut, 0x020f => DragBack, 0x0210 => Held,
        0x0301 => Granted, 0x0302 => Sessions, 0x0303 => Shown, 0x0304 => Failed,
        0x0305 => WindowOpen, 0x0306 => WindowTitle, 0x0307 => WindowLimits, 0x0308 => WindowAsk,
        0x0309 => WindowClosed, 0x030a => WindowState, 0x030b => Cursor, 0x030c => Drag,
        0x030d => SessionState, 0x030e => CursorPicture, 0x030f => TextInput, 0x0310 => TextAround,
        0x0311 => WindowAwake, 0x0312 => Windows, 0x0313 => DragWindow, 0x0314 => HeldNow,
        0x0315 => WindowAsking,
    }
}

impl Control {
    /// May the viewer (or else the host) send this?
    pub fn allowed_from(&self, viewer: bool) -> bool {
        match self.id() & 0x7f00 {
            0x0200 => viewer,
            0x0300 => !viewer,
            _ => true,
        }
    }
}

/// The version both speak, or None.
pub fn agree(a: &Hello, b: &Hello) -> Option<u16> {
    let v = a.max_version.min(b.max_version);
    (v >= a.min_version && v >= b.min_version && v > 0).then_some(v)
}

/// Ranges the types cannot hold. Call it on everything received.
pub fn check(m: &Control) -> Result<(), crate::Error> {
    use crate::Error::Invalid;
    let size = |w: u32, h: u32| if w <= 32768 && h <= 32768 { Ok(()) } else { Err(Invalid("size")) };
    let mode = |s: u32, r: u32| {
        if (30..=1200).contains(&s) && (1000..=1_000_000).contains(&r) { Ok(()) } else { Err(Invalid("mode")) }
    };
    match m {
        Control::Take(t) => {
            size(t.width, t.height)?;
            mode(t.scale120, t.refresh_mhz)
        }
        Control::WindowConfigure(c) => {
            size(c.width, c.height)?;
            mode(c.scale120, c.refresh_mhz)
        }
        Control::WindowState(s) => {
            size(s.width, s.height)?;
            s.surfaces.as_slice().iter().try_for_each(|s| size(s.width, s.height))
        }
        Control::Windows(w) => w.windows.as_slice().iter().try_for_each(|w| size(w.width, w.height)),
        Control::DragWindow(d) => {
            size(d.width, d.height)?;
            if d.window == 0 || (d.width > 0 && d.height > 0 && (30..=1200).contains(&d.scale120)) { Ok(()) } else { Err(Invalid("drag")) }
        }
        Control::CursorPicture(c) => {
            let (w, h) = (c.width as usize, c.height as usize);
            let fits = (1..=120).contains(&w) && (1..=120).contains(&h) && c.pixels.as_slice().len() == w * h * 4;
            if fits && c.scale120 >= 30 { Ok(()) } else { Err(Invalid("cursor")) }
        }
        Control::TextAround(t) => {
            let end = t.text.as_str().len() as u32;
            if t.cursor <= end && t.anchor <= end { Ok(()) } else { Err(Invalid("text cursor")) }
        }
        Control::Environment(e) if !(50..=400).contains(&e.text_percent) => Err(Invalid("text size")),
        _ => Ok(()),
    }
}
