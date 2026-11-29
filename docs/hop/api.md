# Hop session API (`org.projectluma.Hop1`)

`luma-hop` serves this on the session bus at `/org/projectluma/Hop1`. The shell
(host indicator, Devices list, approval card), Settings and the viewer use it.
Sandboxed callers (Flatpak, Snap, a portal app id) are refused for every method.

All dictionaries are `a{sv}`. Times are Unix microseconds (`x`). Unknown keys
may appear; readers ignore them.

## Session dictionary

| Key | Type | Meaning |
|---|---|---|
| `id` | s | Session id, unique per daemon run |
| `direction` | s | `incoming` (someone views this device) or `outgoing` (this device views another) |
| `device` | s | The other device's Connect device id |
| `name` | s | The other device's display name ("Dell XPS 14") |
| `state` | s | `authenticating`, `awaiting-approval`, `active` |
| `route` | s | `local`, `direct`, `relayed` |
| `rtt_ms` | d | Last measured round trip in the tunnel, 0 when unknown |
| `started` | x | When the tunnel came up |

## Properties

| Name | Type | Access | Meaning |
|---|---|---|---|
| `Allowed` | b | read | "Allow my devices to Hop in" is on for this account (`org.projectluma.HopAuth1.Enabled` and `Owner` on the system bus; the Settings switch drives it through polkit) |
| `Listening` | b | read | Incoming connections are accepted now (Allowed and the host side came up) |
| `Sessions` | aa{sv} | read | Every current session, both directions |

`PropertiesChanged` is emitted for all three.

## Methods

| Method | Meaning |
|---|---|
| `Stop(s id)` | End one session. The host indicator's "Stop" calls this. Unknown ids are ignored. |
| `StopAll()` | End every session. |
| `Approve(s request, b allow)` | Answer an `ApprovalRequested` signal. Only the first answer counts; a late one is ignored. |
| `Peers() → aa{sv}` | The account's devices that offer Hop: `device` s, `name` s, `class` s (`computer`, `handheld`, `tv`), `same_network` b. |
| `Connect(s device) → s id` | Open an outgoing session (the viewer). Returns at once; progress arrives as `SessionChanged`. |

## Signals

| Signal | Meaning |
|---|---|
| `SessionChanged(a{sv} session)` | A session started or changed state, route or rtt (rtt changes at most once a second). |
| `SessionEnded(s id, s reason)` | `stopped` (Stop on either side), `closed`, `auth-failed`, `denied`, `locked-out`, `error`. |
| `ApprovalRequested(s request, a{sv} who)` | Someone is at this device and another of the account's devices wants in: `device`, `name`. The shell shows "<name> wants to Hop in" with Allow and Deny and calls `Approve`. Unanswered for 30 s it lapses and the viewer is asked for the password instead. |
| `ApprovalWithdrawn(s request)` | The request lapsed or the viewer gave up: close the card. |

## Host indicator contract

While `Sessions` holds any `incoming` session in state `active`, the shell shows
"Being viewed from <name> - Stop", Stop calling `Stop(id)`. Until the shell
indicator is present, luma-hop raises a resident notification with a Stop
action itself; it does that only when no process owns
`org.projectluma.HopIndicator` on the session bus. The shell claims that name to
take over.

## Authentication (stream H4)

The host never checks a password itself. For each connection it sends the
password to luma-hop-auth over `/run/luma-hop/auth.sock` (SOCK_SEQPACKET, one
request per connection; docs/hop/security.md P-3):

- `op=verify` with `device`, `name`, `connection`, `route` and the password
  after a blank line. Reply `result=ok|wrong|locked-out|paused|off|approval-limit|error`,
  plus `presence=attended|unattended` and `action=unlocked|signed-in|none` on ok.
- `presence=attended`: the host asks for approval as well (A-1), default Deny
  after 30 s. The password is always asked first.
- `op=end` with `connection` when a verified connection ends (relock, S-3).
- `op=audit` with `event` (`tunnel-open`, `tunnel-refused`, `tunnel-closed`,
  `approval-asked`, `approval-granted`, `approval-denied`, `session-start`,
  `session-stop`).

Lockout and pause are luma-hop-auth's (L-1); the host only closes a connection
after three wrong passwords. No socket means every password is refused (fail closed).
