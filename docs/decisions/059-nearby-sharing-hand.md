# ADR-059: Nearby sharing (Hand)

- **Status:** Accepted
- **Date:** 2026-11-27
- **Owner:** Project Luma
- **Review basis:** the share sheet on main (`luma_appkit/bar_share.py`, Nearby target placeholder); `luma-continuity` (`luma-files/1`, phone to desktop); ADR-054 device identity and transport keys and the peer lane (§1, §6a); ADR-051 contact identity; Quick Share (Google Nearby Connections, rquickshare), LocalSend 2, AirDrop (AWDL, OWL/OpenDrop), NearShare; BlueZ 5.8x, NetworkManager 1.5x (Wi-Fi P2P), as of November 2026
- **Revisit trigger:** Wi-Fi Aware (NAN) usable from NetworkManager on shipped Luma hardware; a public AirDrop or Quick Share interoperability programme; the Android companion shipping; a regulator-mandated interoperability API on another platform
- **Extends:** ADR-054 (device keys, account bundle, peer lane), ADR-051 (contact identity), ADR-052 (one permission system). ADR-060 (Beam) shares the service and trust model defined here.
- **Working name:** Hand. The UI says **Nearby**.

## User problem

Sending a file, link or text to a device in the same room needs the receiver to run the same vendor's OS. Luma has no nearby sharing: the share sheet's Nearby target is a placeholder, `luma-continuity` moves files only from a Luma phone to a Luma desktop on the same LAN, and nothing on Luma speaks Bluetooth LE advertising. A person with a Luma laptop, an Android phone and a friend's iPhone has no single place that reaches all three.

## Constraints

- One service owns nearby trust, discovery and transport. Sharing (this ADR) and casting (ADR-060) must not each grow their own discovery, keys and pairing.
- Works on every Luma device class (computer, phone, tablet, TV), x86_64 and aarch64, from the same source.
- No reachability without consent. A device is invisible to strangers by default; identifiers on the air rotate and cannot be linked across rotations without a shared key.
- No account required on the LAN. Devices of the same Luma account and saved contacts are recognised without the Hub; the Hub is never on the data path.
- Interoperability with other vendors goes through their open or reverse-engineered protocols, never through another vendor's device keys or forged hardware identity.
- Large files move at radio speed: no relay unless both peers fail to reach each other directly.

## Decision

### 1. One service: luma-nearbyd

`luma-nearbyd` is a Rust session service, D-Bus activated (`org.projectluma.Nearby1`), with one system helper for radio operations that need privileges (BLE advertising, Wi-Fi P2P group creation). It owns:

- **Trust:** device and contact keys, the reach setting, pairing codes.
- **Discovery:** BLE and DNS-SD (section 3).
- **Sessions:** authenticated, encrypted transport and its radio upgrades (section 4).
- **Hand:** offers, transfers, receipts (section 5).
- **Beam:** casting sessions (ADR-060).
- **Bridges:** plug-ins that speak another vendor's protocol (section 6). Each bridge is a separate process with its own sandbox profile; `luma-nearbyd` passes it a session or a file descriptor, never keys.

Apps reach it through the share sheet and the portal (`org.freedesktop.portal` share/file transfer), never directly.

### 2. Trust model

1. **My devices.** Devices in the person's ADR-054 account bundle. Each authenticates with its ADR-054 transport key (Ed25519, certified by the device identity key). No prompt; files land in Downloads with a notification.
2. **Contacts.** People in the person's contacts with a known Luma identity (ADR-051). Their devices prove possession of a key certified by that identity. Received items ask first unless the person turned that off for the contact.
3. **Everyone.** Unknown devices. Every offer asks first and shows the sender's self-declared name marked unverified.
4. **One-time code.** Two devices with no shared key pair with a short numeric code over SPAKE2 (RFC 9382); the result is a session key only, unless the person chooses to save the device, which stores its key under the contact or as a known device.
5. **Reach setting** (who can see this device): *Nobody*, *Only my devices*, *Contacts*, *Everyone*. *Everyone* reverts to the previous setting after 10 minutes on phones and laptops. *Ask first* is a separate switch and is always on for *Everyone*.
6. **Room mode (TV):** a TV may set *Everyone* permanently with no ask, for casting in a shared room (ADR-060), optionally gated by a 4-digit room code shown on the screen.

Keys live in the Secret Service with the ADR-054 keys. A device that leaves the account bundle stops being "my device" at the next bundle refresh.

### 3. Discovery

