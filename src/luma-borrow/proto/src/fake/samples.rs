// SPDX-License-Identifier: Apache-2.0
//! One conversation with every message in it: the golden files, the fuzz seeds and the fake peer.
use luma_borrow_proto::*;

const SESSION: SessionId = *b"session-00000001";

pub fn conversation() -> (Vec<Control>, Vec<Control>) {
    let hello = |device: &str, name: &str| Hello {
        min_version: 1, max_version: VERSION, features: FEATURE_SCENE | FEATURE_SOUND,
        device: Text::new(device), name: Text::new(name),
    };
    let viewer = vec![
        Control::Hello(hello("dev-viewer", "Surface Pro")),
        Control::Prove(Prove { password: Secret::new("example password") }),
        Control::Environment(Environment {
            form: Form::Desktop, input: 1 | 2 | 8, dark: true, text_percent: 100, accent: 0x7a5cff,
            locale: Text::new("de_DE.UTF-8"), decodes: 1 | 2, lock: ScreenLock::Unlocked,
            keymap: Keymap { rules: Text::new("evdev"), model: Text::new("pc105"), layout: Text::new("de"), repeat_rate: 33, repeat_delay: 500, ..Default::default() },
            ..Default::default()
        }),
        Control::ListSessions(ListSessions {}),
        Control::Take(Take { request: 1, session: SESSION, window: 42, width: 1100, height: 720, scale120: 180, refresh_mhz: 120_000, ..Default::default() }),
        Control::WorkArea(WorkArea { window: 1, x: -40, y: -60, width: 1464, height: 940 }),
        Control::WindowConfigure(WindowConfigure { window: 1, width: 1200, height: 800, states: 1, scale120: 180, refresh_mhz: 120_000 }),
        Control::FrameShown(FrameShown { window: 1, frame: 1 }),
        Control::Refresh(Refresh { surface: 1 }),
        Control::WindowClose(WindowClose { window: 2 }),
        Control::Invite(Invite { request: 9, window: 7 }),
        Control::ListWindows(ListWindows { request: 10 }),
        Control::DragOut(DragOut { request: 11 }),
        Control::Held(Held { request: 12 }),
        Control::DragBack(DragBack { window: 42, moving: true }),
        Control::PutAway(PutAway { session: SESSION }),
        Control::GiveBack(GiveBack { session: SESSION }),
        Control::Goodbye(Goodbye { problem: Problem::Off, detail: Text::new("") }),
    ];
    let host = vec![
        Control::Hello(hello("dev-host", "Gaming PC")),
        Control::Failed(Failed { request: 0, problem: Problem::NeedPassword, detail: Text::new("") }),
        Control::Granted(Granted { version: 1 }),
        Control::Sessions(Sessions { sessions: List::new(vec![Session { id: SESSION, app_id: Text::new("org.projectluma.Notes"), title: Text::new("Groceries"), ..Default::default() }]).unwrap() }),
        Control::Shown(Shown { request: 1, session: SESSION, viewer: 0 }),
        Control::WindowOpen(WindowOpen { session: SESSION, window: 1, app_id: Text::new("org.projectluma.Notes"), title: Text::new("Groceries"), ..Default::default() }),
        Control::WindowLimits(WindowLimits { window: 1, min_width: 360, min_height: 294, ..Default::default() }),
        Control::WindowState(WindowState {
            window: 1, frame: 1, width: 1100, height: 720, geometry_x: 26, geometry_y: 23,
            surfaces: List::new(vec![Surface { surface: 1, lane: Lane::Scene, frame: 1, width: 1152, height: 772, ..Default::default() }]).unwrap(), ..Default::default()
        }),
        Control::WindowTitle(WindowTitle { window: 1, title: Text::new("Groceries, edited") }),
        Control::WindowAsk(WindowAsk { window: 1, ask: Ask::Move, value: 0 }),
        Control::Cursor(Cursor { shape: 9 }),
        Control::Drag(Drag { active: true }),
        Control::CursorPicture(CursorPicture { width: 2, height: 1, hotspot_x: 1, scale120: 240, pixels: List::new(vec![0, 0, 0, 255, 0, 0, 128, 128]).unwrap(), ..Default::default() }),
        Control::TextInput(TextInput { window: 1, active: true, hint: 1, purpose: 0, x: 120, y: 80, width: 1, height: 18 }),
        Control::TextAround(TextAround { text: Text::new("Grüße"), cursor: 7, anchor: 7 }),
        Control::WindowAwake(WindowAwake { window: 1, awake: true }),
        Control::WindowOpen(WindowOpen { session: SESSION, window: 2, kind: Kind::Popup, parent: 1, ..Default::default() }),
        Control::WindowClosed(WindowClosed { window: 2 }),
        Control::SessionState(SessionState { session: SESSION, state: State::Waiting, why: Why::PutAway, ..Default::default() }),
        Control::Windows(Windows { request: 10, windows: List::new(vec![Lendable { window: 42, session: SESSION, app_id: Text::new("org.projectluma.Notes"), title: Text::new("Groceries"), x: 10, y: 40, width: 1100, height: 720 }]).unwrap() }),
        Control::DragWindow(DragWindow { request: 11, window: 42, app_id: Text::new("org.projectluma.Notes"), title: Text::new("Groceries"), x: 10, y: 40, width: 1100, height: 720, grab_x: 32768, grab_y: 900, radius: 12, scale120: 240 }),
        Control::HeldNow(HeldNow { request: 12, held: true }),
        Control::WindowAsking(WindowAsking { window: 1, asking: true }),
    ];
    (viewer, host)
}

