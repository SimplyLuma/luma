# Beam protocol, version 1

Status: implemented in `src/luma-beam` (reference implementation). Not frozen until it
has been discussed with the FCast maintainers (ADR-060 §1). This document replaces §4–§6
of `protocol-outline.md`; discovery, trust and sessions (outline §1–§3) belong to
`luma-nearbyd` and are not repeated here.

Beam is the W3C Open Screen Network Protocol (OSP) message model plus a Luma mirroring
extension. It carries screen mirroring (Mirror, Extend, Window, Stage) and media handoff
(Media) between a **sender** and a **receiver**. An implementation needs: a QUIC
connection (or a luma-nearbyd engine socket), a CBOR codec, an H.264 or HEVC encoder or
decoder, and Opus.

## 1. Conventions

- **Message.** A type key encoded as a QUIC variable-length integer (RFC 9000 §16),
  followed by one CBOR data item (RFC 8949), as in OSP. Maps use small unsigned integer
  keys as in OSP's CDDL. Definite lengths only; indefinite-length items are a protocol
  error.
- **Type keys.** Below 14000: OSP's (`messages_appendix.cddl` of the OSP specification).
  14100–14199: the Luma extension (§4). A receiver of an unknown OSP type key closes the
  connection (OSP rule); an unknown key in 14100–14199 is ignored.
- **Unknown map keys are ignored.** New optional fields may be added to any map without a
  version change.
- **Clocks.** Each device timestamps with its own monotonic clock in microseconds
  (`CLOCK_MONOTONIC` on Linux). Timestamps of the other device are converted with the
  clock offset from §6.
- **Media time.** Video `start-time` counts 90 kHz ticks, audio `start-time` 48 kHz
  samples, both from the session's `media-epoch` (§4.2). Capture time of a frame in the
  sender's clock = `media-epoch + start-time / time-scale`.

## 2. Transport

### 2.1 Inside a luma-nearbyd session (production)

The engine gets one `SOCK_SEQPACKET` socket per cast (`api.md` §6, outline §3); each packet
is a 1-byte channel and a payload.

| Channel | Carries |
| --- | --- |
| 0 reliable, ordered | every CBOR message of §3–§5 except those below |
| 1 unreliable | `video-fragment` (§5.2) |
| 2 unreliable | `audio-frame`, `network-feedback`, pointer and touch motion `input-event` |
| 3 reliable | other `input-event`s |
| 4 reliable | keyframes as `video-frame` when the datagram carriage is used (§5.2) |
| 0x80 local | luma-nearbyd path statistics; feeds rate control (§7) |

