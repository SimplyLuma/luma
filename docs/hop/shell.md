# Hop in the Shell

gnome-shell patch 0416 draws Hop's surfaces: Quick Options › Devices, Hop in on
Glide's card, search, the authentication box and the host indicator. It reads
`org.projectluma.Hop1` as docs/hop/api.md describes it, Connect Sync
(`ListDevices`, `GlidePeers`) and Glide (`Peers`). Reference: Design Center
`mockups/hop/hop.html`.

## What the Shell uses from api.md

| Use | API |
|---|---|
| Hop in offered for a device | the device is in `Peers()`; `same_network` makes it Nearby |
| Hop in | `Connect(device)`, then `SessionChanged` for that id |
| Box state | `state`: `authenticating` → password, `awaiting-approval` → waiting, `active` → box closes (the viewer takes over) |
| Box result | `SessionEnded`: `auth-failed` (wrong password, next try reconnects), `denied`, `locked-out` keep the box up and say so; `stopped`/`closed` close it; `error` closes it with a notification |
| Cancel (Esc, tap outside) | `Stop(id)` |
| Host indicator | `Sessions` (+ `PropertiesChanged`): every `incoming` session in `active`; Stop calls `Stop(id)` |
| luma-hop's own notification | the Shell owns `org.projectluma.HopIndicator` while it runs |
| Someone at this device asked | `ApprovalRequested` → notification with Allow / Deny → `Approve`; `ApprovalWithdrawn` closes it (until the H4 approval card is drawn) |

## Additions the Shell needs (requested from H1)

The viewer has no way to hand luma-hop the password in api.md. The Shell calls
these when they exist and degrades without them:

| Addition | Meaning | Without it |
|---|---|---|
| `Authenticate(s id, s password)` | The password for the target account, sent once inside the tunnel; luma-hop answers with `SessionChanged` or `SessionEnded` | the box cannot sign in |
| `AskApproval(s id)` | Ask someone at the target instead of the password ("Ask someone at the Surface instead") | the button is hidden (introspected) |
| session `target` (s) | `unlocked`, `locked`, `login`: the box's words ("Surface is locked", "Sign in to Surface") | the box says "Hop into <device>" |
| session `error` (s), `attempts_left` (i), `retry_after` (i, s) | a wrong password that keeps the session in `authenticating` ("Wrong password. 2 tries left.") | the session ends with `auth-failed` and the next try reconnects |
| `Peers()` `target` (s) | the Devices line "Over the internet · locked" | the line says "Over the internet" |
| `PeersChanged` signal | refresh Devices at once | the Shell reads `Peers()` every 30 s and on Connect Sync's signals |

The password is typed only in the Shell's box (a surface no app draws or
reads), cleared from the field as it is sent, and never logged.
