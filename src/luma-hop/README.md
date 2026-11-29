# luma-hop

Hop: view and control another of your own Luma devices, on the LAN or (with the
remote routes of `luma-hop-net`) from anywhere. API: `docs/hop/api.md`.

## Path of a session

1. The viewer (`luma-hop view <device>`) opens a `luma-hop-net` link to the
   device: one QUIC stream, dialled straight to the offer's LAN addresses
   (port 47130/udp), else over the best remote route when a rendezvous is set
   (`LUMA_HOP_RENDEZVOUS=host:port`, `LUMA_HOP_ACCOUNT=<64 hex>` until Connect
   serves them). The device key doubles as the QUIC transport identity, and the
   route (Local, Direct, Relayed) is read live. Over the link both sides run
   TLS 1.3 with raw Ed25519 public keys (RFC 7250). Each side accepts
   only the key the account published for that device in Connect Sync's `hop`
   zone (sealed to the members, signed by the device's identity key). The key
   itself lives in the login keyring.
2. Inside the tunnel the host asks for this account's password on every
   connection and hands it to luma-hop-auth (`/run/luma-hop/auth.sock`,
   docs/hop/security.md P-3), which checks it, keeps the persistent lockout and
   pause (L-1), and unlocks a locked session. When someone is at the host,
   they also allow it (A-1; default Deny after 30 s).
3. The host sets fresh random RDP credentials in gnome-remote-desktop (login
   keyring, through grdctl), sends them and grd's certificate fingerprint into
   the tunnel, and splices the tunnel to grd's unix socket
   (`$XDG_RUNTIME_DIR/luma-hop/rdp.sock`, mode 0600; patches/gnome-remote-desktop
   0001). The credentials are replaced again when the session ends.
4. The viewer starts FreeRDP's SDL client (Wayland native) against a private
   unix socket that leads into the tunnel, with H.264 (AVC444) graphics, the
   clipboard and dynamic resolution, and the certificate pinned.

grd never listens on the network while Hop runs it, and nothing is served until
"Allow my devices to Hop in" is on for this account (luma-hop-auth's
admin-gated switch, `org.projectluma.HopAuth1.Enabled` on the system bus).

## Development without Connect

`~/.config/luma-hop/peers.json`:

    {"peers":[{"device":"pi","name":"Raspberry Pi","addr":"192.168.1.228:47130","key":"<luma-hop key on that device>"}]}

Build: `scripts/packages/build-luma-hop.sh`. Tests: `cargo test`.
