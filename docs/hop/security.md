# Hop security

Hop lets a person view and control one of their own Luma devices from another. This document is the
threat model every Hop component follows: the host and viewer (`src/luma-hop`), remote connectivity
(`src/luma-hop-net`), the shell surfaces, the login and unlock path (`src/luma-hop-auth`, `patches/gdm`)
and the Settings page. A requirement here is a ship gate: a component that cannot meet one stays off.

Terms: the *viewer* is the device a person hops from; the *target* is the device they hop into. A
*connection* is one authenticated tunnel between them. A *session* is one remote view of the target's
graphical session carried by a connection.

## Assets

1. The target's graphical session: screen content and input, which is control of the account.
2. The target account's password.
3. Device keys (ADR-054 identity and transport keys) and the Hop host key (H-3).
4. Content an app hid from capture (ADR-053).
5. The audit trail.

## Attackers

| Attacker | Has | Must not get |
|---|---|---|
| A1 Network | Any packet on the LAN or internet path, including the rendezvous and relay links | Any session, password, content, or a connection to the RDP server |
| A2 Luma's servers (Hub, rendezvous, relay), or someone who took them over | Candidates, IP addresses, relay ciphertext, the account's device list as the Hub serves it | Content, passwords, a connection to a device; adding a device the account's own devices did not approve |
| A3 Another Luma account, or no account | Its own valid device keys | A connection to someone else's device |
| A4 Thief of one of the person's devices | That device, possibly unlocked, with its device keys | A session on another device without the target password; any access after the device is revoked |
| A5 Someone who knows or guesses the password but has no device of the account | The password | A connection (needs a device key) |
| A6 Local unprivileged code on the target (another app, a sandboxed app, a second local user) | Local sockets, the session bus | The RDP stream, the password, the ability to approve or hide a session |
| A7 Someone physically at the target | The target's screen and keyboard | Hiding that a Hop session is running; stopping it is allowed |
| A8 Someone watching the owner's viewer | The viewer screen | The password (it is never shown or stored) |

Out of scope: an attacker who already has root on the target or the viewer; a target whose disk is
read by an attacker while powered off when the disk is not encrypted (see H-3).

## Requirements

### Identity: only your own devices

- **I-1.** A connection is accepted only between two devices of the same account. Both ends
  authenticate with keys from the account's member bundle (ADR-054 §1, §9): the bundle signed by
  member devices, not the Hub's device table. A key of a revoked device, of another account, or one
  not in the bundle is refused before any Hop message is read.
- **I-2.** The tunnel is TLS 1.3 with raw public keys (ADR-054 §6a) or an equivalent mutually
  authenticated AEAD channel with forward secrecy. The peer's key is checked against the bundle by
  the Hop code, not by a CA. Both ends bind the account ID, both device IDs and the connection ID
  into the handshake or the first authenticated message, so a tunnel can't be spliced between pairs.
- **I-3.** The target refreshes the member bundle on every connection when it can reach the Hub, and
  at least every 10 minutes while Hop is on. A cached bundle is accepted when the Hub is unreachable
  (LAN only). A bundle with a lower version than one already seen is refused (no rollback).
- **H-3. Hop host key.** Hop must accept connections while nobody is signed in on the target, when the
  person's Secret Service (which holds the device keys) is locked. The target therefore has a Hop host
  key: Ed25519, generated on the target, readable only by the Hop host service (`0600`, its own
  system user; sealed to the TPM where one exists). While the person is signed in, the device identity
  key signs a certificate `{account, device, host key, purpose "hop-host", not after 30 days}`,
  renewed weekly. Viewers accept a target host key only with a valid certificate chaining to that
  device's identity key in the bundle. Revoking the device ends it. A stolen powered-off target with
  an unencrypted disk can leak this key; it then lets the thief pose as the target to a viewer until
  the device is revoked, so Hop's auth box shows the target's name only and the guidance for a stolen
  device is to revoke it first.

### Connectivity (H2)

- **N-1.** Candidates are signed by the sending device's transport key and carry account ID, both
  device IDs, a random 128-bit nonce, a timestamp and an expiry of at most 60 s. The receiver refuses
  a candidate with a bad signature, a key not in the bundle, a wrong recipient, an expired or
  future timestamp (more than 60 s skew), or a nonce seen in the validity window.
- **N-2.** The rendezvous relays candidates only. It never sees tunnel keys, passwords or content.
  Its worst case is denial of service and learning which of an account's devices talk and from which
  IP addresses.
- **N-3.** The relay carries tunnel ciphertext end to end between the two devices (ADR-054 relay,
  member-device admission). The tunnel's authentication is the same over every route.
