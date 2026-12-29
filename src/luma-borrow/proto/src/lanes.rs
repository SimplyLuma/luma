// SPDX-License-Identifier: Apache-2.0
//! Everything that is not the control lane: stream headers and datagrams.

use crate::{wire_enum, wire_struct, Error, List, Reader, Wire};

/// First byte of a stream, then the header struct of that kind.
pub const STREAM_CONTROL: u8 = b'c';
pub const STREAM_SCENE: u8 = b's';
pub const STREAM_PIXELS: u8 = b'p';
pub const STREAM_PICTURE: u8 = b'd';

/// Largest frame of a lane, as announced in its header.
pub const MAX_SCENE: u32 = 16 * 1024 * 1024;
pub const MAX_PIXELS: u32 = 64 * 1024 * 1024;
/// Bytes of the PNG of a window in the hand, and its largest side.
pub const MAX_PICTURE: u32 = 32 * 1024 * 1024;
pub const MAX_PICTURE_SIDE: u32 = 4096;
/// Streams of one kind open at once; more is a protocol error.
pub const MAX_STREAMS: usize = 64;

wire_struct! {
    /// 's': one stream for each surface and history. Then frames: SceneFrame, `length` bytes.
    SceneStream { surface: u32, history: u32 }
    /// `length` bytes of the scene format (docs/borrow/scene.md) follow.
    SceneFrame { frame: u32, input: u32, length: u32 }
    /// 'p': one stream for each frame; the sender resets an older one that is not done.
    /// `base` 0: the frame stands alone.
    PixelStream { surface: u32, frame: u32, base: u32, input: u32, width: u32, height: u32, codec: PixelCodec,
                  length: u32 }

    /// 'd': the PNG of DragWindow's window, `length` bytes.
    PictureStream { request: u32, length: u32 }

    Motion { window: u32, x: i32, y: i32 }
    Event { sequence: u32, time_ms: u32, what: InputEvent }
    /// Every datagram repeats the events the host has not acknowledged, oldest first, and the
    /// newest pointer position. Position and events carry one order: `after` is the sequence of
    /// the last event before the position.
    /// `number` goes up with every datagram: a position from an older one is stale.
    InputPacket { after: u32, motion: List<Motion, 1>, events: List<Event, 32>, number: u32 }
    InputAck { sequence: u32 }
    /// A scene frame that fits, sent a second time 8 ms after its stream bytes.
    SceneRepeat { surface: u32, history: u32, frame: u32, input: u32, data: List<u8, 1100> }
    VideoPart { surface: u32, frame: u32, part: u16, parts: u16, key: bool, codec: u8, time_us: u64, data: List<u8, 1100> }
    SoundPart { session: [u8; 16], sequence: u32, time_us: u64, opus: List<u8, 1100> }
}

wire_enum! {
    PixelCodec { /// zstd over the block format of docs/borrow/pixels.md
        Blocks = 0 }
}

/// Positions are 1/256 logical pixels in the window geometry, as wl_fixed.
#[derive(Debug, Clone, PartialEq, Eq, Default)]
pub enum InputEvent {
    #[default]
    Leave,
    Button { button: u32, down: bool },
    Axis { source: u8, dx: i32, dy: i32, v120_x: i32, v120_y: i32, stop: bool },
    Focus { window: u32 },
    Key { key: u32, down: bool },
    Modifiers { depressed: u32, latched: u32, locked: u32, group: u32 },
    TouchDown { window: u32, id: i32, x: i32, y: i32 },
    TouchMove { id: i32, x: i32, y: i32 },
    TouchUp { id: i32 },
    TouchCancel,
    DismissPopups,
    /// Text from the viewer's input method; feature TEXT_INPUT.
    Commit { text: crate::Text<1000> },
    /// Text being composed; empty ends it. Cursor in bytes, -1 hides it. TEXT_INPUT.
    Preedit { text: crate::Text<1000>, begin: i32, end: i32 },
    /// Bytes around the cursor, without the selection. TEXT_INPUT.
    Delete { before: u32, after: u32 },
    /// Where the pointer is, in order with what follows. Sent before Button and Axis when it moved since the
    /// last event: the datagram with that position may be lost.
    Move { window: u32, x: i32, y: i32 },
    /// The whole state of the pen; window 0: it left. Tilt in 1/100 degree, contact: 1 tip, 2, 4, 8 buttons.
    Pen { window: u32, x: i32, y: i32, pressure: u16, tilt_x: i16, tilt_y: i16, eraser: bool, contact: u8 },
}