#[allow(dead_code)]
pub fn datagrams() -> Vec<Datagram> {
    let event = |sequence, what| Event { sequence, time_ms: 1000 + sequence, what };
    vec![
        Datagram::Input(InputPacket {
            after: 18,
            number: 40,
            motion: List::new(vec![Motion { window: 1, x: 20 * 256, y: 30 * 256 }]).unwrap(),
            events: List::new([
                InputEvent::Focus { window: 1 }, InputEvent::Modifiers { depressed: 1, latched: 0, locked: 0, group: 0 },
                InputEvent::Key { key: 30, down: true }, InputEvent::Key { key: 30, down: false },
                InputEvent::Button { button: 0x110, down: true }, InputEvent::Button { button: 0x110, down: false },
                InputEvent::Axis { source: 0, dx: 0, dy: 3840, v120_x: 0, v120_y: 120, stop: false },
                InputEvent::TouchDown { window: 1, id: 7, x: 1280, y: 1280 }, InputEvent::TouchMove { id: 7, x: 1290, y: 1280 },
                InputEvent::TouchUp { id: 7 }, InputEvent::TouchCancel, InputEvent::DismissPopups, InputEvent::Leave,
                InputEvent::Commit { text: Text::new("がç") },
                InputEvent::Preedit { text: Text::new("にほ"), begin: 6, end: 6 }, InputEvent::Delete { before: 3, after: 0 },
                InputEvent::Move { window: 1, x: 256, y: -256 },
                InputEvent::Pen { window: 1, x: 2560, y: 5120, pressure: 30000, tilt_x: -1550, tilt_y: 2000, eraser: false, contact: 1 },
            ].into_iter().zip(1..).map(|(w, i)| event(i, w)).collect()).unwrap(),
        }),
        Datagram::InputAck(InputAck { sequence: 18 }),
        Datagram::SceneRepeat(SceneRepeat { surface: 1, history: 1, frame: 2, input: 3, data: List::new(vec![0x28, 0xb5, 0x2f, 0xfd]).unwrap() }),
        Datagram::Video(VideoPart { surface: 3, frame: 1, parts: 1, key: true, codec: 2, time_us: 5, data: List::new(vec![0, 0, 0, 1]).unwrap(), ..Default::default() }),
        Datagram::Sound(SoundPart { session: SESSION, sequence: 1, time_us: 10_000, opus: List::new(vec![0xfc, 0xff, 0xfe]).unwrap() }),
    ]
}
