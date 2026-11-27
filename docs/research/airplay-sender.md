<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# AirPlay sender feasibility for Luma Cast (ADR-034 workstream 3)

Status: research complete, recommendation below. Date: 2026-09-15. Scope: what a Luma **sender** must do to mirror/extend a
Linux desktop to Apple TV and AirPlay 2 TVs, which open code and licenses can
be used, and where the legal line is.

Committed research doc for ADR-034 workstream 3. See
`docs/architecture/luma-cast-backends.airplay.md` and
`docs/changes/2026-09-15-luma-cast-airplay.md` for the implementation.

---

## 1. The AirPlay 2 sender protocol (mirroring)

### 1.1 Discovery
Receivers advertise mDNS/DNS-SD `_airplay._tcp` (control) and, on Apple/AirPlay-2
gear, `_raop._tcp` (audio). Relevant TXT keys, confirmed against live devices on
the owner's LAN and against the spec at
<https://openairplay.github.io/airplay-spec/>:

- `features` — a 64-bit bitfield written as two 32-bit hex words
  `"0xLLLLLLLL,0xHHHHHHHH"` (low word first). Also appears on `_raop._tcp` as
  `ft`. Key bits for a sender:
  - bit 7 `Screen` — receiver supports mirroring.
  - bit 9 `Audio` — receiver supports audio.
  - bit 4 `VideoHTTPLiveStreams` — receiver plays HLS via the video/`/play` path.
  - bit 14 `Authentication4` (FairPlay), bit 12 `FPSAPv2pt5`.
  - bit 27 `SupportsLegacyPairing`.
  - bit 30 `RAOP` present on this port.
  - bit 38/40/41 `UnifiedMediaControl`/`BufferedAudio`/`PTP` — AirPlay 2 audio.
  - bit 42 `SupportsScreenMultiCodec` — receiver takes HEVC as well as H.264 mirror.
  - bit 43 `SystemPairing`, bit 46 `HKPairingAndAccessControl`, bit 48
    `CoreUtilsPairingAndEncryption` (transient), bit 51 `UnifiedPairSetupAndMFi`.
- `flags`/`sf` — status: bit 3 `PINRequired`, bit 7 `PasswordRequired`, bit 9
  `OneTimePairingRequired`, bit 10 `DeviceWasSetupForHKAccessControl`.
- `pk` — the receiver's Ed25519 public key (hex). `pi`/`psi` device identifiers,
  `deviceid` (MAC), `model`, `srcvers`, `protovers`, `acl`, `at`.
- pyatv's pairing decision (MIT, `pyatv/protocols/airplay/auth/__init__.py`
  `extract_credentials`): if `SupportsSystemPairing` (43) **or**
  `SupportsCoreUtilsPairingAndEncryption` (48) is set → use **transient**
  pairing; else legacy/no pairing. Password/PIN come from the status flags.

### 1.2 Pairing
Three schemes, all HTTP over the control channel:

- **Legacy pairing** (`/pair-pin-start`, `/pair-setup-pin`, `/pair-verify`):
  Apple-modified SRP-6a (2048-bit, SHA-1, session key = SHA512(S||0)||SHA512(S||1)),
  then X25519 ECDH + Ed25519 signatures, AES-CTR. Old Apple TVs / receivers that
  advertise only bit 27.
- **HomeKit pair-setup (HAP)** (`/pair-setup`, `/pair-verify`, TLV8, header
  `X-Apple-HKP: 3`): SRP-6a (3072-bit, SHA-512) with the on-screen 8-digit PIN,
  HKDF-SHA512 key derivation, Ed25519 long-term keys, ChaCha20-Poly1305. Yields
  a persistent credential (ltpk/ltsk/ids) stored for "Require password"/"Allow
  access" receivers.
- **Transient pairing** (`X-Apple-HKP: 4`, TLV8 `Flags=TransientPairing`, fixed
  PIN 3939): the M1–M4 half of HAP with no persisted credential. This is what
  iOS/macOS use for a normal, no-password AirPlay 2 receiver. The SRP shared
  secret becomes the session key; HKDF derives the ChaCha20 control-channel keys
  and the stream `shk`.

