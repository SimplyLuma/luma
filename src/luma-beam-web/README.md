# luma-beam-web

Beam's browser receiver (ADR-060 §1, §3): any device with a modern browser receives
Beam over WebRTC after entering the room code the Luma sender shows, or scanning its
QR code. The same receiver code runs in Luma's receiver apps (`src/luma-beam-receivers`).

```
Luma sender                                         Browser (phone, laptop, TV)
┌───────────────────────────────────────────┐      ┌────────────────────────────┐
│ Beam pipeline (luma-beam) ─RTP H.264/Opus─┐│      │ http://SENDER:47800/#CODE  │
│ or PipeWire screencast ─ encode ──────────┤│      │                            │
│                          tee ─ webrtcbin ─┼┼─SRTP/SCTP (DTLS) ─ RTCPeerConnection│
│ luma-beam-web: HTTP page + /beam/ws ──────┼┼─ WebSocket: SPAKE2, signed SDP/ICE  │
└───────────────────────────────────────────┘      └────────────────────────────┘
```

## Running

```
luma-beam-web serve --source probe --approve auto --allow-input --qr
```

Status is printed as JSON lines (`room` with `url`, `join` and `code`; `code-changed`;
`receiver-waiting`; `receiver-joined`; `receiver-left`; `input`; `error`). Commands
are read from stdin: `approve ID`, `decline ID`, `rotate`, `allow-input on|off`,
`quit`. The Beam service runs it as a child process for the length of a browser
session; the Shell shows the code, the QR code (`join` URL) and the approval card from
these events.

Sources (`--source`):

