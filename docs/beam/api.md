# Beam and Nearby: the luma-nearbyd D-Bus API

Status: version 1, contract. Owner: `luma-nearbyd` (`src/luma-nearbyd/`).
Decisions: [ADR-059](../decisions/059-nearby-sharing-hand.md) (service, trust, discovery,
sessions), [ADR-060](../decisions/060-casting-beam.md) (Beam).
Introspection (installed to `/usr/share/dbus-1/interfaces/`):

| File | Interfaces | Who calls |
| --- | --- | --- |
| `src/luma-nearbyd/data/dbus/org.projectluma.Nearby1.xml` | `org.projectluma.Nearby1` | Shell, Settings, share sheet broker, CLI |
| `src/luma-nearbyd/data/dbus/org.projectluma.Beam1.xml` | `Beam1`, `Beam1.Receiver`, `Beam1.Session` | Shell (Beam panel, island, approval card), Settings › Displays › Beam, CLI |
| `src/luma-nearbyd/data/dbus/org.projectluma.Beam1.Route.xml` | `Beam1.Route`, `Beam1.RouteHost` | luma-nearbyd and route plug-ins only ([routes.md](routes.md)) |
| `src/luma-nearbyd/data/dbus/org.projectluma.Beam1.Engine.xml` | `Beam1.Engine` | luma-nearbyd and the luma-beam engine only (§6) |

The XML lives with the service that installs it, as every other Luma D-Bus interface does.

## 1. Bus names, objects, activation

- One process, `/usr/libexec/luma-nearbyd`, a systemd user service (`luma-nearbyd.service`),
  D-Bus activated by either name.
- `org.projectluma.Nearby1` → `/org/projectluma/Nearby1`.
- `org.projectluma.Beam1` → `/org/projectluma/Beam1` (manager and receiver),
  `/org/projectluma/Beam1/sessions/<n>` (sessions), `/org/projectluma/Beam1/RouteHost`.
- Every object implements `org.freedesktop.DBus.Properties` with `PropertiesChanged`.
  Clients watch properties instead of polling.
- **Sessions it runs in.** The person's graphical session only. The greeter and first-boot
  setup sessions don't start it: the unit has `ConditionUser=!@system` and is not wanted by
  the greeter's or setup's targets, and both names refuse activation there. A device is
  invisible until someone has signed in. Room-mode TVs sign in automatically, so they receive
  from boot.

## 2. Compatibility and callers

- Dictionaries may gain keys and enumerations may gain values within version 1. Clients
  ignore unknown keys and treat an unknown enumeration value as the documented fallback.
  A breaking change is a new interface (`Beam2`).
