---
title: Luma Cast service API
summary: The org.projectluma.Cast1 session bus API the Shell, Settings and apps use to find screens, start and change casts, pair, curtain private moments and read stats.
order: 3
section: Platform
---

# Luma Cast service API (`org.projectluma.Cast1`)

`luma-cast` is the session service behind **Quick Settings › Cast**
([ADR-034](../../decisions/034-luma-cast.md)). It merges every protocol
backend into one device list, remembers devices and their last choices, runs
one cast at a time, captures and composes what is shared, encodes it, and hands
the stream to the backend that speaks the receiver's protocol.

This page is the contract for its clients: the Shell (tile, device menu,
sharing sheet, indicator, pairing and privacy), Settings › Displays › Cast,
and apps through [`luma_appkit.cast`](#kit-api-luma_appkitcast). The internal
interface protocol backends implement is described in
[Luma Cast backends](../../architecture/luma-cast-backends.md).

> **Stability.** Interface version **1**. Names, signatures, state strings and
> error codes on this page are stable. Dictionaries may gain keys and error
> codes may be added within version 1: clients ignore keys they do not know and
> show `ErrorMessage` (always a complete sentence) for a code they do not know.
> A breaking change ships as `org.projectluma.Cast2` beside version 1.

Machine-readable introspection:
`/usr/share/dbus-1/interfaces/org.projectluma.Cast1.xml`
(source `src/luma-cast/data/dbus/org.projectluma.Cast1.xml`).

## Bus names and objects

| What | Value |
| --- | --- |
| Bus | session |
| Well-known name | `org.projectluma.Cast1` (D-Bus activatable) |
| Manager | `/org/projectluma/Cast1`, interface `org.projectluma.Cast1` |
| Sessions | `/org/projectluma/Cast1/sessions/<n>`, interface `org.projectluma.Cast1.Session` |

The service starts on the first call and exits after 60 seconds with no
discovery client and no session. Nothing about casting runs while nobody is
casting or looking for a screen.

## Concepts

- **Device**: one physical screen, however many protocols it speaks. A TV that
  does both Google Cast and AirPlay is one device, named the way the room names
  it. `GetDevices()` lists only devices that are present now; unavailable
  devices never show.
- **Device id**: 16 lowercase hex characters, stable across protocols,
  restarts and reboots.
- **Session**: one screen cast. At most one exists at a time; `Connect` while
  one is live ends the old one first. Media casts from apps
  (`CastMedia`) are separate sessions, one per device.
- **Source** (what is shared):

  | Source | Meaning | Capture |
  | --- | --- | --- |
  | `screen` | Mirror the primary monitor (or `connector`) | Mutter `RecordMonitor` |
  | `extend` | Use the receiver as a separate screen, placed to the right of the primary monitor | Mutter `RecordVirtual` at the receiver's mode |
  | `display` | Share one of several physical monitors (`connector`) | Mutter `RecordMonitor` |
  | `app` | Present one app floating on the person's wallpaper | Mutter `RecordWindow`, composed by the service |

- **Optimize** (`screen` and `display`):
  - `receiver`: the laptop temporarily takes the receiver's aspect and
    resolution (its nearest supported mode), so the receiver is filled. The
    exact previous display configuration is restored on stop, on disconnect,
    and if the service crashes or is killed.
  - `local`: the laptop is left alone; the receiver shows it letterboxed.
- **Audio**: `receiver` plays sound on the receiver through a PipeWire output
  named after the device, which becomes the default output while casting;
  `local` leaves sound where it is.

## Manager interface `org.projectluma.Cast1`

### Properties

| Property | Type | Meaning |
| --- | --- | --- |
| `Discovering` | `b` | At least one client holds discovery open |
| `Session` | `o` | The live screen session, `/` when idle |
| `WifiDirectAvailable` | `b` | This machine has a Wi-Fi Direct capable device, Wi-Fi is on and `allow-wifi-direct` is true |
| `Version` | `u` | `1` |
| `Capabilities` | `as` | What this machine can do now: `screen`, `extend`, `display` (more than one monitor), `app`, `audio`, `media`, `hardware-encoding` |

### Methods

#### `StartDiscovery() → ()` / `StopDiscovery() → ()`

Reference-counted per caller. Call `StartDiscovery` when the device menu
opens and `StopDiscovery` when it closes. A caller's references are dropped
when it leaves the bus. Devices arrive through `DevicesChanged` as they are
found, usually within one to three seconds for network receivers and up to ten
seconds for Wi-Fi Direct. Wi-Fi Direct scanning is included when
`WifiDirectAvailable` is true.

#### `GetDevices() → (aa{sv} devices)`

Present devices, already in display order (see [Device order](#device-order)).

#### `Connect(s device_id, a{sv} options) → (o session)`

Starts a screen session and returns at once with the session in `connecting`.
Missing options come from the device's `last-choices`, then from the defaults,
so a second cast to the same screen is `Connect(id, {})`.

| Option | Type | Default | Meaning |
| --- | --- | --- | --- |
| `source` | `s` | `screen` | `screen`, `extend`, `display`, `app` |
| `connector` | `s` | primary monitor | Monitor connector for `display` (and `screen`), e.g. `eDP-1` |
| `app-id` | `s` | — | For `app`: desktop app id without `.desktop`. The service shares that app's focused (else most recent) normal window and follows its other windows and dialogs |
| `window-ids` | `at` | — | For `app`: Mutter window ids (`MetaWindow.get_id()`) the person picked. The first is presented; the others are followed when they take focus |
| `optimize` | `s` | `local` | `receiver` or `local` |
| `audio` | `s` | GSettings `default-audio` | `receiver` or `local` |
| `cursor` | `b` | `true` | Draw the pointer into the stream |
| `max-framerate` | `u` | receiver's best, at most GSettings `max-framerate` | |

`app` needs `app-id` or `window-ids`. Errors: `NotFound`, `NotSupported`
(the device cannot take that source), `InvalidArgument`, `PermissionDenied`
(see [Access](#access)).

#### `ForgetDevice(s device_id) → ()`

Drops the device's history and last choices and asks its backends to delete
pairing credentials from the keyring. A present device stays listed as nearby.

#### `SetPinned(s device_id, b pinned) → ()`

Addition for Settings: pinned devices are listed first.

#### `GetRememberedDevices() → (aa{sv} devices)`

Addition for Settings › Displays › Cast: every remembered device, present or
not, with the device keys below plus `present` `b`.

#### `CastMedia(s device_id, a{sv} media) → (o session)`

Addition for apps (`luma_appkit.cast`): the receiver plays media itself, no
mirroring. The returned session has `Source` `media`, `CapturedConnectors`
empty, and never affects the screen `Session` property.

| Key | Type | Meaning |
| --- | --- | --- |
| `uri` | `s` | `http`/`https` URL the receiver can reach, or `file://` (unsandboxed callers only) |
| `fd` | `h` | A readable, seekable file instead; served to the receiver on the local network at a single-use address for the life of the session |
| `mime-type` | `s` | e.g. `video/mp4` |
| `title` / `subtitle` | `s` | Shown on the receiver |
| `artwork-uri` | `s` | `http`/`https` image |
| `position` | `x` | Start, microseconds |
| `autoplay` | `b` | Default `true` |

### Signals

#### `DevicesChanged(aa{sv} added_or_changed, as removed_ids)`

Full dictionaries for devices that appeared or changed, and ids that went away.
After any change the complete order is `GetDevices()`; each dictionary also
carries `rank` so a client can re-sort without a call.

### Device dictionary

| Key | Type | Meaning |
| --- | --- | --- |
| `id` | `s` | Stable device id |
| `name` | `s` | "Conference Room B", never a protocol |
| `kind` | `s` | `tv`, `speaker-display`, `computer`, `conference-room`, `projector`, `unknown` (streaming sticks report `tv`) |
| `recent` | `b` | Cast to within the last 30 days |
| `last-used` | `x` | Unix microseconds, 0 if never |
| `direct` | `b` | Needs Wi-Fi Direct ("Connects directly") |
| `higher-delay` | `b` | Only a delayed protocol reaches it: `latency-class` is not `realtime` |
| `latency-class` | `s` | Addition: `realtime` (mirroring, well under a second), `buffered` (a player about 1–2 s behind, e.g. AirPlay presentation while true AirPlay mirroring is unavailable), `high` (DLNA, several seconds). The best class of any protocol that reaches the device |
| `capabilities` | `as` | Subset of `screen`, `extend`, `display`, `app`, `audio`; plus `media` when it can play media itself |
| `native-width` / `native-height` | `i` | Receiver's native mode, 0 until known (many receivers report it only once connected) |
| `last-choices` | `a{sv}` | `source`, `optimize`, `audio`, `app-id`, `connector` of the last cast |
| `pinned` | `b` | Addition |
| `rank` | `u` | Addition: position in display order, 0 first |
| `busy` | `b` | Addition: in use by someone else |
| `casting` | `b` | Addition: this machine is casting to it |
| `may-ask-for-code` | `b` | Addition: pairing may request a code |
| `manufacturer` / `model` | `s` | Addition, may be empty |
| `protocols` | `as` | Addition, diagnostics only, best first: `googlecast`, `airplay`, `ms-mice`, `miracast`, `dlna` |

### Device order

1. Pinned, by name.
2. Recent, most recently used first.
3. Nearby, by name (locale collation), so the list does not reshuffle while the
   menu is open.

A device changes group only when the person pins it or casts to it, never
because another protocol found it later.

## Session interface `org.projectluma.Cast1.Session`

### Properties

| Property | Type | Meaning |
| --- | --- | --- |
| `DeviceId` | `s` | |
| `DeviceName` | `s` | For "Casting to Conference Room B" |
| `DeviceKind` | `s` | As the device `kind` |
| `State` | `s` | `connecting`, `pairing`, `streaming`, `reconnecting`, `ended` |
| `Source` | `s` | `screen`, `extend`, `display`, `app` (`media` for `CastMedia`) |
| `Connector` | `s` | Monitor shared by `screen`/`display`; the virtual monitor for `extend` |
| `AppId` | `s` | For `app` |
| `Optimize` | `s` | `receiver` or `local` |
| `Audio` | `s` | `receiver` or `local` |
| `ErrorCode` | `s` | Empty unless the session ended with an error |
| `ErrorMessage` | `s` | Complete, localized sentence saying what to do |
| `CapturedConnectors` | `as` | Every monitor connector whose pixels reach the receiver, including the virtual `extend` monitor. Empty for `app`. The Shell hides banners on these |
| `PrivacyCurtain` | `b` | Addition: the curtain is up |
| `WindowIds` | `at` | Addition: for `app`, the window presented now first, then the others followed |
| `AudioOutput` | `s` | Addition: PipeWire `node.name` of the session's sound output, empty for `local` |
| `Resolution` | `(uu)` | Addition: stream size |
| `Framerate` | `d` | Addition |
| `Codec` | `s` | Addition: `h264`, `vp8`, `vp9`, or `raw` (the backend encodes) |
| `HardwareEncoding` | `b` | Addition |
| `StartedAt` | `x` | Addition: Unix µs when the first frame reached the backend, 0 before |
| `Stats` | `a{sv}` | Addition, see [Stats](#stats) |
| `Media` | `a{sv}` | Addition, `media` sessions: `state` (`buffering`, `playing`, `paused`, `idle`), `position` `x`, `duration` `x`, `volume` `d` |

### States

```text
connecting ─▶ pairing ─▶ connecting ─▶ streaming ⇄ reconnecting
     └────────────┴─────────────┴────────────┴──────────┴──▶ ended
```

| State | Meaning | Shell shows |
| --- | --- | --- |
| `connecting` | Reaching the receiver, or starting capture and the encoder | "Connecting to <device>…" |
| `pairing` | A `CodeRequested` prompt is open | The code dialog |
| `streaming` | Frames are reaching the receiver | Indicator with Stop |
| `reconnecting` | Connection or backend lost; retrying for up to 20 seconds | "Reconnecting…" |
| `ended` | Final. `ErrorCode` empty for a normal stop | The error sentence once, if any |

`Ended` is emitted when the state becomes `ended`; the object is removed 10
seconds later.

### Methods

#### `Change(a{sv} options) → ()`

Switches `source`, `connector`, `app-id`, `window-ids`, `optimize` or
`audio` **without reconnecting**. The receiver keeps its connection; a switch to
or from `extend` changes the stream size, which some receivers show as a
brief black frame. Changes are remembered as the device's `last-choices`.

#### `Stop() → ()`

Always works, in any state, and never waits on the receiver. Displays and sound
are restored before it returns; the backend disconnects in the background.
The session ends with an empty `ErrorCode`.

#### `SubmitCode(s code) → ()`

Answers `CodeRequested` mode `enter`. A wrong code produces a new
`CodeRequested` (the Shell says "That code didn't match"); after the
receiver's attempt limit the session ends with `code-rejected`.

#### `CancelPairing() → ()`

Closes a pairing prompt of any mode and ends the session with an empty
`ErrorCode`.

#### `SetPrivacyCurtain(b active, s reason) → ()`

The Shell calls this with `true` **before** it shows one of its modal password
dialogs (polkit, keyring, network secrets, the unlock dialog) and with `false`
after the dialog is gone. `reason` is for the journal only (`polkit`,
`keyring`, `network-secrets`, `unlock`).

- While active, every outgoing frame is replaced by a composed curtain: the
  person's wallpaper, a lock glyph and "Paused for privacy". Audio keeps
  flowing.
- The call returns only after the curtain is in the compositor, so no frame
  produced after the reply contains the screen. Frames captured before the call
  are unaffected, which is why the Shell must await the reply before mapping
  the dialog.
- Calls nest per caller: each `true` needs a `false`.
- **Watchdog:** the curtain is held by the calling bus name. When that name
  leaves the bus (the Shell crashed or restarted, which also destroys the
  dialog), its holds are dropped.
- Works for every source, including `app`, and costs nothing when inactive.

#### `MediaControl(s action, a{sv} arguments) → ()`

Addition, for `media` sessions: `play`, `pause`, `seek` (`position` `x`),
`volume` (`level` `d`).

### Signals

#### `CodeRequested(s mode, s code, u digits)`

| Mode | `code` | `digits` | Dialog |
| --- | --- | --- | --- |
| `enter` | empty | Expected length | "Enter the code shown on <device>", answered with `SubmitCode` |
| `show` | The code | Its length | "Enter this code on <device>"; closes when `State` leaves `pairing` |
| `confirm` | empty | 0 | Addition: "Accept on <device>"; only Cancel (`CancelPairing`); closes when `State` leaves `pairing` |

#### `Ended(s error_code, s message)`

Once, when the state becomes `ended`. `error_code` is empty for a normal stop.

### Error codes

`ErrorCode`/`Ended` codes and their English source messages (`<device>`
and `<network>` filled in):

| Code | Message |
| --- | --- |
| `no-answer` | "<device> didn't answer. Make sure it's on and connected to this network." |
| `code-rejected` | "<device> didn't accept the code. Try again." |
| `wifi-direct-busy` | "Wi-Fi Direct isn't available while this network is in use; Luma will reconnect when you stop." |
| `wifi-direct-disabled` | "Casting to <device> needs Wi-Fi Direct, which is turned off or not available on this computer." |
| `lost-connection` | "The connection to <device> was lost." |
| `backend-failed` | "Casting to <device> stopped unexpectedly. Try again." |
| `unsupported-source` | "<device> can't show this. Try sharing the entire screen." |
| `locked` | "Casting stopped when the screen locked." |
| `declined` | Addition: "<device> declined the request." |
| `receiver-busy` | Addition: "<device> is showing something else. Stop it there, then try again." |
| `capture-failed` | Addition: "Luma couldn't capture the screen." |
| `app-closed` | Addition: "The app you were sharing was closed." |
| `encoder-failed` | Addition: "Luma couldn't encode video for <device>." |

A failure to change the laptop's display for `optimize` `receiver` does not
end the session: it continues letterboxed, `Optimize` reads `local`, and the
journal records why.

D-Bus method errors: `org.projectluma.Cast1.Error.NotFound`, `.NotSupported`,
`.InvalidArgument`, `.PermissionDenied`, `.Unavailable` (no backend can
reach the device now), `.Busy` (a backend is at its session limit), `.Failed`.

### Stats

All keys optional:

| Key | Type | Meaning |
| --- | --- | --- |
| `framerate` | `d` | Frames handed to the backend per second, last second |
| `frames-dropped` | `t` | Frames dropped before encoding since start |
| `bitrate` | `u` | Encoder target, bits per second |
| `sent-bitrate` | `u` | Measured by the backend |
| `latency-ms` | `u` | Capture to encoded frame handed to the backend |
| `receiver-latency-ms` | `u` | Reported by the receiver protocol |
| `round-trip-ms` | `u` | Network round trip |
| `packet-loss` | `d` | Fraction, 0–1 |
| `encoder` | `s` | e.g. `vah264lpenc`, `vp8enc` |
| `cpu-percent` | `d` | Service CPU, percent of one core |
| `audio-offset-ms` | `i` | Audio delay applied for A/V sync |

## Settings

GSettings schema `org.projectluma.cast` (path `/org/projectluma/cast/`),
shipped by `luma-cast`:

| Key | Type | Default | Meaning |
| --- | --- | --- | --- |
| `silence-notifications` | `b` | `true` | Read by the Shell: no banners while casting |
| `default-audio` | `s` | `'receiver'` | `receiver` or `local` |
| `allow-wifi-direct` | `b` | `true` | Allow devices that need Wi-Fi Direct |
| `max-framerate` | `u` | `60` | Diagnostics: ceiling for every cast |
| `hardware-encoding` | `b` | `true` | Diagnostics: use VA-API when available |

Remembered and pinned devices and each device's last choices live in
`$XDG_STATE_HOME/luma-cast/devices.json`, written atomically. It holds names,
merge identifiers (MAC addresses, protocol ids) and choices. Pairing secrets
are in the keyring, stored by backends.

## Privacy and safety

Ownership follows the rulings recorded with ADR-034's build:

- **Notifications belong to the Shell.** While a session is not `ended` and
  `silence-notifications` is on, the Shell draws no banners on
  `CapturedConnectors` as runtime state only. The service never writes
  `org.gnome.desktop.notifications`, so a crash cannot leave Do Not Disturb on.
- **Lock screen:** the service ends every session with `locked` when
  `org.gnome.ScreenSaver` becomes active or logind locks the session.
- **Password prompts:** the Shell raises `SetPrivacyCurtain` (above).
- **Journal:** one line when a session starts streaming and one when it ends,
  `SYSLOG_IDENTIFIER=luma-cast`, fields `LUMA_CAST_SESSION`,
  `LUMA_CAST_DEVICE` (name), `LUMA_CAST_PROTOCOL`, `LUMA_CAST_SOURCE`,
  `LUMA_CAST_RESULT`, `LUMA_CAST_DURATION_S`. Never window titles, URLs or
  content. `journalctl --user -t luma-cast`.
- **Display restore:** before changing a monitor mode for `optimize`
  `receiver`, the service writes the exact configuration to
  `$XDG_RUNTIME_DIR/luma-cast/display-restore.json` and hands it to a guard
  process. If the service exits for any reason, including `SIGKILL`, the guard
  applies it back; the unit's `ExecStopPost` and the next service start do the
  same if the guard is gone too. A restore only applies while the same monitors
  are connected.
- **Virtual monitors** for `extend` belong to the capture connection, so Mutter
  removes them if the service dies.

## Access

| Caller | Allowed |
| --- | --- |
| Unsandboxed session processes (the Shell, Settings, native apps) | Everything |
| Flatpak apps with `--talk-name=org.projectluma.Cast1` | `StartDiscovery`, `StopDiscovery`, `GetDevices`, `DevicesChanged`, `CastMedia` with `http`/`https` `uri` or `fd`, and `Stop`/`MediaControl` on media sessions they started. Everything else is `PermissionDenied`; sandboxed apps share screens through the ScreenCast portal |

## Kit API (`luma_appkit.cast`)

For apps written with the Python kit (Apache-2.0). The classes are GObjects
wrapping this D-Bus API and work unchanged in a Flatpak with
`--talk-name=org.projectluma.Cast1`. Without Luma Cast,
`CastController.available` is `False`; hide the Cast button.

```python
from gi.repository import Gio
from luma_appkit import cast

controller = cast.CastController()
controller.connect("notify::media-devices", on_devices)
controller.start_discovery()                   # while your picker is open
...
device = controller.media_devices[0]           # cast.CastDevice
session = controller.cast_media(device, file=Gio.File.new_for_path(path),
                                title="Holiday", mime_type="video/mp4")
session.connect("notify::state", on_state)     # cast.CastSession
session.pause(); session.seek(30_000_000); session.stop()
controller.stop_discovery()
```

`cast.CastButton` is a ready-made button for a header or island: it hides
itself when no media-capable screen is present, opens a device menu, starts
and stops discovery with the menu, and emits `device-chosen(device)`.
