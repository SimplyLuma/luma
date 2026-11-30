# Provenance review: AirPlay receiver bridge (UxPlay)

ADR-060 requires a written provenance review before a reverse-engineered
implementation ships: origin, licence, absence of vendor-confidential material,
and every embedded key or identifier. This covers UxPlay as packaged by Fedora
(`uxplay`), which the AirPlay bridge of `luma-beam-in` ran.

**Result: fails. The AirPlay bridge is not shipped.** UxPlay cannot receive
without FairPlay, and its FairPlay code embeds key material and white-box
tables taken from Apple's FairPlay implementation, plus replayed Apple
handshake messages. That is vendor key material extracted from Apple software,
which ADR-060 rules out.

## Origin

| | |
|---|---|
| Upstream | https://github.com/FDH2/UxPlay |
| Release | `v1.73.7`, commit `df67c212a433cf6dda3676dd40c097900d24e645` (4 Sep 2026) |
| Fedora | `uxplay` 1.73.7, `Source:` the upstream tag archive, SHA-512 `269efad0...a250d21`; patches unbundle llhttp and move the beacon modules, `lib/playfair` is built unchanged |
| Lineage | UxPlay (antimof, then FDH2) from RPiPlay, from AirplayServer and shairplay (Juho Vähä-Herttua, LGPL-2.1-or-later), with FairPlay from playfair (EstebanKubata, GPL-3.0) in `lib/playfair` |

## Licence

GPL-3.0-or-later AND LGPL-2.1-or-later (Fedora `License:`); `lib/playfair`
carries GPL-3.0 (`lib/playfair/LICENSE.md`). The licences alone would allow
shipping.

## FairPlay: why the review fails

An AirPlay sender (iPhone, iPad, Mac) runs FairPlay SAP against the receiver
(`POST /fp-setup`, two rounds) and then sends the stream key wrapped with
FairPlay (`ekey`, 72 bytes, in the RTSP SETUP). UxPlay answers and unwraps
with playfair (`lib/raop_handlers.h`: `fairplay_setup`, `fairplay_handshake`,
`fairplay_decrypt`). Mirroring and audio both need the unwrapped key, so there
is no FairPlay-free mode to build or configure.

Embedded material, upstream source at the commit above:

| Where | What |
|---|---|
| `lib/fairplay_playfair.c` `reply_message[4][142]`, `fp_header` | The four `FPLY` replies to the sender's first fp-setup message, one per mode, stored verbatim and replayed. They are Apple FairPlay server responses captured from Apple receivers, not computed. |
| `lib/playfair/omg_hax.h` `message_key[4][144]`, `message_iv[4][16]` | Per-mode key and IV material for the SAP exchange. |
| `lib/playfair/omg_hax.h` `z_key`, `x_key`, `t_key` | Fixed 16-byte keys used to unwrap the session key. |
| `lib/playfair/omg_hax.h` `table_s1` ... `table_s10`, `lib/playfair/hand_garble.c`, `modified_md5.c`, `sap_hash.c` | White-box cipher tables and obfuscated routines (about 180 KB of constants) reproducing Apple's FairPlay code. |

playfair publishes no derivation for these constants; they reproduce the
behaviour of Apple's FairPlay binaries, so they were lifted or traced from
Apple software. Upstream's own README calls the legal status of the library
"unclear", and Fedora's spec says the bundled playfair's "provenance and
modifications are unclear". Neither the origin of the key material nor the
absence of Apple-confidential material can be established, and the material is
vendor keys extracted from Apple software by construction. ADR-060 forbids
vendor keys, extracted or replayed.

## Alternatives checked

- Legacy RAOP (AirPlay 1 audio, shairport-sync style) unwraps the AES key with
  the AirPort Express RSA private key, an Apple device key extracted from
  hardware: ruled out on the same ground.
- AirPlay 2 buffered audio keys the stream through pairing instead of
  FairPlay (`docs/research/airplay-sender.md`), but mirroring always wraps the
  stream key with FairPlay. An audio-only AirPlay 2 receiver without FairPlay
  would need its own review before it ships.
- No clean-room FairPlay implementation with documented key provenance exists.

## What changed

- `luma-beam-in` 0.1.0-1.luma.4 drops the `airplay` subpackage (`Obsoletes:`
  removes it on upgrade), the bridge module and its policy entry.
- Revisit trigger: an AirPlay receiver licence (Apple MFi), or a FairPlay
  implementation whose key material has a documented clean origin.
