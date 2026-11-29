<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# Luma Cast API: status and change log

Owner: `luma-cast` core (`src/luma-cast/`, branch `work/luma-cast`). Decision:
[ADR-034](../decisions/034-luma-cast.md).

This page is the coordination point for everyone building against Luma Cast:
the Shell Cast UI (patches 0121+), Settings (gnome-control-center 0016), and the
Miracast, Google Cast, AirPlay and DLNA backends. It does not repeat the
contracts. It lists where they are, what each one guarantees, and every addition
made after the agreed version 1.

| Contract | Consumers | Normative document | Introspection |
| --- | --- | --- | --- |
| `org.projectluma.Cast1` (client API) | Shell, Settings, `luma-cast` CLI, `luma_appkit.cast` | [developer/platform/cast.md](../developer/platform/cast.md) | `src/luma-cast/data/dbus/org.projectluma.Cast1.xml` |
| `org.projectluma.Cast1.Backend` (backend API) | Protocol backends | [architecture/luma-cast-backends.md](../architecture/luma-cast-backends.md) | `src/luma-cast/data/dbus/org.projectluma.Cast1.Backend.xml` |
| LCF1 encoded-frame socket | Backends using `fd` transport | backends doc section 5.1 | `src/luma-cast/luma_cast/frames.py` |
| GSettings `org.projectluma.cast` | Shell, Settings | cast.md "Settings" | `src/luma-cast/data/glib-2.0/org.projectluma.cast.gschema.xml` |

Stability: interface version 1. Names, signatures, state strings and error codes
never change within version 1. Dictionaries may gain keys and enumerations may
gain values; clients ignore what they do not know. A breaking change would be
`org.projectluma.Cast2`, shipped beside version 1.

## The agreed version 1 (implemented)

Manager `org.projectluma.Cast1` at `/org/projectluma/Cast1`, session bus,
D-Bus activated (`luma-cast.service` user unit):

- `StartDiscovery()` / `StopDiscovery()`: reference-counted per caller; a
  caller that leaves the bus drops its references.
- `GetDevices() → aa{sv}`
- `Connect(s device_id, a{sv} options) → o`, where `options` holds `source`
  (`screen`, `extend`, `display` or `app`) plus `connector`, `app-id`,
  `window-ids`, `optimize` (`receiver` or `local`) and `audio` (`receiver` or
  `local`).
- `ForgetDevice(s device_id)`
- Properties `Discovering` `b`, `Session` `o` (`/` when idle),
  `WifiDirectAvailable` `b`.
- Signal `DevicesChanged(aa{sv} added_or_changed, as removed_ids)`.

Device dictionary: `id`, `name`, `kind`, `recent`, `last-used`, `direct`,
`higher-delay`, `capabilities`, `native-width`, `native-height`,
`last-choices`.

Session `org.projectluma.Cast1.Session`:

- Properties: `DeviceId`, `DeviceName`, `DeviceKind`, `State`, `Source`,
  `Connector`, `AppId`, `Optimize`, `Audio`, `ErrorCode`, `ErrorMessage`,
  `CapturedConnectors`.
- `State` is one of `connecting`, `pairing`, `streaming`, `reconnecting` or
  `ended`.
- Methods: `Change(a{sv})` (same keys as `Connect`, never reconnects), `Stop()`,
  `SubmitCode(s)`, `CancelPairing()`, `SetPrivacyCurtain(b active, s reason)`.
- Signals: `CodeRequested(s mode, s code, u digits)`, `Ended(s code, s message)`.

Error codes: `no-answer`, `code-rejected`, `wifi-direct-busy`,
`wifi-direct-disabled`, `lost-connection`, `backend-failed`,
`unsupported-source`, `locked`.

GSettings `org.projectluma.cast`: `silence-notifications` (default `true`),
`default-audio` (default `'receiver'`), `allow-wifi-direct` (default `true`).

Ownership rules:

- The Shell owns banners and Do Not Disturb, and only as runtime state. Nobody
  writes `show-banners`.
- The service ends the cast when the screen locks (`locked`).
- The Shell calls `SetPrivacyCurtain` around password modals. The service sends
  the wallpaper, a lock glyph and "Paused for privacy", and it lowers the
  curtain by itself if the caller's bus name vanishes (watchdog).

## Additions since the agreed version (all backward compatible)

