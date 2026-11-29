# luma-hop

Hop: view and control another of your own Luma devices, on the LAN or (with the
remote routes of `luma-hop-net`) from anywhere. API: `docs/hop/api.md`.

## Path of a session

1. The viewer (`luma-hop view <device>`) dials the device's Hop port (47130/tcp)
   and runs TLS 1.3 with raw Ed25519 public keys (RFC 7250). Each side accepts
   only the key the account published for that device in Connect Sync's `hop`
   zone (sealed to the members, signed by the device's identity key). The key
   itself lives in the login keyring.
2. Inside the tunnel the host asks for proof of the person: approval on the
   host when someone is at it (unlocked, input in the last five minutes),
   otherwise this account's password, checked on the host by
   `/usr/libexec/luma-hop-auth` through PAM service `luma-hop`. Five failures
   from one device in 15 minutes lock it out for 15 minutes.
3. The host sets fresh random RDP credentials in gnome-remote-desktop (login
   keyring, through grdctl), sends them and grd's certificate fingerprint into
   the tunnel, and splices the tunnel to grd's unix socket
   (`$XDG_RUNTIME_DIR/luma-hop/rdp.sock`, mode 0600; patches/gnome-remote-desktop
   0001). The credentials are replaced again when the session ends.
4. The viewer starts FreeRDP's SDL client (Wayland native) against a private
   unix socket that leads into the tunnel, with H.264 (AVC444) graphics, the
   clipboard and dynamic resolution, and the certificate pinned.

grd never listens on the network while Hop runs it, and nothing is served until
`org.projectluma.hop allow-incoming` is true ("Allow my devices to Hop in").

## Development without Connect

`~/.config/luma-hop/peers.json`:

    {"peers":[{"device":"pi","name":"Raspberry Pi","addr":"192.168.1.228:47130","key":"<luma-hop key on that device>"}]}

Build: `scripts/packages/build-luma-hop.sh`. Tests: `cargo test`.
