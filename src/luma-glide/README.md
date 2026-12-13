# luma-glide

Keyboard and mouse across a person's own Luma devices (ADR-063, working name Glide). One static binary, both roles:

- **Controlling device:** Mutter `org.gnome.Mutter.InputCapture`, one barrier on the session's edge, events over EIS
  (`reis`), sent as they arrive.
- **Controlled device:** Mutter `org.gnome.Mutter.RemoteDesktop` with `ConnectToEIS`: absolute pointer, keyboard,
  buttons, scroll.
- **Wire:** one UDP socket (DSCP EF), Noise `IK_25519_ChaChaPoly_BLAKE2s` with explicit nonces; motion and scroll as
  cumulative totals (loss-tolerant, never resent), keys/buttons/enter/leave on a small reliable channel
  (`src/wire.rs`).
- **Trust:** only devices with a current offer in Luma Connect Sync's `glide` zone (`luma_connect_sync/glide.py`):
  sealed to the account's members and signed by the device's identity key. The list, the sessions and this device's key
  are for one sign-in (GetState's `this_device`): signed out, removed or signed in anew, the list is emptied, every
  session ends and a new key is made. A device that ListDevices no longer names was removed from the account: its
  session ends and it leaves the list. An answer that doesn't say changes nothing.
  `$XDG_CONFIG_HOME/luma-glide/peers.json` replaces Connect for bring-up only.

```
luma-glide daemon                       the session service (org.projectluma.Glide1, data/org.projectluma.Glide1.xml)
luma-glide peers | status | stats       ask the running service
luma-glide start DEVICE EDGE            arm EDGE (left|right|top|bottom) to lead to DEVICE
luma-glide stop                         end every session
luma-glide bench DEVICE [SECS] [HZ]     synthetic motion to DEVICE, then the latency report
```

The Shell's half (edge bulge, "What are we connecting to?", the session pills) is gnome-shell patch 0413.

Tests: `cargo test` (needs dbus-daemon); `tests/two-shells.sh BINARY` runs two headless Mutters in containers, pushes a virtual pointer
through A's armed edge and checks B's injection (keys, buttons, motion, coming home).
