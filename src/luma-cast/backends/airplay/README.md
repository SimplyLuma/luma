<!-- SPDX-License-Identifier: MPL-2.0 -->
# luma-cast-airplay — the AirPlay sender backend for Luma Cast

Part of **ADR-034 (Luma Cast)**, workstream 3. A separate process behind the
core `luma-cast` service (`org.projectluma.Cast1`) that lets Luma cast to Apple
TV and AirPlay 2 TVs (Roku/Fire TV/VIZIO/Samsung/LG/Sony) from the one-list
Quick Settings Cast experience.

## What ships (legal, no FairPlay)

- **Discovery** of `_airplay._tcp` receivers, decoded into capabilities and
  merged by the core with the other protocols.
- **Pairing**: transient (normal AirPlay 2 receivers) and HomeKit PIN/HAP
  (password / access-controlled receivers). PIN prompts go through the core
  dialog; HAP credentials are stored in the keyring.
- **Screen presentation** via the AirPlay video `/play` path with a
  low-latency HLS (LL-HLS) stream of the captured screen. This is a *buffered*
  latency class (~1-2 s), advertised honestly so the UI can say "slight delay".
- **AirPlay 2 / RAOP audio** for "play sound on <device>" and kit "Cast this".

## What is gated (pending counsel)

- **Full screen mirroring (AirPlay stream type 110)** lives in `mirror.py`
  behind the build flag `LUMA_CAST_AIRPLAY_MIRROR` and is **off**. Delivering
  the mirror stream key needs either a FairPlay `ekey` (requires Apple's
  FairPlay client code — which we do not have and will not extract) or an
  unproven transient-keyed type-110 path. See
  `docs/research/airplay-sender.md` and the owner probe in
  `tools/airplay_probe.py`. No FairPlay / playfair / Apple-derived material is
  present anywhere in this backend.

## Layout

| File | Role |
| --- | --- |
| `luma_cast_airplay/features.py` | Decode `features`/`flags`, pick pairing kind |
| `luma_cast_airplay/discovery.py` | mDNS discovery (zeroconf) + avahi-browse parser |
| `luma_cast_airplay/srp.py` | SRP-6a client (HAP 3072/SHA-512, legacy 2048/SHA-1) |
| `luma_cast_airplay/tlv8.py` | HomeKit TLV8 |
| `luma_cast_airplay/pairing.py` | Transient + HAP pair-setup / pair-verify |
| `luma_cast_airplay/hap_session.py` | ChaCha20-Poly1305 encrypted control-channel framing |
| `luma_cast_airplay/statestore.py` | XDG-state pairing store for the tools (0600) |
| `luma_cast_airplay/rtsp.py` | RTSP/HTTP control client, failure classification |
| `luma_cast_airplay/hls.py` | LL-HLS packager + playlist |
| `luma_cast_airplay/capture.py` | GStreamer screen→CMAF fMP4 parts |
| `luma_cast_airplay/session.py` | Pair + `/play` presentation session |
| `luma_cast_airplay/mirror.py` | **Gated** type-110 mirror framing/crypto |
| `luma_cast_airplay/backend.py` | Device table, sessions, prompts, keyring |
| `luma_cast_airplay/dbus_service.py` | Provisional backend D-Bus skeleton |
| `tools/airplay_probe.py` | Harmless receiver probe (owner-run) |

## Run standalone (diagnostics)

```
python3 -m luma_cast_airplay --discover      # list receivers
python3 -m luma_cast_airplay --serve         # backend service
```

## Provenance and licence

MPL-2.0 (a Luma operating-system service, per the owner's licensing decision;
only the kit API `luma_appkit.cast` is Apache-2.0).
The pairing and audio flows are a **clean-room** implementation cross-checked
against pyatv (MIT) and pair_ap (MIT); no third-party code is copied. See
`docs/research/source-register.md` for the full record. Test target UxPlay is
GPL-3.0 and is used only as a separate receiver process, never linked.
