# Luma Cast backends: the internal interface

Status: version 1, stable. Owner: `luma-cast` core (`src/luma-cast/`).
Decision: [ADR-034](../decisions/034-luma-cast.md). Client API:
[org.projectluma.Cast1](../developer/platform/cast.md).

A **backend** speaks one family of receiver protocols and nothing else. The
core (`luma-cast`) owns the device list, sessions, capture, composition,
encoding, audio, display changes, privacy rules and the UI API. Backends run
as separate processes behind the D-Bus interface below, so a crash in a
protocol stack (TLS, RTSP, Wi-Fi Direct, a vendor quirk) never takes down the
list, the desktop or the display restore, and each backend keeps its upstream
license.

| Backend | Process | Protocols | Owner |
| --- | --- | --- | --- |
| Google Cast | `luma-cast-googlecast` | `googlecast` | Google Cast workstream |
| Miracast | `luma-cast-miracast` | `miracast` (Wi-Fi Direct), `ms-mice` | Miracast workstream |
| DLNA | `luma-cast-dlna` | `dlna` | Miracast workstream |
| AirPlay | `luma-cast-airplay` | `airplay` | AirPlay workstream |
| Loopback (tests) | `luma-cast-loopback` | `loopback` | core |

The machine-readable introspection is
`src/luma-cast/data/dbus/org.projectluma.Cast1.Backend.xml`, installed to
`/usr/share/dbus-1/interfaces/`. A Python reference implementation of the
backend side, used by the core's own tests, is
`src/luma-cast/backends/loopback/`.

Compatibility rules: every dictionary may gain keys; both sides ignore keys
they do not know. Enumerated strings may gain values; an unknown value is
treated as the documented fallback. A breaking change is a new interface name
(`org.projectluma.Cast1.Backend2`), and the core keeps speaking version 1
until every backend has moved.

## 1. Registration and lifecycle

Each backend installs:

1. A descriptor `/usr/share/luma-cast/backends/<name>.backend` (GKeyFile):

   ```ini
   [Backend]
   Name=googlecast
   BusName=org.projectluma.Cast1.Backend.GoogleCast
   Protocols=googlecast
   # Optional: MS-MICE and Miracast in one process
   # Protocols=miracast;ms-mice
   ```

   The core reads every descriptor at start (`LUMA_CAST_BACKEND_DIRS`, a
   colon-separated list, overrides the directory for tests).

2. A D-Bus activation file
   `/usr/share/dbus-1/services/org.projectluma.Cast1.Backend.GoogleCast.service`
   with `SystemdService=luma-cast-backend-googlecast.service`, and that user
   unit (`Type=dbus`, `BusName=` the same name, `Slice=` the core's slice,
   `Restart=no`: the core decides about restarts).

Rules:

- The backend object is `/org/projectluma/Cast1/Backend` on the bus name
  above, implementing `org.projectluma.Cast1.Backend`.
- The core activates a backend on the first `StartDiscovery`, `Connect` or
  media call and watches its bus name. If the name vanishes while a session is
  live, the session goes to `reconnecting`; the core re-activates the backend
  once and calls `Connect` again. A second loss ends the session with
  `backend-failed`. Crash restarts back off 1 s, 5 s, 30 s.
- A backend with no discovery client and no session for 30 seconds should
  exit. The core never assumes a backend is running.
- Only the core calls a backend. A backend may reject calls from any other
  sender (compare the sender with the unique name owning
  `org.projectluma.Cast1`).
- Backends never talk to Mutter, never capture, never change displays, never
  touch notifications, and never show UI. Anything that needs the person goes
  through an auth prompt (section 4).
- Pairing secrets (AirPlay pairing keys, Cast device-auth caches) go in the
  keyring through libsecret, schema `org.projectluma.Cast.Pairing`, attributes
  `backend`, `endpoint`. `ForgetEndpoint` deletes them.

## 2. Backend interface `org.projectluma.Cast1.Backend`

### Properties

| Property | Type | Meaning |
| --- | --- | --- |
| `Version` | `u` | `1` |
| `Protocols` | `as` | As in the descriptor |
| `Capabilities` | `a{sv}` | Static capabilities, see below |
| `Discovering` | `b` | |
| `Available` | `b` | False when the backend cannot work at all now (no Avahi, no Wi-Fi P2P device, Wi-Fi off). Endpoints are not reported while false |
| `UnavailableReason` | `s` | Diagnostics, e.g. `no-avahi`, `no-p2p-device`, `wifi-disabled` |