- **BLE.** Devices whose reach is not *Nobody* advertise a Luma service UUID with a rotating token, `HMAC(k, epoch)`, a capability field and a version. `k` is the account key for *my devices* and a per-contact key for contacts; for *Everyone* the token is random and only the capability field is meaningful. The token and the BLE address rotate together. A scanner tests tokens against the keys it holds, so only devices that already trust each other learn who is near.
- **DNS-SD** (`_luma-nearby._udp`) on the LAN with the same token in the TXT record and no names, for devices without Bluetooth or with Bluetooth off.
- Discovery runs only while a share sheet, the cast panel or *Everyone* is open, plus low-duty BLE scanning for *my devices* on mains power.

### 4. Sessions and transport

- **Protocol:** QUIC with TLS 1.3 raw public keys (RFC 7250). The peer's key must be the one discovery and trust (section 2) expect; for *Everyone* and one-time codes, the SPAKE2 key confirms the handshake.
- **Radio ladder:** same LAN first; then Wi-Fi Direct (NetworkManager P2P group, negotiated over the BLE/LAN control channel); Wi-Fi Aware when the revisit trigger is met; a relay (the ADR-054 peer-lane relay, end-to-end encrypted) only for *my devices* off-network. A session upgrades in place without restarting a transfer.
- **Off-network fallback:** when Wi-Fi Direct is unavailable on either side, the receiver opens a NetworkManager hotspot for the session (the NearShare/Quick Share pattern) and the sender joins it.

### 5. Hand

- **Items:** files, folders (as an archive stream with paths), links, text, contacts (vCard), and app objects through ADR-052's app records.
- **Offer:** sender name, verified or not, item count, types, total size and a preview (thumbnail or first line). The receiver accepts, declines or blocks.
- **Transfer:** resumable by item and offset, integrity checked per item, progress both sides, cancel either side.
- **Receipt:** items land in Downloads (or the app that owns the type, ADR-052) with a notification; *my devices* may open the item directly.
- **UI:** the share sheet's Nearby target lists devices in trust order (my devices, contacts, everyone), one entry per device whatever protocol reaches it.

### 6. Bridges

| Bridge | Protocol | Reach | Notes |
|---|---|---|---|
| Quick Share | Google Nearby Connections (rquickshare-derived) | Contacts / Everyone | LAN and hotspot upgrade; Wi-Fi Direct later |
| LocalSend | LocalSend 2 (HTTPS + multicast) | Everyone | LAN only |
| AirDrop | AWDL via OWL (MT7925; brcmfmac AWDL series when merged) | Everyone only | Experimental; Apple contact verification is not possible without Apple's certificates |

Bridged peers appear in the same list with the same offer and receipt UI. A bridge never sees Luma keys and never claims to be a device it is not.

## Alternatives rejected

- **Extend `luma-continuity`.** It is a single-direction file protocol between Luma devices on one LAN, with no discovery privacy, no trust levels and no transport upgrades. Its `luma-files/1` endpoint becomes a Hand compatibility path and is retired once both sides ship Hand.
- **Adopt Quick Share or LocalSend as the native protocol.** Quick Share's trust is tied to Google accounts and Android contacts; LocalSend has no device identity beyond a self-signed certificate and no off-LAN path. Both stay as bridges.
- **Separate daemons for sharing and casting.** Two discovery stacks would advertise twice, rotate identifiers out of step and ask for pairing twice.
- **Stable BLE identifiers.** They make every Luma device trackable.
- **Hub-mediated transfers.** The Hub would sit on the data path, need an account, and fail offline.

## Tradeoffs

- BLE advertising needs a privileged helper and controller support; devices without it are LAN-only.
- Token matching costs one HMAC per known key per advertisement; contact lists are bounded by matching only contacts with a Luma identity.
- The AirDrop bridge depends on specific Wi-Fi chips and out-of-tree kernel work and stays experimental.
- Hotspot fallback interrupts the receiver's Wi-Fi connection for the duration of the transfer.

## Order of work

1. Groundwork: luma-cast source on main (ADR-034), casting on aarch64, ADR-059 and ADR-060.
2. Core: `luma-nearbyd` with trust, BLE + DNS-SD discovery, QUIC sessions on the LAN, D-Bus API, tests on two VMs and two physical devices.
3. Hand v1: share sheet Nearby target, files/links/text, my devices and contacts, one-time codes, Quick Share and LocalSend bridges.
4. Off-network: Wi-Fi Direct and hotspot fallback; relay for my devices.
5. AirDrop bridge (experimental).
6. Publish the Luma nearby protocol as an open specification with a reference implementation.
7. Wi-Fi Aware and the Android companion.
