# Luma Connect companion protocol

Contract for ADR-021. It covers the Android app (`src/luma-connect-android`) and the
desktop companion modules (`src/luma-continuity/luma_continuity/companion*.py`).
Where this document and code disagree, the code is wrong until one of them is
corrected in the same change.

Status: implemented. Parts marked **tested** have observed evidence; everything else is
implemented in code but has only run on an Android emulator against the desktop modules.

## 1. Transport (unchanged `luma-continuity/1`)

- TLS 1.3 only, ALPN `luma-continuity/1`, mutual certificates, no session tickets.
- Trust is the exact SHA-256 fingerprint of the peer's DER leaf certificate. System CAs
  and hostnames are never consulted.
- A frame is a 4-byte big-endian length (1..1 048 576) and canonical JSON: sorted
  keys, `(",", ":")` separators, ASCII with lowercase `\uXXXX` escapes, no duplicate
  keys, no floating-point values. A frame must arrive within 20 seconds.
- One connection carries one request and one receipt.

Request:

```json
{"version":1,"epoch":"<32 hex>","id":"<32 hex>","account":null,
 "capability":"clipboard.write","expires":1757790000,"payload":{...}}
```

Receipt: `{"state":"complete"|"unknown"|"denied"|"invalid","result":{...}|null}`.
Adapter validation failures return `{"state":"complete","result":{"error":"invalid-request"}}`,
missing adapters `{"error":"unavailable"}` and revoked grants `{"error":"revoked"}`.

The receiver journals `unknown` before any effect and never retries. A repeated
`(peer, epoch, id)` with identical content returns the stored receipt; different
content is denied. Tombstones whose `expires` has passed are pruned when a peer
reaches 10 000 stored requests. **Tested** (Python and Kotlin).

## 2. Pairing (`org.projectluma.companion-pairing/v1`)

1. On the desktop, the owner chooses what the phone may do on the computer
   (`phone_to_desktop`) and what the computer may do on the phone (`desktop_to_phone`).
2. The desktop opens a pairing listener on an ephemeral port on up to four explicit
   local addresses, using its device certificate with ALPN `luma-companion-pairing/1`
   and no client certificate. It shows:

   `luma-connect://pair?v=1&host=<ip>[&host=<ip>]&port=<n>&pin=<64 hex>&token=<32 hex>&name=<desktop name>`

3. The phone connects to each host in order, requires the exact `pin`, and sends:

   ```json
   {"schema":"org.projectluma.companion-pairing/v1","kind":"request","token":"<32 hex>",
    "certificate":"<PEM>","pin":"<sha256 of certificate>","name":"Pixel 9",
    "model":"Google Pixel 9","platform":"android","listen_port":47811,
    "phone_to_desktop":[...],"desktop_to_phone":[...]}
   ```

4. The desktop checks the secret (constant time; five failures close the invitation),
   expiry (600 s), certificate rules (`pairing._certificate`: P-256+, CA:FALSE,
   digitalSignature, serverAuth+clientAuth, currently valid, pin matches), and not
   self. It intersects both grant lists with the owner's selection, creates a fresh
   epoch, and commits peer, certificate and device metadata in one transaction.
5. Response: `{"schema","kind":"accepted","epoch","name","listen_port","phone_to_desktop","desktop_to_phone","sas"}`
   or `{"schema","kind":"rejected"}`. The phone rejects any grant it did not request
   and verifies `sas`.
6. SAS: `SHA-256("luma-companion-sas/1|<desktop pin>|<phone pin>|<epoch>|<token>")`,
   first four bytes as an unsigned big-endian integer, modulo 1 000 000, six digits.
   Both screens show it; either side can remove the pairing if it differs.

Grants take effect when the desktop commits step 4, before anyone compares the code.
Authentication rests on the QR secret, which only a camera pointed at the desktop's
screen can read; the code is a visible confirmation that also catches a photographed
or relayed QR code. A "hold traffic until Codes match" mode is an open design choice.

**Tested:** narrowing, wrong secret lockout, single use, expiry, self-pairing, strict
fields, Kotlin phone paired with the Python desktop.

## 3. Routes and discovery