`Capabilities` keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `transports` | `as` | Stream hand-offs accepted, best first: `fd` (encoded frames on a socket, section 5.1), `pipewire` (raw PipeWire nodes, section 5.2) |
| `video-codecs` | `as` | For `fd`: codecs the protocol can carry at all, e.g. `h264`, `vp8`, `vp9`. The per-receiver list comes from `Connected` |
| `audio-codecs` | `as` | `opus`, `aac`, `pcm` |
| `media` | `b` | Can ask receivers to play a URL (`LoadMedia`) |
| `needs-wifi-direct` | `b` | Every endpoint of this backend is reached over Wi-Fi Direct |
| `max-sessions` | `u` | Concurrent sessions the backend supports, usually 1 |

### Methods

#### `StartDiscovery(a{sv} options) → ()`

Starts finding endpoints. Idempotent. Options:

| Key | Type | Meaning |
| --- | --- | --- |
| `wifi-direct` | `b` | Wi-Fi Direct scanning allowed (Miracast only) |
| `active` | `b` | `true` when a person has the menu open (scan now, costlier); `false` for background refresh of an active session's receiver |

Endpoints already known are re-emitted with `EndpointAdded` after a
`StartDiscovery` that follows a `StopDiscovery`, so the core can rebuild its
list.

#### `StopDiscovery() → ()`

Stops scanning. Endpoints in a live session stay valid.

#### `GetEndpoints() → (a{sa{sv}} endpoints)`

Every endpoint currently present, keyed by endpoint id, with the same info
dictionaries as `EndpointAdded`. Used after the core restarts.

#### `Connect(s endpoint_id, a{sv} options) → (o session)`

Creates a backend session and starts connecting in the background. Returns at
once; the result comes from the session's `Connected` or `Ended` signal.
Options:

| Key | Type | Meaning |
| --- | --- | --- |
| `purpose` | `s` | `stream` (screen) or `media` |
| `session-id` | `s` | The core's session id, for logs |
| `device-name` | `s` | The merged device name, for prompts and receiver UI |
| `sender-name` | `s` | What the receiver may show as the sender ("Sam's laptop"), from the hostname's pretty name |
| `want-audio` | `b` | The session will send sound |

Errors: `org.projectluma.Cast1.Error.NotFound` for an unknown endpoint,
`.Unavailable`, `.Busy` if `max-sessions` is reached.

#### `ForgetEndpoint(s endpoint_id) → ()`

Deletes stored pairing for this endpoint. Must succeed for endpoints that are
not present.

### Signals

#### `EndpointAdded(s endpoint_id, a{sv} info)` / `EndpointChanged(s endpoint_id, a{sv} info)` / `EndpointRemoved(s endpoint_id)`

`endpoint_id` is chosen by the backend, stable for the same receiver across
restarts and at most 128 printable ASCII characters (e.g. the Cast `id` TXT
record, AirPlay `deviceid`, P2P device address). `EndpointChanged` carries
the full dictionary, not a delta. `EndpointRemoved` is emitted when the
receiver stops answering discovery (mDNS goodbye or TTL expiry, P2P peer lost).

`info` keys. Everything the core uses to merge a device seen over several
protocols is here, so report every identifier the protocol exposes:

| Key | Type | Meaning |
| --- | --- | --- |
| `protocol` | `s` | One of the backend's `Protocols` (**required**) |
| `name` | `s` | Human name as the receiver advertises it (**required**) |
| `unique-id` | `s` | Protocol-level stable id (Cast UUID, AirPlay `pi`/`deviceid`, WFD device address) |
| `mac-addresses` | `as` | Lowercase `aa:bb:cc:dd:ee:ff`: any MAC the protocol exposes (AirPlay `deviceid`, P2P device and interface addresses) |
| `addresses` | `as` | IP addresses, IPv4 and IPv6, without ports |
| `hostname` | `s` | mDNS host, e.g. `Living-Room-TV.local` |
| `interface` | `s` | Network interface name the receiver was seen on |
| `manufacturer` | `s` | |
| `model` | `s` | e.g. `Chromecast Ultra`, `AppleTV14,1` |
| `kind` | `s` | Best guess: `tv` (including streaming sticks), `projector`, `speaker-display`, `computer`, `conference-room`, `unknown` |
| `sources` | `as` | Sources this receiver can take: `screen`, `extend`, `display`, `app`, `media`. Stream-capable receivers list the first four; a media-only receiver (a speaker display that can't mirror, DLNA without live streaming) lists only `media` |
| `audio` | `b` | Can play session sound |
| `busy` | `b` | Receiver is in use by someone else (Cast status, AirPlay `flags`) |
| `wifi-direct` | `b` | Reached over Wi-Fi Direct |
| `high-latency` | `b` | Protocol latency of several seconds (DLNA); same as `latency-class` `high` |
| `latency-class` | `s` | `realtime` (default), `buffered` (the receiver plays a low-latency stream about 1–2 s behind, e.g. AirPlay `/play` LL-HLS) or `high`. `mirror-class` with the same values is accepted as a synonym |
| `may-ask-for-code` | `b` | Pairing may prompt |
| `preferred-mode` | `(uud)` | If the protocol advertises it before connecting |
| `signal` | `i` | Wi-Fi Direct RSSI in dBm, if known |

### Merge and ranking (what the core does with endpoints)

The core merges endpoints into one device when any of these match, in order:

1. a MAC address (comparing with the locally administered bit cleared, so a
   Wi-Fi Direct device address matches the receiver's LAN MAC);
2. the same `unique-id` seen by two backends (some TVs reuse one UUID);
3. an IPv4 or IPv6 address on the same `interface`;
4. the same normalized name (case, spacing and a trailing protocol word such
   as "(AirPlay)" or "Chromecast" removed) **and** the same `manufacturer`
   when both report one.

A merge learned once is remembered in the core's state file, so the device
keeps its id when only one protocol is present later. Protocols are ranked
for a device as `googlecast` = `airplay` (100) > `ms-mice` (70) >
`miracast` (60) > any `buffered` endpoint (40) > `dlna` (20), adjusted per session source (a protocol that
cannot take the requested source is skipped), and demoted by 50 for ten
minutes after it fails to connect to that device. Ties go to the protocol that
last succeeded with the device, then to `googlecast`. `busy` endpoints make
the device `busy`. The device name is taken from the highest-ranked
protocol's `name`.

## 2a. Capability probes `Probe(s endpoint_id, a{sv} options) → (a{sv} capabilities)`

ADR-060 section 2: what this route can do for one screen now. Options and
answer are the Beam route ones (docs/beam/routes.md section 4): `timeout_ms`
(`u`, default 3000; the shared helper answers `ready` false, `reason`
`timeout` when the backend has not replied by then), and `modes` (`as`:
`mirror`, `extend`, `window`, `media`), `video_codecs`, `max_width`,
`max_height`, `max_fps`, `audio`, `audio_codecs`, `input`, `pairing`,
`latency`, `hdr`, `ready`, `reason`. luma-cast adds `identifiers` (`as`,
routes.md section 3 `type:value`, e.g. a Cast receiver's LAN MAC or a Samsung
TV's `p2p-mac`), `apps` and `luma_receiver` (receiver-app routes),
`media_types` (MIME types a DLNA renderer plays), `manufacturer`, `model`,
`probed` (`queried` or `advertised`) and `probe_ms`.
`luma_cast_backend.routecaps` holds the vocabulary.

The core starts from what the endpoint advertised (`sources`, `audio`,
`may-ask-for-code`, `preferred-mode`, `latency-class`, the backend's
`Capabilities`) and lays the answer on top, so a backend without `Probe` or a
failed probe still yields a route. It caches results for 24 hours (60 s after a
failure) in `$XDG_STATE_HOME/luma-cast/probes.json`, keyed by backend and
endpoint and invalidated when the endpoint's id, host, model or addresses
change, and reports them per device in `GetDevices` / `DevicesChanged` as
`routes` (`aa{sv}`: the keys above plus `protocol`, `backend` and `endpoint`, best first in
ADR-060 order: Beam, real-time mirroring, a Luma receiver app, buffered
mirroring, media only) and `modes` (`as`). `luma-cast probe` prints both.

## 2b. Beam routes

Every backend built on `luma_cast_backend.service` also serves luma-nearbyd as
an `org.projectluma.Beam1.Route` (docs/beam/routes.md) from the same process
(`luma_cast_backend.route`): it owns `org.projectluma.Beam1.Route.<name>`,
exports the route at `/org/projectluma/Beam1/Route` and answers only the owner
of `org.projectluma.Beam1`. Screens are its endpoints (`identifiers` from the
endpoint info and from probes), `Probe` is the backend's probe, and discovery
runs while either the core or luma-nearbyd wants it. `media` casts run as a
backend session in the process; `mirror`, `extend` and `window` casts call the
core's `Connect` with the `endpoint` option (`<backend>/<endpoint id>`), so
luma-cast keeps capture, composition, encoding and the ADR-053 rules. Each
package installs `/usr/share/luma-nearbyd/routes/<name>.route`, a D-Bus
activation file for the route name with
`SystemdService=luma-nearby-route-<name>.service`, and that unit name as a
symlink to its `luma-cast-backend-<name>.service`.

luma-cast-miracast is C and answers only the core, so its routes `miracast`
(Wi-Fi Direct) and `ms-mice` are served through the core instead
(`luma_cast_backend.coreroute`, one process per route,
`/usr/libexec/luma-cast/luma-cast-route-<protocol>`): screens are the core's
`GetDevices` routes with that backend and protocol (the route `endpoint` key
names the endpoint), `Probe` answers with the core's route, discovery is the
core's `StartDiscovery` (renewed before its 180 s limit), `miracast` is
available while the core's `WifiDirectAvailable` is true, and casts are the same
core `Connect` calls. Media casts are refused. Their units
(`luma-nearby-route-<protocol>.service`) carry the routes.md section 5 sandbox
with `AF_UNIX` only.

## 3. Backend session `org.projectluma.Cast1.BackendSession`

Object paths are chosen by the backend, conventionally
`/org/projectluma/Cast1/Backend/sessions/<n>`.

### Properties

| Property | Type | Meaning |
| --- | --- | --- |
| `Endpoint` | `s` | |
| `State` | `s` | `connecting`, `waiting` (auth prompt open), `connected`, `streaming`, `reconnecting`, `ended` |
| `Receiver` | `a{sv}` | Same dictionary as `Connected`, empty before |

### Methods

#### `StartStream(a{sv} stream) → ()`

The core calls this once after `Connected`, with the hand-off it chose from
the backend's `transports` and the receiver's capabilities.

| Key | Type | Meaning |
| --- | --- | --- |
| `transport` | `s` | `fd` or `pipewire` |
| `fd` | `h` | `fd`: the read end of a `SOCK_STREAM` Unix socket carrying frames (section 5.1). The backend owns it |
| `video` | `a{sv}` | The video format (section 5.3) |
| `audio` | `a{sv}` | The audio format, absent when there is no sound |
| `pipewire-video-node` | `u` | `pipewire`: `object.serial` of the video source node |
| `pipewire-audio-node` | `u` | `pipewire`: `object.serial` of the audio source node |
| `pipewire-fd` | `h` | `pipewire`: a connected PipeWire core socket (`pw_context_connect_fd`), so a sandboxed backend needs no PipeWire access of its own |
| `latency-target-ms` | `u` | End-to-end budget the core aims for; receivers with a latency or buffer setting should use it |

Backends must begin sending within one second of the first keyframe
arriving, then move to `streaming`.

#### `UpdateStream(a{sv} stream) → ()`

The video or audio format changed (the person switched source, the extend
monitor was resized, the encoder fell back). Same keys as `StartStream`
except the transport and file descriptors, which do not change. For `fd`,
the new format is also sent in-band (a `format` frame) immediately before
the first frame in that format, which is always a keyframe. A backend that must
renegotiate with the receiver (Cast Streaming `OFFER`, RTSP `M4`) does so
here, and emits `KeyframeRequested` when ready.

#### `SubmitAuth(s prompt_id, a{sv} response) → ()`

The person answered a prompt. Keys: `code` `s`, `accept` `b`, `cancel`
`b`. A wrong code is answered by a new `AuthRequested` with
`retry` true.

#### `LoadMedia(a{sv} media) → ()`

For `purpose` `media`, after `Connected`. Keys: `uri` `s` (always
`http`/`https`, reachable from the receiver: the core serves local files
itself), `mime-type`, `title`, `subtitle`, `artwork-uri`, `position` `x`
(µs), `autoplay` `b`.

#### `MediaControl(s action, a{sv} arguments) → ()`

`play`, `pause`, `seek` (`position` `x`), `volume` (`level` `d`), `stop`.

#### `Stop() → ()`

Disconnect cleanly and emit `Ended("", "")`. Must return within 500 ms; slow
protocol teardown continues after the reply. After `Stop` the backend must
not read from the stream fd.

### Signals

#### `Connected(a{sv} receiver)`

The receiver accepted the connection (after any pairing). `receiver`:

| Key | Type | Meaning |
| --- | --- | --- |
| `video-codecs` | `as` | Accepted, best first: `h264`, `vp8`, `vp9` (and `raw` meaning "give me PipeWire") |
| `h264-profiles` | `as` | `constrained-baseline`, `main`, `high` |
| `h264-max-level` | `s` | e.g. `4.2` |
| `modes` | `a(uud)` | Supported modes (width, height, refresh) |
| `preferred-mode` | `(uud)` | Native or best mode |
| `max-framerate` | `d` | |
| `min-bitrate` / `max-bitrate` | `u` | Bits per second |
| `audio-codecs` | `as` | `opus`, `aac`, `pcm` |
| `audio-rates` | `au` | e.g. `[48000]` |
| `audio-channels` | `u` | |
| `render-latency-ms` | `u` | The receiver's own decode and display delay, used for A/V sync |
| `name` | `s` | Receiver name if it differs after connecting |

#### `AuthRequested(s prompt_id, s kind, a{sv} details)` / `AuthCancelled(s prompt_id, s reason)`

The core turns these into the client session's `pairing` state and
`CodeRequested(mode, code, digits)` signal. Kinds:

| Kind | Details | Client `CodeRequested` |
| --- | --- | --- |
| `enter` | `digits` `u`, `retry` `b` | `("enter", "", digits)` |
| `show` | `code` `s` | `("show", code, len(code))` |
| `confirm` | none | `("confirm", "", 0)`: the person accepts on the receiver |

`reason` is `receiver` (answered or withdrawn on the receiver) or `timeout`.
Prompt ids are backend-chosen and unique per session. A backend that must
leave the infrastructure network for Wi-Fi Direct does not prompt: it ends
with `wifi-direct-busy` when the person's settings or connection do not allow
it.

#### `KeyframeRequested()`

The receiver needs a keyframe now (decoder start, loss, PLI/FIR). The core
produces one on the next frame.

#### `BitrateHint(u bits_per_second)`

The backend's congestion control (RTCP receiver reports, REMB/TWCC, Miracast
RTSP) wants this target. The core adjusts the encoder within the receiver's
range, at most every 500 ms, and reports the value in `Stats`.

#### `Stats(a{sv} stats)`

At most once a second while streaming: `round-trip-ms` `u`, `packet-loss`
`d`, `jitter-ms` `u`, `receiver-latency-ms` `u`, `sent-bitrate` `u`,
`frames-dropped` `t` (by the backend).

#### `MediaStatus(a{sv} status)`

For media sessions: `state` (`buffering`, `playing`, `paused`, `idle`),
`position` `x`, `duration` `x`, `volume` `d`.

#### `Ended(s code, s message)`

Final. `code` is one of the session [error codes](../developer/platform/cast.md#errors)
(`no-answer`, `code-rejected`, `declined`, `receiver-busy`,
`wifi-direct-busy`, `wifi-direct-disabled`, `lost-connection`,
`unsupported-source`, `backend-failed`) or empty for a clean stop,
including the receiver stopping on its own side. `message` is English diagnostic text for the journal; the core
writes the person-facing sentence. The object may be removed afterwards.

## 4. Auth prompts

1. The backend emits `AuthRequested` and moves to `waiting`.
2. The core moves the client session to `pairing` and emits
   `CodeRequested`; the Shell shows Luma's dialog.
3. The person answers; the core calls `SubmitAuth(id, {"code": …})`, or
   `SubmitAuth(id, {"cancel": true})` for `CancelPairing`.
4. The backend continues, or emits `AuthRequested` again (`retry` true), or
   `Ended("code-rejected", …)` after the protocol's attempt limit.
5. If the receiver withdraws or times out, the backend emits `AuthCancelled`.

A backend must never prompt through any other channel and must never store a
code the person typed.

## 5. Stream hand-off

### 5.1 `fd`: encoded frames on a socket

The core encodes (VA-API, software fallback) and writes to a `SOCK_STREAM`
Unix socket. The backend reads the other end. Every message is a 32-byte
little-endian header followed by the payload:

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 4 | Magic `LCF1` (`4c 43 46 31`) |
| 4 | 1 | Kind: `1` video, `2` audio, `3` format, `4` end of stream |
| 5 | 1 | Flags: bit 0 keyframe (sync point), bit 1 discontinuity (drop, reset or format change before this frame) |
| 6 | 2 | Reserved, 0 |
| 8 | 8 | `pts`: signed, nanoseconds on the stream clock, which starts at 0 when the stream starts and is shared by video and audio |
| 16 | 8 | `capture_time`: signed, `CLOCK_MONOTONIC` nanoseconds when the frame was captured (0 if unknown), for latency measurement |
| 24 | 4 | Payload size in bytes (at most 16 MiB) |
| 28 | 4 | Sequence number, per kind, starting at 0 |

Payloads:

- **`format`** (kind 3): UTF-8 JSON, one object:
  `{"media": "video", "codec": "h264", "profile": "constrained-baseline",
  "level": "4.1", "width": 1920, "height": 1080, "framerate": [60, 1],
  "bitrate": 8000000}` or `{"media": "audio", "codec": "opus", "rate": 48000,
  "channels": 2, "codec-data": "<base64>"}`. Sent before the first frame of
  each media and before any change.
- **H.264**: Annex B byte stream, one access unit per message, SPS and PPS
  repeated before every IDR, no B-frames, `pts` in presentation order.
- **VP8 / VP9**: one compressed frame per message, no container.
- **Opus**: one packet per message, 48 kHz, 10 or 20 ms frames.
- **AAC-LC**: one raw access unit per message; `AudioSpecificConfig` in the
  format message's `codec-data`.
- **PCM**: signed 16-bit little-endian, interleaved, 48 kHz, 10 ms chunks.
- **End of stream** (kind 4): empty payload; the core is stopping the stream.

Flow control: the core never blocks on the socket. When the backend falls
behind, the core drops video until the next keyframe (setting the
discontinuity flag) and forces one; audio is dropped last. Backends should read
continuously and pace sending themselves.

A/V sync: video and audio `pts` share one clock and are already corrected for
capture delay and the receiver's `render-latency-ms`. Backends map `pts`
directly to protocol timestamps (RTP timestamps, MPEG-TS PTS, AirPlay NTP
times) without adding offsets of their own.

### 5.2 `pipewire`: raw nodes

For stacks that encode themselves (for example a Miracast stack reused from
GNOME Network Displays, which builds its own GStreamer pipeline from a PipeWire
source). The core exposes the composed video as a PipeWire `Video/Source`
node (`BGRx`, or DMA-BUF when the consumer offers modifiers) at the agreed
size and frame rate, and sound as an `Audio/Source` node (`F32LE`, 48 kHz,
stereo). The core still owns capture, composition, cursor and display changes;
the backend owns encoding and must honor `KeyframeRequested` itself (the
signal is not emitted for this transport).

### 5.3 Video and audio format dictionaries

`video`: `codec` `s` (`h264`, `vp8`, `vp9`, `raw`), `profile` `s`,
`level` `s`, `width` `u`, `height` `u`, `framerate-num` `u`,
`framerate-den` `u`, `bitrate` `u`, `keyframe-interval-ms` `u`.

`audio`: `codec` `s`, `rate` `u`, `channels` `u`, `bitrate` `u`,
`codec-data` `ay`.

## 6. How the core picks formats

1. Transport: the first of the backend's `transports` the core supports.
2. Video codec: the first of the receiver's `video-codecs` the core can encode
   now, preferring hardware: `h264` via `vah264lpenc`/`vah264enc`, then
   `vp9` via `vavp9lpenc`/`vavp9enc`, then `vp8` via `vp8enc` (libvpx), then
   `h264` via `openh264enc`, then `vp9` via `vp9enc`. H.264 in software needs
   Fedora's OpenH264, which is not installed by default.
3. Size: `Resolution` option, else the receiver's `preferred-mode`, limited
   to what the codec level and encoder support; for `screen` with `optimize`
   `computer`, the receiver size with the laptop's shape letterboxed inside it.
4. Frame rate: the minimum of the receiver's `max-framerate`, the source
   monitor's refresh, the `max-framerate` option and GSettings.
5. Bitrate: starts at 0.1 bits per pixel per frame (1080p60 ≈ 12 Mbit/s,
   clamped to the receiver's range) and follows `BitrateHint`.

## 7. Testing a backend

`src/luma-cast/backends/loopback/` implements this interface without a network:
one endpoint per `LUMA_CAST_LOOPBACK_ENDPOINTS` entry, optional prompts
(`LUMA_CAST_LOOPBACK_PROMPT=enter:1234`), and it writes every received
frame to `LUMA_CAST_LOOPBACK_OUT` (decoded PNGs every N frames, and a
timing log with capture-to-receive latency). Run the core with
`LUMA_CAST_BACKEND_DIRS` pointing at the loopback descriptor. The core's
integration tests in `tests/luma-cast/` use it against a headless Mutter, and
a new backend can reuse the same harness by swapping the descriptor.