Each payload on an unreliable channel is exactly one message (type key + body). A
reliable channel is an ordered byte stream of self-delimiting messages: a message larger
than one packet (a 4K keyframe exceeds a Unix socket's packet limit) continues in the
following packets of the same channel, and luma-nearbyd forwards reliable-channel bytes
without adding framing of its own. A stream takes its channel from its first message:
`video-frame` 4, `input-event` 3, all else 0; over the engine socket the sender uses the
datagram carriage.

The 0x80 payload is a CBOR map with text keys and unsigned values: `rtt_us`,
`bandwidth_bps`, `lost` (packets) and `max_datagram` (bytes the QUIC path takes for a
DATAGRAM frame, channel byte included); luma-nearbyd sends it about every 500 ms. The
engine is `/usr/libexec/luma-beam-engine` (`src/luma-beam/src/engine.rs`).

### 2.2 Direct QUIC (tests, bring-up, other implementations)

- QUIC v1, TLS 1.3, ALPN `luma-beam/1`. The receiver listens (default UDP 7450); the
  sender connects. The reference CLI authenticates by pinning the SHA-256 of the
  receiver's certificate; inside luma-nearbyd, RFC 7250 raw keys and trust replace this.
- QUIC DATAGRAM (RFC 9221) should be negotiated. Each side opens one **control
  stream** (unidirectional) and writes its ordered messages to it, OSP-style. Every other
  unidirectional stream carries exactly one message. A side reads every incoming
  unidirectional stream to its end and decodes messages as they complete.
- Transport parameters the reference uses: 4096 concurrent unidirectional streams,
  16 MiB stream window, 64 MiB connection window, 1 s keep-alive, 10 s idle timeout.
- Stream priorities: control highest; audio next; video frames FIFO by sequence number
  (`priority = 2^30 − (seq mod 2^29)`), so older frames finish first.
- Close codes: 0 done, 1 protocol error. Stream reset code 0x10 = stale frame (§5.1).

## 3. OSP messages used

Field numbers and semantics are OSP's.

| Key | Message | Direction | Notes |
| --- | --- | --- | --- |
| 10 / 11 | agent-info-request / -response | either | capabilities below |
| 120 | agent-info-event | either | |
| 122 / 123 | streaming-capabilities-request / -response | S→R / R→S | receiver lists video capabilities in its order of preference: hardware decoders first |
| 124 / 125 | streaming-session-start-request / -response | S→R / R→S | one media stream: one video encoding (id 1), optional Opus (id 2) |
| 126 / 127 | streaming-session-modify-request / -response | R→S / S→R | target resolution, max fps |
| 128 / 129 | streaming-session-terminate-request / -response | either | |
| 130 | streaming-session-terminate-event | either | |
| 131 / 132 | streaming-session-sender-stats-event / -receiver-stats-event | | every `desired-stats-interval` (1 s) |
| 22 | audio-frame | S→R | Opus packet; channel 2 or datagram |
| 23 | video-frame | S→R | one access unit (§5) |
| 115 / 116 | remote-playback-start-request / -response | S→R / R→S | Media mode (§8.5) |
| 19 / 20 | remote-playback-modify-request / -response | S→R / R→S | |
| 21 | remote-playback-state-event | R→S | |
| 117 / 118 / 119 | remote-playback-termination-request / -response / -event | | |

OSP authentication (`auth-*`) is not used: the session layer authenticates.

**Agent capabilities.** OSP values (1 receive-audio, 2 receive-video, 5
receive-remote-playback, 6 control-remote-playback, 7 receive-streaming, 8
send-streaming) plus 14100 `luma-beam-1` (this extension), 14101 extend, 14102 window,
14103 stage, 14104 input back-channel.

## 4. Luma extension messages

CDDL, in the OSP style. All are reliable (channel 0 / control stream) unless noted.

```cddl
; 14110 (either direction)
clock-sync-request = { 0: request-id, 1: microseconds ; t0, requester clock }
; 14111
clock-sync-response = {
  0: request-id
  1: microseconds ; t0, echoed
  2: microseconds ; t1, responder clock at receipt
  3: microseconds ; t2, responder clock at send
}

; 14112 (sender to receiver), before streaming-session-start-request
beam-start-request = {
  0: request-id
  1: uint          ; streaming-session-id
  2: beam-mode
  3: microseconds  ; media-epoch, sender clock
  ? 4: display     ; stream size; for extend/stage a proposal
  ? 5: text        ; window title (window mode)
  6: input-classes ; classes the sender offers to accept
}
beam-mode = &( mirror: 0, extend: 1, window: 2, stage: 3 )
display = { 0: uint ; width
            1: uint ; height
            2: uint ; refresh, millihertz
            ? 3: uint ; scale, percent (default 100)
}
input-classes = uint ; bits: 1 pointer, 2 keyboard, 4 touch, 8 remote keys, 16 text

; 14113 (receiver to sender), after the person approved (ADR-060 §4)
beam-start-response = {
  0: request-id
  1: &result
  ? 2: display     ; extend/stage: the receiver's native display
  3: input-classes ; classes the receiver wants to send
}

; 14114 (receiver to sender)
keyframe-request = { 0: uint ; session, 1: uint ; encoding-id, ? 2: uint ; last decoded sequence }

; 14115 (receiver to sender), every 250 ms; may be a datagram
network-feedback = {
  0: uint  ; session
  1: uint  ; encoding-id
  2: uint  ; highest sequence number seen
  3: uint  ; frames received in the interval
  4: uint  ; frames declared lost in the interval
  5: uint  ; bytes received in the interval
  6: microseconds ; interval
  7: int   ; queuing delay estimate, µs (§7)
  ? 8: microseconds ; median capture-to-decoded latency
}

; 14116 (receiver to sender)
bitrate-limit-request = { 0: uint ; session, 1: uint ; encoding-id, 2: uint ; max bit/s }

; 14117 (sender to receiver): what the receiver may send now
input-grant-event = { 0: uint ; session, 1: input-classes }

; 14118 (receiver to sender), channel 3; pointer motion and touch motion may be datagrams
input-event = {
  0: uint ; session
  1: microseconds ; receiver clock
  2: input-kind
  ? 3: any, ? 4: any, ? 5: any, ? 6: any ; per kind, below
}
input-kind = &(
  pointer-motion: 1  ; 3: x, 4: y — absolute, 0..65535 across the video frame
  pointer-button: 2  ; 3: evdev button code (BTN_LEFT = 0x110), 4: pressed (bool)
  scroll: 3          ; 3: dx, 4: dy (float), 5: discrete (bool; detents when true)
  key: 4             ; 3: evdev key code (KEY_A = 30), 4: pressed
  touch: 5           ; 3: slot, 4: phase (0 down, 1 motion, 2 up, 3 cancel), 5: x, 6: y
  remote-key: 6      ; 3: remote key, 4: pressed
  text: 7            ; 3: text (committed input-method text)
)

; 14119 (either)
pause-event = { 0: uint ; session, 1: bool ; paused }
; 14120 (either)
end-event = { 0: uint ; session, 1: end-reason, ? 2: text }
end-reason = &( sender-stopped: 1, receiver-stopped: 2, receiver-declined: 3,
                window-closed: 4, capture-revoked: 5, network: 6, unsupported: 7, error: 255 )
; 14121 (sender to receiver): window mode
window-event = { 0: uint ; session, 1: uint ; width, 2: uint ; height, ? 3: text ; title }
; 14122 (sender to receiver): stage mode
stage-state-event = { 0: uint ; session, 1: uint ; slide, ? 2: uint ; slide count }
; 14123 video-fragment: binary, §5.2
```

**Remote keys:** 1 up, 2 down, 3 left, 4 right, 5 select, 6 back, 7 home, 8 menu,
9 play-pause, 10 stop, 11 next, 12 previous, 13 fast-forward, 14 rewind, 15 volume up,
16 volume down, 17 mute.

## 5. Video

### 5.1 Codecs and access units

- Codec names are RFC 6381 strings: H.264 `avc1.42E02A` (Constrained Baseline, level
  4.2) and HEVC `hvc1.1.6.L153.B0` (Main, level 5.1). Any `avc1`/`avc3` or `hvc1`/`hev1`
  prefix identifies the codec; profile and level beyond that are advisory in version 1.
- Every sender supports H.264. Receivers list HEVC first when they decode it in hardware
  (Raspberry Pi 5: HEVC only), and the sender picks the first listed codec it can encode.
- A payload is one **Annex B access unit** (start codes, `stream-format=byte-stream,
  alignment=au`). Every keyframe (IDR/IRAP) carries its parameter sets (SPS/PPS, plus VPS
  for HEVC). No B-frames: decode order is presentation order.
- `video-frame` fields: `encoding-id` 1, `sequence-number` from 0, `depends-on` empty for a
  keyframe and `[sequence-number − 1]` otherwise, `start-time` in 90 kHz from the media
  epoch, `duration` one frame.

### 5.2 Carriage

Two carriages; the sender chooses, the receiver accepts both at once.

**Streams (OSP).** Each `video-frame` on its own reliable unidirectional stream (direct
QUIC) or channel 4 (engine socket). The sender keeps at most `max-inflight` (6) frames
unfinished; a frame that is not written within its deadline (250 ms) is reset with code
0x10. On a reset, or when the in-flight limit is reached, the sender drops frames until the
encoder's next keyframe, which it forces.

**Datagrams.** Delta frames are split into `video-fragment` datagrams (channel 1); keyframes
still go reliably as `video-frame`, so a lost fragment never costs a keyframe storm. Wire
format after the type key (14123), all big-endian:

| Bytes | Field |
| --- | --- |
| 8 | sequence number |
| 8 | start time (90 kHz) |
| 2 | fragment index |
| 2 | fragment count (≥ 1) |
| 1 | flags (bit 0 keyframe) |
| 1 | encoding id |
| rest | payload slice |

A fragment is at most `max_datagram` bytes including the type key; fragments of a frame
concatenated in index order are the access unit. Lost fragments are not resent.

### 5.3 Receiver ordering and loss

- Frames are decoded in sequence order. A frame that arrives after a later frame was
  decoded is late and dropped.
- A missing sequence number is declared lost after three frame times (at least 40 ms)
  while later frames wait; the receiver then skips to the next waiting frame, sends
  `keyframe-request` (at most every 150 ms) and decodes nothing until a keyframe.
- The first frame decoded in a session is a keyframe.

### 5.4 Rendering

Receivers render each picture as soon as it is decoded (no jitter buffer, no clock
sync to the sender's media time): fullscreen in the receiver's compositor, or straight to
KMS on a bare console. Decoders use slice threading only (frame threading adds a frame
of delay per thread).

## 6. Clock sync

The receiver sends `clock-sync-request` every 100 ms for the first 2 s, then once a second;
either side answers any request at once. For each exchange (t0 request send, t1 remote
receipt, t2 remote send, t3 local receipt):

```
rtt    = (t3 − t0) − (t2 − t1)
offset = ((t1 − t0) + (t2 − t3)) / 2      ; remote clock minus local clock
```

The receiver keeps the last 16 samples and uses the offset of the one with the lowest
RTT (error at most RTT/2). Sender capture time in receiver clock = `capture − offset`.

## 7. Rate control

Congestion signals, evaluated every 250 ms by the sender:

- **Queuing delay.** The receiver computes the mean one-way delay (capture to arrival,
  offset-corrected) per 250 ms interval and reports it minus the lowest interval mean of
  the last 10 s (`network-feedback` key 7). Interval means, not per-frame minima, so
  encoder jitter does not read as queuing. The sender also takes the smoothed RTT above the
  path's minimum RTT.
- **Loss.** Frames the receiver declared lost; frames the sender dropped or reset.

The target bitrate is cut to 70 % when queuing delay exceeds 25 ms or any frame was lost
or dropped (at most one cut per 500 ms), and raised by 10 % after each quiet second,
within [start/8 (≥ 0.5 Mbit/s), 2 × start] and under any `bitrate-limit-request`. Opus
drops from 64 to 32 kbit/s while video is below 1.5 Mbit/s. The receiver may also lower
resolution or frame rate with `streaming-session-modify-request`.

## 8. Session flow and modes

```
sender                                   receiver
  streaming-capabilities-request  ──────▶
                                 ◀──────  streaming-capabilities-response
  beam-start-request (mode, epoch) ─────▶   approval card (ADR-060 §4) unless trusted
                                 ◀──────  beam-start-response (result, display, input)
  input-grant-event (if any)      ──────▶
  streaming-session-start-request ──────▶
                                 ◀──────  streaming-session-start-response
  video-frame / video-fragment / audio-frame ──▶   clock-sync, network-feedback,
                                 ◀──────  keyframe-request, input-event, stats
  end-event + streaming-session-terminate-event ──▶   (either side may end)
```

A receiver that declines answers `beam-start-response` with result 102 and sends
`end-event` reason 3.

### 8.1 Mirror

The sender captures a monitor through the compositor's screen cast (xdg-desktop-portal
ScreenCast on Luma).

### 8.2 Extend

The receiver puts its native resolution in `native-resolutions` of its capabilities and in
`beam-start-response` key 2. The sender creates a virtual monitor of that size and refresh
(on Luma, a portal ScreenCast virtual source: Mutter makes a monitor of the negotiated
stream size) and streams it.

### 8.3 Window

One window, followed across workspaces by the compositor. The sender composes the picture
it sends: the window on the sender's wallpaper, fitted with an even margin, with the
window's corners and elevation shadow, the same presentation as every other route (on
Luma, the luma-cast window geometry, tokens and shader). `window-event` reports size and
title changes; the receiver shows the picture as it shows a mirror. Receiver input
coordinates are on the sent picture; the sender maps them onto the window. When the
window closes, the sender ends with reason 4.

