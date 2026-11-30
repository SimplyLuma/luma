# Provenance: Jellyfin cast target

Bridge: `luma-beam-in-jellyfin` (`src/luma-beam-in/luma_beam_in/bridges/jellyfin.py`,
`luma_beam_in/media/jellyfin.py`, `luma_beam_in/media/mpv.py`).
Result: **passes**. Ships.

## Origin

- Luma-original code (MPL-2.0), written against the Jellyfin server's public
  API: the OpenAPI description served by every server (`/api-docs`,
  api.jellyfin.org) and the server's own source (github.com/jellyfin/jellyfin,
  GPL-2.0) for the WebSocket message names (`Play`, `Playstate`,
  `GeneralCommand`, `ForceKeepAlive`, `KeepAlive`) and the UDP discovery probe
  (`Who is JellyfinServer?`, port 7359).
- No code is copied from the server or from other clients.
  jellyfin-mpv-shim (GPL-3.0) is prior art for "a remote-controllable client
  that plays in mpv"; none of its code is used.
- Nothing is reverse-engineered: Jellyfin is a free-software project whose API
  is published for third-party clients.

## Runtime dependencies (Fedora, x86_64 and aarch64)

| Package | Licence | Use |
|---|---|---|
| mpv | GPL-2.0-or-later and LGPL-2.1-or-later | player, separate process over JSON IPC |
| python3-websocket-client | Apache-2.0 | server WebSocket (imported) |
| python3 stdlib | PSF-2.0 | HTTP, UDP discovery, IPC |

mpv runs as a separate process (no linking). websocket-client's Apache-2.0
is compatible with MPL-2.0 for import.

## Keys, identities, confidential material

- No vendor keys, certificates or client secrets: Jellyfin has none.
- Client identity: `Client="Luma Beam"`, a random per-install `DeviceId`
  (uuid4, state directory) and the receiver's display name. It never claims to
  be another client.
- Sign-in is Quick Connect: the bridge shows a code, the person approves it
  from their own account in a Jellyfin app. The resulting access token is kept
  in the bridge's state directory (`jellyfin.json`, mode 0600); the bridge has
  no session bus and no access to Luma keys or the Secret Service.

## Admission (ADR-060 section 3 In, ADR-059 section 6)

`account`: the bridge acts only for the account that approved the code, on
the server in `[jellyfin] server=`. LAN discovery is used only in room mode
without a room code: outside it, a forged discovery reply could point the
screen at a server someone else controls. Which users on that server may
cast is the server's own remote-control policy.
