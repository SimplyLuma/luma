# Provenance review: DLNA renderer bridge (Rygel)

ADR-060 requires a written provenance review for third-party receivers: origin,
licence, absence of vendor-confidential material, and every embedded key or
identifier. This covers Rygel as packaged by Fedora (`rygel`), run by the
`dlna` bridge of `luma-beam-in`.

**Result: passes.** Rygel is an independent implementation of the published
UPnP AV specifications, not a reverse-engineered vendor protocol. It embeds no
keys, certificates or vendor identities.

## Origin

| | |
|---|---|
| Upstream | GNOME Rygel, https://gitlab.gnome.org/GNOME/rygel |
| Packaged | Fedora `rygel` 45.2 (Fedora 44, on the Pi 5 TV), Fedora rawhide 46.1 from `download.gnome.org` (SHA-512 `186db4a1...2e726a7`) |
| Libraries | GUPnP, GSSDP and gupnp-av (GNOME, LGPL-2.1-or-later), GStreamer for playback |

## Licence

LGPL-2.1-or-later (code) AND CC-BY-SA-3.0 (artwork), per Fedora. Run unmodified
as a separate process; nothing links into Luma code.

## Protocol and vendor material

- UPnP Device Architecture and the UPnP AV MediaRenderer, AVTransport,
  RenderingControl and ConnectionManager services are published by the Open
  Connectivity Foundation (formerly UPnP Forum) for anyone to implement.
- DLNA guidelines are a members-only specification and certification. Rygel
  follows the parts visible in the UPnP AV protocolInfo fields (DLNA.ORG_PN
  profile names and flags), which are interoperability identifiers, not keys.
  Luma does not claim DLNA certification and does not use the DLNA logo.
- No DRM: DLNA's optional link protection (DTCP-IP) is licensed separately;
  Rygel does not implement it and the bridge plays only unprotected media.
- No embedded keys, certificates or hardware identities. The renderer
  announces itself with the Rygel server string and the name the person set;
  its UDN is a random UUID that Rygel keeps in the bridge state directory.

## How Luma runs it

`luma-beam-in@dlna.service` runs Rygel's Playbin renderer only (every media
server plugin off, its own `XDG_CONFIG_HOME`, `GSETTINGS_BACKEND=memory`) as a
sandboxed user service with no session bus, no keyrings and no home except the
receiver settings. UPnP has no way to ask the person first, so the policy runs
it only in room mode without a room code.

## Proof

Pi 5 TV (aarch64, Fedora 44 Rygel 45.2), room mode: the unit started from the
packaged unit file, a control point on luma-build drove it over the LAN
(SetAVTransportURI, Play, GetTransportInfo `PLAYING`, GetPositionInfo
advancing, Stop) for a Matroska VP8 clip, shown through the compositor's
Wayland socket, and a WAV tone, played through PipeWire's pulse socket.