### 8.4 Stage

An Extend session whose virtual monitor shows the presentation; notes and controls stay
on the sender. Presenter remotes on the receiver arrive as `remote-key` input (next,
previous, play-pause = blank). `stage-state-event` lets the receiver show "3 / 20".

### 8.5 Media

The receiver plays the source itself and the sender is a remote control, through OSP
remote playback: `remote-playback-start-request` (sources, headers, controls),
`remote-playback-modify-request` (paused, muted, volume, seek, playback-rate),
`remote-playback-state-event` (position, duration, paused, ended, volume, muted), at least
once a second while playing and on every change. A local file is offered through an
HTTP(S) URL the sender serves to this receiver only; a byte-range channel over channel 4
(outline §6) is reserved for version 2.

Media mode needs no `beam-start-request` or streaming session: the connection carries
remote playback only. Receivers open `http`, `https`, `rtsp` and `rtsps` URLs and refuse
every other scheme and any loopback or unspecified host, so a sender can never make a
receiver read its own files or local services. A refused start is answered with a
`remote-playback-start-response` without a state, followed by
`remote-playback-termination-event` reason 10. Termination reasons: 1 sender ended,
2 receiver ended, 3 media ended, 10 refused, 255 playback error. `loading` in the state is
the HTML media ready state (0 nothing yet, 4 playable).

