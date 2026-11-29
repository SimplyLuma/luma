# Provenance: Plex cast target

Result: **not shipped**. The protocol surface is clean; the bridge cannot be
tested here, so it is not implemented yet.

## What would be used

- plex.tv PIN linking (`POST https://plex.tv/api/v2/pins`, the person enters
  the code at plex.tv/link, the client reads the token from
  `GET /api/v2/pins/{id}`). Published by Plex for third-party apps.
- The Plex player ("companion") remote-control protocol: GDM discovery
  (UDP 32412/32413), the player's HTTP endpoints (`/resources`,
  `/player/playback/playMedia`, `/player/timeline/subscribe|poll`) and
  timeline reports to the server. Described in Plex's published
  remote-control documentation and implemented by Plex Media Player
  (GPL-2.0, github.com/plexinc/plex-media-player); a Luma implementation
  would be written from that documentation, not copied.

## Review

- Origin and licence: clean. Luma-original MPL-2.0 code from public
  documentation; no Plex code would be copied.
- Keys and identities: none needed. Plex uses an app-chosen
  `X-Plex-Client-Identifier` (random uuid) and `X-Plex-Product`; there is no
  vendor key or client secret. The token would stay in the bridge's state
  directory.
- Confidential material: none found or needed.

## Why it is not shipped

- No test path without a plex.tv account: PIN linking, the plex.tv device
  registration and the server's token checks need a real account, and the
  Plex Media Server is proprietary software that has to be claimed by one.
- Unverified: whether current Plex mobile and TV apps still list
  third-party companion players as cast targets, and which plex.tv
  entitlements (Plex Pass, remote playback rules) apply to them. Shipping
  without seeing a real Plex app cast to it would be a guess.

Revisit with a test plex.tv account and a Plex sender app on the LAN.
