# Beam protocol outline

Status: outline for version 1. The nearby layer (§1–§3) is owned by `luma-nearbyd`; the
Beam message layer (§4–§6) is fleshed out by the media stream into `docs/beam/protocol.md`,
which replaces §4–§6 here. The protocol is not frozen until it has been discussed with the
FCast maintainers (ADR-060 §1).

Beam = the W3C Open Screen Network Protocol (OSP) message model, carried in luma-nearbyd's
QUIC sessions instead of OSP's own transport and authentication, plus a Luma mirroring
extension. OSP message names below are the spec's; their CBOR type keys come from the
spec's CDDL appendix and are fixed in protocol.md.

## 1. Discovery (nearby layer)

**Token.** `token(k, e) = HMAC-SHA256(k, "luma-nearby/1 token" || u64be(e))`, epoch
`e = floor(unix_time / 900)` (15 minutes). Scanners also test `e-1` and `e+1`.
`k` per reach audience:

- *my devices* (`t0`): the device's *mine* token key (32 random bytes), published to the
  account's other devices in its Nearby offer through Connect Sync (§2). A scanner tests
  every member's key; one key per device lets a removed device drop out without rotating
  the rest.
- *contacts* (`t1`, reach `contacts` or `everyone`): the device's *contacts* token key,
  given to each device that pairs with it and saves it (sent in the pairing confirmation).
  A scanner tests the key of every contact and saved device it holds.
- *everyone* (`t2`, reach `everyone`): random bytes per epoch; only the flags are
  meaningful, and a scanner learns who it is from `hello` over a session.

**DNS-SD.** `_luma-nearby._udp`, instance name 12 random hex characters re-drawn every
epoch, SRV port = the QUIC port, TXT:
`v=1`, `t0`…`t3` = tokens (first 16 bytes, base64url; one per audience the reach admits),
`f=<flags, hex>`. No names, no ids.

**BLE.** Legacy advertising (31 bytes), non-connectable, service data for the Luma
128-bit UUID `4c756d61-4e65-6172-6279-000000000001`: `version << 4 | slot` (1 byte; slot
0 = `t0`, 1 = `t1`, 2 = `t2`) ‖ `flags` (1 byte) ‖ `token` (first 8 bytes), one
advertisement per slot the reach admits. The advertising address is a resolvable-or-random
private address rotated with the token every epoch (BlueZ broadcast advertisements: a
non-resolvable private address per registration). Scanners filter on the UUID and treat a
device's slots as one record. BLE gives presence; the connection goes over the LAN (DNS-SD)
in version 1, Wi-Fi Direct later (ADR-059 §4).

**Flags:** bit 0 hand, bit 1 beam-in, bit 2 beam-out, bit 3 room mode, bit 4 room code
required, bit 5 everyone-visible, bits 6–7 device class (0 computer, 1 handheld, 2 tablet, 3 tv).

## 2. Trust and keys (nearby layer)

- Each device has an Ed25519 **transport key** made by luma-nearbyd and kept in the Secret
  Service (ADR-054 §1.1: certified by the device identity key, never the identity key itself).
