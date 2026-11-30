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
| `Allowed` | b | read | "Allow my devices to Hop in" is on (GSettings `org.projectluma.hop` `allow-incoming`, default false; the Settings switch writes it) |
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

## Authentication hook (stream H4)

The password check runs on the target, inside the tunnel, through an external
helper so the PAM flow is replaceable:

- Path: `/usr/libexec/luma-hop-auth` (override for tests: `LUMA_HOP_AUTH_HELPER`).
- Invoked as the session user with argument `--user <name>`; the password is
  written to stdin followed by a newline, then stdin is closed.
- Exit 0: accepted. Exit 1: wrong password. Exit 2: account locked. Any other
  exit, a signal or no reply in 15 s: refused.
- The helper never logs the password. luma-hop applies its own limit on top: five
  failures from one device in 15 minutes lock that device out for 15 minutes.

No helper installed means every password is refused (fail closed).