## 9. Input back-channel

The sender decides which input classes it accepts (`beam-start-request` key 6); the
receiver asks for the classes it has (`beam-start-response` key 3); the sender grants the
intersection with `input-grant-event` and may change it at any time. Events of a class not
granted are dropped by the sender. Coordinates are absolute over the video frame; the
sender maps them to the captured monitor or window. Keyboard and button events are
reliable and ordered; motion may use datagrams (latest wins). On Luma the sender injects
through the RemoteDesktop portal, so the compositor applies its own policy.

**Grant.** On Luma the grant is the intersection of four things: the classes the sender
offers, the classes the receiver wants, the devices the person allowed in the portal
dialog, and the sender's live permission (the Beam panel's input switch). The screen cast
runs inside the RemoteDesktop session when any input is offered, so one dialog covers
picture and input. When the grant shrinks, or the session ends, the sender releases every
key, button and touch point the receiver left down.

**Sender mapping.** `pointer-motion` and `touch` map from 0..65535 to the stream's logical
size. `key` and `pointer-button` are evdev codes, injected as they are. `remote-key` maps
to evdev keys (arrows, Enter, Escape, media keys); in Stage, next and previous become Page
Down and Page Up and play-pause becomes B (blank), which presentation apps share. `text`
is injected as keysyms, one press and release per character (at most 256 per event).