- **My devices:** luma-nearbyd publishes a Nearby offer through Connect Sync (a `nearby`
  zone, as Glide's offers, ADR-063 §3): transport public key, token key, device class and
  name, sealed to every member and signed by the device identity key. Peers accept a key
  only from a verified offer of a current, non-revoked member.
- **Contacts:** keys saved after a one-time code (or, later, certified by the contact's
  ADR-051 identity).
- **Everyone:** any key, marked unverified; a one-time code or room code binds the session.

## 3. Sessions (nearby layer)

**QUIC** (RFC 9000) with TLS 1.3 and raw public keys (RFC 7250) for both client and server
certificates, Ed25519 only. ALPN `luma-nearby/1`. After the handshake each side checks the
peer key against trust for the device it expects; unexpected keys are allowed only for
*everyone* and pairing, and then marked unverified. QUIC DATAGRAM (RFC 9221) is negotiated.

**Streams.** Every stream starts with a 1-byte stream type, then messages as
`varint length ‖ CBOR`:

| Type | Stream | Content |
| --- | --- | --- |
| `0x01` | control (bidi, first) | `hello` {v, name, kind, services, reach}; `bye` {reason} |
| `0x02` | pairing (bidi) | SPAKE2 over the Ed25519 group (the RFC 9382 construction as the RustCrypto `spake2` crate implements it; identities A = dialler's, B = listener's transport key) `pake-a`, `pake-b`, `confirm-a`, `confirm-b`; the code is 6 digits; the confirmation keys are bound to the TLS exporter so the code authenticates this QUIC connection |
| `0x10` | beam control (bidi, one per cast) | `cast_id` u32, then Beam control messages (§4, §5) |
| `0x11` | beam reliable channel (uni) | `cast_id` u32, `channel` u8, then length-delimited payloads |
| `0x20` | hand (reserved) | Hand offers and transfers |

**Datagrams.** `varint flow ‖ payload`, `flow = cast_id << 4 | channel`.

**Engine socket.** luma-nearbyd hands the engine a `SOCK_SEQPACKET` socket per cast (api.md §6).
Each packet is `channel` (1 byte) ‖ payload:

| Channel | Kind | QUIC mapping |
| --- | --- | --- |
| `0` | reliable, ordered | beam control stream `0x10` (CBOR messages, §4–§5) |
| `1` | unreliable, video | datagrams, ≤ `max_datagram − 1` bytes |
| `2` | unreliable, audio | datagrams |
| `3` | reliable, input | stream `0x11` channel 3 |
| `4` | reliable, bulk | stream `0x11` channel 4 (keyframe fallback, media-mode data) |
| `0x80` | local, from luma-nearbyd | CBOR {`rtt_us`, `bandwidth_bps`, `lost`, `max_datagram`} once per 100 ms; never sent to the peer |

## 4. OSP messages used

From the Open Screen Network Protocol, carried on the beam control stream:

- **Agent info:** `agent-info-request` / `agent-info-response` (display name, model,
  capabilities, locale), `agent-status-request` / `agent-status-response`. OSP's own
  authentication (`auth-*`, SPAKE2 over OSP) is not used: the nearby layer authenticates.
- **Streaming** (Mirror, Extend, Window): `streaming-capabilities-request` /
  `streaming-capabilities-response`, `streaming-session-start-request` /
  `streaming-session-start-response`, `streaming-session-modify-request` /
  `streaming-session-modify-response`, `streaming-session-terminate-request` /
  `streaming-session-terminate-event`, `video-frame`, `audio-frame`,
  `video-request` (keyframe request), `streaming-session-sender-stats-event`,
  `streaming-session-receiver-stats-event`. Frames travel on datagram channels 1 and 2
  (fragmented, §5) instead of OSP's per-frame QUIC streams.
- **Presentation** (Stage): `presentation-start-request` / `-response`,
  `presentation-connection-open-request` / `-response`, `presentation-connection-message`,
  `presentation-termination-request` / `-response` / `-event`.
- **Remote playback** (Media): `remote-playback-availability-request` / `-response`,
  `remote-playback-start-request` / `-response`, `remote-playback-modify-request` /
  `-response`, `remote-playback-state-event`, `remote-playback-termination-request` /
  `-response` / `-event`.

## 5. Luma mirroring extension

Advertised as an agent capability in `agent-info-response`; messages use extension type
keys registered in protocol.md.

- **`luma-cast-start`** {mode (`mirror`|`extend`|`window`), source (monitor connector or
  window id, sender-local), `extend` {width, height, scale, refresh, position}, audio,
  input (allowed kinds)} → **`luma-cast-start-response`** {result, receiver display size}.
  Sent before `streaming-session-start-request`; Extend creates a virtual monitor on the
  sender (Mutter virtual stream) sized to the receiver.
- **`luma-video-fragment`** (datagram, channel 1): {frame id, fragment index/count,
  keyframe flag, capture timestamp µs, codec config generation} ‖ payload. Lost fragments
  are not resent; the receiver sends `video-request` for a keyframe or
  **`luma-loss-report`** {frame ids} for reference-frame invalidation.
- **`luma-audio-packet`** (datagram, channel 2): Opus, 10 ms frames, timestamp.
- **`luma-cursor`** (channel 0 or datagram): shape (on change, cached by serial) and
  position, so the cursor stays sharp and moves at input rate independent of video.
- **`luma-input`** (channel 3): pointer motion (absolute, normalised 0..65535),
  buttons, scroll, keyboard (evdev codes), touch (slots), remote keys (`up`, `down`, `left`,
  `right`, `select`, `back`, `home`, `play-pause`). Sent only while the sender's
  `allow_input` is on; the sender drops it otherwise.
- **`luma-window-follow`** {window id, title, app id, size}: window mode updates when the
  window moves, resizes or changes workspace; **`luma-window-gone`** ends the cast with
  `capture-ended`.
- **`luma-pause`**, **`luma-resume`**, **`luma-end`** {reason, message}: map to the
  api.md end reasons.
- **`luma-congestion`** {target bitrate, max fps}: receiver hints on top of QUIC's own
  congestion control (fed to the encoder from channel `0x80`).
- **`luma-latency-probe`** / **`-echo`** {sent µs}: glass-to-glass estimation for Stats.

Hidden-from-capture content (ADR-053) is removed by the compositor before encoding; the
protocol has no way to request it.

## 6. Media mode

Media mode uses OSP remote playback: the sender sends `remote-playback-start-request`
with the source URL; the receiver's engine plays it and sends `remote-playback-state-event`
(position, duration, playing/paused, volume). Local files are served by the sender over the
bulk channel 4 as a byte-range stream (`luma-media-range-request` {offset, length} /
`luma-media-range-data`), so the receiver needs no HTTP access to the sender.