- The phone listens on TCP 47811 (the next free port if taken) and reports its port
  in `device.status.listen_port`. The desktop companion listener uses TCP 47810.
- Every authenticated inbound connection updates the stored address of that peer.
- Both sides advertise `_luma-connect._tcp` with TXT `v=1` only: no names or pins, so
  the service does not identify a person on a shared network. After a network change
  a device resolves all instances and tries mutual TLS with its paired pin.
- Planned, not implemented: a Bluetooth LE advertisement (service UUID
  `7c5e0b9a-4d3f-4b8e-9a61-3f1c2d4e5a60`) so Android's CompanionDeviceManager can
  associate with, and observe the presence of, the desktop. KDE Connect ships no CDM
  association, so this stays optional and physically unproven; see ADR-021 gates.
- The phone serializes NSD resolves and probes each candidate with mutual TLS pinned to
  the paired computer before adopting a new address. **Tested** on an emulator only for
  the direct route; mDNS rediscovery is not yet exercised.

## 4. Capabilities and payloads

Directions: **P→D** phone calls desktop, **D→P** desktop calls phone.

| Capability | Direction | Payload | Result |
|---|---|---|---|
| `device.status` | P→D | `{battery?: 0..100\|null, charging?: bool, network?: "wifi"\|"cellular"\|"none"\|"other", listen_port?: int, name?: str}` | `{accepted}` |
| `device.ring` | D→P, P→D | `{ring: bool}` (required). `false` stops ringing | `{ringing: bool}` phone; `{accepted}` desktop |
| `clipboard.write` | both | `{text: str ≤262 144 UTF-8 bytes, sensitive?: bool}`. Desktop→phone text sent through the daemon's `CompanionInvoke` is capped at 64 KiB | `{accepted}` |
| `clipboard.read` | P→D | `{}` | `{text: str\|null}` |
| `links.open` | both | `{url: http(s) ≤4096, title?: str ≤256}`. Shown as a tap-to-open notification, never opened silently | `{accepted}` |
| `files.write` | both | `{transfer: 32 hex, name: str ≤128 (no "/"), size: int ≤4 GiB, offset: int, data: base64 ≤512 KiB, final: bool, sha256: 64 hex\|null}`. Chunks in order from 0; `final` carries the whole-file SHA-256 | `{received}`; final adds `{name}` |
| `notifications.mirror` | P→D | `{op:"post", key, app, package, title, text, when (ms), silent, actions:[{id,label,reply}] ≤4, conversation: [{sender,text,when}] ≤10 \| null}`, `{op:"remove", key}`, `{op:"clear"}`. Keys and action IDs are 32 hex derived with a per-install salt | `{accepted}` |
| `notifications.act` | D→P | `{key, action: <action id>\|"dismiss"\|"open", text?: str ≤4096}`. `operation` is injected by the receiver | `{state:"complete"\|"unknown"}` |
| `media.mirror` | P→D | `{state:"playing"\|"paused"\|"stopped"\|"none", title, artist, album, app, duration_ms\|null, position_ms\|null, actions:["play","pause","next","previous","seek"]}` | `{accepted}` |
| `media.control` | D→P | `{command:"play"\|"pause"\|"next"\|"previous"\|"seek", position_ms?: int}` | `{accepted}` |
| `input.control` | P→D | `{events: [...] ≤64}`; `move {dx,dy}` integers ±1024; `scroll {dx,dy}` ±600 in Mutter units (10 = one wheel step); `button {button:"left"\|"right"\|"middle", pressed}`; `key {key, pressed}` where key is one printable character or `enter`, `backspace`, `tab`, `escape`, `delete`, `insert`, `space`, `left`, `right`, `up`, `down`, `home`, `end`, `page_up`, `page_down`, `shift`, `control`, `alt`, `super`, `caps_lock`, `menu`, `f1`–`f12`; `text {text}` ≤256 per event, ≤1024 per batch. Dropped while the desktop is locked | `{accepted}` or `{error:"needs-user"}` when locked |
| `device.rotate` | both | `{certificate: PEM, pin: sha256 of certificate, proof: base64 DER ECDSA-SHA256 by the NEW key over "luma-rotate/1\|<old pin>\|<new pin>\|<receiver pin>\|<epoch>"}`. Sent over the link still authenticated by the old certificate. Always granted in both directions at pairing | `{accepted, pin}`; the receiver moves the pairing to the new pin (same epoch, account and grants) and refuses the old one |
| `camera.stream` | D→P | `{session: 32 hex, port: int, facing: "back"\|"front", width, height, fps, bitrate, audio: bool, codecs?: ["av1"\|"vp9"\|"vp8"\|"h264"\|"h265"] ≤5}` | `{accepted}` or `{error:"needs-user"}` |
| `screen.view` | D→P | `{session, port, max_size, fps, bitrate, codecs?}` | `{accepted}` or `{error:"needs-user"}` |
| `screen.control` | D→P | granted alongside `screen.view`; events travel on the media stream (section 5) | — |

