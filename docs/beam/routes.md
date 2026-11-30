# Beam routes: the plug-in interface

Status: version 1, contract. Owner: `luma-nearbyd` (host side); each route its own side.
Decision: [ADR-060 §2](../decisions/060-casting-beam.md). Introspection:
`src/luma-nearbyd/data/dbus/org.projectluma.Beam1.Route.xml`. Client API: [api.md](api.md).

A **route** speaks one family of screen protocols. luma-nearbyd owns the screen table,
merging, probing order, route choice, sessions, approvals, receiver settings and the UI API.
Routes run as separate sandboxed processes, so a crash in a protocol stack never takes down
the screen list or a Beam session, and each route keeps its upstream licence.

`luma-cast`'s backends (ADR-034) become routes; `org.projectluma.Cast1` stays as a
compatibility API until the Shell and Settings use Beam1. The native Beam route (Luma to
Luma) is built into luma-nearbyd and follows the same rules internally.

## 1. Descriptor and process

Each route installs `/usr/share/luma-nearbyd/routes/<name>.route` (GKeyFile):

```ini
[Route]
Name=googlecast
BusName=org.projectluma.Beam1.Route.googlecast
Exec=/usr/libexec/luma-cast-googlecast
# out: Luma sends; in: Luma receives (cast-in bridges)
Direction=out
# beam | native | receiver-app | media  (ADR-060 §2 order 1-4)
Class=native
# Order inside a class; lower first
Priority=10
Protocols=googlecast
Modes=mirror;media
```

- The route also installs a D-Bus activation file for `BusName` with
  `SystemdService=luma-nearby-route-<name>.service`, and that user unit is its sandbox
  (§5). luma-nearbyd starts routes by activating `BusName` when discovery starts or a cast
  needs one, and lets idle routes exit (a route may exit after 60 s with no discovery and no cast).
