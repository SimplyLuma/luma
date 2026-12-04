# Hop connectivity

Hop is peer to peer, always. Two of a person's devices talk over a direct QUIC connection
(`src/luma-hop-net`). Luma runs no relay, so Luma's servers carry no session traffic.

## Routes

In order of preference:

1. Same LAN.
2. IPv6 direct.
3. Hole-punched IPv4, with a router port mapping (PCP, NAT-PMP or UPnP-IGD) where the router allows one.

When none of these works, `Node::connect` fails with `Unreachable::NoDirectRoute`. That happens about 6 s
after the other device answered. The viewer then says: **"Can't reach <device> directly from this
network."** If the other device never answers, it gets `Unreachable::NoAnswer` after 15 s and says
"<device> didn't answer". To read the reason from the `io::Error`, use `luma_hop_net::unreachable(&err)`.

No direct path means both networks give each destination its own mapping (symmetric NAT on both sides,
or symmetric on one and port-restricted on the other), or a firewall drops UDP. The netns matrix in
`src/luma-hop-net/tests/netns-nat.sh` shows which pairs hole-punch.

## What Luma runs: the address-check reflector

A device behind NAT can't see its own public address. The reflector answers a STUN Binding request with
the address and port it saw. It runs on udp/3478, and the second port, 3479, tells symmetric NAT apart.
Clients use it by default (`luma_hop_net::DEFAULT_REFLECTOR` = `hub.simplyluma.com:3478`). To override
it, set `Config::reflector` or the CLI's `--reflector HOST:PORT|off`.

- **Binary:** `luma-hop-rendezvous --listen 0.0.0.0:3478 --reflector-only`. It answers Binding requests
  and nothing else: no mailbox, no relay, no admission list.
- **No amplification:** a request shorter than its answer gets no answer. Luma clients pad theirs to
  44 bytes with RFC 5780 PADDING (`stun::binding_request`), so the answer (32 B for IPv4, 44 B for
  IPv6) is never larger than the request.
- **Rate limits:** each source (an IPv4 address or an IPv6 /64) gets 5 answers a second with a burst of
  20. All sources together get 2000 a second. At most 65,536 sources are tracked, about 3 MB.
- **Logs:** no addresses. Only hourly totals are logged: answered, rate-limited, too short, and not a
  Binding request.
- **Footprint:** a 0.8 MB static binary with about 0.5 MB RSS. The cap is MemoryMax=32M.

Connection offers (candidates, sealed to the recipient's key and signed: security.md N-1) travel over
another channel: Connect Sync's live relay in production (`Node::signal_channel` /
`Node::handle_signal`), or `--signal-in`/`--signal-out` in the CLI.

## In luma-hop

The daemon binds one node at start (`src/luma-hop/src/p2p.rs`), keyed with the device's Hop key, so
the device QUIC admits is the device Hop's TLS pins. Its signals ride the account's Hop room on
luma-coeditd (`org.projectluma.Coedit1`, document `signals`; the room id is an HMAC under the
account's naming key, and the signals' account tag is derived from it). While incoming Hop is on,
links across networks are served like LAN TCP connections; while it is off they are refused. A Hop
dial races the offered LAN addresses over TCP and, 250 ms later, a link across networks; the first
that finishes Hop's TLS handshake wins. When both fail and the device answered the offer, the
session ends `no-direct-route` and the viewer says "Can't reach <device> directly from this
network."; when it never answered, `unreachable` and "<device> didn't answer."

## Measured across real networks (29 Nov 2026)

Dialer: the Mac at the office (192.168.10.156, seen as 136.39.1.170). Server: luma-build at home
(192.168.1.172, seen as 136.39.62.100). Both are behind consumer NAT with endpoint-independent mapping.
luma-build's firewalld had no Hop port open. Offers went over an SSH session.

