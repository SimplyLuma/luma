# luma-beam-in

Beam's cast-in bridges (ADR-060 section 3, In): Luma receives from other
ecosystems through separate, sandboxed processes that never see Luma keys
(ADR-059 section 6).

| Bridge | Receiver | Admission outside room mode |
|---|---|---|
| airplay | UxPlay (Fedora `uxplay`) | PIN shown on screen per new sender |
| dlna | Rygel Playbin renderer (Fedora `rygel`) | none possible: room mode only |
| youtube | Luma lounge screen (`luma_beam_in.ytlounge`), Fedora `mpv` + `yt-dlp` | YouTube "Link with TV code" code shown on screen |
| jellyfin | Jellyfin cast target playing in mpv (Fedora `mpv`) | the person's own account (Quick Connect code shown on screen) |
| spotify | librespot (`librespot`, Luma package) | the person's own account (`spotify-sign-in`) |

## Runtime

`luma-beam-in@<bridge>.service` (user unit, `luma-beam-in.target`) runs
`luma-beam-in exec <bridge>`. `ExecCondition` skips a bridge that the receiver
settings do not allow. The unit removes the session bus, keyrings and home, and
gives the bridge its state directory, the network, and the display and audio
sockets.

Receiver settings come from `/usr/share/luma/beam/receiver.conf`,
`/etc/luma/beam/receiver.conf` and `~/.config/luma/beam/receiver.conf` (later
wins) until luma-nearbyd serves them. `luma-beam-in status` prints the decision
for each bridge:

- reach Nobody (the default): every bridge is off;
- TV posture with reach unset: room mode, every bridge advertises and admits
  without asking;
- room mode with a room code: code-capable bridges ask for the room code,
  account bridges take the person's own account only, DLNA is off;
- any other reach: code-capable bridges ask for a code shown on screen,
  account bridges take the person's own account only, DLNA is off.

Bridges write state to `$XDG_RUNTIME_DIR/luma-beam-in/<bridge>.json` and events
to `.../events`; `luma-beam-in-notify.path` shows codes as notifications until
the approval card (stream U) and luma-nearbyd take them over.
`luma-beam-in-settings.path` restarts the bridges when a decision changes.

Jellyfin: set `[jellyfin] server=` in receiver.conf (LAN discovery only in
room mode without a room code). The bridge shows a Quick Connect code; approve
it in a Jellyfin app (Settings > Quick Connect) and this screen appears in the
app's cast menu. Media plays direct (`static=true`) in mpv. Plex: not shipped,
see `docs/beam/provenance/plex.md`.

Provenance reviews: `docs/beam/provenance/`.