| `dnd.set` | both | `{on: bool}` | `{on: bool}`, the state after applying; `{error:"needs-user"}` without Do Not Disturb access. On Android 15+ the phone owns a "Luma Connect – focus on computer" mode; on 10–14 `setInterruptionFilter`. Both sides suppress echoes by state |
| `hotspot.request` | D→P | `{}` | `{error:"needs-user"}`; the phone's notification opens its hotspot screen. No network name is reported; the desktop rescans and joins a connection it learned for that phone |
| `auth.request` | D→P | `{request: 32 hex, reason: str ≤200, app: str ≤64, challenge: base64 of 32 bytes, expires: int ≤ now+60}`; text must be one printable line | `{error:"needs-user"}` |
| `auth.response` | P→D | `{request, approved: bool, signature: base64 DER ECDSA-SHA256 over "luma-approval/1\|<desktop pin>\|<request>\|<challenge>\|true\|false" \| null, public_key: base64 SPKI P-256}` | `{accepted}`, `{error:"expired"}` (unknown, late, replayed or another phone's), `{error:"key-changed"}`. The desktop pins the approval key per phone on the first verified approval. Not a polkit agent or login factor |
| `input.control` | D→P | `{events ≤64}` of `text {text}` and `key {key, pressed}` only (same key names as P→D) | `{accepted}`, or `{error:"needs-user"}` when Luma Keyboard is not the active keyboard |
| `messages.read` | D→P | exactly `luma_continuity/native.py` NativeMessages: `{query, limit}` → `{threads:[ThreadRecord], truncated}`; `{address, limit}` → `{messages:[MessageRecord]}` (timestamps in seconds; SMS only, attachments empty) | as described |
| `messages.send` | D→P | `{address, body, operation}` (injected `operation`) | `{uid: "android-send:<operation>", state: "queued"}`; the stored message later reports the same uid so the desktop reconciles instead of duplicating. Only the direct-download `full` build declares SMS permissions |
| `calls.read` | D→P | exactly `{operation: "history", limit: 1..100}` (`full` build only) | `{calls: [{uid: "android-call:<id>", address ≤64, display_name ≤512, direction: "incoming"\|"outgoing", started (s), duration (s), outcome: "answered"\|"missed"\|"declined"\|"blocked"\|"voicemail"\|"unanswered"}], truncated}`, newest first; Prairie Phone's `CallRecord` plus `display_name`. Withheld numbers have an empty address |
| `contacts.read` | D→P | exactly `{search: str ≤128, limit: 1..100}`; empty search lists all (`full` build only) | `{contacts: [{uid: "android-contact:<lookup key>", name, phone, email, organization, role, categories: []}], truncated}`, Prairie's `ContactRecord`; first phone, email and organization per contact, primary rows first |
| `bluetooth.bond` | D→P | `{address: "AA:BB:CC:DD:EE:FF", name: str 1–128}` | `{error:"needs-user"}` after the phone posts "Use <computer> for calls"; `{error:"unavailable"}` without Bluetooth. The outcome is not reported: the desktop accepts exactly one new phone-class bond during its 120 s window |

`needs-user` means Android requires a visible tap (camera services and screen capture
cannot start from the background). The phone posts a notification; the desktop shows
"Continue on your phone".

## 5. Media stream (`luma-media/1`)

1. The desktop opens a one-shot listener on an ephemeral port (same interfaces as the
   companion listener) and calls `camera.stream` or `screen.view` with a fresh session.
2. The phone connects with mutual TLS 1.3, ALPN `luma-media/1`, pinned to the desktop,
   and sends one JSON frame (section 1 framing):
   `{"session","kind":"camera"|"screen","codec","width","height","fps","rotation":0|90|180|270,"audio":"opus"|null}`.
   `codec` is one of the request's `codecs`: the desktop lists what it can decode, most
   preferred first, and the phone takes the first codec it has a hardware encoder for, then
   the first it can encode at all. A request without `codecs` means H.264. Luma and Fedora ship
   no H.264 decoder, so a Luma desktop sends `["av1","vp9","vp8"]`; Android requires a VP8
   encoder, so a codec is always shared. **Tested:** streams recorded from the app on an Android
   16 emulator decode with the ThinkPad's stock GStreamer (AV1 `vaav1dec`, VP9 `vavp9dec`,
   VP8 `vp8dec`).