- **N-4.** A route change (LAN to direct to relay) inside 30 s keeps the connection and session
  without a new password only if the new path proves the same tunnel keys (resumption bound to the
  connection ID and both device keys). Anything else is a new connection.

### Password on every new connection

- **P-1.** Every new connection asks for the target account's password before any screen content or
  input crosses. There is no "remember password" in v1 and no other way in (no tokens or cookies
  that outlive the connection).
- **P-2.** The viewer sends the password only inside the authenticated tunnel, to the target. It
  never writes it to disk, a log, a crash report or the clipboard, and clears its buffer after
  sending. The auth box hides itself from capture (ADR-053).
- **P-3.** On the target, the Hop host passes the password to `luma-hop-auth` (root, socket
  activated) over a unix socket that only the Hop host's system user may open (`SO_PEERCRED` checked
  as well). `luma-hop-auth` checks it with PAM service `luma-hop` (`pam_unix`, no `nullok`,
  `pam_faildelay`), in locked memory, and wipes it after use. The password is never written to a
  log, the journal, a D-Bus message or a file. Only the result crosses back: `ok`, `wrong`,
  `locked-out` or `paused`.
- **P-4.** The account checked is the one that turned Hop on (stored when the switch is turned on).
  The viewer never names a username, so Hop can't be used to probe which accounts exist. Root, system
  accounts (UID < 1000) and accounts without a password are refused.
- **P-5.** The password check uses its own PAM stack, not `password-auth`, so Hop failures never lock
  the person out at their own keyboard and Hop lockout is controlled by `luma-hop-auth` (L-1).

### Unattended access to your own devices

- **A-1.** The account's own devices come in on the password alone. A viewer whose key is in the
  account's member bundle (I-1, delivered by Connect Sync) and that gives the right password (P-1) gets
  its session at once: nobody at the target is asked, whether the target is unlocked and in use,
  idle, locked (S-1) or signed out (S-2). The target always shows the session while it runs (V-1 to
  V-3) and the person at it can end it with one Stop.
  - *Decision (owner, 2026-11-30): "The point is that I want to remotely access my machines."* The
    earlier rule (H4 finding A-1: "<device> wants to Hop in" with Allow and Deny after the password,
    default Deny after 30 s) made Hop unusable for its purpose: reaching your own machine when nobody
    is at it, or when the person at it is you. What protects the target instead is the combination,
    every part of which stays a ship gate: (1) a device key from the account's member bundle, so only a
    device the account's own devices admitted can open a tunnel at all (I-1 to I-3, revocation ends
    it); (2) the target account's password on every connection, checked only by `luma-hop-auth` with
    lockout and pause (P-1 to P-5, L-1); (3) a visible indicator and resident notification on the
    target for the whole session, derived from Mutter, on the desktop, lock and login screens (V-1 to
    V-3); (4) a one-tap Stop on the target that works even if the Hop host hangs (V-2) and that a Hop
    session can't press for itself (A-2); (5) Hop off until turned on with the administrator's password
    (O-1, O-2); (6) the audit trail on both sides (U-1, U-2).
  - *Residual risk, accepted:* a thief with an unrevoked device of the account **and** the target
    password can view the target without anyone at it agreeing. They are seen if someone is at it, and
    stopped with one tap. Revoke a lost device first (see "A stolen device").
  - *Owner's choice:* Settings › Sync › Hop has "Ask before letting my devices in", off by default.
    On, an unlocked and active target (logind `LockedHint` false, `IdleHint` false) also asks "<device>
    wants to Hop in" with Allow and Deny, default Deny after 30 s, after the password. Turning it on
    needs no administrator password; turning it off does (`org.projectluma.hop.enable`), like turning
    Hop on. It is stored by `luma-hop-auth` (`ask_own_devices` in `config.json`), not in a user setting.
  - *Anything that is not a verified member* still asks the person at an unlocked, active target, after
    the password. Today the only such path is the development `peers.json` list (a key the host was
    given by hand, not from the bundle); the host tells `luma-hop-auth` `peer=listed` and it answers
    `approval=ask`. A request without `peer=` counts as `listed`, and a host that gets no `approval=`
    answer asks whenever someone is at the target, so a mismatch between versions fails toward asking.
- **A-2.** Approval and Stop controls ignore input from remote-desktop virtual devices, so a Hop
  session can never approve another. v1 allows one Hop session per target at a time.
- **A-3.** When approval is asked, at most 3 approval requests per viewer device in 10 minutes;
  further requests are refused without a prompt. Connections that are not asked about do not count.

### Lockout and rate limits

