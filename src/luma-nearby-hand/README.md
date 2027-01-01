# luma-nearby-hand

Reference implementation of Hand/1 (docs/nearby/protocol.md), Luma's open nearby sharing protocol (ADR-059 §5):
offers, accept/decline/block, resumable per-item transfer with SHA-256 checks, progress, cancel, receipts, reach
(Nobody, My devices, Contacts, Everyone with a 10-minute revert, Ask first) and one-time codes.

- `luma_nearby_hand.transport.Transport` is the session interface Hand needs. luma-nearbyd provides it over its QUIC
  sessions; `TlsTransport` is the stand-in (TLS 1.3 over TCP, Ed25519 identity, peer id = SHA-256 of the SPKI).
- `luma-nearby-hand serve|send|reach|peers|id` runs Hand on the stand-in. Received files land in the XDG download
  directory with a notification. Reach `nobody` means no announce and every connection
  closed before the handshake, which would show this device's key.
- `luma-nearby-hand daemon` (user unit `luma-nearby-hand.service`, started with the graphical session) owns
  `org.projectluma.Nearby1.Hand` on `/org/projectluma/Nearby1` for the Shell and the share sheet
  (`data/dbus/org.projectluma.Nearby1.Hand.xml`): Hand/1 on the stand-in, LAN discovery while a caller holds
  `StartDiscovery`, and the bridge/1 supervisor (docs/nearby/bridges.md) that runs
  `/usr/libexec/luma-nearby-bridge-<name>` under `systemd-run --user` as reach allows and merges their peers.
  Test switches: `LUMA_NEARBY_HAND_DISCOVERY=dir:<path>`, `LUMA_NEARBY_BRIDGE_DIR`, `LUMA_NEARBY_BRIDGE_SANDBOX=0`,
  `LUMA_NEARBY_NAME`, `LUMA_NEARBY_HAND_PORT`, `LUMA_NEARBY_COMMAND` (luma-nearbyd's command).
  Apps in a sandbox may call only what sending needs (`SANDBOXED_MAY` in `daemon.py`).

Who can see this device is one choice, made here (`SetReach`) by Settings › Nearby and Quick Options › Nearby alike:

- `luma_nearby_hand.beam` passes Nobody, My devices and Contacts on to luma-nearbyd, which beams. `BeamOpen` says when
  Beam, changed on its own page, is still seen by more. A choice that couldn't be passed on yet waits, and gives way to
  a stricter one made on that page meanwhile.
- `luma_nearby_hand.settle` runs once, at the first start that knows of it, and again after a downgrade: before, Settings
  set luma-nearbyd and Quick Options this service. Each gets the stricter of the two; `hand.json` notes it as `settled`,
  and a notification says so when the person would find something changed.
- `data/who-can-send.json` is what the two say about it. `tests/who_can_send.py` runs a switch's own code against this
  service with three made-up devices that try to send, and holds its words to that list; it runs when gnome-shell,
  gnome-control-center and luma-nearby-hand are built.

Tests: `python3 -m pytest tests` (`test_daemon.py` needs PyGObject and dbus-daemon).