3. The desktop rejects unknown sessions, a session used twice, or one older than 30 s.
4. Then binary packets: `type` (1 byte), `pts_us` (8 bytes, big-endian), `length`
   (4 bytes, at most 8 MiB), payload.
   - `0x01` video codec config: H.264/H.265 parameter sets in Annex B, or an AV1
     `av1C` record (the receiver keeps only OBUs after its 4-byte header; key frames carry the
     sequence header). Ignored for VP8/VP9
   - `0x02` video frame, `0x03` video key frame (Annex B)
   - `0x04` audio codec config: a raw RFC 7845 `OpusHead` (Android's `AOPUSHDR`
     wrapper is removed by the phone)
   - `0x05` audio frame; only allowed when the header declares `audio: "opus"`
   - `0x7f` end of stream, length 0
   Packets `0x01`–`0x05` never have an empty payload.
5. The first connection that authenticates with the paired pin consumes the session,
   even if its header is invalid. Eight failed handshakes, 30 s without a connection,
   or 120 s without any packet close it. The phone's encoder repeats the last frame
   when the picture is static, so an idle screen keeps the stream alive.
6. For `screen` sessions with `screen.control` granted, the desktop may send control
   frames the other way, using section 1 framing:
   `{type:"touch",action:"down"|"move"|"up",x,y}` with x and y in 0..10000 (normalized),
   `{type:"text",text}` (1–4096 characters), `{type:"key",key:"back"|"home"|"recents"}`.
7. Either side ends the session by closing the stream. The phone shows a persistent
   notification while any session is active and stops on screen lock (Android 15
   enforces this for screen capture).

## 5b. Input and file streams (`luma-input/1`, `luma-files/1`)

Both reuse the `luma-media/1` listener rules (single-use session, 30 s to connect, eight
failed handshakes, mutual TLS 1.3 pinned to the paired certificate) and section 1 framing.
Code: `luma_continuity/companion_streams.py`.

`luma-input/1` (phone to desktop):

1. Journaled `input.control` with payload exactly `{"stream": {}}`; result
   `{"session": <32 hex>, "port": n}`.
2. The phone connects with ALPN `luma-input/1` and sends `{"session"}`.
3. Each further frame is an `input.control` batch `{"events": [...]}`, validated and applied
   exactly like the per-request form (lock-screen refusal unchanged).
4. The desktop sends `{"state": "needs-user"}` when injection starts being refused and
   `{"state": "accepted"}` when it applies events again.
5. Buttons and keys still held when the stream ends are released. Authorization is re-read
   at least every five seconds.

`luma-files/1` (either direction; the sender connects to the receiver):

1. Journaled `files.write` with `{"stream": {"transfer", "name", "size", "sha256"}}`; result
   `{"session", "port", "offset"}`, where `offset` is the end of a persisted partial file or 0.
2. The sender connects with ALPN `luma-files/1`, sends `{"session", "offset"}`, then exactly
   `size - offset` raw bytes. The size delimits the data; no TLS half-close is needed.
3. The receiver hashes the stored prefix, appends, verifies the whole-file digest, commits
   atomically and replies `{"state": "complete", "name"}` or `{"state": "failed", "error"}`.
   Partial files and their 0600 sidecars live in `transfers/` and expire after seven days.

