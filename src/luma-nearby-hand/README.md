# luma-nearby-hand

Reference implementation of Hand/1 (docs/nearby/protocol.md), Luma's open nearby sharing protocol (ADR-059 §5):
offers, accept/decline/block, resumable per-item transfer with SHA-256 checks, progress, cancel, receipts, reach
(Nobody, My devices, Contacts, Everyone with a 10-minute revert, Ask first) and one-time codes.

- `luma_nearby_hand.transport.Transport` is the session interface Hand needs. luma-nearbyd provides it over its QUIC
  sessions; `TlsTransport` is the stand-in (TLS 1.3 over TCP, Ed25519 identity, peer id = SHA-256 of the SPKI).
- `luma-nearby-hand serve|send|reach|peers|id` runs Hand on the stand-in. Received files land in the XDG download
  directory with a notification. Reach `nobody` means no announce and every session refused.
- `luma-nearby-hand daemon` (user unit `luma-nearby-hand.service`, started with the graphical session) owns
  `org.projectluma.Nearby1.Hand` on `/org/projectluma/Nearby1` for the Shell and the share sheet
  (`data/dbus/org.projectluma.Nearby1.Hand.xml`): Hand/1 on the stand-in, LAN discovery while a caller holds
  `StartDiscovery`, and the bridge/1 supervisor (docs/nearby/bridges.md) that runs
  `/usr/libexec/luma-nearby-bridge-<name>` under `systemd-run --user` as reach allows and merges their peers.
  Test switches: `LUMA_NEARBY_HAND_DISCOVERY=dir:<path>`, `LUMA_NEARBY_BRIDGE_DIR`, `LUMA_NEARBY_BRIDGE_SANDBOX=0`,
  `LUMA_NEARBY_NAME`, `LUMA_NEARBY_HAND_PORT`.

Tests: `python3 -m pytest tests` (`test_daemon.py` needs PyGObject and dbus-daemon).
