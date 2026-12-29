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
| `target` | s | Outgoing: the target's state when the password is asked: `unlocked`, `locked`, `login`, or empty when unknown |
| `error` | s | Outgoing: `wrong-password` while a retry is open, else empty |
| `attempts_left` | i | Outgoing: tries left on this connection after a wrong password |
| `retry_after` | i | Seconds before luma-hop-auth takes another password from this device, 0 when not locked out |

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
| `Peers() → aa{sv}` | The account's devices that offer Hop (not one that only told its key to Hop out: port 0 in Connect Sync's offer): `device` s, `name` s, `class` s (`computer`, `handheld`, `tv`), `same_network` b. |
| `Connect(s device) → s id` | Open an outgoing session. luma-hop runs it: it dials, then waits in `authenticating` for `Authenticate`. Returns at once; progress arrives as `SessionChanged`. Once in, it starts the RDP client window and the session turns `active`. |
| `Authenticate(s id, s password)` | The target account's password for an outgoing session in `authenticating`, from the Shell's auth box. It goes only into the tunnel, and on the target only to luma-hop-auth. A wrong one keeps the session in `authenticating` with `error` and `attempts_left`; the third wrong one ends it with `auth-failed`. Fails for an unknown id or when no password is being asked for. |

## Signals

| Signal | Meaning |
|---|---|
| `SessionChanged(a{sv} session)` | A session started or changed state, route or rtt (rtt changes at most once a second). |
| `SessionEnded(s id, s reason)` | `stopped` (Stop on either side), `closed`, `auth-failed`, `denied`, `locked-out`, `paused` (the target paused Hop after too many failures), `off` (Hop is off on the target), `busy` (the target already has a Hop session), `unreachable` (no address the target offers answered, and it didn't answer an offer across networks), `no-direct-route` (it answered, but no direct path works between the two networks: "Can't reach <device> directly from this network."), `error`. |
| `PeersChanged()` | The result of `Peers()` changed. |
| `ApprovalRequested(s request, a{sv} who)` | Someone is at this device and a device that must be approved wants in (a peer that is not a verified account member, or any device when the owner turned on "Ask before letting my devices in"; security.md A-1): `device`, `name`. The account's own devices are not asked about. The shell shows "<name> wants to Hop in" with Allow and Deny and calls `Approve`. It comes after the viewer gave the right password. Unanswered for 30 s it lapses as Deny. |
| `ApprovalWithdrawn(s request)` | The request lapsed or the viewer gave up: close the card. |

Not offered, by design: approval instead of the password (`AskApproval`;
security.md A-1: approval is in addition, never instead), and the target state
in `Peers()` (it is known only inside an authenticated tunnel, so it arrives as
the session's `target`).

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

- `op=verify` with `device`, `name`, `connection`, `route`, `peer` and the
  password after a blank line. `peer=member` when the viewer's key came from the
  account's member bundle (Connect Sync `HopPeers`), `peer=listed` when it came
  from the development `peers.json` (missing = `listed`). Reply
  `result=ok|wrong|locked-out|paused|off|approval-limit|error`, plus
  `presence=attended|unattended`, `action=unlocked|signed-in|none` and
  `approval=ask|none` on ok.
- `approval=ask`: the host asks the person at the target as well (A-1), default
  Deny after 30 s. luma-hop-auth answers `ask` only for an attended target and a
  `listed` peer, or any peer when the owner turned on "Ask before letting my
  devices in" (`HopAuth1.AskOwnDevices`). A reply without `approval` (older
  luma-hop-auth) means ask whenever `presence` is not `unattended`. The password
  is always asked first.
- `op=end` with `connection` when a verified connection ends (relock, S-3).
- `op=audit` with `event` (`tunnel-open`, `tunnel-refused`, `tunnel-closed`,
  `approval-asked`, `approval-granted`, `approval-denied`, `session-start`,
  `session-stop`).

`org.projectluma.HopAuth1` (system bus) carries the owner's choice:
`AskOwnDevices` (b, read) and `SetAskOwnDevices(b ask)` (polkit
`org.projectluma.hop.disable` to turn it on, `org.projectluma.hop.enable`, admin,
to turn it off).

Lockout and pause are luma-hop-auth's (L-1); the host only closes a connection
after three wrong passwords. No socket means every password is refused (fail closed).
