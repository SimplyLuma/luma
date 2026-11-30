# Nearby bridges: host contract (bridge/1)

ADR-059 §6. A bridge speaks another vendor's nearby-sharing protocol (Quick Share, LocalSend 2, AirDrop) so the
devices it reaches appear in the same Nearby list, with the same offer card and the same receipt, as Luma devices.

Each bridge is a separate executable, `luma-nearby-bridge-<name>`, started by the Hand host (in luma-nearbyd once it
lands; in `luma-nearby-hand daemon` until then) in its own systemd sandbox. A bridge never sees Luma keys, never
claims to be a device it is not, and only runs while the reach setting allows it (table below). A bridge ships only
after its provenance review in `provenance/<name>.md` passes.

## Process and sandbox

- argv: `luma-nearby-bridge-<name> --staging <dir>`. The host creates `<dir>` (mode 0700, under
  `$XDG_RUNTIME_DIR/luma-nearby/<name>/`); the bridge writes received files only there. The host moves them to
  their destination after `received` and removes the staging copy.
- Files to send are passed by absolute path; the host binds them read-only into the sandbox.
- The unit: `ProtectHome=tmpfs` plus the two binds above, `PrivateTmp=yes`, `NoNewPrivileges=yes`,
  `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX` (+ `AF_NETLINK AF_PACKET` for AirDrop's OWL helper only),
  `SystemCallFilter=@system-service`, no D-Bus, no Secret Service.
- stdin/stdout carry bridge/1 messages: one JSON object per line, UTF-8, at most 1 MiB per line. stderr is the log.
- The bridge exits on EOF on stdin. The host restarts a crashed bridge at most 3 times per 10 minutes.

## Ports and firewall

The firewalld service `luma-nearby` (shipped by luma-nearby-hand, added to the default zone on first
install) opens what Nearby listens on: mDNS 5353/udp, Hand/1 discovery 53531/udp, luma-nearbyd QUIC 53532/udp and the Hand/1
TLS stand-in 53532/tcp (luma-nearbyd falls back to a free port when 53532 is taken),
the Quick Share bridge 53533/tcp (it falls back to any free port when 53533 is taken, which the firewall
then blocks), and the LocalSend bridge 53317/tcp+udp.

## Reach

| Host reach | quickshare | localsend | airdrop |
|---|---|---|---|
| nobody | not started | not started | not started |
| my-devices | not started | not started | not started |
| contacts | receive from no one (send only, while the share sheet is open) | send only | not started |
| everyone | send + receive | send + receive | send + receive |

Sending works whenever the person opens the share sheet (discover on); receiving needs the reach above. Every
incoming bridge offer asks first: bridged senders are always unverified.

## Host to bridge

```json
{"op":"start","v":1,"name":"Nick's laptop","kind":"computer","receive":true}
{"op":"reach","receive":false}
{"op":"discover","on":true}
{"op":"send","id":"t1","peer":"localsend:3f9a…","items":[{"path":"/home/n/a.jpg","name":"a.jpg","mime":"image/jpeg","size":123}]}
{"op":"send","id":"t2","peer":"quickshare:AB12","items":[{"text":"hello","mime":"text/plain"}]}
{"op":"answer","id":"o7","decision":"accept"}            // accept | decline | block (block is reported to the peer as decline)
{"op":"cancel","id":"t1"}                                 // a send or an accepted offer
```

## Bridge to host

```json
{"ev":"ready","v":1,"bridge":"localsend","version":"0.1.0","caps":["send","receive"]}
{"ev":"peer","peer":{"id":"localsend:3f9a…","name":"Pixel 9","kind":"phone","addr":"192.168.1.40","hint":{"model":"Pixel 9"}}}
{"ev":"peer-lost","id":"localsend:3f9a…"}
{"ev":"offer","id":"o7","peer":{"id":"…","name":"Pixel 9","kind":"phone","addr":"…"},"items":[{"name":"IMG_1.jpg","mime":"image/jpeg","size":2400000}],"preview":{"text":"…"}}
{"ev":"progress","id":"o7","done":1048576,"total":2400000}
{"ev":"received","id":"o7","files":[{"path":"IMG_1.jpg","name":"IMG_1.jpg","mime":"image/jpeg","size":2400000}],"texts":["…"]}
{"ev":"done","id":"t1","outcome":"sent"}                  // sent | declined | cancelled | failed
{"ev":"done","id":"o7","outcome":"failed","reason":"peer closed"}
{"ev":"error","reason":"…"}
```

- `peer.id` is `<bridge>:<stable id within that bridge>` (LocalSend fingerprint, Quick Share endpoint id, AirDrop
  sender record hash). `files[].path` is relative to the staging directory.
- `kind`: `phone`, `tablet`, `computer`, `tv`, `unknown`.

## One device, one entry

The host merges peers before the share sheet sees them:

1. A Luma device that runs bridges announces its own bridge identities in its Hand `hello` (`bridges`:
   `{"localsend":"<fingerprint>","quickshare":"<endpoint name>"}`); bridge peers matching a Hand peer collapse into it.
2. Otherwise bridge peers with the same address, or the same name and kind, are one device.
3. The route used is the best one the device has: Hand, then Quick Share, then LocalSend, then AirDrop.
4. Order in the list: my devices, contacts, then everyone (verified before unverified), then by name.