| Added | Where | What | Why |
| --- | --- | --- | --- |
| 2026-09-15 | Manager | Properties `Version` `u` (=1), `Capabilities` `as` | Feature probing without guessing |
| 2026-09-15 | Manager | `SetPinned(s, b)`, `GetRememberedDevices() → aa{sv}` | Settings › Displays › Cast |
| 2026-09-15 | Manager | `CastMedia(s, a{sv}) → o` (with fd) | `luma_appkit.cast` media casting |
| 2026-09-15 | `Connect` options | `cursor` `b`, `max-framerate` `u` | Diagnostics, app presentation |
| 2026-09-15 | Device dict | `latency-class`, `pinned`, `rank`, `busy`, `casting`, `may-ask-for-code`, `manufacturer`, `model`, `protocols` | UI order and labels; `higher-delay` stays authoritative for the "Higher delay" hint |
| 2026-11-29 | Device dict | `routes` `aa{sv}` (Beam route capability keys, docs/beam/routes.md §4), `modes` `as` (`mirror`, `extend`, `window`, `media`) | Capability-probed routes per screen (ADR-060 §2; luma-cast-backends.md §2a) |
| 2026-11-29 | `Connect` options | `endpoint` `s` (`<backend>/<endpoint id>`; `device_id` may be empty) | A Beam route started by luma-nearbyd casts through the endpoint it chose (luma-cast-backends.md §2b) |
| 2026-09-15 | Session | `PrivacyCurtain`, `WindowIds`, `AudioOutput`, `Resolution`, `Framerate`, `Codec`, `HardwareEncoding`, `StartedAt`, `Stats`, `Media` | Indicator, details popover, Settings diagnostics |
| 2026-09-15 | Session | `MediaControl(s, a{sv})` | Media sessions |
| 2026-09-15 | `CodeRequested` mode | `confirm` ("Accept on <device>") | Receivers that ask for acceptance on the TV |
| 2026-09-15 | Error codes | `declined`, `receiver-busy`, `capture-failed`, `app-closed`, `encoder-failed` | Show `ErrorMessage` for codes a client does not know |
| 2026-09-15 | GSettings | `max-framerate` `u`, `hardware-encoding` `b` | Diagnostics |
| 2026-09-15 | Backend endpoint info | `latency-class` (`realtime`, `buffered`, `high`); `mirror-class` is accepted as a synonym | AirPlay `/play` presentation ranks below real-time mirroring and sets `higher-delay` |
| 2026-09-15 | Backends | `googlecast` backend: descriptor `googlecast.backend`, bus `org.projectluma.Cast1.Backend.GoogleCast`, transport `fd`, receiver codecs `h264`, `vp8`, audio `opus`; never prompts. Built on `luma-cast-backend-common` (`luma_cast_backend`) | Google Cast workstream |
| 2026-09-15 | Backends | `airplay` backend: descriptor `airplay.backend`, bus `org.projectluma.Cast1.Backend.AirPlay`, `latency-class` `buffered`, `may-ask-for-code` true. A receiver's code arrives as `AuthRequested(id, "enter", {digits: 4, retry})`, which becomes `CodeRequested("enter", "", 4)`; a wrong code asks again, and three wrong codes end with `code-rejected`. The screen is presented through the counsel-safe `/play` route: `StartStream` repackages the core's H.264 as CMAF parts of a low-latency HLS stream, served only to the receiver's address, then sends `POST /play`. Carries H.264 only; about 1–2 s behind. Built on `luma-cast-backend-common`. Held pending counsel | AirPlay workstream (PR #15, #17) |
| 2026-09-15 | Journal | One `luma-cast` line per cast: `Video encoder for <device>: <element> (hardware\|software): <reason>. Skipped: …`, fields `LUMA_CAST_ENCODER`, `LUMA_CAST_HARDWARE`, `LUMA_CAST_ENCODER_REASON`, `LUMA_CAST_ENCODERS_TRIED`, `LUMA_CAST_RECEIVER_CODECS`. Software fallback is priority 5 (notice) | Vitals, owner testing of VA-API |
| 2026-09-15 | Backends | `miracast` backend (GPL-3.0-or-later, GNOME Network Displays stack): descriptor `miracast.backend`, bus `org.projectluma.Cast1.Backend.Miracast`, protocols `miracast;ms-mice`, transports `fd` and `pipewire`, codec `h264`, audio `aac` (`pcm` when an AAC encoder is installed) | Miracast workstream |
| 2026-09-15 | Backends | `dlna` backend (MPL-2.0): descriptor `dlna.backend`, bus `org.projectluma.Cast1.Backend.DLNA`, transport `fd`, codec `h264`, audio `aac`/`pcm`, `media` true; every endpoint `high-latency` and `latency-class` `high` | DLNA fallback |
| 2026-09-15 | Backend `Capabilities` | `wifi-direct-available` `b`, `wifi-direct-reason` `s` (`no-p2p-device`, `wifi-disabled`, `wifi-direct-busy`, `no-networkmanager`, `starting`), `available` `b`; updated with `PropertiesChanged` | `WifiDirectAvailable` must follow the Wi-Fi Direct device, not the backend: `Available` is also true when only MS-MICE works |
| 2026-09-15 | Backend `Connect` options | `wps-method` `s` (`auto`, `pbc`, `enter`, `show`), Miracast only | Owner diagnostics for receivers that need a PIN (NetworkManager 1.60+) |
| 2026-09-15 | Backend helper | `luma_cast_backend.Backend.connect()` counts only sessions that have not ended against `max-sessions` | A reconnect or the next cast right after a stop was refused with `Busy` for 5 s |

When you add something, add a row here in the same commit as the code and the
normative document, and push `work/luma-cast`.

## Backend registration quick reference

1. Install `/usr/share/luma-cast/backends/<name>.backend`:

   ```ini
   [Backend]
   Name=miracast
   BusName=org.projectluma.Cast1.Backend.Miracast
   Protocols=miracast;ms-mice
   ```

2. Install a D-Bus activation file and a `Type=dbus` user unit with the same
   bus name.
3. Implement `org.projectluma.Cast1.Backend` on `/org/projectluma/Cast1/Backend`.
4. Ship the backend as its own RPM (`luma-cast-<name>`, `Requires: luma-cast`),
   under its own license: GPL stacks such as GNOME Network Displays stay in
   their own process.
5. Test against the loopback harness: `tests/luma-cast/headless/session.sh`
   with `LUMA_CAST_BACKEND_DIRS` pointing at your descriptor. Use a real
   receiver only in the owner test plan.

## Command line (owner testing)

```
luma-cast list [--wait SECONDS]
luma-cast start "<device name or id>" [--mode screen|extend|display|app] [--connector eDP-1]
          [--app-id org.gnome.Nautilus] [--window-id N] [--optimize receiver|local]
          [--audio receiver|local] [--no-cursor] [--max-framerate N] [--wait]
luma-cast change [same options as start, without the device]
luma-cast status [--watch]
luma-cast stop
luma-cast displays | remembered
luma-cast forget|pin|unpin "<device>"
```

While `start --wait` is running, a pairing prompt is answered on the terminal.
