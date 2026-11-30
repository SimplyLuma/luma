# luma-nearby-hand

Reference implementation of Hand/1 (docs/nearby/protocol.md), Luma's open nearby sharing protocol (ADR-059 §5):
offers, accept/decline/block, resumable per-item transfer with SHA-256 checks, progress, cancel, receipts, reach
(Nobody, My devices, Contacts, Everyone with a 10-minute revert, Ask first) and one-time codes.

- `luma_nearby_hand.transport.Transport` is the session interface Hand needs. luma-nearbyd provides it over its QUIC
  sessions; `TlsTransport` is the stand-in (TLS 1.3 over TCP, Ed25519 identity, peer id = SHA-256 of the SPKI).
- `luma-nearby-hand serve|send|reach|peers|id` runs Hand on the stand-in. Received files land in the XDG download
  directory with a notification. Reach `nobody` means no announce and every session refused.
- D-Bus surface for the shell and the share sheet: `data/dbus/org.projectluma.Nearby1.Hand.xml`. Bridges:
  docs/nearby/bridges.md.

Tests: `python3 -m pytest tests`.
