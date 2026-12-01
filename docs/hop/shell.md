# Hop in the Shell

gnome-shell patch 0423 draws Hop's surfaces: Quick Options › Devices, Hop in on
Glide's card, search and the host indicator. It reads
`org.projectluma.Hop1` as docs/hop/api.md describes it, Connect Sync
(`ListDevices`, `GlidePeers`), Glide (`Peers`) and Beam (`GetScreens`, `Cast`). Reference: Design Center
`mockups/hop/hop.html`. On a phone the Devices list is Continue's bottom
drawer ("Your devices"), the drawer Beam's page uses (`ContinueDrawer` with
its own content, gnome-shell 0417).

## What the Shell uses from api.md

| Use | API |
|---|---|
| Hop in offered for a device | the device is in `Peers()`; `same_network` makes it Nearby |
| Hop in | the Shell starts `/usr/libexec/luma-hop-viewer --device <device>` (a unique application: a second Hop in raises or opens that device's window); the viewer calls `Connect` and `Authenticate` and asks for the password |
| Host indicator | `Sessions` (+ `PropertiesChanged`): every `incoming` session in `active`; Stop calls `Stop(id)` |
| luma-hop's own notification | the Shell owns `org.projectluma.HopIndicator` while it runs |
| Someone at this device asked | `ApprovalRequested` (only for a non-member peer, or with "Ask before letting my devices in" on) → notification with Allow / Deny → `Approve`; `ApprovalWithdrawn` closes it |

| Devices refresh | `PeersChanged`, plus Connect Sync's signals |
| Beam to | a nearby device that is also a Beam screen of yours (`org.projectluma.Beam1` `GetScreens`: `trust` `mine`, `verified`, `available`, same name); `Cast(id, default_mode, {})`; `ScreensChanged` refreshes |

The Shell draws no password box. The viewer asks for the target's password
(security.md A-1: approval never replaces it); the account's own devices come
in on the right password alone, unattended, and the target shows the host
indicator and notification with Stop for the whole session. The target's state
is known only inside an authenticated tunnel, so the Devices line says "Over
the internet".
