# Provenance review: YouTube lounge receiver (luma-beam-in youtube bridge)

ADR-060 sections 3 (In) and 5.2; ADR-059 section 6.

## Verdict

Ships. The receiver is Luma-original code under MPL-2.0. It uses no Google Cast
receiver, no device keys or certificates, and no vendor-confidential material,
and it identifies itself as Project Luma / Luma Beam.

## What it is

`luma_beam_in.ytlounge` registers a YouTube "lounge screen", the same role
YouTube's TV apps take. YouTube senders (the phone apps, youtube.com) pair
with a lounge screen and send playback commands through YouTube's servers.
Playback runs locally in mpv, and yt-dlp resolves the streams.

| Part | Origin | Licence |
|---|---|---|
| `luma_beam_in/ytlounge/` (pairing, bind channel, commands, DIAL/SSDP) | written for Luma | MPL-2.0 |
| `luma_beam_in/bridges/youtube.py` | written for Luma | MPL-2.0 |
| mpv | Fedora package `mpv` (x86_64, aarch64) | GPL-2.0-or-later AND LGPL-2.1-or-later (plus BSD/ISC/MIT parts) |
| yt-dlp | Fedora package `yt-dlp` (noarch) | Unlicense |

mpv and yt-dlp run as separate processes from Fedora packages. No code is
linked or copied, so the MPL-2.0 packaging is unaffected.

## Protocol sources

The wire format was taken from two independent open-source receivers. They
were read only as references, and no code was copied:

- yt-cast-receiver, Patrick Kan, MIT (https://github.com/patrickkfkan/yt-cast-receiver)
- plaincast, Ayke van Laethem, BSD-2-Clause (https://github.com/aykevl/plaincast)

The DIAL server follows the public DIAL 2.x specification. A test-only sender,
pyytlounge (GPL-3.0, PyPI), was used in a throwaway venv to prove the bridge.
It is not shipped.

## Keys, identities, authentication

- **No keys.** The lounge pairing endpoints (`generate_screen_id`,
  `get_lounge_token_batch`, `get_pairing_code`, `register_pairing_code`) and
  the `bc/bind` channel take no API key, client secret or certificate. Every
  token is issued to this screen at run time and kept only in the bridge's
  state directory (mode 0600).
- **Not Google Cast.** There is no Cast V2 channel, no Cast device
  authentication (no device certificate, no signed challenge) and no mDNS
  `_googlecast._tcp` advertisement. Cast senders see no Cast device.
- **Honest identity.** The screen registers with app name `luma-beam`, brand
  `Project Luma` and model `Luma Beam`. The DIAL description names Project Luma
  and Luma Beam. `clientName=TVHTML5` names the protocol client kind (YouTube's
  HTML5 TV client), not a device. The screen never presents another vendor's
  hardware identity.
- **Screen id is a credential.** Anyone with the screen id can obtain a lounge
  token, so it is never advertised: DIAL hands out only the app state, and
  pairing goes through a code.

## Admission (ADR-059 section 6)

- **Room mode without a room code** (`open_lan`): a DIAL server and SSDP
  responder expose only the YouTube app. A sender on the LAN POSTs a pairing
  code, and the screen registers it.
- **Every other reach that runs:** no DIAL and no SSDP. A sender links only
  with the 12-digit "Link with TV code" code shown on this screen. A 4-digit
  room code cannot replace YouTube's own code.
- Linking is permanent per screen, like a saved device after a one-time code.
  Open mode and code mode use separate screen identities, so phones linked
  while the room was open get no access once a code is required. Removing the
  bridge's state directory unlinks every sender.
- The bridge runs without the session bus, keyrings or home
  (`luma-beam-in@.service`).

## Residual notes

- The lounge API is undocumented and can change. When it breaks, the bridge
  stops pairing. Nothing else is affected.
- YouTube Music's lounge theme (`m`) is not registered yet.
- Fedora updates yt-dlp often. Stream extraction depends on that package
  staying current.