| Source | Use |
|---|---|
| `rtp:VPORT[:APORT]` | H.264 RTP (and Opus RTP) on 127.0.0.1 from the Beam pipeline; repayloaded, never re-encoded |
| `pipewire:FD:NODE` | a screencast node from the portal (or `luma-cast`'s Mutter ScreenCast session); encoded here |
| `probe` | test picture whose top third carries the sender's wall clock as 32 bars; the page's `?stats=1` mode decodes it to measure capture-to-display latency |
| `test` | `videotestsrc` and `audiotestsrc` |

Encoders, in order: `vah264lpenc`, `vah264enc`, `x264enc`, `openh264enc` (all H.264
constrained baseline, which every browser decodes, Safari and Fire TV's WebView
included), then `vp8enc`. The same source runs on x86_64 and aarch64; on the Pi 5,
which has no H.264 encoder, Beam to a browser uses `openh264enc` or VP8.

Content hidden from capture (ADR-053) is removed by the capture stage before any
frame reaches this gateway; the gateway adds no capture path of its own.

## Signalling

Everything happens on the sender's own origin on the LAN. There is no cloud service
on the path and no STUN or TURN server: ICE uses host candidates (Chrome's mDNS
`.local` candidates resolve as peer-reflexive when its checks arrive).

WebSocket `/beam/ws`, JSON text messages:

| Direction | Message | Meaning |
|---|---|---|
| S→B | `welcome {v, room, name, digits}` | protocol version, room id, sender name |
| B→S | `hello {v, pA, name}` | SPAKE2 share; receiver's display name |
| S→B | `spake {pB, cB}` | SPAKE2 share and the sender's key confirmation |
| B→S | `confirm {cA}` | receiver's key confirmation; a wrong code ends here |
| S→B | `waiting` | code proven, the approval card is showing |
| S→B | `allow {input, seq, mac}` | approved; whether the input back-channel is on |
| S→B | `offer {sdp, seq, mac}` | sendonly H.264/VP8 + Opus, data channel `input` |
| B→S | `answer {sdp, seq, mac}` | |
| both | `ice {mline, candidate, seq, mac}` | trickle ICE |
| both | `bye {reason}` | end |

SPAKE2 is RFC 9382 with the P256-SHA256-HKDF-HMAC suite (the suite of its test
vectors), A = `luma-beam-web/1 receiver`, B = `luma-beam-web/1 sender <room>`,
w = HKDF-SHA256(code digits, salt `luma-beam-web/1`, info `room code`, 40 bytes) mod n.
Every message after `confirm` carries `seq` (1, 2, … per direction) and
`mac` = HMAC-SHA256(Ks, `dir\nt\nseq\npayload`) with
Ks = HKDF-SHA256(Ke, info `luma-beam-web/1 signalling`), dir `s2b` or `b2s`, and
payload the SDP, `mline\ncandidate`, or the JSON `input` flag.

## Security

- **Code strength.** The room code (6 digits by default, 4 to 10 allowed; room mode's
  4-digit code from ADR-059 §2 also works) is a SPAKE2 password, so an attacker on
  the LAN gets one online guess per exchange and nothing to test offline. Every
  exchange counts as an attempt until a confirmation succeeds; after 3 the sender
  rotates the code (`code-changed`). Because the code is single-use and only online
  guesses are possible, w is derived with HKDF rather than a memory-hard function.
- **No MITM on the media.** The DTLS fingerprints are in the SDP, and the SDP is
  MAC'd under the SPAKE2 key, so an active attacker on the LAN cannot insert itself
  into the DTLS-SRTP session without the code.
- **Approval.** A receiver that proves the code still waits for the approval card
  (ADR-060 §4) unless the sender admits it automatically (room mode, the person's own
  devices).
- **The page itself** comes over plain HTTP from the sender. An attacker who can
  rewrite LAN traffic can serve a different page, as with any HTTP origin; that page
  still cannot get the code-protected stream without the code, but it could phish
  the code typed into it. The HTTPS options below close this.
- The page loads no third-party code; CSP is `default-src 'self'`. The
  WebSocket accepts the page's own origin and native receiver apps (no `Origin`).
- Implementation: the big-integer elliptic-curve code (Python and JavaScript) is
  not constant-time. Scalars are ephemeral and used for one exchange, and the timing
  of one scalar multiplication is not observable to a LAN peer at useful precision.

## Secure contexts

`http://192.168.x.y:47800/` is not a secure context. What that costs:

| Feature | Over HTTP | Effect |
|---|---|---|
| `RTCPeerConnection`, data channels | yes | — |
| `crypto.getRandomValues` | yes | — |
| `crypto.subtle` | no | SHA-256, HMAC, HKDF and SPAKE2 are plain JavaScript (`beam-crypto.mjs`) |
| Fullscreen API | yes | — |
| Screen Wake Lock | no | a phone may dim and sleep while receiving; the page asks when it is available |
| Service worker / installable app | no | no offline page or home-screen app |
| Clipboard, Keyboard Lock | no | not used |

Ways to a secure context, none needed for v1:

1. **Per-device public certificate.** The Hub issues each Luma device a certificate
   for a name like `<device-id>.beam.simplyluma.net` that resolves to its LAN
   address (the Plex `plex.direct` pattern). Needs DNS and ACME infrastructure on the
   Hub and Nick's decision (NICK.md).
2. **Static page on simplyluma.com.** An HTTPS page cannot open `ws://` to the LAN
   (mixed content) and is subject to Private Network Access, so it would have to
   signal through the cloud; that is only allowed for the person's own devices
   (ADR-059 §3). A static page there is useful as a launcher for my-devices; the LAN
   page stays the default. Needs Nick's yes (NICK.md).
3. **Self-signed HTTPS.** Every browser shows a full-page warning; rejected.

## Cloud fallback (design only, my devices only)

ADR-059 allows a relay only for *my devices* off-network. A browser signed in to the
person's Luma account (simplyluma.com, secure context) can receive from their own
Luma device when they are not on the same LAN:

1. The browser and the sender each hold a Hub session for the same account. The
   browser opens `wss://hub/beam/rooms/<device-id>` and the sender, already connected
   to the Hub's peer-lane, gets a join request naming the browser session.
2. The two run the same message sequence as on the LAN through the Hub, which only
   forwards. SPAKE2 is replaced by key confirmation with the account's ADR-054 keys,
   so no code is typed; the SDP is still MAC'd end to end.
3. Media goes direct when ICE finds a path (STUN from the Hub); otherwise through the
   ADR-054 peer-lane relay as TURN, end-to-end encrypted by DTLS-SRTP. The Hub never
   sees media keys.
4. Nothing of this is deployed; it needs the Hub routes and Nick's yes.

## HLS for receivers without WebRTC

`--hls` adds an H.264 (1 s GOP) + AAC HLS output with 1-second segments, served at
`/beam/hls/<token>/index.m3u8`, and a remote-key endpoint `POST /beam/remote/<token>`
(`{"key": "select"}`), both behind a 192-bit token printed in the `room` event (`hls`,
`remote`). The Roku channel uses it (src/luma-beam-receivers). It plays 3 to 5 seconds
behind and is not encrypted on the LAN; the token is the only credential.

## Input back-channel

When the sender allows it, the receiver sends events on the `input` data channel
(ordered, reliable): `pointer {e: move|down|up, x, y, b}`, `wheel {dx, dy}`,
`key {code, down}` (UI Events `KeyboardEvent.code`), `touch {e, id, x, y}`, and
`remote {key}` for TV remotes. x and y are 0..1 over the picture, letterboxing
removed. The gateway validates and clamps them (`inputs.py`) and prints them as
`input` events for the Beam session to inject. `ping {t0}` is answered with
`pong {t0, t1}` whether or not input is allowed, for clock offset and latency.

## Tests

- `python3 -m unittest discover -s tests` — SPAKE2 against RFC 9382 Appendix B, the
  browser crypto under Node against the same vectors, the signalling state machine
  (wrong code, rotation, decline, tampering, replay), input validation.
- `tests/e2e/run.sh` in the `tests/e2e/Containerfile` image — the sender and
  headless Chromium (Playwright) in one container: joins with the code, measures
  capture-to-display latency from the probe source, checks a click and a key arrive
  as input events and that a wrong code is refused.

Measured capture-to-display latency (probe source, 1280x720 at 30 fps, headless
Chromium receiver, clock offset from the data-channel ping), 29 November 2026:

| Sender | Path | Encoder | Median | p95 |
|---|---|---|---|---|
| luma-build container | loopback | vp8enc | 21–28 ms | 31–59 ms |
| luma-build container | loopback | openh264enc | 23 ms | 36 ms |
| Dell XPS (x86_64), Wi-Fi | LAN to luma-build | openh264enc | 30 ms | 40 ms |
| Raspberry Pi 5 (aarch64) | LAN to luma-build | openh264enc | 43 ms | 73 ms |
