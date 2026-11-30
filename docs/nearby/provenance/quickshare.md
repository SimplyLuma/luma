# Provenance review: Quick Share bridge

Reviewed 2026-11-29 for ADR-059 §6. Verdict: **passes**. The bridge may ship.

## What ships

`luma-nearby-bridge-quickshare` (src/luma-nearby-bridges/quickshare/) is a separate executable that speaks bridge/1
to the Hand host. It links a vendored copy of rquickshare's `core_lib` (`rqs_lib`).

| Component | Origin | Revision | Licence |
|---|---|---|---|
| rqs_lib (core_lib) | github.com/Martichou/rquickshare, `core_lib/` | 378d8ae969941bee4bf60ad34ac9cf8bb7005eb7 (2025-06-16) | GPL-3.0 (LICENSE in the vendored copy) |
| `proto_src/*.proto` except wire_format | Google Nearby Connections / Nearby Share public protos (github.com/google/nearby) | as vendored | Apache-2.0, "Copyright 2020 Google LLC" headers intact |
| `proto_src/wire_format.proto` | Chromium (Nearby Share sharing frames) | as vendored | BSD-3-Clause, "Copyright 2020 The Chromium Authors" header intact |
| bridge (src/main.rs) | Luma | this repo | GPL-3.0-or-later |
| crates.io / git dependencies | Cargo.lock, vendored at package time | locked | listed in the RPM licence field, texts installed per crate |

The protocol knowledge rquickshare implements was documented independently by NearDrop
(github.com/grishka/NearDrop, `PROTOCOL.md`, released under the Unlicense, public domain) from observation of
the wire protocol and the public protos above. No code from NearDrop is used.

## Licence consequence

rqs_lib is GPL-3.0, so the bridge binary is GPL-3.0 as a whole. It runs as its own process and talks to the Hand
host only through JSON lines over stdin/stdout (bridge/1), so luma-nearbyd and Hand keep their own licences. The
source RPM carries the complete corresponding source (bridge, rqs_lib, vendored crates).

## Vendor-confidential material

None found.

- No Google keys, certificates, account tokens or device identities. In the paired-key exchange rquickshare sends
  random bytes (`secret_id_hash` = 6 random bytes, `signed_data` = 72 random bytes, `inbound.rs`) and answers the
  peer's paired-key frame with `Unable`. That is the documented "not a contact" path that every Quick Share device
  accepts in Everyone mode; nothing is forged or replayed.
- Endpoint ids are 4 random characters per run. The announced name and device type are the ones the Hand host
  passes in `start` (Luma patch below); the bridge never claims to be a phone model or a Google device.
- UKEY2 uses fresh P-256 keys per connection (`p256` crate); key derivation is HKDF/HMAC-SHA256 from public specs.
- The protos are Google's own Apache-2.0 publication; no decompiled Play services code.

## Luma changes to the vendored copy

The first commit vendors core_lib unchanged (minus TypeScript bindings and npm files); the second commit is the
whole Luma diff:

- `set_device_identity(name, type)`: announce the Hand device name and kind instead of the hostname and "Laptop".
- Report a peer's refusal (reject, no space, unsupported, timed out) as `Rejected`, not `Disconnected`.
- Report a send that fails to connect or breaks (also before the handshake ends) and a dropped incoming transfer as
  `Disconnected` under its transfer id and direction; upstream logged these without telling the front end.
- `build.rs`: drop the TypeScript `bindings/index.ts` generation (wrote into the source tree).
- Remove the demo `core_bin`. Built with `default-features = false`: rqs_lib's BLE code (bluer, btleplug and a
  vendored libdbus) is not compiled; discovery is LAN mDNS (`_FC9F5ED42C8A._tcp`).
- Drop the `sys_metrics` git dependency (AGPL-3.0, used only for the hostname): the hostname is read from
  `/proc/sys/kernel/hostname`. The aarch64-only `dbus` (vendored libdbus) dependency is now part of the
  `experimental` (BLE) feature, so the bridge links no C library from it.

## BLE fast-init (src/ble.rs)

While the bridge discovers, it registers one BlueZ `org.bluez.LEAdvertisement1` (type broadcast, service data under
UUID 0xFE2C) over the system bus with zbus (MIT), and unregisters it when discovery stops. It uses the first powered
adapter and never powers one on. This replaces rqs_lib's `hdl/blea.rs` (bluer) and sends the same 24 service-data
bytes, taken from that file (GPL-3.0; this bridge is GPL-3.0-or-later), which reproduces what an Android phone
broadcasts while its share sheet looks for receivers. The frame is fixed: it carries no device identity, key or
secret, and no Google code is involved.
rqs_lib's BLE listener (`hdl/ble.rs`, which notices Android phones that are sharing) is not ported.

## Limits

- No Wi-Fi Direct or hotspot upgrade yet; BLE only wakes Android receivers (transfers stay on the LAN). Android devices must be on the same
  network with Quick Share visibility set to Everyone (or the Luma device sharing to them).
- Sending text is not supported (rqs_lib sends files only); the bridge answers such a send with `failed`.
- rqs_lib keys discovered peers by `ip:port` and gives incoming offers no endpoint id, so peer ids are
  `quickshare:<ip:port>` (discovered) and `quickshare:<sender name>` (offers); the host merges by address and name.
- Tested bridge to bridge (two network namespaces, 3 MiB file byte-exact, decline); not yet against Android.
