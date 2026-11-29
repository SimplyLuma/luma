# luma-beam-receivers

Luma receiver apps for screens that cannot run a Luma receiver but can run an app
(ADR-060 §2, route order item 3, and §3). Each plays Beam from a Luma sender through
`luma-beam-web` (src/luma-beam-web), which the sender's route starts for the session.

| Screen | App | Transport | Launched by |
|---|---|---|---|
| Chromecast, sites-only screens | Cast Web Receiver (`cast/`) | WebRTC; signalling relayed over the Cast channel | the Google Cast route, by Luma's Cast app ID |
| Fire TV, Android TV | Luma Beam APK (`firetv/`) | WebRTC in a WebView of the sender's receiver page | DIAL (Fire TV) or the launcher |
| Roku | Luma Beam channel (`roku/`) | HLS from `luma-beam-web --hls` (Roku has no WebRTC) | ECP |

None of these needs a vendor device key or identity: the Cast receiver is an ordinary
registered Cast app, the TV app and the Roku channel are store apps.

## How the routes launch them (for luma-cast / nearbyd route plug-ins)

In every case the route starts `luma-beam-web serve` for the session with the Beam
pipeline's stream as `--source rtp:VPORT[:APORT]`, `--approve auto` (the person
picked this screen on the sender, which is the approval) and `--allow-input` when
input is on. It reads the `room` event (`url`, `code`, and with `--hls` also `hls`
and `remote`) and ends the session by writing `quit`.

### Chromecast (Cast Web Receiver)

1. Launch the receiver app by Luma's Cast app ID (NICK.md) over the Cast channel
   (Open Screen libcast, as `luma-cast-googlecast` does for its own sessions).
2. On namespace `urn:x-cast:org.projectluma.beam` (JSON), wait for `{t: "beam-ready"}`.
3. Send `{t: "beam-join", code, name}` with the `room` code and the sender's name.
4. Open `ws://127.0.0.1:PORT/beam/ws` with no `Origin` header and relay every message
   both ways unchanged. SPAKE2 and the MAC'd SDP run end to end between the page and
   `luma-beam-web`; the route never sees keys.
5. Stop: send `{t: "bye"}` on the WebSocket, then stop the app.

The page must be served over HTTPS at the URL registered for the app ID, so it cannot
open `ws://` to the LAN itself; that is why the Cast channel carries the signalling.
WebRTC media goes directly between the Chromecast and the sender.

### Fire TV (DIAL)

1. Discover over SSDP (`urn:dial-multiscreen-org:service:dial:1`), read the
   `Application-URL` header.
2. `GET {Application-URL}org.projectluma.beam`: 404 means the app is not installed
   (offer the Appstore page); otherwise `<state>` is `running` or `stopped`.
3. `POST {Application-URL}org.projectluma.beam` with body
   `u=<urlencoded room url>&c=<code>` (`text/plain; charset=utf-8`). Fire TV's DIAL
   server starts the app with the body in the `com.amazon.extra.DIAL_PARAM` extra.
4. Stop: `DELETE` the instance URL from the POST's `Location` header.

The app loads only LAN addresses (private, link-local or loopback literals, `.local`).
Started from the launcher, it lists senders advertising `_luma-beam-web._tcp` and takes
the code on an on-screen number pad. The same APK runs on Android TV, launched from the
launcher or by intent (`url` and `code` extras, or `http://SENDER:PORT/#CODE` as data).

### Roku (ECP)

1. Discover over SSDP (`roku:ecp`); `GET http://ROKU:8060/query/apps` and find the Luma
   Beam channel id (`dev` for a sideloaded build).
2. Start `luma-beam-web` with `--hls`.
3. `POST http://ROKU:8060/launch/<id>?u=<hls>&r=<remote>&n=<name>` (each urlencoded).
   If the channel is already running, `POST /input?u=...&r=...&n=...` instead.
4. Stop: `POST /keypress/Home`.

Roku remote keys reach the sender as `remote` input events through
`POST <remote> {"key": ...}` when input is allowed.

**Roku is media-grade, not a mirror.** HLS with 1-second segments plays 3 to 5 seconds
behind the sender, so the route reports the Roku as Media/Stage only (no interactive
mirroring), and the stream is not encrypted on the LAN: it is protected only by a
192-bit token in the URL that the route gives the Roku over ECP. The capability probe
should say both.

## Capabilities to report (route probing)

| Route | Video | Audio | Input back-channel | Latency (measured) |
|---|---|---|---|---|
| Browser, Chromecast, Fire TV (WebRTC) | H.264 constrained baseline, or VP8; up to the sender's size | Opus | pointer, wheel, keys, touch, remote keys | headless Chromium, LAN loopback, 720p30: median 21–28 ms, p95 31–59 ms (VP8 and OpenH264); see src/luma-beam-web/README.md |
| Roku (HLS) | H.264 Main, 1 s GOP | AAC when an AAC encoder is installed | remote keys | segment-bound, 3–5 s |

## Building and testing

- **Cast:** `cast/` is static. Deploy `cast/index.html`, `cast.mjs`, `cast.css` with
  `receiver.mjs` and `beam-crypto.mjs` from `src/luma-beam-web/web/` to the registered
  HTTPS URL. `cast/tests/run.sh` (in the luma-beam-web e2e image) joins a real sender
  through a stand-in for the Cast framework and channel and checks frames decode.
- **Fire TV:** `firetv/build.sh OUT` builds the APK with the SDK's aapt2, javac, d8 and
  apksigner (no Gradle, no libraries); `firetv/test-emulator.sh APK OUT` boots a
  headless TV AVD, launches the app the way DIAL does and screenshots it.
- **Roku:** `roku/build.sh OUT` renders the artwork, checks the BrightScript with
  BrighterScript's compiler and zips the channel for sideloading or the dashboard.
  Playback needs a Roku in developer mode; `src/luma-beam-web/tests/e2e/hls_check.py`
  plays the same HLS playlist with GStreamer.
- **Artwork:** `store/make-assets.sh OUT` renders store icons, banners and Roku
  images from `store/art.py` with Figtree.
