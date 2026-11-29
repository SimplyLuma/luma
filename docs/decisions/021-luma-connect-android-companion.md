# ADR-021: Luma Connect for Android is a companion bridge on the existing continuity protocol

- **Status:** Accepted; implemented in `src/luma-connect-android` and `src/luma-continuity/luma_continuity/companion*.py`
- **Date:** 2026-09-13, updated 2026-11-29
- **Reviewers:** security (Class D: pairing, identity, remote control), desktop shell, release engineering
- **Supersedes:** none
- **Revisit trigger:** Google Play rejects the accessibility or keyboard declarations; Android removes
  self-signed mutual TLS with Keystore keys; before any release enables remote control by default; when the
  Beam wire format lands (screen share moves from `luma-media/1` to Beam)

## User problem

A person who runs Luma on a computer but keeps an Android phone loses the
continuity people expect from a single-vendor ecosystem: copy on one device and
paste on the other, phone notifications on the computer, the phone as a webcam,
sending files and links, seeing and controlling the phone, calls, texts and call
history. The bridge must be honest about platform limits, progressive in
permissions, visibly revocable, and never marketed as parity with Luma-to-Luma
devices.

## Constraints

- **No root.** The Android app works from a normal install. Features that need more
  privilege use Android's own wireless debugging ("Power Mode"), started by the
  person, never an exploit.
- **Native core independence.** The companion lives on the person's own phone. It is
  not Luma's Android runtime and provides no Luma core capability; Luma behaves
  identically when no companion is paired.
- **One protocol.** `src/luma-continuity` owns `luma-continuity/1`: TLS 1.3 with ALPN,
  exact SHA-256 leaf pinning, length-prefixed canonical JSON, directional grants and
  an at-most-once request journal. A second protocol would duplicate a Class D trust
  boundary.
- **Android platform limits:** background clipboard reads are blocked since Android 10;
  screen capture needs per-session consent since Android 14 and stops on lock in
  Android 15; camera services cannot start from the background; only the default
  dialer can read or answer calls through Telecom; accessibility control is revoked
  under Advanced Protection; Android 17 adds a local-network runtime permission.
- **Distribution.** Google Play permits SMS and call log access only to default
  handler apps, and since Android 13 sideloaded apps hit "restricted settings" for
  notification and accessibility access.
- **Naming.** The Android app and the desktop feature share the name **Luma Connect**.

## Existing standards and options

### KDE Connect protocol

Mature and GPL-licensed, with TLS and trust-on-first-use certificates. Adopting it
would add a second pairing and authorization model beside `luma-continuity/1`,
without directional grants or the replay journal. Studied, not used.

### AirSync-style design

AirSync (MPL-2.0 with additional restrictions) uses one static AES key in a QR code
over cleartext WebSocket and an unauthenticated WebDAV server. Its screen features
are scrcpy over ADB. The security model is rejected; the ADB-QR pairing idea is
adopted at the design level only. No code is used.

### Extend `luma-continuity/1` with a companion profile (chosen)

Keep the transport, journal and grant semantics. Add companion capabilities, a QR
invitation, and separate long-lived streams for video, input and files.

### Do nothing

Leaves mixed-device users with third-party tools that cannot integrate with Luma's
notification, clipboard, camera, messages and phone owners.

## Decision

1. **Protocol.** The Android app implements `luma-continuity/1` exactly. The contract is
   `docs/research/luma-connect-android-protocol.md`. Kotlin lives in
   `src/luma-connect-android/protocol`, a pure JVM module tested against the Python
   modules (`DaemonInteropTest`, enabled with `LUMA_INTEROP_PYTHON`).
2. **Pairing.** Schema `org.projectluma.companion-pairing/v1`. The desktop owner selects
   grants for both directions, then shows a QR code with the desktop's full certificate
   pin and a single-use 128-bit secret (ten minutes, five wrong attempts). The phone pins
   that certificate, returns its own certificate and the secret inside TLS, and may only
   narrow grants. Both devices display the same six-digit code. Grants remain
   directional and revocable from either device. No account is needed.
3. **Identities.** The phone's key is a non-exportable P-256 key in Android Keystore.
   Companion device certificates may be valid up to 398 days. `device.rotate` replaces
   a certificate over the existing link without re-pairing: the phone renews 60 days
   before expiry, the desktop 10 days before its 30-day expiry.