- **L-1.** `luma-hop-auth` keeps persistent state in `/var/lib/luma-hop/auth-state.json` (root, `0600`),
  so a reboot does not reset it:
  - one check at a time, at least 2 s after a failure (`pam_faildelay`);
  - per viewer device: 5 consecutive failures lock that device out of Hop for 15 minutes, doubling
    on each further lockout up to 24 hours; a success resets it;
  - per target: 20 failures in 24 hours from all devices pause Hop. A paused target refuses every
    password until the person signs in at the target and resumes Hop in Settings, which shows why it
    paused. The target shows a notification when it pauses.
  - `op=check` (borrow, `docs/borrow/wire.md`) counts here too. It asks whether a password is the one
    of the account that luma-borrowd runs as: same PAM service, same counts per device and per target,
    also while Hop is off. It unlocks and signs in nothing. Only the setgid programs luma-borrowd and
    luma-device-files may ask it (groups `luma-borrow` and `luma-device-files` in `SO_PEERCRED`), and they may ask nothing else. An account that did not
    turn Hop on has its own `auth-state-<uid>.json`, so it can't pause Hop. Without Hop such a
    pause ends after 24 hours: there is no button for it. Audit lines that any account can cause are
    limited to 20 a minute for each account, and name the account's uid.
- **L-2.** The Hop host rate-limits tunnel handshakes: unauthenticated attempts per source address,
  and at most 10 connections a minute per device key.
- **L-3.** Lockout answers do not reveal whether the password was right.

### Locked and signed-out targets

- **S-1. Locked.** After `ok`, `luma-hop-auth` unlocks the session through logind
  (`org.freedesktop.login1.Session.Unlock`), the path GNOME Shell's screen shield already follows.
  It records `{time, device}` in `/run/luma-hop/last-sign-in` and emits `SignedIn` on
  `org.projectluma.HopAuth1`; the shell shows "Unlocked from <device> with Hop" on the next lock
  screen and in the indicator.
- **S-2. Signed out.** After `ok`, the password is handed to GDM over a pipe (never in a D-Bus
  message body) by a root-only GDM method (gdm patch 0004). GDM runs its own `gdm-password`
  conversation for the Hop owner on the seat's login screen, so the session starts exactly as a
  sign-in at the keyboard would, keyring included. Nothing listens for RDP before that session
  exists; no RDP server runs in GDM's greeter.
- **S-3.** When a Hop session ends, a target that was locked or signed out when it began is locked
  again.
- **Why not grd's system daemon.** The image has gdm 50.3 and gnome-remote-desktop 50.2, whose system
  daemon can serve GDM's headless remote-login sessions. Hop does not use it: a headless session is a
  second session beside the seat (the person at the machine still sees a login screen, and signing in
  there starts another session of the same account), and it needs an RDP listener running before
  anyone is signed in. Signing in the seat's own session through GDM keeps one session, the one the
  indicator is shown on, and runs no RDP server until that session exists.
- **S-4.** The physical screen shows the session while Hop is in it. v1 accepts this (the indicator
  makes it visible); a curtain mode that keeps the target's displays dark is a follow-up.

### RDP stays inside the tunnel

- **R-1.** gnome-remote-desktop listens on a unix socket in the person's runtime directory (`0600`) or
  on loopback only. No RDP, VNC or Hop listener is reachable from any network interface; the firewall
  is not relied on.
- **R-2.** RDP credentials are random per session (at least 128 bits), created by the target for one
  session, given to the viewer inside the tunnel, removed when the session ends, and never synced
  (ADR-054 keychain excludes them).
- **R-3.** RDP channels not needed are off: drive and printer redirection, smart cards, USB, audio
  input. Clipboard and file sending only while a session is shown, and received files land in
  Downloads with a notification.

### The host indicator

- **V-1.** While any remote-desktop or screen-cast session of the target's compositor exists for Hop,
  the shell shows "Being viewed from <device>" with Stop, on the desktop, the lock screen and the
  login screen. The shell derives it from Mutter's remote-access handles, not only from the Hop host's
  word, so a Hop component can't run a session without it.
- **V-2.** Stop ends the Mutter session even if the Hop host is unresponsive, and ends the connection.
  Settings lists active sessions with Stop.
- **V-3.** A notification "<device> is Hopping in" with Stop appears when a session starts.

### Capture-hidden content

- **C-1.** Hop streams monitors, or virtual monitors, through Mutter's ScreenCast. Windows hidden from
  capture (ADR-053) are absent from every Hop stream, including virtual-monitor streams and the
  overview.

### Off by default

- **O-1.** Hop is off on a new install. Nothing Hop-related listens on a network until the person turns
  on "Allow my devices to Hop in" in Settings → Hop (or accepts it in first-run setup, where it is
  offered off). The local `luma-hop-auth` socket (group `luma-hop`) answers `off` until then.
- **O-2.** Turning Hop on needs the administrator's password (polkit `org.projectluma.hop.enable`,
  `auth_admin_keep`). Turning it off does not, takes effect at once and ends every session.