- luma-nearbyd accepts a route only when the owner of `BusName` runs the descriptor's
  `Exec` (checked through `/proc/<pid>/exe` of the connection's credentials) and the
  descriptor is in `/usr/share` (or `/etc/luma-nearbyd/routes` for root-installed local routes).
  Route-host calls from any other process get `PermissionDenied`.
  An interpreted route (`python3` or `gjs` running the `Exec` script as its first
  non-option argument) passes the same check. Descriptors with a `BusName` outside
  `org.projectluma.Beam1.Route.`, a relative `Exec`, or `Name=beam` are ignored (`beam` is
  built into luma-nearbyd). `LUMA_NEARBYD_ROUTES=<dir>` in the service's own environment
  replaces both descriptor directories (tests).
- A route that loses its bus name ends its casts (`route-error`); luma-nearbyd restarts it
  with backoff (1 s, 5 s, 30 s, then on the next discovery).

## 2. Discovery: reporting screens

`StartDiscovery(options)` / `StopDiscovery()`; `options` carries `"purpose"` s and
`"lan_only"` b. While discovering, the route emits `ScreensChanged(added_or_changed,
removed_ids)`; `GetScreens()` returns its current list. Each entry:

| Key | Type | Meaning |
| --- | --- | --- |
| `endpoint_id` | s | Route-local id, stable while the screen is reachable (**required**) |
| `name` | s | Name the screen announces (**required**) |
| `kind` | s | As in api.md §5.1; `other` if unknown |
| `model`, `manufacturer` | s | When announced |
| `identifiers` | as | Typed identifiers for merging (§3) (**required**, may be empty) |
| `addresses` | as | IP addresses the route reaches it on |
| `available` | b | Reachable now (default true) |
| `reason` | s | When not available |
| `modes_hint` | as | Modes likely without a probe (from discovery records alone) |

## 3. Merging into one entry per screen

Identifiers are `type:value`, lower case:

| Type | Strength | Example |
| --- | --- | --- |
| `mac` | strong | `mac:a4:77:33:12:9e:01` (Wi-Fi or Ethernet, from TXT, IEs or ARP) |
| `p2p-mac` | strong | Wi-Fi Direct device address |
| `uuid` | strong | `uuid:…` as announced (UPnP UDN, DIAL, Cast `id`, AirPlay `pi`) |
| `airplay-id` | strong | AirPlay `deviceid` |
| `serial` | strong | `serial:<manufacturer>/<serial>` |
| `nearby` | strong | `nearby:nd-…` (Luma device id) |
| `hostname` | weak | mDNS host name |
| `ip` | weak | Current address |

Two route entries are the same screen when they share a strong identifier, or share an
`ip` and their names match after normalising (case, punctuation, trailing model or
protocol words such as "(AirPlay)", "[TV]"). luma-nearbyd keeps the merge and its
`scr-` id in its cache so a screen keeps its id and preferences across restarts. A route
must report every identifier it knows; wrong merges are worse than duplicates, so a route
never invents an identifier from a name. `nearby:` identifiers are dropped from plug-in routes'
entries: only the built-in `beam` route, which has the verified key, claims a Luma device.
An entry that shares strong identifiers with two screens merges them; the older id stays.
Screens unseen for 90 days leave the cache unless pinned.

## 4. Capability probes and route choice

`Probe(endpoint_id, options)` returns what the route can do with that screen now
(`options`: `"timeout_ms"` u, default 3000). It may contact the screen. Keys:

| Key | Type | Meaning |
| --- | --- | --- |
| `modes` | as | `mirror`, `extend`, `window`, `stage`, `media` |
| `video_codecs` | as | `h264`, `hevc`, `av1`, `vp9` |
| `max_width`, `max_height`, `max_fps` | u | Best the screen accepts |
| `audio` | b | Carries audio |
| `audio_codecs` | as | `opus`, `aac`, `lpcm` |
| `input` | as | `pointer`, `keyboard`, `touch`, `remote` (back-channel) |
| `pairing` | s | `none`, `pin` (one-time PIN shown on the screen), `code` (Luma code), `room-code`, `homekit`, `confirm` (the screen asks its owner) |
| `latency` | s | `low` (< 100 ms), `normal`, `high` (buffered media) |
| `hdr` | b | |
| `ready` | b | Probe succeeded; false with `reason` when it failed |
| `reason` | s | `unreachable`, `refused`, `unsupported`, `timeout` |

luma-nearbyd caches probe results per screen and route for 24 hours, refreshed in the
background when the panel opens. For each mode it picks the first route that supports it
in **class order** `beam`, `native`, `receiver-app`, `media` (ADR-060 §2), then by
`Priority`, then by better `latency`. A per-screen `route` preference overrides the choice
when that route supports the mode.

## 5. Sandbox

Each route unit runs with at least:
`NoNewPrivileges=yes`, `ProtectSystem=strict`, `ProtectHome=read-only` (or `tmpfs`
when the route reads no files), `PrivateTmp=yes`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6`
(plus `AF_NETLINK` for Wi-Fi Direct), `RestrictNamespaces=yes`, `LockPersonality=yes`,
`MemoryDenyWriteExecute=yes` unless a JIT is needed, `SystemCallFilter=@system-service`,
and a `StateDirectory`/`CacheDirectory` of its own for pairing records. A route never
gets the Secret Service, Luma keys or another route's files. Routes needing the system
bus (NetworkManager, Avahi, BlueZ) say so in their unit.

## 6. Casting (out routes)

`Start(endpoint_id, mode, options) → cast_id` starts a cast. `options` are the
api.md §5.2 options luma-nearbyd forwards (`monitor`, `window`, `uri`, `fd`, `audio`,
`allow_input`, `max_height`, `max_fps`), plus `video_codec` s and `hidden_windows`
handling, which is always on: a route captures through Mutter ScreenCast (or the
engine) and never bypasses ADR-053.

The route owns its media path. luma-cast backends keep luma-cast's capture, composition
and encoding; a receiver-app or browser route that wants Luma's engine calls
`RouteHost.OpenEngine(cast_id, options)` and gets an fd, never a key.

The route reports progress with `CastChanged(cast_id, state, details)` using
`Beam1.Session` states: `connecting`, `needs-code` (`details["code_kind"]` = `pin`,
`room-code`, `homekit`), `starting`, `active`, `paused`, `ended` (`details["reason"]`
from api.md's end reasons, `details["message"]`). `details["stats"]` (a{sv}) and
`details["media_status"]` (a{sv}) ride on `active` updates, at most once a second.

`Control(cast_id, action, arguments)`: `pause`, `resume`, `update` (same keys as
`Session.Update`), `submit-code` (`code` s), `media` (`media_action` s and its arguments),
`input` (`allowed` b). `Stop(cast_id, reason)` ends it; the route answers with
`CastChanged(..., "ended", ...)`.

## 7. Cast-in routes (bridges)

`Direction=in` routes (AirPlay receiver, YouTube lounge, Spotify Connect, DLNA renderer,
Plex/Jellyfin; stream I) make Luma a receiver for other vendors' senders.

- luma-nearbyd calls `SetReceiverSettings({enabled, name, reach, room_mode})` at start
  and on every change. A bridge advertises only while `enabled` and `reach` is not
  `nobody`; with `my-devices` or `contacts` it advertises only if its protocol can
  authenticate the sender, otherwise not at all. It uses `name` as its announced name.
- A sender arrives: the bridge calls `RouteHost.RequestApproval(request)` with the
  api.md §5.3 request keys it knows (`sender_name`, `mode`, `route`, `audio`), `verified`
  false, and waits for `ApprovalDecided(request_id, allow|deny|timeout)`. In room mode the
  host answers `allow` at once.
- Once playing, `RouteHost.IncomingStarted(cast_id, info)` gives the cast a session object
  so the island shows it with Stop; the host ends it with `Route.Stop(cast_id, reason)`, and
  the bridge reports `CastChanged(cast_id, "ended", …)` when the sender stops.
- Bridges render through their own player in the session (Wayland), honour the
  receiver's volume, and never see Luma keys or the Nearby trust store.

## 8. Writing a route

Reference implementation: the loopback route in `src/luma-nearbyd/tests/` (a small
process implementing `Beam1.Route` for the integration tests). A route's tests run against
it with a private session bus (`dbus-run-session`).