4. **Capabilities** (receiver's point of view, `Capabilities.kt` = `policy.py`):
   `device.status`, `device.ring`, `device.rotate`, `clipboard.write`, `clipboard.read`,
   `links.open`, `files.write`, `notifications.mirror`, `notifications.act`,
   `media.mirror`, `media.control`, `input.control`, `camera.stream`, `screen.view`,
   `screen.control`, `dnd.set`, `hotspot.request`, `auth.request`, `auth.response`,
   `bluetooth.bond`, `messages.read`, `messages.send`, `calls.read`, `contacts.read`.
   `companion_desktop.PHONE_TO_DESKTOP` and `DESKTOP_TO_PHONE` bound what pairing offers.
5. **Streams.** Camera and screen video use `luma-media/1`; phone-as-trackpad uses
   `luma-input/1`; files use `luma-files/1` (resumable, whole-file SHA-256). Each is a
   mutually authenticated TLS 1.3 connection to a single-use listener, authorized by
   one journaled request that names the session.
6. **Two builds.** `play` (Google Play) and `full` (direct download) share one source
   tree. Only `full` declares `READ_SMS`, `SEND_SMS`, `READ_CONTACTS` and
   `READ_CALL_LOG`; the Play build never offers texts, call history or contacts.
   Screen control (accessibility) and Luma Keyboard need Play declarations.
7. **Calls.** Live calls use Bluetooth hands-free: the computer is the HFP unit through
   PipeWire telephony. Call history is a read (`calls.read {operation: "history"}`) from
   the phone's call log; `calls.control` and call snapshots are not offered by Android.
8. **Access tiers.** *Pair* (no Android special access), *one-time permission*
   (notification listener, Luma Keyboard, accessibility, notification policy, SMS, call
   log, contacts), *Power Mode* (desktop-driven wireless debugging with the system
   `adb` and `scrcpy`) and *not offered* (anything that needs root or a system
   signature).
9. **Location.** `src/luma-connect-android/`, Gradle-built, application ID
   `org.projectluma.connect`, minSdk 29, targetSdk 36.
10. **Desktop ownership.** Desktop effects stay with their owners: notifications through
    `org.freedesktop.Notifications`; clipboard through a Luma GNOME Shell interface (a
    Wayland client cannot own the clipboard in the background); media through one MPRIS
    player per phone; trackpad through Mutter RemoteDesktop; camera and screen through
    GStreamer/PipeWire; texts in Prairie Messages; call history and contacts through
    `org.projectluma.Connect1.CompanionRead` for Prairie Phone; settings and pairing UI
    in the Luma Connect application.

## Consequences

- One audited trust model serves Luma phones and Android phones.
- The phone runs a TLS listener on the local network, reachable only by paired
  certificates. It is a new attack surface and must stay inside the pinned trust
  manager and strict payload validation. Results the phone returns to `CompanionRead`
  are re-validated and bounded on the desktop.
- Connection-per-request TLS adds a handshake to every control request; high-rate
  traffic uses the long-lived streams.
- The request journal has an `expires` column so tombstones of expired requests can be
  pruned instead of exhausting the fixed 10 000-request quota.
- Google Play review is a dependency for accessibility-based control and the keyboard.
- Maintenance: a JVM/Gradle toolchain sits in a Python/C/RPM repository.

## Compatibility and migration

- Existing `luma-continuity` journals migrate in place (`ALTER TABLE requests ADD COLUMN
  expires`). Old rows keep `NULL` and are never pruned.
- Existing Luma-to-Luma pairings, the message-pairing schema and the 30-day identity
  default are unchanged.
- Adding capability names widens `CAPABILITIES`; older daemons reject unknown names, so
  a companion paired with a newer desktop fails closed on an older one.

## Recovery and reversal

- Removing the Android app removes its key; the desktop entry is revoked from Luma
  Connect. Revocation takes effect on the next connection on both sides.
- Removing `companion*.py` and the capability additions leaves the journal readable by
  the previous code (the extra column and table are ignored).
- Grants cannot be "un-shared" retroactively: data already sent (a notification, a
  file) remains on the receiving device.

## Verification

- Kotlin protocol unit tests and the Python companion suites on every change.
- Emulator end-to-end drivers in `src/luma-connect-android/tools/` (`emulator_*_e2e.py`)
  run the APK on an Android 16 emulator against the desktop modules.
- Not yet observed: physical Android 10, 14, 15 and 16 phones; Doze and OEM battery
  managers; network change and reboot recovery; the desktop owners (Notify actions,
  MPRIS, Mutter input, GStreamer sink) in a Luma session; Play pre-launch report;
  accessibility of the phone UI (TalkBack, font scale 200%); an independent security
  review of pairing and the streams.

## Sources and licenses

- Android: background clipboard (<https://developer.android.com/about/versions/10/privacy/changes>),
  foreground service types and timeouts (<https://developer.android.com/develop/background-work/services/fgs/timeout>),
  MediaProjection consent (<https://developer.android.com/about/versions/14/behavior-changes-14>),
  CompanionDeviceManager (<https://developer.android.com/reference/android/companion/CompanionDeviceManager>),
  local network permission (<https://developer.android.com/privacy-and-security/local-network-permission>).
- Play policy: SMS and Call Log (<https://support.google.com/googleplay/android-developer/answer/10208820>),
  AccessibilityService (<https://support.google.com/googleplay/android-developer/answer/10964491>).
- Studied, not incorporated: AirSync (<https://github.com/sameerasw/airsync-android>, MPL-2.0 with
  additional terms), KDE Connect (<https://invent.kde.org/network/kdeconnect-android>, GPL-2.0-or-later).
  Power Mode runs the system scrcpy (<https://github.com/Genymobile/scrcpy>, Apache-2.0); nothing is vendored.
- Incorporated dependency: Bouncy Castle `bcpkix-jdk18on` 1.81 (MIT-style Bouncy Castle licence) for
  certificate construction.