| run | route | setup | RTT median / p95 (50 pings) |
|---|---|---|---|
| default (port mapping allowed) | IPv4 hole-punched | 359 ms | 5.4 / 6.9 ms |
| `--no-port-mapping` | IPv4 hole-punched | 359 ms | 5.7 / 7.6 ms |
| `--no-port-mapping` | IPv4 hole-punched | 354 ms | 5.5 / 7.0 ms |
| `--no-direct` (forces the failure) | none | `NoDirectRoute` after 6.08 s | n/a |

The first working path is found in about 6 to 9 ms. Setup also includes the offer/answer round trip and
a 200 ms wait for a better route class. Both reflector ports reported the correct public address for
the Mac and for luma-build, and neither port answered an unpadded request.

## Operations (Hub droplet 167.71.22.210)

Deployed on 29 Nov 2026 from 89a65a6c (static musl build, sha256 `245528da…cfd054`):

- user `luma-hop` (static, `useradd --system`; never a DynamicUser name, see the 10 Nov ufw outage);
- binary `/usr/local/libexec/luma-hop-rendezvous`;
- unit `/etc/systemd/system/luma-hop-rendezvous.service`, running as User=luma-hop with
  NoNewPrivileges, ProtectSystem=strict, PrivateTmp, no capabilities and MemoryMax=32M;
- `ufw allow 3478:3479/udp comment 'Hop reflector'`. A backup of /etc/ufw, passwd and group is in
  `/root/backups/ufw-20261129T203703Z`.

Check it with `systemctl status luma-hop-rendezvous` and `journalctl -u luma-hop-rendezvous` (hourly
totals). Rollback:

    systemctl disable --now luma-hop-rendezvous
    ufw delete allow 3478:3479/udp
    userdel luma-hop
    rm /usr/local/libexec/luma-hop-rendezvous /etc/systemd/system/luma-hop-rendezvous.service
    systemctl daemon-reload

## Next: relay through the person's own reachable device (design)

Some pairs can't hole-punch, for example a phone on carrier NAT and a laptop on a hotel network that are
both symmetric. They could still meet through a third device of the same person that is reachable from
anywhere, so Luma's servers still carry nothing.

- **Who can help:** a device that holds a router port mapping (PCP, NAT-PMP or UPnP-IGD, already
  gathered as the `mapped` candidate), or that has a global IPv6 address another device has reached
  unsolicited (a peer-reflexive check that arrived before we sent to that address). Default on for
  mains-powered desktops and TVs. Off on battery, on metered or cellular links, and on phones. There is a
  switch in Settings › Sync › Hop: "Let my other devices connect through this one".
- **Advertising:** the helper's reachable address goes in its Connect Sync presence, which is already
  per account. Each offer lists the helpers its sender knows (`helpers: [{key, addrs}]`), inside the
  sealed signal.
- **Session:** this is the relay that is already built and tested in `rendezvous.rs` (RELAY_OPEN, signed
  RELAY_BIND, ticket pairing, 4 MB/s token bucket), run by the helper's node on its shared socket. It
  admits only keys that its `Trust` (the account's member bundle, security.md I-1) admits, instead of an
  admit file. The two ends keep their own QUIC/TLS, so the helper forwards ciphertext and sees only the
  two device keys and addresses.
- **Choice:** if no direct path works 1.5 s after the offer, both ends open a session with the helper
  that both offers list. They pick the lowest sum of reflector RTTs, and break ties by key. The route
  reads Relayed, "through <helper>", in the viewer. When a direct path appears later, it moves over
  without a reconnect (security.md N-4).
- **Limits:** at most 2 relayed sessions per helper at 4 MB/s each. The helper's Hop indicator shows
  "Connecting your <A> and <B>", so no traffic moves unseen. A helper never relays for another account.
- **Tests:** add a netns scenario with a full-cone or port-mapped third device in front of a
  symmetric↔symmetric pair. Also test a helper whose mapping disappears mid-session, so the session
  ends cleanly and the viewer shows the message above.
