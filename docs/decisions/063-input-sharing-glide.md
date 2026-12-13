# ADR-063: Keyboard and mouse across your devices (Glide)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Owner:** Project Luma
- **Working name:** Glide. The picker asks "What are we connecting to?". The name is undecided.
- **Review basis:**
  - Luma: ADR-054 (Connect Sync: device keys, signed member list, peer lane), ADR-055 §5 (records sealed to members), ADR-059 (`luma-nearbyd`), ADR-061 (Continuity Camera's offer records), ADR-062 (Universal Clipboard); Mutter 50.4 and GNOME Shell 50.3 with Luma's patches on main.
  - [Mutter `org.gnome.Mutter.InputCapture` and `RemoteDesktop` D-Bus APIs](https://gitlab.gnome.org/GNOME/mutter/-/tree/main/data/dbus-interfaces); [`meta-remote-access-controller.c`](https://gitlab.gnome.org/GNOME/mutter/-/blob/main/src/backends/meta-remote-access-controller.c). The Shell inhibits both APIs while the screen is locked ("Session creation inhibited"; open sessions close).
  - The [xdg-desktop-portal InputCapture](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.InputCapture.html) and [RemoteDesktop](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) portals. xdg-desktop-portal-gnome 50 can't remember an InputCapture grant ([persistence landed for 51](https://gitlab.gnome.org/GNOME/xdg-desktop-portal-gnome)).
  - [libei](https://gitlab.freedesktop.org/libinput/libei) 1.6 (MIT); [`reis`](https://github.com/ids1024/reis) 0.7, a pure-Rust ei/eis implementation (MIT).
  - [lan-mouse](https://github.com/feschber/lan-mouse) 0.11 (GPL-3.0; InputCapture portal + `reis`, UDP with DTLS; issue #247, the GNOME capture dialog that keeps coming back).
  - [Deskflow](https://github.com/deskflow/deskflow) 1.27 (GPL-2.0; Synergy/Barrier/Input Leap line; TCP 24800, TLS pinned by fingerprint, a hand-made screen layout; libei + portals on Wayland). [Input Leap](https://github.com/input-leap/input-leap) is archived.
  - [Apple Universal Control](https://support.apple.com/en-us/102459): same Apple Account, devices awake and unlocked, an arrangement in Displays settings, then pushing through the edge; it runs over AWDL ([Eclectic Light, 2022](https://eclecticlight.co/2022/06/06/inside-universal-control/)).
  - Latency: [RFC 9221](https://www.rfc-editor.org/rfc/rfc9221.html) (QUIC unreliable datagrams); the [Noise Protocol Framework](https://noiseprotocol.org/noise.html) (IK; §11.4 explicit nonces for lossy transports); [`snow`](https://github.com/mcginty/snow) 0.10 (`StatelessTransportState`); Linux `cfg80211_classify8021d` (DSCP 46 → user priority 6 → WMM AC_VO, RFC 8325).
- **Revisit trigger:** `luma-nearbyd` ships its peer lane; Luma moves to a portal (or Mutter access checks) that gates these APIs per executable; phones leave phoc for Mutter; a request for drag-and-drop of files across devices.
- **Extends:** ADR-054, ADR-061, ADR-062.

## User problem

Someone on the couch has a laptop on their lap, a tablet to the right and the TV across the room, all signed in to their Luma account. They want to push the pointer off the laptop's edge and keep working on the tablet or the TV: the same keyboard, the same mouse, copy here and paste there. They don't want a layout to draw, a code to type or a server to configure. The devices already know they belong to the same person.

## Decision

### 1. Push, pick, glide

1. The pointer pushed against any outer edge of the screen makes the edge bulge with the push. Past the threshold it pops into a card at that point: "What are we connecting to?", listing the account's devices that are online now. Pointer, arrow keys and Enter, or a TV remote pick one. Esc or moving away closes it.
2. The pick replaces Apple's arrangement. Luma doesn't know where devices sit in the room, so it asks once, at the moment it matters. That edge then leads straight to that device for the session: pushing through it again shows no card. The pointer comes back through the target's opposite edge. The other edges still offer the card.
3. Every device class can be controlled: computers, tablets, TVs and phones. Luma doesn't decide which pairs make sense.
4. Shown on the target: "Dell XPS 14 is controlling this", with Stop, in the status island (the phone's lip, the TV bar). The controlling device shows "Using Surface Pro 11" with ×. Both devices keep their own input working.

### 2. Sessions and safety

1. **On by default, no pairing.** Every Luma device signed in to Connect with Sync on takes part. Settings › Luma account › Sync gets a "Keyboard and mouse" group with two switches, both on: "Use keyboard and mouse on your other devices" and "Let your other devices control this one". There is no prompt at any step.
2. **A session ends** after 60 minutes without a crossing, when either device locks, sleeps or logs out, on Stop or ×, or after 5 seconds without the peer.
3. **Locked means never.** Mutter refuses capture and injection while the Shell's lock screen is up, and closes open sessions when it appears. A locked device can't be controlled, and its lock screen can't be typed into from another device.
4. **One key home.** Holding Esc for ¾ s on the controlling keyboard brings the pointer back at once. A tap of Esc still reaches the target as Esc.
5. **Fail-safe.** While the pointer is away, 300 ms without a heartbeat from the target brings it home, and the target lets go of every key and button it was holding. If either daemon crashes, its Mutter session closes, which has the same effect. A stuck modifier can't outlive the link.

### 3. Trust: own devices only

1. Each `luma-glide` daemon makes an X25519 key when it starts and keeps it in memory. Connect Sync publishes the public half in an `offer.<device>` record in a new `glide` zone (`glide.py`, as Continuity Camera's offers work, ADR-061 §1): the port, LAN addresses, the key and the device class. The record is sealed to every member's X25519 key and signed with the device's identity key. It lives 10 minutes and is renewed every 5 while Glide runs. While the Hub doesn't answer a device sees no renewals, so it judges offers at the Hub's last answer, for 4 hours at most. TVs are readers and writers here; Universal Clipboard still never reaches a TV (ADR-062 §1).
2. A connection is a Noise handshake, `Noise_IK_25519_ChaChaPoly_BLAKE2s`. The initiator knows the target's key from its offer. The target accepts only a static key that appears in a verified, unexpired offer from a current, non-revoked member. A device of another account, or one removed from the account, fails the handshake.
3. The Hub sees an opaque zone change every 5 minutes. It never sees who controls whom, or any address or key.
4. `org.projectluma.ConnectSync1.PublishGlideOffer` and `GlidePeers` are callable only by `/usr/libexec/luma-glide` (`callers.py`, by executable and bus name).
5. A sandboxed app can't reach `org.projectluma.Glide1` (no talk permission), so no app can start a session. Only the person's own pointer push or the Shell's picker can.

### 4. Capture, injection and the wire

1. **Capture (controlling device):** `luma-glide` calls Mutter's `org.gnome.Mutter.InputCapture` directly, the in-session API that xdg-desktop-portal-gnome wraps. It puts one barrier on the session's edge and reads events over EIS with `reis`. There is no portal dialog: Glide is a system component and the person is signed in. Events arrive per libinput frame, without Clutter's per-frame motion compression.
2. **Entering right after a pick:** the Shell warps the pointer to the edge and pushes 1 px of virtual motion into the capture barrier. Barriers apply to every pointer device, so Mutter activates capture with no second push. (Proved in `tests/two-shells.sh` with a RemoteDesktop virtual pointer.)
3. **Injection (controlled device):** a Mutter `RemoteDesktop` session with no screencast, `ConnectToEIS`: Mutter's absolute pointer over the logical monitors, plus a keyboard, buttons and scroll. The target keeps the cursor position itself, so it knows when the pointer leaves through the entry edge and where along it.
4. **One UDP socket, DSCP EF.** After the handshake, every datagram is ChaCha20-Poly1305 with an explicit 64-bit nonce and a 64-packet replay window.
   - Motion and scroll travel as cumulative fixed-point totals (1/256 px since the session began). A lost datagram's motion arrives in the next one, nothing is resent, and stale datagrams are dropped by sequence number.
   - Keys, buttons, enter/leave and control messages form a small reliable, ordered channel on the same socket: sequence numbers, a cumulative ack, and a resend after 2×RTT (at least 8 ms). A button carries the motion total it follows, so a click lands where the pointer was.
   - A 50 Hz heartbeat runs while the pointer is away. It detects loss and keeps both Wi-Fi radios out of power save.
   - DSCP 46 maps to WMM voice, the lowest-latency Wi-Fi queue, on Linux stations.
   - There is no pointer prediction. Each frame is injected the moment it arrives.
5. **Off the LAN:** frames go through the Hub's live relay (`/api/sync/v1/live`) with the same encryption. When `luma-nearbyd` ships, the session moves onto its QUIC peer lane (RFC 9221 datagrams for motion, one stream for the reliable channel), and the Noise layer is dropped there. The message format stays the same.
6. **Clipboard:** Universal Clipboard (ADR-062) already moves copies between Computers and Handhelds. Each crossing carries the time of the source's newest copy. The target asks Connect Sync to read the clipboard zone at once, so the copy is there before the first paste.

### 5. Pieces

- `src/luma-glide`: a Rust user service, D-Bus activated (`org.projectluma.Glide1`: `Start(device, edge)`, `Stop`, `Status`, `Peers`, `Stats`, `StateChanged`). It is one static binary of about 2.5 MB, used for both roles.
- `luma-connect-sync`: `glide.py` (the zone, offers, `PublishGlideOffer`, `GlidePeers`, `GlidePeersChanged`).
- GNOME Shell patch 0413, `js/ui/lumaGlide.js`: pressure barriers, the bulge, the card, the nudge, and the island pills. It follows the Design Center reference `mockups/glide/` (design-center ff19e7b).
- gnome-control-center: the two switches on the Sync page.
- Phones on phoc (wlroots) need a second injection backend (`zwlr_virtual_pointer_v1`, `zwp_virtual_keyboard_v1`) in the same daemon.

## Alternatives rejected

- **Adopt lan-mouse or Deskflow.** Both are GPL and built around a hand-drawn layout and pairing. Deskflow is TCP-only, so a lost packet stalls motion behind it. lan-mouse goes through the portal, which on GNOME 50 asks again for every session. Glide reuses their transferable piece, the ei protocol through `reis`, and keeps Luma's own trust and UI.
- **The InputCapture and RemoteDesktop portals.** On GNOME 50 they ask on every session, which is the prompt spam Luma avoids. The Mutter APIs underneath are the same, without the dialog.
- **The Shell captures input in JavaScript.** Clutter compresses motion to one event per frame and adds a D-Bus hop per event. EIS delivers libinput frames straight to the daemon.
- **TCP or one ordered stream for everything.** Head-of-line blocking turns one lost packet into a visible stall. Motion must never wait behind a resend.
- **QUIC now.** It is right for the peer lane, which `luma-nearbyd` will own. Before that, Noise over UDP with explicit nonces gives the same security with no TLS stack, and in pure Rust it cross-compiles to every Luma CPU.
- **Directional setup (Apple's arrangement).** Luma has no indoor positioning, and a layout to draw is setup. Asking once, at the edge, costs one click.
- **Pointer prediction.** It overshoots when the hand stops, and on a LAN the network is not the bottleneck.

## Tradeoffs

- Without the Shell patch, pushing through needs a pre-armed edge (`luma-glide start DEVICE EDGE`). With it, the card arms the edge.
- Any unsandboxed program running as the person can call Mutter's InputCapture and RemoteDesktop today, Glide or not. Gating those APIs per executable is the revisit trigger.
- On Wi-Fi, the tail comes from the radios, not from Glide. On the home LAN, Glide's own work is under 0.1 ms per frame (two headless Mutters on one host, end to end: p50 0.06 ms). Over Wi-Fi, Surface → TV measured p50 2.1 ms, p95 4.4 ms, p99 32 ms end to end, from a synthetic source at 250 Hz. Wi-Fi power save on a sleeping sender adds tens of milliseconds at p95. The heartbeat keeps an active session awake.
- A TV gets no clipboard, as ADR-062 decided. Pasting text into a TV field over the Glide channel is a follow-up.
