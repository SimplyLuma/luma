# luma-hop-net

Peer-to-peer QUIC between a person's own Luma devices across networks (Hop stream H2). It is a
library that `luma-hop` and `luma-nearbyd` link, plus two tools.

## Routes

In order of preference: same LAN, IPv6 direct, hole-punched IPv4 (with PCP, NAT-PMP or UPnP-IGD
port mappings where the router allows), then a relay where one is configured. Luma runs no relay:
Hop is peer to peer, and two networks that can't hole-punch get `Unreachable::NoDirectRoute` ("Can't
reach <device> directly from this network"). Luma runs only the address-check reflector
(`DEFAULT_REFLECTOR`, `luma-hop-rendezvous --reflector-only`); see docs/hop/connectivity.md. Every connection is QUIC with TLS 1.3 raw
public keys (RFC 7250) between ADR-054 device transport keys, so the relay carries ciphertext only.
A device is accepted only if the caller's `Trust` check admits its key (the account's member bundle,
security.md I-1).

## Other services

A service with a node of its own sets `Config::alpn`; nodes with different ones never connect. `Config::transport` has the
last word on datagram buffers, windows and timeouts. `Conn::open_uni` and `open_bi` take a priority, `Conn::send_datagram`
sends once. The defaults are Hop's.

## How it works

- **One UDP socket** carries STUN-framed control packets and QUIC. They are told apart by the first
  byte and the STUN magic cookie (RFC 7983; QUIC bit greasing is off). A check that opens a NAT
  mapping therefore opens the mapping QUIC then uses.
- **Candidates:** interface addresses (LAN IPv4, global and ULA IPv6), the reflexive address the
  reflector (or a full rendezvous) saw, a second reflector port to detect symmetric NAT, and a router port mapping.
- **Signals:** each offer or answer carries candidates, a session id and check key, a relay ticket,
  the account tag, a 128-bit nonce, a timestamp and a 60 s expiry. It is sealed to the recipient's
  transport key (X25519 from Ed25519, HKDF-SHA256, ChaCha20-Poly1305) and signed by the sender
  (security.md N-1). Replayed nonces, foreign accounts and stale signals are refused. Signals travel
  through the rendezvous or any other channel (`Node::signal_channel`, `Node::handle_signal`).
- **Checks:** both sides send STUN-framed checks on every candidate pair, authenticated with
  HMAC-SHA256 under the session key. A check from an unknown address adds a peer-reflexive path
  and gets a check back (symmetric NAT on one side). Checks run every 100 ms for 3 s, then every
  second on known paths, which keeps NAT mappings open and measures each path's RTT.
- **Relay:** with no direct path after 1.5 s, both sides open a relay session on the shared ticket.
  The relay pairs two signed binds and forwards datagrams, rate limited.
- **Route switching:** quinn sees each device at a stable virtual address (`fd68:6f70::/32`). The
  socket maps it to the current best live path, so a switch (LAN lost, IPv6 back, relay) keeps the
  QUIC connection, keys and streams (security.md N-4). On a local address change the node
  re-gathers, sends an update, and drops LAN paths on networks it left at once.

## Tools

    luma-hop-net key     --key PATH
    luma-hop-net serve   --key PATH --trust FILE [--reflector HOST:PORT|off] [--signal-in PATH --signal-out PATH]
                         [--rendezvous HOST:PORT --account HEX] [--forward HOST:PORT|unix:PATH]
    luma-hop-net dial    ... --peer HEX [--pings N] [--watch SECONDS]
    luma-hop-net forward ... --peer HEX --listen 127.0.0.1:PORT [--status FILE]
    luma-hop-rendezvous  --listen ADDR --reflector-only
    luma-hop-rendezvous  --listen ADDR --admit FILE [--relay-ports LO-HI | --no-relay] [--relay-rate BYTES]

Without `--rendezvous`, signals are hex lines on `--signal-out` / `--signal-in` (files, FIFOs,
/dev/stdin, /dev/stdout). `--reflector-only` answers only padded STUN Binding requests (never more
bytes than the request), 5 a second per source (IPv4 address or IPv6 /64, burst 20), 2000 a second
in all, and logs hourly totals, never addresses.

`forward --status FILE` writes the route readout (route, Local/Direct/Relayed, remote, path RTT,
QUIC RTT) as JSON every second.

## Tests

- `cargo test`: codec, sealing and route-class unit tests, and in-process end-to-end tests (direct,
  relay, refusal of a key outside the account, LAN dial, link stream).
- `tests/netns-nat.sh BIN_DIR SCENARIO [DELAY_MS]` (root): network-namespace NAT simulations with
  full-cone, address-restricted, port-restricted, symmetric and carrier-grade NAT routers, IPv6
  behind stateful firewalls, and a LAN-to-internet-to-LAN migration.