**Receiver capture.** A receiver in a window takes pointer, wheel, touch and keys from
the window over the picture (on Luma: the video sink's navigation events, already in
picture coordinates). A click carries a reliable `pointer-motion` to the click position
just before the button, so it never lands where an older motion datagram left the
pointer. Keys go out as `key` when keyboard input is granted, else as `remote-key` for the
keys a remote has (arrows, Enter = select, Escape and Backspace = back, space and media
keys = play-pause, Page Down/Up = next/previous). A receiver on a bare console (no window)
captures nothing.

## 10. Audio

Opus, 48 kHz stereo, 10 ms packets, restricted low-delay mode, in-band FEC. Each packet is
an OSP `audio-frame` (encoding id 2, start-time in samples from the media epoch), sent as a
datagram when it fits, else on its own stream. Receivers play packets as they arrive with
packet-loss concealment.

## 11. Privacy

Senders capture only through the compositor's screen cast, which removes windows hidden
from capture (ADR-053) from monitor and virtual-monitor streams before encoding. A window
cast of a hidden window shows it only because the person chose that window (ADR-053 §2).
The protocol has no message that asks for hidden content. A hidden window moved onto an
Extend display is invisible on both ends; the Shell keeps hidden windows off Beam virtual
monitors.

## 12. Measurement

Receivers report, per session: frames received, decoded, lost and late; latency
percentiles from capture to decoded (offset-corrected); capture to arrival; arrival to
decoded. Glass-to-glass is estimated as measured latency plus the display stages that
cannot be measured without a camera: one refresh for the receiver's scanout (1.5 through a
compositor) and, for screen capture, one refresh on the sender.

**Frame marks** (test sources only). The sender paints two rows of 64 blocks, 16×16 pixels,
luma 16 (0) or 235 (1), most significant bit first, into the top-left of each test
frame: row 0 the 64-bit capture time (sender clock, µs); row 1 a 32-bit frame number, the
16-bit magic `0xBEA0` and a 16-bit check. The check is computed from capture time `c` and
frame `f`:

```
x = c XOR (f << 17) XOR 0x9E3779B97F4A7C15
x = x XOR (x >> 29);  x = x * 0xBF58476D1CE4E5B9 (mod 2^64);  x = x XOR (x >> 32)
check = (x & 0xFFFF) XOR ((x >> 16) & 0xFFFF)
```

A receiver reads each block's centre 4×4 average against 125. Valid marks prove the
decoded picture is the frame sent; gaps in frame numbers count frames lost anywhere
between source and decoder.

## 13. Test vectors

- `agent-info-request {0: 1}` = `0A A1 00 01`.
- Varint 15293 = `7B BD`; type key 14110 = `77 1E`.
- `video-fragment` for sequence 7, start time 900, fragment 0 of 5, delta, encoding 1:
  `77 2B` `00 00 00 00 00 00 00 07` `00 00 00 00 00 00 03 84` `00 00` `00 05` `00` `01`
  then payload.

The reference implementation's tests (`src/luma-beam`) round-trip every message above,
decode streams split at every byte boundary, and run Mirror end to end over loopback QUIC
with both carriages, frame marks and the input back-channel.