- **Callers.** Unsandboxed clients of the person's session (Shell, Settings, `luma-nearby`
  CLI, the share portal backend). A sandboxed caller (Flatpak, Luma app scope with an app
  identity, ADR-052 §2.8) gets `PermissionDenied` on every method; apps reach sharing
  through the portal and casting through the Shell. `Respond` and `SetReach` additionally
  require the caller to be the Shell, Settings or the CLI (by executable, as
  `luma-connect-sync`'s `callers.py` does).
- **Discovery is reference counted** per caller (`StartDiscovery`/`StopDiscovery`) and
  released when the caller's unique name leaves the bus. Radios scan only while someone
  holds a reference, plus low-duty BLE scanning for *my devices* on mains power (ADR-059 §3).
  `options`: `"purpose"` s (`beam` | `share`; default `beam` on Beam1, `share` on Nearby1).

## 3. Errors

Error names are `org.projectluma.Nearby1.Error.<Name>` and `org.projectluma.Beam1.Error.<Name>`.
The message is one English sentence for logs; UIs map the name, not the message.

| Name | When |
| --- | --- |
| `NotFound` | Unknown screen, device, session, request or pairing id |
| `InvalidArgs` | Bad mode, reach, response or option value |
| `PermissionDenied` | Sandboxed or not-allowed caller |
| `Unsupported` | The screen has no route for that mode, or the option is not supported by the route |
| `Unavailable` | The screen or device is not reachable now (`reason` key in the screen dictionary says why) |
| `Busy` | A session to that screen is already starting or active; a pairing is already running |
| `CodeRequired` | Reserved; `Cast` returns a session in `needs-code` instead |
| `Declined` | The receiver declined (only when a call waits on it) |
| `Blocked` | The peer is blocked here, or this device is blocked there |
| `ReachDenied` | The peer's reach does not include this device |
| `RouteFailed` | The route process failed or crashed |
| `Failed` | Anything else |

## 4. org.projectluma.Nearby1

Covers trust, reach and devices for both Hand and Beam. Hand's offers and transfers will be a
separate interface (`org.projectluma.Nearby1.Hand`) in its own stream; nothing here changes then.

**Reach** (`Reach`, `SetReach`): `nobody`, `my-devices`, `contacts`, `everyone`. Default
`contacts` on computers, phones and tablets; `everyone` with room mode on TVs set up as shared.
`everyone` reverts to the previous value after 10 minutes on phones and laptops
(`ReachRevertsAt`); it does not revert on TVs and desktops. `AskFirst` is forced true while
reach is `everyone`, except in room mode.

**Device dictionary** (`GetDevices`, `GetTrusted`, `DevicesChanged`):

| Key | Type | Meaning |
| --- | --- | --- |
| `id` | s | Stable id: `nd-` + first 16 hex of SHA-256 of the device's transport public key (learned from a token match, or from `hello` for *everyone* devices) |
| `name` | s | Verified name for my devices and contacts; self-declared otherwise |
| `verified` | b | The key is known to trust (my device, contact, saved device) |
| `trust` | s | `mine`, `contact`, `known`, `everyone`, `blocked` (fallback `everyone`) |
| `contact` | s | Contact id for `contact` trust |
| `kind` | s | `computer`, `handheld`, `tablet`, `tv`, `speaker`, `other` |
| `services` | as | `hand`, `beam-in`, `beam-out` |
| `radios` | as | Where it was seen: `ble`, `lan` |
| `last_seen` | x | Unix time |
| `bridge` | s | Empty for Luma devices; reserved for Hand bridges |

**Pairing.** `StartPairing(device)` connects to the device; the device shows a 6-digit code
(`PairingCodeShown` on its side, for its Shell to display); this side's person types it into
`SubmitPairingCode`. Both sides get `PairingFinished` with `paired`, `wrong-code`, `cancelled`,
`timeout` (2 minutes) or `failed`. Three wrong codes end the pairing. A pairing gives a
session key only; `Trust(device, "device" | "contact", {"contact": id})` saves the key.
`Forget` drops a saved key; `Block` refuses the device's sessions and hides it.

**Device** property: `id`, `name`, `kind` of this device.
**Radios**: `ble` and `lan`, each `available` b, `advertising` b, `scanning` b, `reason` s
(`no-adapter`, `powered-off`, `no-advertising-support`, `no-network`).

## 5. org.projectluma.Beam1

### 5.1 Screens

`GetScreens` returns one dictionary per physical screen, merged from every route
([routes.md §3](routes.md)). `ScreensChanged` carries changed and removed entries.

| Key | Type | Meaning |
| --- | --- | --- |
| `id` | s | Stable screen id, `scr-` + 16 hex. Survives restarts for screens seen before |
| `name` | s | Display name (verified name for Luma devices of my devices and contacts) |
| `kind` | s | `tv`, `monitor`, `projector`, `computer`, `handheld`, `tablet`, `speaker`, `browser`, `other` |
| `trust` | s | `mine`, `contact`, `known`, `everyone` (Luma screens); `other` for other vendors |
| `verified` | b | Luma screen with a verified key |
| `modes` | as | Modes offered: `mirror`, `extend`, `window`, `stage`, `media` (ADR-060 §1) |
| `route` | s | Route of the default mode (`beam`, `googlecast`, `miracast`, `ms-mice`, `airplay`, `airplay-media`, `beam-web`, `dial-app`, `roku-app`, `dlna`, …) |
| `routes` | a{ss} | Chosen route per mode |
| `default_mode` | s | `mirror` when offered, else the first of `modes` |
| `media_only` | b | No route can mirror; the panel says so |
| `needs_code` | b | Casting will ask for a pairing or room code |
| `audio` | b | The chosen route carries audio |
| `input` | as | Input the chosen route can carry back: `pointer`, `keyboard`, `touch`, `remote` |
| `available` | b | Reachable now |
| `reason` | s | When not available: `offline`, `busy`, `pairing-required`, `wifi-direct-off`, `route-unavailable` |
| `probing` | b | Probes running; values may still change |
| `pinned` | b | Preference |
| `last_seen` | x | Unix time |
| `protocols` | as | Every protocol seen for the screen (diagnostics and Settings only; the panel never lists protocols) |

Order: the panel sorts by trust (`mine`, `contact`, `known`, `everyone`, `other`), then
pinned, then name. `ProbeScreen(id, refresh)` runs probes now; cached results are kept per
screen for 24 hours and refreshed in the background when the panel opens.

### 5.2 Casting

`Cast(screen, mode, options)` returns a session object at once, in `connecting`.
`mode` must be in the screen's `modes` (`Unsupported` otherwise).

| Option | Type | Modes | Meaning |
| --- | --- | --- | --- |
| `monitor` | s | mirror | Connector to mirror (default: the primary monitor) |
| `window` | t | window | Mutter window id (follows it across workspaces) |
| `stage_app` | s | stage | App id to show on the receiver; empty = slides from the focused presentation |
| `uri` | s | media | URL or file URI to play |
| `fd` | h | media | Local file to serve instead of `uri` |
| `title`, `mime_type` | s | media | Metadata |
| `position` | d | media | Start position, seconds |
| `audio` | b | all | Carry audio (default true) |
| `allow_input` | b | mirror, extend, window, stage | Allow input back (default: the screen preference, else false) |
| `max_height`, `max_fps` | u | video modes | Caps below what the probe allows |
| `route` | s | all | Force a route (Settings and tests only; `Unsupported` if it can't do the mode) |

**Session states** (`State`, `StateChanged(state, reason)`):
`connecting` → (`needs-code`) → (`waiting-approval`) → `starting` → `active` ⇄ `paused` →
`stopping` → `ended`. Fallback for unknown values: `connecting` before `active` was seen,
`ended` after. `needs-code` asks the person for the receiver's pairing code or room code;
`SubmitCode` continues, a wrong code stays in `needs-code` with reason `wrong-code`. After five
wrong room codes, over all its casts, a device is answered `declined` for 30 seconds, and twice as
long after each further one (an hour at most).

**End reasons** (`EndReason`, and `reason` of the `ended` transition):
`stopped` (this side), `stopped-by-peer`, `declined`, `blocked`, `reach-denied`,
`approval-timeout`, `wrong-code`, `network-lost`, `peer-unreachable`, `screen-locked`,
`capture-ended` (window closed, monitor removed), `replaced` (the receiver took another
cast), `unsupported`, `route-error`, `media-error`. Fallback: `route-error`.
`EndMessage` is a human sentence from the peer or route, for logs and a details line.

Pause freezes the receiver on the last frame and stops capture (media mode: pauses
playback). Content hidden from capture (ADR-053) is never sent by any route; it is replaced
as the compositor replaces it, and the session stays active.

**Stats** (signal, once a second while active): `bitrate` u (bits/s), `fps` d, `width` u,
`height` u, `codec` s, `latency_ms` d (glass to glass estimate when known), `loss` d,
`rtt_ms` d. All optional.

**MediaStatus** (media mode): `state` s (`idle`, `buffering`, `playing`, `paused`, `ended`,
`error`), `position` d, `duration` d, `volume` d, `title` s.

**Input back-channel.** `SetInputAllowed(true)` on the sender lets the receiver send pointer,
keyboard, touch and remote keys back; the receiver side shows `InputActive` when they flow.
The sender injects through Mutter RemoteDesktop (same rules as ADR-063: never while locked).
The receiver's person enables sending with nothing: input flows only while the sender allows it.

### 5.3 Receiving (org.projectluma.Beam1.Receiver)

| Property | Meaning |
| --- | --- |
| `Enabled` | Receive casts. Default on for TVs, off for phones; computers and tablets on with reach ≥ `my-devices` |
| `Name` | Shown to senders (the Nearby device name) |
| `Reach` | The Nearby reach; `SetReach` here and on Nearby1 change the same setting |
| `RoomMode` | TVs: the home screen shows the room code while nothing is beamed. Meant to admit *everyone* with no approval (ADR-059 §2.6); luma-nearbyd still asks |
| `RoomCodeRequired`, `RoomCode` | Every device, this person's own too, gives a 4-digit code shown on the receiver; `NewRoomCode` rotates it |
| `ReceiverModes` | Modes this device accepts (from its hardware and the engine) |

**Approval.** A sender that is not one of my devices, (room mode admits nobody yet), makes
the receiver emit `ApprovalRequested(request_id, request)`. The Shell shows the approval
card and answers with `Respond(request_id, response, {})`: `allow`, `allow-always` (saves
the sender as `known` and stops asking for it), `deny`, `block`. Unanswered requests time
out after 30 seconds (`ApprovalCancelled(id, "timeout")`, the sender ends with
`approval-timeout`). `GetPendingRequests` returns the open ones (for a Shell restart).

Request dictionary: `sender_name` s, `verified` b, `trust` s, `device_id` s, `kind` s,
`mode` s, `route` s (`beam` or the cast-in route: `airplay`, `youtube`, `spotify`, `dlna`,
…), `audio` b, `wants_input` b, `expires` x.

`IncomingSession(session)` follows an allowed request; the session has `Role` `receiver`
and the same `Stop`. The receiver can end a cast at any time; the sender sees
`stopped-by-peer` with the receiver's `EndMessage`.

## 6. Engine interface (luma-nearbyd ⇄ luma-beam)

`luma-nearbyd` owns sessions and keys; the luma-beam engine (stream P) owns capture, encode,
decode and render. For each Beam cast, on both sides, luma-nearbyd starts
`/usr/libexec/luma-beam-engine` in its own scope with:

- fd 3: a peer-to-peer D-Bus connection; the engine exports `org.projectluma.Beam1.Engine`
  at `/org/projectluma/Beam1/Engine`, luma-nearbyd is the client;
- fd 4: the cast's transport, a `SOCK_SEQPACKET` socket ([protocol-outline.md §3](protocol-outline.md)).
  The engine never sees keys; luma-nearbyd maps the socket's channels onto the QUIC session.

`Start(config)` keys: `role` s (`sender`|`receiver`), `mode` s, `monitor` s, `window` t,
`stage_app` s, `uri` s, `audio` b, `allow_input` b, `video_codecs` as (negotiated order,
`hevc`, `h264`, `av1`), `max_width`/`max_height`/`max_fps` u, `max_datagram` u (bytes),
`transport` s (`quic` = fd 4; `webrtc` = signalling through `Signal`/`DeliverSignal`),
`peer_name` s. `Update` takes the same keys. The engine reports `StateChanged`, `Stats` and
`MediaStatus`; luma-nearbyd relays them to the session object. If the engine exits, the
session ends with `route-error` unless it reported a reason first.

Routes that want Luma capture and encoding without a Beam session (receiver-app and browser
routes) get the same engine through `RouteHost.OpenEngine`, which returns the fd 3 socket of
an engine started with `transport` `webrtc`.

## 7. Command line

`luma-nearby` (shipped with the daemon) wraps the API for tests and support:
`luma-nearby devices`, `luma-nearby reach everyone`, `luma-nearby pair <device>`,
`luma-nearby screens [SECONDS]`, `luma-nearby probe <screen>`,
`luma-nearby cast <screen> <mode> [route|-] [key=value...]` (prints the session and its states until it ends;
Ctrl-C stops it), `luma-nearby code <session> <code>`, `luma-nearby stop <session>`,
`luma-nearby receiver on|off|room-mode on|off|code on|off|new-code`, `luma-nearby requests`,
`luma-nearby respond <request> allow|allow-always|deny|block`.

Implementation notes (luma-nearbyd 0.1): a session to a screen that is not `ended` makes
`Cast` to the same screen return `Busy`; ended sessions stay exported for the last eight.
A `beam`-route cast opens the nearby session (reach, trust and pairing are enforced), opens a
Beam control stream (`BeamRequest`/`BeamReply`: `needs-code` and `wrong-code` while the
receiver requires its room code, `waiting` while it asks for approval, which this person's own
devices skip; then `accepted`), and starts `/usr/libexec/luma-beam-engine` on both sides. On
QUIC, engine channels 1 and 2 are datagrams `channel ‖ message`; each reliable channel is one
unidirectional stream `0x11 ‖ channel ‖ bytes`. The receiver takes one cast at a time (`busy`
ends the other with `replaced`). Without the engine, casts end `unsupported` and
`ReceiverModes` is empty; `extend` and `stage` are not offered until virtual-monitor captures
keep hidden windows out. `luma-nearby cast` takes `KEY=VALUE` options (e.g. `monitor=HDMI-1`). `ProbeScreen` returns the screen dictionary (probe keys are
folded into `modes`, `audio`, `input`, `needs_code`).
