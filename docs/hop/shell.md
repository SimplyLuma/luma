# Hop in the Shell

gnome-shell patch 0423 draws Hop's surfaces: Quick Options › Devices, Hop in on
Glide's card, search, the authentication box and the host indicator. It reads
`org.projectluma.Hop1` as docs/hop/api.md describes it, Connect Sync
(`ListDevices`, `GlidePeers`), Glide (`Peers`) and Beam (`GetScreens`, `Cast`). Reference: Design Center
`mockups/hop/hop.html`.

## What the Shell uses from api.md

| Use | API |
|---|---|
| Hop in offered for a device | the device is in `Peers()`; `same_network` makes it Nearby |
| Hop in | `Connect(device)`, then `SessionChanged` for that id |
| Box state | `state`: `authenticating` → password, `awaiting-approval` → waiting for someone at the target, `active` → box closes (the viewer takes over) |
| Password | `Authenticate(id, password)` while the session is `authenticating`; `target` (`unlocked`, `locked`, `login`) picks the words ("Surface is locked", "Sign in to Surface") |
| Wrong password | `error` = `wrong-password` with `attempts_left` keeps the box up ("Wrong password. 2 tries left.") |
| Lockout | `retry_after` > 0 or `SessionEnded` `locked-out` ("Too many tries. Try again in 5 minutes.") |
| Box result | `SessionEnded`: `auth-failed` (third wrong password, next try reconnects), `denied`, `locked-out`, `paused`, `off`, `busy` keep the box up and say so; `stopped`/`closed` close it; `error` closes it with a notification |
| Cancel (Esc, tap outside) | `Stop(id)` |
| Host indicator | `Sessions` (+ `PropertiesChanged`): every `incoming` session in `active`; Stop calls `Stop(id)` |
| luma-hop's own notification | the Shell owns `org.projectluma.HopIndicator` while it runs |
| Someone at this device asked | `ApprovalRequested` (only for a non-member peer, or with "Ask before letting my devices in" on) → notification with Allow / Deny → `Approve`; `ApprovalWithdrawn` closes it |

| Devices refresh | `PeersChanged`, plus Connect Sync's signals |
| Beam to | a nearby device that is also a Beam screen of yours (`org.projectluma.Beam1` `GetScreens`: `trust` `mine`, `verified`, `available`, same name); `Cast(id, default_mode, {})`; `ScreensChanged` refreshes |

Approval never replaces the password (security.md A-1): there is no "ask
someone instead" in the box. The account's own devices come in on the right
password alone, unattended, whether someone is at the target or not; the
target shows the host indicator and notification with Stop for the whole
session. Only a peer that is not a verified account member, or any device on a
target whose owner turned on "Ask before letting my devices in", gets
`awaiting-approval` after the right password ("Waiting for someone at <device>
to allow it…") when someone is at the target. The target's state is known only
inside an authenticated tunnel, so the Devices line says "Over the internet",
and the box takes `target` from the session.

The password is typed only in the Shell's box (a surface no app draws or
reads), cleared from the field as it is sent, and never logged.
