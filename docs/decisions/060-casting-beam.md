# ADR-060: Casting (Beam)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Owner:** Project Luma
- **Review basis:** `luma-cast` (ADR-034: `org.projectluma.Cast1`, Google Cast via Open Screen libcast, Miracast and MS-MICE via vendored GNOME Network Displays, DLNA, AirPlay) and its Shell and Settings patches; W3C Open Screen Network Protocol and its remote playback and presentation APIs; FCast; DIAL 2.x; Roku ECP; UxPlay, pyatv, open-airplay; yt-cast-receiver (YouTube lounge), librespot (Spotify Connect); Android MediaRoute2ProviderService; Matter Casting; Shanocast, as of November 2026
- **Revisit trigger:** a Google Cast receiver licence becoming available to Luma; Open Screen gaining a mirroring extension upstream; Matter Casting receivers shipping in TVs; FCast and Beam converging
- **Extends:** ADR-034 (Luma Cast), ADR-059 (luma-nearbyd, trust, discovery, sessions), ADR-053 (windows hidden from capture)
- **Name:** Beam. The UI says **Beam**: the Beam panel, the Beam island, Settings › Displays › Beam. Sharing (ADR-059) keeps **Nearby**.
- **Contract:** `docs/beam/` (D-Bus API, route plug-in interface, protocol outline).

## User problem

Every screen in a room speaks some casting protocol, but rarely the one the sender's OS speaks. Luma Cast (ADR-034) sends to Chromecast, Miracast, MS-MICE and DLNA screens from x86_64 computers, but nothing casts *to* a Luma device, nothing casts between Luma devices without a vendor protocol, and the list shows protocols rather than screens. The failure people meet is a standards mismatch, not the network: the screen is there, the sender just cannot speak to it. Casting should pick the best route itself and just work.

## Constraints

- One entry per screen, whatever protocols it speaks. The person picks a screen and a mode, never a protocol.
- Luma to Luma uses an open protocol Luma controls, published for others to implement.
- No vendor device keys. Luma does not ship another vendor's certificates, signing keys or device identities, extracted or replayed.
- There is no Google Cast licence. Google Cast receive ("cast-in") uses only routes that do not depend on Google's device authentication.
- Third-party reverse-engineered implementations pass a provenance review (clean-room or clearly licensed, no leaked vendor material) before they ship.
- Content hidden from capture (ADR-053) stays hidden in every route.
- Same source on x86_64 and aarch64; any device class can send, any can receive.

## Decision

### 1. Beam protocol

Beam is the W3C Open Screen Network Protocol (discovery, authentication, remote playback, presentation) with a Luma mirroring extension, carried in `luma-nearbyd` sessions (ADR-059: trust, discovery, QUIC). Modes:

- **Mirror:** the whole screen.
- **Extend:** a virtual monitor on the receiver.
- **Window:** one window, follows it across workspaces.
- **Stage:** a presentation: slides or a chosen app on the receiver, notes and controls on the sender.
- **Media:** the receiver plays the URL or stream itself; the sender is a remote.

The receiver can send input back (pointer, keyboard, touch, remote control keys) over the same session when the sender allows it. A browser receiver (any device with a modern browser) joins with a room code and receives Beam over WebRTC. Raspberry Pi 5 receivers get HEVC.

The protocol is not frozen until it has been discussed with the FCast maintainers.

### 2. Capability-probed casting: one entry per screen

`luma-nearbyd` merges what every route discovers (Beam, Google Cast mDNS, Wi-Fi Display IEs, MS-MICE, AirPlay, DIAL, Roku ECP, DLNA) into one entry per physical screen, matched by device identifiers, addresses and names. For each screen it probes what each route can do (mirroring, extend, codecs, resolution, audio, input back-channel, whether pairing is needed) and picks a route in this order:

1. **Beam** (Luma receiver, native or browser).
2. **Native mirroring:** Google Cast streaming, Miracast, MS-MICE, AirPlay.
3. **A Luma receiver app** on the screen, launched over the screen's own app protocol, playing Beam over WebRTC.
4. **Media only:** the screen plays a URL (DLNA, Cast media, AirPlay media, DIAL apps).

The Beam panel shows the screen once, with the modes its chosen route supports. A screen whose best route is media only says so instead of offering mirroring it cannot do. `luma-cast`'s backends (ADR-034) become `luma-nearbyd` route plug-ins behind this table; `org.projectluma.Cast1` stays as a compatibility API until the Shell and Settings move to the new panel.

### 3. Route table

**Out (Luma sends):**