pyatv implements all three, sender-side, in pure Python over `cryptography` +
`srptools`. `verify_connection()` enables a ChaCha20 `HAPSession` on the control
socket after pair-verify.

### 1.3 /info and SETUP
- `GET /info` (bplist, qualifier `txtAirPlay`) returns the receiver's features,
  displays (resolution/refresh/overscan), audio formats, `deviceID`.
- `POST /fp-setup` — FairPlay handshake, see §1.5.
- `SETUP` (RTSP-over-HTTP, bplist) is sent twice: first a base SETUP with
  `deviceID`, `sessionUUID`, `timingProtocol` ("NTP" for AirPlay-1-style,
  "PTP" for AirPlay 2), `timingPort`/`timingPeerInfo`, and — for the legacy
  encrypted path — `ekey`+`eiv`; then a stream SETUP with a `streams` array.
  - Mirror stream: `{type: 110, streamConnectionID: <int>, ...}`. Receiver
    replies with `dataPort` (a TCP port the sender then connects to and pushes
    H.264/H.265 to).
  - Audio stream: `{type: 96, audioFormat, ct, spf, shk, controlPort, ...}`.
    On the AirPlay 2 buffered path pyatv sends `shk = shared_secret` (from the
    pairing HKDF) and encrypts audio with ChaCha20 — **no FairPlay**.

### 1.4 The mirroring stream (type 110) and timing
Confirmed by reading the receiver in UxPlay (`lib/raop_rtp_mirror.c`,
`lib/mirror_buffer.c`):

- The sender opens a TCP connection to `dataPort` and writes framed packets:
  `[0:4]` payload length (LE), `[4]`/`[5]` payload type (0x00 encrypted VCL NAL,
  0x01 unencrypted SPS+PPS), `[6]`/`[7]` option, `[8:16]` an NTP timestamp,
  `[16:128]` geometry (width/height as floats) on SPS/PPS packets, then the
  payload. NAL units are length-prefixed (4-byte big-endian), not Annex-B.
- **Video encryption**: AES-128-CTR. The key/iv are **derived, not FairPlay** for
  the stream itself: `key = SHA512("AirPlayStreamKey"+streamConnectionID, aeskey)`,
  `iv = SHA512("AirPlayStreamIV"+streamConnectionID, aeskey)` (`mirror_buffer_init_aes`).
  The catch is `aeskey`: it is the 16-byte AES key the sender chose, delivered to
  the receiver in the SETUP `ekey`/`eiv` — **FairPlay-encrypted** (§1.5). So the
  stream cipher is open, but the key-delivery envelope is FairPlay.
- **Timing**: UDP NTP-style exchange (`lib/raop_ntp.c`), request `0x80 0xd2 ...`
  32-byte packet, four timestamps t1..t4, RFC-5905-style offset/delay filtering.
  AirPlay 2 receivers can also do PTP (IEEE-1588) instead; the sender picks NTP
  or PTP in SETUP `timingProtocol`.

### 1.5 The FairPlay `fp-setup` handshake — the crux
`/fp-setup` is a two-message exchange. The **receiver** answers a 16-byte
challenge with a 142-byte reply, then a 164-byte message with a 32-byte reply,
and later FairPlay-decrypts the 72-byte `ekey` from SETUP to recover the 16-byte
AES key. The receiver side is implemented openly (playfair, see §2). But the
**sender** must do the opposite: run Apple's FairPlay *client* to (a) drive
`fp-setup` and (b) produce the encrypted `ekey`. There is **no open-source
implementation of the FairPlay sender/encryption side** — playfair is decrypt
only. Producing a valid `ekey` requires Apple's FairPlay client code or keys.

Whether a modern receiver still needs `ekey` for **mirroring** depends on the
pairing:
- Legacy / fp-setup receivers (incl. **UxPlay's default advertisement**
  `features 0x5A7FFEE6,0x0` — bit 27 on, bit 48 off): the receiver's SETUP
  handler only initialises the cipher when `ekey`+`eiv` are present
  (`raop_handler_setup`), so mirroring **requires** a FairPlay `ekey`.