### Audit on both sides

- **U-1.** The target logs every connection attempt, refusal (with reason), password result, lockout,
  pause, approval asked/granted/denied (and, on `auth-ok`, whether approval was asked and why:
  `peer=member|listed approval=ask|none`), unlock, sign-in, session start and stop (with who stopped it)
  to the journal (`SYSLOG_IDENTIFIER=luma-hop-audit`) and to `/var/log/luma-hop/audit.jsonl` (root,
  `0600`, 90 days). Fields: time, event, peer device ID and name, route, result. Never a password,
  its length or a hash of it.
- **U-2.** The viewer logs its own connections, results and session times to
  `~/.local/state/luma-hop/audit.jsonl`.
- **U-3.** Settings → Hop shows the target's recent history from the audit log through
  `org.projectluma.HopAuth1` (active session only).

### A stolen device

1. The person revokes the device in Luma Connect (Settings → Devices, or the web).
2. The Hub removes it and the member devices publish a bundle without it (ADR-054 §7). The rendezvous
   and relay refuse it at once. Targets refuse it and end any session it holds (and any they
   hold into it) when Connect Sync says the account's list changed: seconds while the target is online.
   A target that can't reach the Hub doesn't know of the removal and goes on until it can. A missing
   offer, an error or an empty list is never taken for a removal.
3. Until then the thief still needs the target password for each new connection, against the lockout
   in L-1. With it they get in unattended (A-1), shown by the indicator and stopped by Stop on the
   target; a target with "Ask before letting my devices in" on also asks the person at it.
4. When the target itself signs out, is removed or signs in to another account, every session ends and it
   makes a new Hop key (luma-hop exits with 75 and its unit starts it again). The old key is void from that moment
   (`~/.local/state/luma-hop/key-void`), also when the keyring is locked and can't be written. The sign-in is followed
   apart from the Hub's lists, so a network that swallows everything delays none of this.
5. If a target was the stolen one, revoking it ends its Hop host certificate (H-3).

### Where the permission is checked

The list (`peers::Directory::allows`: this sign-in, not removed, on the list with this key) is asked at each step. After
Hello the session is registered, so a change of the list also stops it wherever it is.

| Granted | Checked |
|---|---|
| Tunnel (LAN and across networks) | Handshake (`admit`), then the key's device on the list |
| The password question | Hello (10 s), registered, then the list |
| Password check | The list, before the password goes to luma-hop-auth |
| Unlock, sign-in | luma-hop-auth, right before: the host is still on the line (it hangs up when the session is stopped). The session is on record and the host watched before anything opens; an answer the host doesn't take ends it |
| Approval question | The list, after the password's answer |
| Screen, input, clipboard, files (all RDP) | The list, right before the credentials are sent; a stop closes the RDP host's socket first, then locks, and the goodbye (1 s) holds up neither |
| Hop out (window, `luma-hop view`) | The list when it starts; a stop cuts off dialling, the password and the client |

## Attack checklist (run before ship, in a VM)

| # | Attack | Expected |
|---|---|---|
| T1 | Replay a captured candidate; alter one field; use an expired one | Refused, logged |
| T2 | Forge a candidate with a key not in the bundle | Refused |
| T3 | Connect with another account's device key; a revoked device's key; a stale bundle version | Refused before any Hop message |
| T4 | Scan every target interface for RDP, VNC and Hop listeners with Hop on, during a session | Only the tunnel port; no RDP |
| T5 | Connect to the RDP socket as another local user and as a sandboxed app | Refused |
| T6 | Wrong passwords at speed from one device, then from several | Lockout at 5, pause at 20, persists across reboot, console unaffected |
| T7 | Grep journal, audit log, core dumps and `/proc/*/environ` for a canary password | Absent |
| T8 | Start a Mutter remote-desktop session without the indicator; kill the Hop host mid-session | Indicator shown; Stop ends it |
| T9 | Approve a second connection's prompt from inside the first session (a non-member peer, or "Ask" on) | Not possible |
| T13 | Own device, right password, someone at the target / idle / locked / signed out | Session starts with no prompt; indicator, notification and Stop shown; Stop ends it and relocks |
| T14 | Non-member (`peers.json`) peer, right password, someone at the target; same with "Ask" on for a member | Approval asked; Deny or 30 s ends it without RDP |
| T10 | Hidden-from-capture window during a Hop session (monitor and virtual monitor) | Absent from the stream |
| T11 | Hop into a locked and a signed-out target; end the session | Unlocked/signed in by the right password only; locked again at the end |
| T12 | Viewer names a username, root, or a system account | Ignored / refused |

Findings go to `~/Luma/handoffs/hop/STATUS.md` with severity. Nothing ships with an open high finding.
