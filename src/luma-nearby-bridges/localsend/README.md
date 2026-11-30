# luma-nearby-bridge-localsend

LocalSend 2 bridge for Luma Nearby (ADR-059 section 6). It speaks bridge/1
(`docs/nearby/bridges.md`) on stdin/stdout and the LocalSend protocol v2 on the network:
multicast discovery on 224.0.0.167:53317 and HTTPS on TCP 53317.

    luma-nearby-bridge-localsend --staging DIR

- Received files are written only under `DIR` (as `name.part`, renamed when complete); sender file
  names are reduced to relative paths without `..`. `received` lists paths relative to `DIR`.
- A successful offer ends with `received`; a declined, cancelled or failed offer ends with `done`.
  Every send ends with exactly one `done`.
- LocalSend text messages (`text/plain` with the whole text in `preview`) are offered with
  `preview.text` and delivered in `received.texts`; nothing is written to disk for them.
- `reach` with `receive: false` refuses incoming offers (LocalSend 403). With receive off and discover
  off the bridge does not announce or answer announcements.
- Peers are re-announced every 15 s while discover is on and reported lost after 50 s of silence.
- Peer certificates are pinned to the fingerprint they announce; the bridge presents its own
  certificate as a client (the official clients require it).

Requirements: Python 3 (stdlib) and the `openssl` command for the per-run certificate.

Tests: `python3 -m pytest tests` (two bridges over loopback).