macro_rules! input_events { ($($id:literal => $v:ident { $($f:ident),* }),* $(,)?) => {
    impl Wire for InputEvent {
        fn put(&self, out: &mut Vec<u8>) { match self { $(InputEvent::$v { $($f),* } => { out.push($id); $($f.put(out);)* })* } }
        fn get(r: &mut Reader) -> Result<Self, Error> {
            Ok(match u8::get(r)? {
                $($id => InputEvent::$v { $($f: Wire::get(r)?),* },)*
                _ => return Err(Error::Invalid("input event")),
            })
        }
    }
} }
input_events! {
    1 => Leave {}, 2 => Button { button, down }, 3 => Axis { source, dx, dy, v120_x, v120_y, stop },
    4 => Focus { window }, 5 => Key { key, down }, 6 => Modifiers { depressed, latched, locked, group },
    7 => TouchDown { window, id, x, y }, 8 => TouchMove { id, x, y }, 9 => TouchUp { id }, 10 => TouchCancel {},
    11 => DismissPopups {}, 12 => Commit { text },
    13 => Preedit { text, begin, end }, 14 => Delete { before, after },
    15 => Move { window, x, y },
    16 => Pen { window, x, y, pressure, tilt_x, tilt_y, eraser, contact },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Datagram {
    Input(InputPacket),
    InputAck(InputAck),
    SceneRepeat(SceneRepeat),
    Video(VideoPart),
    Sound(SoundPart),
}

/// What always fits a QUIC datagram on a path of 1280 bytes.
pub const MAX_DATAGRAM: usize = 1200;

impl Datagram {
    pub fn encode(&self) -> Vec<u8> {
        let mut out = Vec::with_capacity(MAX_DATAGRAM);
        match self {
            Datagram::Input(m) => (out.push(b'i'), m.put(&mut out)),
            Datagram::InputAck(m) => (out.push(b'k'), m.put(&mut out)),
            Datagram::SceneRepeat(m) => (out.push(b'r'), m.put(&mut out)),
            Datagram::Video(m) => (out.push(b'v'), m.put(&mut out)),
            Datagram::Sound(m) => (out.push(b'a'), m.put(&mut out)),
        };
        out
    }
    /// A bad datagram is dropped; it is not a protocol error, because it may be from the future.
    pub fn parse(bytes: &[u8]) -> Result<Self, Error> {
        if bytes.len() > MAX_DATAGRAM {
            return Err(Error::TooLong { limit: MAX_DATAGRAM, got: bytes.len() });
        }
        let mut r = Reader(bytes);
        Ok(match u8::get(&mut r)? {
            b'i' => Datagram::Input(Wire::get(&mut r)?),
            b'k' => Datagram::InputAck(Wire::get(&mut r)?),
            b'r' => Datagram::SceneRepeat(Wire::get(&mut r)?),
            b'v' => Datagram::Video(Wire::get(&mut r)?),
            b'a' => Datagram::Sound(Wire::get(&mut r)?),
            t => return Err(Error::Unknown(t as u16)),
        })
    }
}

/// Host side of the input lane: events once each and in order, however datagrams arrive.
#[derive(Default)]
pub struct InputOrder {
    last: u32,
}
impl InputOrder {
    /// The new events, and the pointer position when nothing newer was seen. A gap means the
    /// repeats were cut: nothing after it is given out until the missing ones arrive.
    pub fn accept<'a>(&mut self, p: &'a InputPacket) -> (Vec<&'a Event>, Option<&'a Motion>) {
        let mut new = Vec::new();
        for e in p.events.as_slice() {
            if e.sequence == self.last.wrapping_add(1) {
                self.last = e.sequence;
                new.push(e);
            }
        }
        let motion = p.motion.as_slice().first().filter(|_| p.after == self.last);
        (new, motion)
    }
    pub fn acknowledged(&self) -> InputAck {
        InputAck { sequence: self.last }
    }
}