- Transient/HomeKit AirPlay 2: for **audio** the stream key is `shk` derived
  from pairing, no FairPlay (proven by pyatv/OwnTone). For **mirroring video**
  it is **not publicly established** whether a real Apple TV / AirPlay-2 TV
  accepts a type-110 stream keyed from the pairing secret without `fp-setup`.
  No open sender does type-110 over transient pairing that this research
  confirmed. **This is the central open question** and the reason mirroring is
  gated on counsel + a spike against a real device (with the owner's approval).

---

## 2. Open-source implementations and licenses

Cloned and read at the commits noted (full source review recorded in the change note):

| Project | Commit | License | Role | What it gives a sender |
|---|---|---|---|---|
| **pyatv** (postlund) | `b277a4c` 2026-06-19 | **MIT** | sender | Discovery, **legacy + HAP + transient pairing** (`auth/`), AirPlay 2 **buffered audio** with `shk` (`raop/protocols/airplayv2.py`), **`/play` play-URL** (`airplay/player.py`), RTSP/HTTP, ChaCha20, opack, TLV8. No mirroring, no FairPlay sender. |
| **UxPlay** (FDH2) | `59f65c8` 2026-09-15 | **GPL-3.0** (bundles LGPL-2.1 llhttp; `lib/playfair` GPL-3.0) | receiver | Reference for exactly what a sender must send: SETUP/`streams`, mirror framing, NTP, `/play`, HLS. **Test target.** GPL-3.0 → keep at arm's length (separate process, not linked). |
| **shairport-sync** (mikebrady) | `7bad231` 2026-09-09 | mixed (GPL-2.0+ core; some BSD) | receiver | AirPlay-2 audio receiver; corroborates `shk`/PTP audio. |
| **pair_ap** (ejurgensen) | `7f53a9c` 2026-08-29 | **MIT** | both | Clean HAP/transient pairing + ChaCha20 in C, used by OwnTone. Good C reference if we ever drop the Python. |
| OwnTone `outputs/airplay.c` | (ref) | GPL-2.0 | sender | AirPlay-2 **audio** sender; the `auth-setup` static Curve25519 pubkey pyatv reuses comes from here (documented in pyatv `support/rtsp.py`). |

**FairPlay / playfair** (UxPlay `lib/playfair`, GPL-3.0; also in shairplay/
RPiPlay; header `Copyright (C) 2018 Juho Vähä-Herttua` on the glue): it embeds
four static 142-byte reply blobs plus `omg_hax.c`/`hand_garble.c`/
`modified_md5.c` — a **reverse-engineered receiver-side** FairPlay decryptor,
derived from Apple binaries. It is **decrypt-only (receiver)** and does not help
a sender. Using it, or any Apple-derived FairPlay material, in a Luma **sender**
is exactly the "Apple's copyrighted keys or code extracted from Apple binaries"
the task forbids unless already carried by an established public impl and
documented for counsel. **We do not vendor playfair into the sender.**

`auth-setup` (MFiSAP) note: pyatv/OwnTone send a *static, non-secret* Curve25519
public key to satisfy `/auth-setup` on AirPort-Express-class receivers; this is
not FairPlay and carries no Apple code — safe, but only needed for old audio
receivers.

### 2.1 Existing screen-mirroring senders and their FairPlay dependence
A survey of open mirroring senders sharpens the FairPlay line:

- **doubletake** (Go, LGPL-3.0) and its ports **airfry** (Rust) and
  **objevovat/fairplay-sap-core** do full type-110 mirroring to real Apple TVs
  — but **only by carrying Apple-derived FairPlay white-box material**:
  doubletake's git history held `internal/fpemu/fpexchange_data.go`, a
  ~165 KB **ARM64 code snapshot with Apple symbol names**
  (`_FigGetUpTimeNanoseconds`, `_CC_SHA512_Init`) plus an ARM64 interpreter;
  objevovat states it "replaces a ~1.07 MB Apple binary and an ARM64 emulator".
  These are precisely the "code extracted from Apple binaries" the task
  forbids. **We do not use doubletake/airfry/objevovat's FairPlay code.**
- **spielAb** (Rust, GPL-2.0, alpha, created 2026-09-11) claims mirroring to
  "modern Apple TVs with HomeKit pairing and PTP" using `shk` from pair-verify
  and **no fp-setup** — i.e. the clean transient-keyed type-110 path. **But its
  real-hardware status is unverified**, and doubletake's own `main.go` says the
  opposite ("Pair-verify **and** FairPlay are both needed … in the normal modern
  flow", skipping fp-setup only when feature bit 14 is unadvertised). So whether
  a current Apple TV accepts a transient-keyed mirror without FairPlay is
  **genuinely contested** — the exact thing the owner probe (below) settles.
- **Clean AUDIO senders** exist and are usable: **akustikrausch/
  airplay2-sender-cpp** (**Apache-2.0**, real-time ALAC to a real Apple TV 4K,
  no fp-setup) and OwnTone/pyatv/pair_ap. Apache-2.0 is directly compatible with
  Luma's platform license.

### 2.2 Do real receivers verify the FairPlay handshake?
Yes on Apple hardware, which is why a `playfair`-only sender cannot fake it:
HomePods (firmware 23L471) accept a correct fp-setup m3 and **reject a single
flipped bit**; an Apple TV 3,2 returns `466 Key Management Error` on an
incomplete m3 (doubletake #17). Open **receivers** (UxPlay, Shairport Sync) do
**not** verify m3 — UxPlay echoes the last 20 bytes — which is why UxPlay is a
usable mirroring test target for a sender that *does* have FairPlay, but is
**not** evidence that real Apple gear will accept the same sender. This is the
single biggest way UxPlay differs from a real Apple TV (see §7).

---

## 3. What is legally and technically workable

**(a) Full screen mirroring (type 110).** Technically understood end-to-end.
**Blocked** on FairPlay: delivering the stream AES key needs a FairPlay `ekey`,
and no open sender-side FairPlay exists. Two sub-cases:
- Against legacy/fp-setup receivers (and UxPlay default): needs `ekey` → needs
  Apple FairPlay client code → **not doable cleanly. Do not ship.**
- Against transient-paired AirPlay 2 receivers: *may* be keyable from `shk`
  without FairPlay, but unproven. **Counsel + real-device spike required.**
  Keep the code behind a build flag, off by default.

**(b) AirPlay video "play URL" with a low-latency screen stream.** Fully open
and legal. The sender pairs (transient, no FairPlay), then `POST /play` a
`Content-Location` pointing at a **local low-latency HLS (LL-HLS) or fMP4**
stream of the captured screen, served by the sender's own HTTP server. The
receiver's AVPlayer pulls and decodes it. No FairPlay, no Apple code. This is
how AirPlay handles Safari/Photos video and is on the clean side of the line.
- **Latency**: this path targets ~1–4 s glass-to-glass with tuned LL-HLS
  (`EXT-X-PART` parts of ~200–330 ms, `PART-HOLD-BACK`, `CAN-BLOCK-RELOAD`),
  vs. the ~100–250 ms of true type-110 mirroring. It is a *presentation* path,
  not a pointer-following mirror. Good for slides/video/"extend as a second
  screen"; not for dragging windows with a cursor. We advertise it with an
  honest **latency class** so the UI can say "slight delay".

**(c) RAOP / AirPlay 2 audio.** Fully open and legal (pyatv/OwnTone/
shairport-sync). Buffered audio (type 96) with `shk` from transient pairing,
ChaCha20; ALAC/AAC/PCM. Ships for "play sound on <device>" and for kit
`luma_appkit.cast` "Cast this" audio.

---

## 4. Recommendation

Ship, now, behind the ADR-034 one-list Cast UI, the **legal open paths**:

1. **Discovery** of every `_airplay._tcp`/`_raop._tcp` device, merged into the
   core's device list, ranked below Cast Streaming for mirroring but usable.
2. **Transient + PIN/HAP pairing** (ported from pyatv, MIT), PIN prompts through
   the core API, persistent HAP credentials in the keyring.
3. **Screen → LL-HLS `/play` presentation** for `screen`/`extend`, advertised
   as latency class "buffered" (a visible slight delay), audio in sync.
4. **RAOP/AirPlay-2 audio** for sound-only and kit "Cast this".

Leave **full mirroring (type 110)** implemented but **behind build flag
`LUMA_CAST_AIRPLAY_MIRROR` (off)**, because it needs either FairPlay `ekey`
(Apple code — not doable cleanly) or an unproven transient-keyed type-110 path.
Capability flags reported to the core mark AirPlay mirroring as "video/buffered"
until counsel and a real-device spike clear the full path.

## 5. Counsel questions

1. **FairPlay for mirroring.** May Luma ship a sender that performs the
   interoperability `fp-setup` exchange at all? We would only *drive* the
   handshake and would **not** vendor any Apple-derived FairPlay code or the
   `playfair` decryptor into the sender. But producing a valid `ekey` needs
   Apple's FairPlay *client*, which we do not have and will not extract. Confirm
   we correctly treat legacy-receiver mirroring as **out of scope**.
2. **Transient-keyed type-110.** If a real AirPlay 2 receiver accepts a
   mirroring stream keyed from the HomeKit/transient pairing secret (no
   `fp-setup`, no Apple code), is implementing that interoperability path
   acceptable? This is the one that would give true low-latency mirroring
   cleanly. We need approval to run a **read-then-pair spike against one real
   device the owner nominates** to answer it.
3. **DMCA §1201 / interoperability.** Our screen→LL-HLS path streams *our own*
   captured desktop to a receiver; it circumvents no content protection and
   strips no DRM. Confirm the reverse-engineering here is interoperability under
   §1201(f) and equivalent EU rules, given we ship no Apple keys/binaries.
4. **Ported MIT code.** pyatv (MIT) pairing/audio/`/play` code will be vendored
   with its license and provenance recorded in the source register and ledger.
   Confirm MIT-into-Apache-2.0 platform packaging is fine (it is, with notice
   retention) and that our own additions are Apache-2.0 per the licensing
   decision.
5. **Trademark.** The UI names devices the way the room names them; we show
   "AirPlay" only as a nominative capability label. Confirm nominative use is
   fine and that we make no "works with Apple / Made for" claim.
6. **DMCA precedent.** Squirrels (Reflector/AirParrot) filed 2016 DMCA takedowns
   against `*/fairplay-server` repositories that held "decompiled … components".
   No Apple AirPlay/shairport/RAOP DMCA notice was found in github/dmca (limited
   coverage). Confirm our design — clean-room pairing (MIT/Apache references),
   **no** decompiled FairPlay, receiver-only playfair never vendored into the
   sender — stays clear of that precedent.

## 5a. Add to §3(a): the contested transient-keyed mirror
The one path that could give clean, low-latency **full mirroring** is a
type-110 stream keyed from the transient/HomeKit pairing secret (`shk`), with
**no fp-setup and no Apple code**. One alpha project (spielAb) claims it works
on current Apple TVs; another mature project (doubletake) says FairPlay is still
required. The evidence is a README claim vs. a code comment — not a capture.
Because the only way to resolve it is to pair with and stream to a **real Apple
TV**, and the owner will run those tests himself, Luma ships this path **behind
`LUMA_CAST_AIRPLAY_MIRROR` (off)** and the owner runs the probe in §8 to decide
whether it can be turned on.

## 6. Devices seen (passive mDNS, owner's LAN) — summary
AirPlay 2 TVs present and mirror-capable (Screen bit + transient bit):
Roku (onn·Roku `G820X`, features `0x7F8AD0,0x38BCF46`), Amazon Fire TV
(`AFTDCT31`), VIZIO (`D32f-G1`, `D70-F3`, features `0x7F8AD0,0xBCB46`). Many
Macs (senders/receivers). **No Apple TV** was on the network during the scan.
The models and feature/flag decode are recorded with the change (see the source register and change note).
Notably the TVs advertise bit 48 (transient) and bit 46 (HK) but **not** bit 27
legacy — so a real-device pairing spike would use the transient path.