A sender whose peer refuses the stream form falls back to chunked `files.write` (section 4).

## 5c. Calls (Bluetooth hands-free)

The computer is the HFP hands-free unit through PipeWire's `org.pipewire.Telephony` on the
session bus; oFono is never used (it would also contend for the Handsfree UUID in BlueZ).
Only the phone starts pairing and connects hands-free. Every gateway starts and ends each
call with `RejectSCO=true`: audio moves to the computer only when the person answers there
or chooses computer audio (`RejectSCO=false` and `Activate()`). A composed Luma desktop
removes `hfp_hf` and the telephony service from WirePlumber's roles
(`config/desktop/wireplumber/60-luma-bluetooth-roles.conf`); Luma Connect writes a per-user
drop-in that enables them for the chosen phone, never while a call is live. The phone's
Bluetooth address is kept in `companion-bluetooth.json` (0600), not in the journal. Contacts
and messages over Bluetooth (PBAP, MAP) are out of scope.

## 5d. Messages through a companion

Prairie Messages shows a companion phone without a Luma account
(`SelectedPhone(carrier="companion", account=None)`). Authorization is the pairing: the
Connect link must be on, the phone paired, and `messages.read`/`messages.send` granted. The
route follows the phone's last authenticated connection.

No selection is needed (ADR-022): `message_services` lists every active companion whose
pairing granted `messages.read` and that has connected once, beside this device's own
messages, and each conversation sends through its own service. A saved companion selection
is still honoured and not listed twice.

## 5e. Call history and contacts

The desktop reads them on demand; nothing is synced or stored. D-Bus:
`org.projectluma.Connect1.CompanionRead(fingerprint, capability, query) -> result`, both
JSON strings, for `calls.read` and `contacts.read` only. The daemon validates the query
(`companion_desktop.validate_read`), sends one journaled request to the phone, and
re-validates the answer (`validate_read_result`: exact fields, string and integer bounds,
at most `limit` rows) before returning a fresh copy. A refused or unreachable phone returns
an error. The phone answers only in the `full` build and only with the permission granted;
otherwise the request fails as `unavailable` or `invalid-request`.

## 6. Power Mode

Power Mode is not part of the phone app's network protocol. The desktop pairs with the
phone's Android wireless debugging (`WIFI:T:ADB;S:<name>;P:<password>;;` QR code, then
`adb pair`/`adb connect` against `_adb-tls-pairing._tcp`/`_adb-tls-connect._tcp`), and
runs the system `scrcpy` (3.0 or newer for per-app virtual displays) for full input,
audio and app windows. Nothing is vendored or downloaded. The phone app only tells the
user how to enable wireless debugging.

Unpairing the companion runs `adb disconnect` and forgets the serial link. The desktop
cannot remove its ADB key from the phone, and must never delete `~/.android/adbkey`
because other adb use shares it; the person removes the computer under the phone's
Wireless debugging → Paired devices, and the desktop says so.

## 7. Gates

- **Identity lifetime.** `device.rotate` is **tested** against the Python daemon in both
  directions (Kotlin `DaemonInteropTest`, Python `test_companion_rotation.py`). The phone
  renews 60 days before expiry; the desktop renews with every paired phone 10 days before
  its 30-day expiry. Still open: a physical-device check of Keystore alias switching, and
  Luma-to-Luma pairings, which do not rotate.
- **High-rate traffic.** Trackpad and files use the long-lived streams in section 5b.
- **Local-origin filtering.** The phone accepts connections only from loopback,
  private, link-local, carrier-grade NAT and unique-local addresses. The desktop
  listener binds only explicit private addresses.

Not yet observed:

- Physical-device behaviour, Doze and OEM battery managers, network changes.
- Android Keystore keys in Conscrypt TLS 1.3 client and server authentication on
  Android 10–16.
- CompanionDeviceManager association with the BLE advertisement, and whether the
  association exempts OTP redaction as the Android 15/16 source suggests.
- GNOME Shell clipboard owner interface, notification actions, PipeWire camera node.
- Play policy review for accessibility and Luma Keyboard (SMS, call log and contacts ship
  only in the direct-download `full` build).
- Screen share moves to Beam once its wire format exists; `luma-media/1` stays until then.
