# ADR-034: Luma Cast — one button for every screen in the room

Status: accepted, in build
Date: 2026-09-15

## Problem

Casting a laptop to a TV or conference-room display is still unreliable in
2026, especially on Linux. Receivers speak different protocols: Google Cast,
AirPlay, Miracast, Miracast over infrastructure (MS-MICE), DLNA. Each platform
supports only some of them, and the person has to know which. A Luma user must
be able to open Quick Settings, press **Cast**, see every screen they could
use, pick one, and be presenting within seconds. It should feel graceful
enough that "every business person on the planet breathes a sigh of relief".

## Principles

- **Every receiver, one list.** Devices are named the way the room names them
  ("Conference Room B", "Living Room TV"), never by protocol. When a device
  speaks several protocols, it appears once, and Luma picks the best one.
- **Choose what to share, then how.** Entire screen (mirror), a new screen
  (extend), one display (on multi-monitor machines), or one app.
- **One app is presented, not captured.** The app floats on the person's
  wallpaper with a soft shadow and minimal padding, at the receiver's
  resolution. Nothing else on the desktop can leak: notifications, other
  windows and the Shell never reach the receiver.
- **Optimize for the right screen.** When mirroring, the person picks
  "Optimize for <TV>" (the laptop takes the TV's aspect and resolution) or
  "Optimize for this Mac-class laptop" (the TV is letterboxed at the laptop's
  shape). This matches macOS's mirroring choices.
- **Private by default while casting.** Notifications are silenced on the
  shared surface (Do Not Disturb while casting, on by default). A clear
  sharing indicator sits in the shelf with Stop, and Stop always works.
- **Low latency, high quality.** Hardware encoding where available, adaptive
  bitrate, and audio routed to the receiver in sync.
- **Legal and open.** Only interoperability implementations with clear
  licenses. Nothing that circumvents content protection. Codec patent exposure
  follows the pending HEVC decision; H.264 uses Fedora's OpenH264 or
  hardware, VP8/VP9 wherever the receiver accepts them.

## Protocols

| Receivers | Protocol | Discovery | Mirroring transport | Implementation plan |
|---|---|---|---|---|
| Chromecast, Google TV, TVs with Chromecast built-in, Nest Hub | Google Cast (Cast v2 over TLS 8009) + Cast Streaming | mDNS `_googlecast._tcp` | Cast Streaming (RTP, VP8/H.264, Opus/AAC), the "mirroring" receiver app | Open Screen Project's libcast sender (BSD-3-Clause, used by Chromium); receiver device-auth verified the way Chromium does |
| Apple TV, AirPlay 2 TVs (Samsung, LG, Vizio, Sony, Roku TVs) | AirPlay 2 | mDNS `_airplay._tcp`, `_raop._tcp` | AirPlay screen mirroring (H.264 over the mirroring stream), with a video-URL fallback | Feasibility spike first: open implementations, pairing (transient, PIN), the encryption handshake, legal review before shipping |
| Windows-class and TV Miracast sinks, Roku, Fire TV, many Samsung/LG/Sony TVs, conference dongles | Miracast (Wi-Fi Direct P2P + RTSP/RTP MPEG-TS H.264) | Wi-Fi P2P discovery via NetworkManager/wpa_supplicant | RTP MPEG-TS | Reuse and extend GNOME Network Displays' proven stack (GPL-3.0, so it runs as a separate service process) |
| Surface Hub, Windows PCs with Wireless Display, enterprise conference rooms | Miracast over Infrastructure (MS-MICE) | mDNS `_display._tcp` | Same stream over the LAN | Same stack as Miracast |
| DLNA renderers (older smart TVs) | UPnP AV | SSDP | Low-latency live stream pushed as a URL | Fallback only; shown with "higher delay" |
| Other Luma devices | Luma Cast receiver (future) | mDNS `_luma-cast._tcp` | WebRTC | Later; the protocol stays open |

The ThinkPad X1 (Intel BE200) supports P2P-GO/P2P-client, and Lunar Lake has
VA-API encode through `libva-intel-media-driver`. Both are verified present on
Luma today.

## Architecture

- **`luma-cast` session service** (D-Bus `org.projectluma.Cast1`, a user
  service in `luma-background.slice`'s system category, not frozen):
  - **Discovery** aggregates protocol backends into one device list. It merges
    the same physical device across protocols by name, MAC or IP, and ranks
    protocols by quality: Cast Streaming / AirPlay mirroring > MS-MICE >
    Miracast P2P > DLNA. It remembers recent and pinned devices and their last
    mode.
  - **Sessions** hold one active cast: source (screen, extend, display, app),
    optimization (receiver or local), audio (to receiver or stay local), state
    and stats.
  - **Backends** run as separate processes behind a small internal D-Bus
    interface, so a backend crash never takes down the desktop or the list:
    `luma-cast-googlecast`, `luma-cast-airplay`, `luma-cast-miracast` (P2P and
    MICE) and `luma-cast-dlna`. Their licenses stay with their upstream.
- **Capture** uses Mutter's ScreenCast API directly. The service runs inside
  the session, so it is trusted like the Shell's own screen recorder; sandboxed
  apps still use the portal.
  - *Mirror*: `RecordMonitor`.
  - *Extend*: `RecordVirtual`, a virtual monitor at the receiver's native mode.
    It is added to the display layout to the right of the laptop, so windows
    can be dragged onto the TV.
  - *One display*: `RecordMonitor` for that connector.
  - *One app*: `RecordWindow` for the app's windows. The service composes the
    presentation surface: the person's wallpaper (blurred slightly at the
    receiver's size), the window scaled to fit with 4% padding, rounded corners
    and the Luma window shadow, and the app's other windows or dialogs following
    it. It is composed on the GPU (GStreamer GL compositor or a Clutter
    offscreen stage) at the receiver's frame rate.
- **Optimize for** uses `org.gnome.Mutter.DisplayConfig`:
  - *Receiver*: temporarily apply a laptop mode matching the receiver's aspect
    (or the nearest scaled mode), and restore the exact previous configuration
    on Stop, crash or disconnect.
  - *This laptop*: leave the laptop alone and letterbox the stream.
- **Encoding**: GStreamer with VA-API (`vah264lpenc`, `vavp9enc` where
  supported) and a software fallback (OpenH264, libvpx). Adaptive bitrate from
  receiver feedback (RTCP) and per-device profiles (resolution, fps, codecs
  the receiver advertises). Target latency is under 150 ms on Cast Streaming
  and Miracast.
- **Audio**: a PipeWire sink "<Device name>" is created for the session and
  becomes the default output while casting if the person chooses. Its latency
  is matched to video.
- **Privacy while casting**:
  - Do Not Disturb turns on automatically, and the Shell's banner stack is
    never drawn on a captured monitor (Mutter's `is-recording` handling plus a
    Luma rule).
  - Password prompts over a mirrored screen are covered on the receiver.
  - The lock screen ends the cast.
- **Security**:
  - Devices are only on the local network or Wi-Fi Direct. A PIN or pairing
    code is shown in Luma's own dialog when the receiver requires it.
  - Pairing credentials are stored in the keyring.
  - Nothing is sent to a device the person didn't pick.
  - Every session is logged with device and protocol (not content) for Vitals.

## What people see

- **Quick Settings › Cast** (a tile beside Screen Recording). Pressing the tile
  opens a device menu:
  - Screens appear as they're found: recent first, then nearby, with a small
    icon for TV, speaker-display, computer or conference room.
  - A device that needs Wi-Fi Direct shows "Connects directly".
  - Unavailable devices never show.
- **Choosing a device** opens one compact sheet, in the style of macOS's
  Screen Mirroring menu and the ScreenCast chooser:
  - **Share:** Entire screen · Use as a separate screen · One app… · (one
    display on multi-monitor machines).
  - **Optimize for:** <Device> · This computer (mirroring only).
  - **Sound:** Play on <Device> · Keep on this computer.
  - A **Start** button; the last choices for that device are pre-selected, so a
    second cast is one click.
- **One app…** shows the running app windows as live thumbnails, reusing the
  dock preview style.
- **While casting**:
  - The shelf shows a cast indicator with the device name.
  - Its menu offers Stop, switching what's shared without reconnecting, and
    sound output.
  - The Cast tile shows "Casting to Conference Room B".
- **Errors say what to do**, e.g. "Conference Room B didn't answer. Make sure
  it's on and connected to this network", "Enter the code shown on Living Room
  TV", or "Wi-Fi Direct isn't available while this network is in use; Luma will
  reconnect when you stop".
- **Settings › Displays › Cast:** remembered devices, "Silence notifications
  while casting" (on), default sound, and "Allow casting to devices that need
  Wi-Fi Direct".
- **Apps** get the standard ScreenCast portal for in-app sharing, plus a kit
  API `luma_appkit.cast` for "Cast this" buttons, e.g. Reel or Tide sending
  media directly to Cast or AirPlay receivers without mirroring.

## Testing

- Receivers in CI:
  - Open Screen's standalone cast receiver;
  - UxPlay (AirPlay receiver);
  - a Miracast sink built from GNOME Network Displays' test sink or MiracleCast's sink;
  - a DLNA renderer (gmrender-resurrect).
- Every mode is checked with pixel comparisons of the received stream
  (wallpaper composition, letterboxing, extend layout) and with latency and
  frame-drop measurements.
- Real devices are tested only with the owner's approval of which receivers
  may be used.

## Workstreams

1. **Core**: the `luma-cast` service, discovery merge, sessions, capture and
   composition, optimization, encoding, audio, privacy rules, D-Bus API and the
   kit API.
2. **Google Cast and Miracast/MS-MICE/DLNA backends.**
3. **AirPlay backend**: feasibility, legal review, then implementation.
4. **Shell and Settings**: Quick Settings tile and menu, sharing sheet, app
   picker, indicator, Settings page, and the banner rule on captured monitors.