| Screen | Route | State |
|---|---|---|
| Luma device | Beam | new |
| Any browser | Beam over WebRTC (room code) | new |
| Chromecast / Google TV | Cast streaming (Open Screen libcast) | `luma-cast-googlecast` |
| Chromecast, sites-only screens | Luma Cast Web Receiver (registered Cast app ID) playing Beam over WebRTC | new |
| Miracast TV, Windows PC | Miracast over Wi-Fi Direct | `luma-cast-miracast` |
| Surface Hub, Windows on the LAN | MS-MICE | `luma-cast-miracast` |
| AirPlay 2 TV (non-Apple) | AirPlay mirroring with HomeKit pairing | `luma-cast-airplay`, not shipped |
| Apple TV | AirPlay mirroring with reverse-engineered FairPlay | after provenance review |
| AirPlay speaker / media | AirPlay media and audio (pyatv) | new |
| Fire TV | Luma receiver app launched over DIAL | new |
| Roku | Luma receiver channel launched over ECP | new |
| DLNA renderer | DLNA media | `luma-cast-dlna` |
| Matter Casting TV | Matter Casting | later |

**In (Luma receives):**

| Sender | Route |
|---|---|
| Luma device, browser | Beam |
| Apple devices | AirPlay receiver (UxPlay) |
| YouTube apps | YouTube lounge (yt-cast-receiver) |
| Spotify apps | Spotify Connect (librespot) |
| Plex, Jellyfin | their own cast/remote protocols |
| DLNA controllers | DLNA renderer |
| Viola | its Cast button sends Beam |
| Android | the Luma phone Android layer and the Android companion's MediaRoute2ProviderService route to Beam |

### 4. Receiving and approval

A Luma receiver shows an approval card (sender, verified or not, mode) unless the sender is one of the person's devices or the TV is in room mode (ADR-059 §2). The receiver can end a session at any time; the sender sees why. Room mode admits *Everyone* without asking, optionally behind a 4-digit room code shown on screen.

### 5. Decisions of 27 November 2026

1. **Apple TV mirroring** through a reverse-engineered FairPlay implementation is approved. It ships only after a provenance review of the implementation (origin of the code and of any key material, licence, absence of Apple-confidential material).
2. **There is no Google Cast licence.** Cast-in uses only routes that do not reuse another vendor's device keys: YouTube lounge, Spotify Connect, Plex and Jellyfin, DLNA, Viola's Cast button, the Luma phone Android layer and the Android companion's media routes. A real Google Cast receiver needs a Google partner licence; that is the revisit trigger.

### 6. UI

The UI calls the feature Beam. The Beam panel opens from the shelf's Beam island and from Quick Settings. It lists screens, with the person's own devices first, and the modes each one supports. A Beam in progress shows in the Beam island with its mode, the screen, pause and stop. Settings › Displays › Beam keeps per-screen preferences and the receiver settings (reach, room mode, room code).

## Alternatives rejected

- **Replayed or extracted Chromecast keys (Shanocast-style).** A receiver that answers Google Cast device authentication with signatures or keys taken from certified Chromecast hardware impersonates another vendor's certified device. Google can revoke those keys at any time, breaking every Luma receiver at once, and shipping them distributes another vendor's device identity. Rejected.
- **A protocol list instead of screens.** ADR-034's backends listed per protocol; a screen reachable by two protocols appeared twice and the person had to know which works.
- **Google Cast as the Luma-to-Luma protocol.** It needs Google's device authentication to receive, which Luma cannot have.
- **Miracast as the Luma-to-Luma protocol.** Wi-Fi Direct only, no extend or window modes, no input back-channel, poor on many chips.
- **FCast as-is.** Media only, no mirroring; discussed with its maintainers before Beam is frozen instead.
- **WebRTC everywhere.** Kept for browser receivers and receiver apps; native receivers use QUIC sessions for lower latency and a single trust model with Hand.

## Tradeoffs

- Probing every route costs a few seconds and several network requests per screen when the panel opens; results are cached per screen.
- Receiver apps on Fire TV, Roku and Chromecast need store listings and a registered Cast app ID, which Luma maintains.
- Reverse-engineered routes (AirPlay mirroring, YouTube lounge, Spotify Connect) can break when their vendors change them.
- Without a Google Cast licence, Android and Chrome's own Cast buttons do not see Luma receivers; Android reaches them through the companion app.

## Order of work

1. Groundwork: luma-cast source on main, luma-cast on aarch64, ADR-059 and ADR-060.
2. `luma-nearbyd` core (ADR-059).
3. Beam v1: Luma to Luma Mirror and Media, receiver approval card, Beam panel with capability probing over the existing luma-cast routes.
4. Beam v2: Extend, Window and Stage, input back-channel, browser receiver, AirPlay receiver, cast-in routes, receiver apps.
5. Apple TV mirroring after its provenance review.
6. Off-network casting over Wi-Fi Direct (ADR-059 §4).
7. Publish Beam as an open specification; Matter Casting; Wi-Fi Aware.
