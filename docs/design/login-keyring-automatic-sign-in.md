# Saved passwords on accounts that sign in automatically

Saved passwords live in the login keyring: Wi-Fi passwords a person saves for
themselves, app and website sign-ins, Luma Connect tokens. gnome-keyring keeps
the keyring encrypted, and `pam_gnome_keyring` unlocks it with the password
typed at login.

An account that signs in automatically types no password, so the keyring
stays locked. The first thing that stores a secret then asks "Unlock
keyring". On a TV there is nobody to ask.

The mechanism lives entirely in `luma-keyring`. gnome-keyring, its file
formats, PAM stacks and the display manager are unchanged.

## The rule

Signed in means unlocked. Whoever is in the session is not asked for a
keyring password. Exactly one case is left in which a person can be asked: a
keyring that holds something, and that neither this device nor any password
typed here opens. It is asked once, when an app needs it, with "Start Fresh"
next to the password field.

What brings a keyring out of step, and what puts it right:

| What happened | What puts it right | Anybody asked? |
| --- | --- | --- |
| No keyring yet | Made on a sealed key at the start of the session | No |
| Something was typed at the lock screen of a session without a keyring | Nothing is made from it (see "The lock screen") | No |
| A keyring nothing opens, with no entries in it | Put aside, a new one made on a sealed key | No |
| A keyring on the current PIN or password, no seal | The next unlock of the screen, or password sign-in, enrols it | No |
| The seal stopped opening | The same; the recovery copy opens the key | No |
| A keyring on an older password, with entries | "Unlock your saved passwords", at the first use | Once |

## Design: envelope encryption with two key slots

This follows the pattern of LUKS2 keyslots and of FileVault and BitLocker
with a TPM protector plus a recovery key. One random data key is wrapped
once per unlock method, and any one slot opens it.

- **Data key.** Each automatic-sign-in account gets a keyring key: 256 bits
  from the OS CSPRNG (`secrets.token_bytes`), base64-encoded. The login
  keyring is locked with it through gnome-keyring's own master-password
  interface, so the keyring file stays in gnome-keyring's encrypted format.
- **Slot 1, the device seal (automatic unlock).**
  - The key is sealed with `systemd-creds --user --with-key=auto` as a
    user-scoped credential (`login.cred`). Only that user on that machine
    can open it.
  - Where there is a TPM2, the seal is bound to the TPM2 and the
    installation's host key; otherwise to the host key alone.
  - Where the root file system itself is on dm-crypt (LUKS), the seal is
    also bound to PCR 7, the Secure Boot state (`--tpm2-pcrs=7`). The root
    is found from `/proc/self/mountinfo` (`/sysroot` on OSTree, else `/`)
    and its device followed through device-mapper in sysfs, so LVM on LUKS
    and btrfs are both seen; an encrypted data disk or swap alone does not
    count. A Secure Boot database update then needs the password once.
    Without an encrypted root no PCR policy is used; the threat model below
    says what each case protects.
  - At the start of each session, `luma-keyring-autologin.service` (a user
    unit before `graphical-session-pre.target`) unseals the key. It then
    unlocks the keyring with gnome-keyring's `UnlockWithMasterPassword`, the
    same unlock `pam_gnome_keyring` performs. The unit is bounded to a few
    seconds and never fails the session.
- **Slot 2, the password wrap (recovery).**
  - The key is encrypted with AES-256-GCM under a key derived from the
    account password with Argon2id. The result is stored in `login.wrap`.
  - Argon2id uses RFC 9106's second recommended profile: 64 MiB, t=3, p=4.
    That is above the OWASP Password Storage Cheat Sheet minimum and takes
    about 0.25 s on a Raspberry Pi 5.
  - The salt is 16 random bytes and the GCM nonce 12 random bytes, both fresh
    on every wrap.
  - Both primitives come from python-cryptography, which wraps OpenSSL and
    is in Fedora. There is no custom construction and no unauthenticated
    mode.
  - The file is versioned JSON: `magic`, `version` (3), `kdf`, `kdf_params`,
    `aead`, `salt`, `nonce`, `password_changed`, `wrapped_at`,
    `password_id`, and `ciphertext`. Version 2 files (no `password_id`)
    still open.
  - `password_id` is HMAC-SHA256, under the keyring key, of the account's
    crypt(3) hash at wrap time. It tells the session whether the password
    changed since the wrap, and it is useless without the key, so it is no
    password verifier even for a weak legacy hash.
  - Every header field, canonically encoded, is the GCM associated data, so
    no field can be changed without the password.
  - `kdf_params` and the salt length are bounds-checked before any work
    (memory 19 MiB to 1 GiB, t 2 to 16, p 1 to 16). A tampered header can
    neither weaken the derivation nor exhaust the device.
- **The account password is never stored** in any form that can be turned
  back into it. Opening the seal yields the keyring key, not a password the
  person may use elsewhere.

### Crash consistency

Every change of key writes the new wrap and seal as `login.wrap.new` and
`login.cred.new` (each fsynced, then the directory), moves the keyring, and
then promotes the wrap before the seal (rename, then fsync the directory).
`ensure` tries `login.cred` and `login.cred.new` and promotes whichever opens
the keyring (a `*.new` left by a key change that never reached the keyring is
discarded); `recover` tries `login.wrap`, `login.wrap.new` and
`login.wrap.prev`, and falls back to the password itself when the keyring
never moved. So at every instant a
slot on disk opens the keyring. The unit tests kill the enrolment after each
step and check this.

### Why not the alternatives

- **A second unlock method inside gnome-keyring:** it holds one master
  password per keyring, so the slots live outside it.
- **A sealed copy of the account password:** opening the seal would then
  reveal that password. On a device without a TPM2, root or the whole disk
  is enough to open the seal.
- **An empty keyring password**, GNOME's long-standing autologin advice,
  stores the keyring unencrypted. Luma fails closed instead: if sealing
  fails, nothing changes, the keyring stays on the password, and Luma asks
  again later. Plain text is only an explicit opt-in
  (`luma-keyring --enable-auto-unlock --unencrypted`).
- **The PAM slot** (`pam_systemd_loadkey`, or GDM's `pam_gdm` in
  `gdm-autologin`): these read a LUKS passphrase from root's kernel keyring.
  Feeding them would put a per-user secret where every root process can read
  it, need a change to `gdm.service`, and displace `pam_gdm`'s existing LUKS
  use. A keyring that `pam_gdm` already unlocked is left alone.

## Enrolment

Each account is enrolled at a point where its password is already in hand.

- **Installer.** When "Sign me in automatically" is chosen, the Atlas
  Account step hands the password to the kickstart `%post`:
  - It travels through the installer's memory only, in
    `/run/luma-atlas/keyring-enrol`. The file is written from stdin, is
    root-only from its first byte, and is never on a command line.
  - The `%post` runs `luma-keyring --enrol USER` inside the installed system,
    which generates, seals and wraps the key.
  - The intent file is shredded either way.
  - At the first sign-in, the session's keyring daemon makes the login
    keyring with the key.
  - New installs are never prompted.
- **Devices set up earlier, or automatic sign-in turned on in Settings.** The
  next password sign-in or unlock of the screen enrols the account without
  asking (see "Password sign-ins" and "The lock screen" below). Only a TV,
  whose screen nobody unlocks, asks once at the start of the session (see
  "First unlock" below).
  - The keyring is re-keyed onto a new key that is sealed and wrapped. Its
    contents are kept.
  - The new seal and wrap are written before the keyring is re-keyed, and
    moved into place only after it succeeds. The keyring is never left on a
    key nothing holds.
  - Over SSH: `luma-keyring --enable-auto-unlock`, with the password on
    stdin, inside the person's session.
- **No keyring to protect with the password.** An automatic sign-in with no
  seal whose login keyring does not exist yet, or is stored readable (an
  empty password), needs no password to move: `luma-keyring-autologin`
  makes it, or re-keys it from the empty password, on a new key sealed to
  the device, at the start of the session. Otherwise the first app to store
  a secret would have gnome-keyring ask for a new keyring password. There is
  no recovery copy until the password is typed where Luma sees it: the next
  password change (pam_luma_keyring.so in passwd writes a wrap for every
  seal) or password sign-in. If the device cannot seal, nothing changes.

## The lock screen

An account that signs in automatically types its password in one place: the
lock screen. Two things happen there.

**No keyring is ever made from what was typed.** `gdm-password` runs
`pam_gnome_keyring` as an optional line after the `password-auth` substack,
so it runs whether or not the password was right. When the keyring daemon is
already running, `pam_gnome_keyring` hands it the password at once, and
gnome-keyring's `unlock_or_create_login` *creates* the login keyring with it
when there is none. On a phone that had signed in by itself, the first PIN
typed at the lock screen, one the lock screen then refused included, became
the password of the login keyring, and nothing opened it again. So a line
goes right before it:

    -auth [success=1 default=ignore] pam_luma_keyring.so before_keyring
    auth        optional      pam_gnome_keyring.so

It returns `PAM_SUCCESS`, which steps over that one line, only when the
account's keyring daemon is running (`$XDG_RUNTIME_DIR/keyring/control`) and
there is no login keyring. Otherwise it is `PAM_IGNORE`. It lets nobody in:
the substack before it has already passed or failed the attempt, and libpam
does not turn a failure back into a success. At a sign-in the daemon is not
running yet; `pam_gnome_keyring` keeps the password for its session phase,
which only runs after a successful sign-in. A missing module is ignored.

**An accepted password puts right what it can.** The session leaves
`$XDG_RUNTIME_DIR/luma-keyring/wants-password` while its keyring is locked,
unsealed, or without a recovery copy on the current password
(`autounlock.note_wants_password`). gdm unlocks a session with
`pam_authenticate` and, only once that and the account check passed,
`pam_setcred(PAM_REINITIALIZE_CRED)`; no session is opened. In that call
`pam_luma_keyring.so` sends the password kept by its auth line (verified
against the account's hash, as at a sign-in) to `luma-keyring-unlock.socket`
of the account's own user manager, if the file is there, and does not wait.
The socket and the file must belong to the account, and the listener must run
as it; the receiver takes a password from root only. It does what a password
sign-in does (`autounlock.follow_password`), and tells the session service,
so a waiting prompt is answered and a sheet that is up goes away. While all is
well the file is not there and an unlock starts nothing.

**A password that failed is forgotten.** gnome-keyring remembers a password
that `pam_gnome_keyring` gave it and that did not open the login keyring, and
re-keys the keyring to it as soon as a prompt opens it
(`fix_login_keyring_if_unlock_failed`). On a keyring that is on its device
key that is every PIN typed at the lock screen, so an answered prompt would
move the keyring onto the PIN and leave the seal with a key nothing uses.
Each time Luma opens the login keyring it therefore also says so on the
daemon's control socket, as `pam_gnome_keyring` does, which clears it
(`Keyring.forget_failed_login`).

## A keyring with nothing in it

gnome-keyring keeps the number of entries in the plain header of the keyring
file, so it is known without a password (`state.stored_entries`; anything
that is not exactly the known layout counts as "has entries"). A locked
login keyring with none, which no key on the device opens, is put aside as
`login.keyring.kept-<date>` and a new one is made on a sealed key: at the
start of the session on an automatic sign-in, 20 seconds into it on others,
or at the unlock of the screen. Nothing is lost, so nothing is said. This is
also what repairs the devices the lock screen had left with such a keyring.
Where the device cannot seal a key, the new keyring is made on the password
that unlocked the screen.

## First unlock

On a TV, an automatic sign-in with no seal and a locked login keyring that
holds something is a case nothing opens, and no password is typed anywhere
later. Rather than let the first app that wants a secret raise gnome-keyring's
own prompt, `luma-keyring.service` asks first (phones and computers do not:
the lock screen or a sign-in brings the password):

- The unit is ordered after `gnome-session-initialized.target` (the shell
  is up) and before `graphical-session.target`, so autostarted apps start
  after it. It is `Type=notify`: it decides before loading GTK, says
  `READY=1` at once when there is nothing to ask, as soon as the sheet is up
  when there is, and never later than 8 seconds. The session never waits on
  a person.
- The sheet: "Unlock your saved passwords", one line, a password field (the
  TV keyboard on a TV) and "Unlock automatically on this TV" (LumaUI's
  device noun), on by default. The password is checked by unlocking the
  keyring with it (`UnlockWithMasterPassword`); a wrong one stays on the
  sheet. With the switch on, the enrolment above follows (PAM check, seal,
  wrap, re-key; nothing changes if any step fails, and the keyring stays
  unlocked for the session). With it off, only this session is unlocked.
  Cancel leaves it locked; apps then treat it as locked, not signed out.
- While the sheet is up the service holds the system prompter's bus name
  (`org.gnome.keyring.SystemPrompter`; GNOME Shell allows it to be replaced
  and queues for it again) and declines every prompt, which gnome-keyring
  reports to the app as dismissed at once. gnome-keyring decides to prompt
  before it waits for the prompter, so a prompt merely queued behind the
  sheet would still appear afterwards, asking for a password that no longer
  opens a re-keyed keyring. The name is released when the sheet closes, and
  by the bus if the process dies. Where the prompter cannot be replaced
  (gcr-prompter while it shows a prompt) the sheet waits up to 5 seconds and
  then shows anyway.
- Opened by hand, the same window shows the state and the switch. Turning
  automatic unlock on or off needs the password once: off moves the keyring
  back onto the login password and removes both slots, since removing only
  the seal would leave it on a key that only the recovery copy opens.

## Password changes

A line in the passwd PAM stack keeps the wrap in step, the way
`pam_gnome_keyring use_authtok` keeps the login keyring in step:

    -password   optional	pam_luma_keyring.so

`luma-keyring-pam-setup` adds it after `pam_gnome_keyring` (package `%post`
with `Requires(post): passwd`, and a trigger on `passwd` and `shadow-utils`,
either of which owns `/etc/pam.d/passwd` depending on the Fedora release)
and removes it on uninstall. It replaces the `pam_exec` line of earlier
builds.

`pam_luma_keyring.so` is a small native module (C, built with meson,
`/usr/lib64/security`). Optional lines still run after a failing substack,
so it trusts nothing the stack says and checks the outcome itself:

- In the update phase only, it reads `PAM_AUTHTOK` with `pam_get_item`. It
  never starts a conversation, so it cannot add a "Password:" prompt (which
  `pam_exec expose_authtok` does when a module before it cleared the token,
  and which confuses GNOME Settings driving `passwd`). No token is
  `PAM_IGNORE`.
- Accounts without a seal are left alone without starting anything.
- The new password must verify against the account's own hash in
  `/etc/shadow` (`crypt_rn` from libxcrypt, compared in constant time).
  Otherwise the change did not happen (`pam_unix` failed after
  `pam_pwquality` set the token) and nothing is written.
- Only then does it run `/usr/libexec/luma-keyring --pam-rewrap` with a
  clean environment and the password on a socket, bounded to 20 seconds.
  No file descriptor of the caller reaches the helper (`close_range`).
  It always returns `PAM_IGNORE`, so it can neither fail nor pass a
  password change. The leading `-` skips the line if the module is missing
  (after a rollback).

The helper does everything that touches the account's files as the
account: it reads each seal itself (no links, FIFOs or devices), opens it
with `systemd-creds --user` on standard input, wraps the key with the new
password, and writes the slot. The last confirmed wrap is kept as
`login.wrap.prev` until the session confirms the change; a second change
before that keeps it rather than replacing it, so an `/etc` rolled back to
the confirmed password still finds its wrap. Each pending seal
keeps its own wrap. `passwd`, Settings (which runs `passwd`) and an
administrator's `passwd USER` go through it.

Where SELinux is enforcing, `passwd` runs as `passwd_t`, which may not look
into `~/.local`: the module finds no slots and writes nothing. The seal
still opens the keyring. The next session start sees that the recovery copy
is on another password (below), and the next unlock of the screen or
password sign-in writes it again.

At each session start of an automatic sign-in, the session compares the
account's own hash, which systemd-userdbd gives to the account itself, with
the wrap's `password_id`:

- Equal: the change is confirmed and `login.wrap.prev` is removed.
- Equal to the previous wrap's: the change did not stick (`/etc` rolled
  back), so the previous wrap is put back.
- Neither: the password changed outside PAM (AccountsService,
  `usermod -p`, `chpasswd`). Nothing is asked: the seal keeps opening the
  keyring, and the next password sign-in (see below) or password change
  writes the recovery copy again. Only if the seal stops opening before
  then does the recovery copy's older password matter (see "When only a
  password opens it").

Without userdbd the change day (AccountsService) is compared instead, and
only a later day counts. Other writes to `/etc/shadow` never raise a prompt.

## Password sign-ins

A password sign-in keeps the keyring in step with how the account signs
in, the way `pam_gnome_keyring` keeps it in step with the password.
Automatic sign-in turned off: the keyring moves onto the password (below).
Automatic sign-in on (gdm's `custom.conf` names the account; the person
signed out and back in, or signed in before the next automatic sign-in):
`repair.onto_device_key` puts it onto a sealed key.

- A keyring on the password (made at a password sign-in, or automatic
  sign-in turned on since) is enrolled: a new key, sealed and wrapped with
  this password, the keyring re-keyed onto it, contents kept.
- A keyring on its sealed key keeps it; a seal that no longer opens is made
  again from the recovery copy, which this password opens.
- A recovery copy that is missing or not on this password is written again
  from the sealed key.
- If no key opens it, nothing changes.

The PAM lines run for an account with slots, or one that `custom.conf`
signs in automatically (AutomaticLogin or TimedLogin, enabled); for any
other account they start nothing.

## Automatic sign-in turned off

Once an account signs in with its password again, the keyring follows that
password by itself, the way `pam_gnome_keyring` keeps a keyring in step.
Nothing is shown and nothing is asked: whether saved passwords are on a
device key or on the password is not a question a person should have to
answer.

    -auth       optional      pam_luma_keyring.so
    -session    optional      pam_luma_keyring.so

`luma-keyring-pam-setup` adds these lines to `/etc/pam.d/gdm-password`, each
right after `pam_gnome_keyring`'s line of the same type (package `%post`,
and a trigger on `gdm`, which owns the file). In a password sign-in:

- libpam clears `PAM_AUTHTOK` when `pam_authenticate` returns, so the auth
  line keeps a copy in PAM's own data for the session line, as
  `pam_gnome_keyring` does. It does so only for an account with a seal
  (`login.cred`, `login.cred.new`) and only once the password checks
  against the account's own hash in `/etc/shadow`, as for a password
  change; the copy is wiped once the session line has used it or the PAM
  handle ends. gdm-session-worker runs as SELinux `xdm_t`, which may not
  read `/etc/shadow`; there the password goes to `unix_chkpwd`, the helper
  `pam_unix` itself uses. The check is made in the auth phase: in the
  session phase `pam_selinux` has already set the session's context for
  whatever runs next, and `unix_chkpwd` cannot start in it.
- The session line starts no conversation and does nothing without that
  copy. It needs `XDG_RUNTIME_DIR` from `pam_systemd`.
- It runs `luma-keyring --pam-login` with the password on a socket, bounded
  to 10 seconds, and always returns `PAM_IGNORE`.
- The helper works as the account, over its session bus, after
  `pam_gnome_keyring` has started the keyring daemon and tried the password:
  - A keyring that already opens with the password (it was made at a
    password sign-in, or the slots outlived an earlier move) only loses the
    stale slots. `ChangeWithMasterPassword` from the password to itself is
    the check; it fails without changing anything on any other key.
  - Otherwise the keyring is re-keyed from whichever key the slots hold
    (the device seal, a pending seal, then the recovery copies, which the
    same password opens) onto the password, unlocked, and the slots are
    removed.
  - The keyring is moved before the slots go. A crash in between leaves a
    keyring on the password and slots the next sign-in removes.
- If no key opens it, or the daemon or bus is not there, nothing changes:
  the slots stay, the device seal keeps unlocking the keyring at session
  start, and the next password sign-in tries again. A sign-in without a
  password (a fingerprint) changes nothing either.

The session service tells nothing in this state. Earlier builds showed a
notification offering to move the keyring back onto the login password; it
is gone.

Turning automatic sign-in on again later finds no slots, which is the
"devices set up earlier" case of enrolment above.

## When only a password opens it

Some keyrings no key on the device opens: the seal stopped opening (new
board, cleared TPM) and no password sign-in has come since, or the keyring
is on a password the account no longer uses (changed outside PAM, so
`pam_gnome_keyring` never re-keyed it). Nothing is said at sign-in. The
session service is the keyring prompter (`org.gnome.keyring.SystemPrompter`,
as for the first unlock) from before the Shell starts, and waits. When
something needs a saved password, it asks once, in Luma's sheet: "Unlock your
saved passwords" and the password or PIN in use on this device. Once that is
known not to open them (it was typed here, at the lock screen or at the
sign-in, and did not) the sheet says that they were saved with an older one
and offers "Start Fresh" beside Cancel, which puts the keyring aside, kept under its date,
and makes a new one on a sealed key. With a password,
`repair.unlock_when_used`:

- on an automatic sign-in, tries the recovery copies with it and seals the
  key again, or enrols a keyring that is on that password;
- on a keyring on an older password, opens it with it and moves it onto a
  new key sealed to the device, with a recovery copy under that older
  password (recorded without a `password_id`, so it is never taken for the
  current one). The next session opens it by itself, and the next password
  sign-in moves it onto the login password and removes the slots, as when
  automatic sign-in is turned off;
- on a keyring on the login password itself (a sign-in that typed none,
  such as a fingerprint), only unlocks it.

The prompts that were waiting are answered with the key the keyring is on
now, so the app that asked gets its secret. A wrong password changes
nothing and stays on the sheet. Closing the sheet answers neither way: apps
are told the keyring is locked until the end of the session, with no further
question in it. No keyring is ever deleted, and there is no notification,
window or setting about any of this.

### gnome-keyring stopped at its own question

An app on the Secret Service (libsecret) is asked for on a thread of
gnome-keyring's. The Secret portal, which every Flatpak uses, is not: its
question stops the daemon's one main loop, and from then on no call is taken,
neither the Secret Service's nor the control socket's, until the question is
answered. So (`luma_keyring/asked.py`):

- **No answer means locked.** A call without an answer raises `NoAnswer`,
  which is not a `KeyringError`: it is never read as "wrong password", "no
  keyring" or "nothing opens it". Nothing is created, re-keyed or put aside
  before the daemon answers, and a re-key that got no answer keeps its
  pending slots, since it may still have happened.
- **The question is answered first,** with each key the slots give up for
  what was typed, then with the password. gnome-keyring says itself whether
  it was right. Only then come the steps above. The same goes for the device
  seal, at the start of the session and before any sheet.
- **Only gnome-keyring's own question for the login keyring** gets that
  password: the asker's process owns `org.freedesktop.secrets`, and its words
  name no other keyring. Anything else that comes to the prompter (gpg's
  passphrase, another keyring) gets a sheet of its own, with its own words.
- **Start Fresh and Cancel** answer it with "no" first. The app that asked is
  told so and can ask again.
- **The lock screen goes first.** `pam_gnome_keyring` hands every password
  typed there to the control socket and waits without a limit, so a question
  left open would keep the person out. While one is open, a connection that
  waits there (`/proc/net/unix`) makes the question step aside: it is
  declined, and comes back with the next app that asks.
  That counts for any question it waits behind: gpg's, with gnome-keyring's
  own queued after it, steps aside too.
- **A slip at the lock screen.** gnome-keyring remembers a password typed
  there that did not open the keyring, and re-keys to it when its own question
  is answered with the right one
  (`gkm-wrap-prompt.c`, `fix_login_keyring_if_unlock_failed`). The saved
  passwords would then be on a slip nobody knows. An empty password on the
  control socket takes its place, but only while gnome-keyring takes calls: an
  app that asks behind the lock stops it first, and somebody who then gets in
  with a finger answers that question. So a slip counts as possible from the
  moment the screen locks (or somebody waits at the control socket) until
  gnome-keyring was heard to forget it with no lock screen of this person's up,
  and from the start of the service unless the first look of the session had it
  forgotten (`ready.decide`). While it is possible, neither the sheet's password
  nor the device seal is given to the question. It is told "no", the slip is
  forgotten, and the keyring is opened over the Secret Service. That one app
  hears "locked" and has to ask again.
- The service answers it when it ends (a sign-out, a change of desktop). When
  it is killed or crashes, `luma-keyring --let-go` does (`ExecStopPost`):
  gnome-keyring goes on waiting for a prompter that is gone.

## Storage hygiene

- The slots live in `~/.local/state/luma-keyring` (0700; the same path for
  the installer, PAM and the session). The files are 0600 and owned by the
  user. A copy of the standalone recovery script sits next to them (0700).
- Every write goes to a temporary file created with `O_CREAT|O_EXCL|O_NOFOLLOW`
  (after removing anything there), is fsynced, renamed into place, and the
  directory fsynced. A linked or group/other-accessible directory is refused.
- The installer's `--enrol` seals as root (`--uid`) and writes in a child
  that has dropped to the account's uid and gid. The password-change hook
  does all of its work in such a child. A planted link, FIFO or device is
  never opened with root's rights: slots are read with
  `O_NOFOLLOW|O_NONBLOCK` and must be regular files, and are handed to
  `systemd-creds` on standard input rather than by path.
- Secrets reach `systemd-creds` and the CLI on stdin only, never in argv or
  the environment. One secret is the whole input less one trailing newline
  or NUL, so a password may contain newlines. Two are each NUL-terminated.
  Secrets are never logged.
- Password-holding processes switch off core dumps and tracing
  (`RLIMIT_CORE=0`, `PR_SET_DUMPABLE=0`; `LimitCORE=0` in the units).
- Python cannot reliably wipe its own strings, so key material is held only
  for the length of one call.
- The installer's handoff file is written root-only (`superuser: "require"`)
  and removed by the `%post`, when the Account step fails, when automatic
  sign-in is turned off, and on the installer's error screen.

## Failure modes

| Situation | What happens |
| --- | --- |
| Seal unusable (new board, cleared TPM, lost host key, Secure Boot change with FDE) or corrupt | Keyring left intact and locked; the next password sign-in, or the password asked when something needs a saved password, unwraps the key; the key is sealed again |
| Sealing fails | Nothing changes; the keyring stays on the password; Luma asks again later |
| Crash during a key change | Some slot on disk always opens the keyring (see crash consistency) |
| Wrap missing | Written again from the seal at the next password sign-in or change |
| Wrap corrupt or missing and the seal unusable | Keyring left intact and locked; nothing on the device opens it, and nothing is reset |
| Password changed | Re-wrapped at the change by pam_luma_keyring.so; the previous wrap is kept until the session confirms it; a change outside PAM is re-wrapped at the next password sign-in, silently |
| Password change fails | The new password does not verify against /etc/shadow; nothing is written; no extra prompt |
| Automatic sign-in turned off | The next password sign-in moves the keyring onto the password and removes both slots, silently; until then the seal keeps unlocking it |
| Wrong password at any prompt | Nothing changes |
| Nothing opens the keyring and it holds nothing | Put aside; a new one on a sealed key, silently |
| A password mistyped at the lock screen | Nothing: it never reaches a keyring that is not there, and cannot change one that is |

No path deletes a keyring. Starting again moves the old file aside with the
date in its name, with its seal and recovery copy.

## What protects them on each kind of device

The seal is only as good as the place its key is kept.

- **TPM2:** see below.
- **No TPM2, encrypted disk:** the disk's encryption protects the host key,
  and with it the keyring.
- **No TPM2, disk not encrypted (today's phones):** the host key is a file
  on the same storage (`/var/lib/systemd/credential.secret`, root only). It
  keeps the keyring from other accounts and from apps without root, and from
  someone who has only the home folder or a backup of it. It does **not**
  protect against someone who reads the phone's whole storage or starts
  their own system on it.
- **A four-digit PIN adds nothing there.** It has ten thousand values; with
  the files in hand they can all be tried within hours, for a keyring on the
  PIN as for the recovery copy under it. What a PIN protects is the running,
  locked phone.

A key in the phone's own secure hardware (KeyMint in Trusty or QTEE) could
take the TPM2's place as a third kind of seal. Nothing here has it yet.

## Threat model

Automatic sign-in trades user presence for convenience. Whoever can use the
signed-in device can use the account's saved passwords, the same as its files
and open sessions. This is the model of TVs and set-top boxes. Someone who
wants a typed password to stand between the device and their secrets should
not turn on automatic sign-in.

**With a TPM2 and an encrypted root:**
- Protected: a copied home folder or keyring, a removed disk, a backup
  restored on other hardware, and booting the device with Secure Boot off
  or under other keys (PCR 7). None of these opens the keyring without the
  account password.
- PCR 7 does not tell apart other media signed under the same Secure Boot
  chain, such as a distribution's live image. Against those, the seal rests
  on the host key, which is on the encrypted root: the protection is as
  strong as the disk's unlock. If the disk itself unlocks from the TPM2
  with PCR 7 alone, such media can unlock it too; a disk passphrase or a
  TPM2 PIN closes that.
- Offline guessing against `login.wrap` costs one Argon2id evaluation
  (64 MiB) per guess.

**With a TPM2 and no encrypted root:** no PCR policy is used, so the
TPM2 releases the seal to whatever boots. Someone with physical access can
boot another system from a USB stick, read the host key from the
unencrypted disk and unseal the key through the same TPM2. The TPM2 then
protects only against the disk being read on another machine. Encrypting
the root is what closes this; with it, the seal is also bound to PCR 7.

**Without a TPM2 (for example a Raspberry Pi 5):**
- Protected: the keyring, credential or wrap copied on their own, such as a
  home-folder backup, a synced folder or a single stolen file.
- **Not protected: someone holding root on the device or the whole disk.**
  They hold the host key in `/var/lib/systemd/credential.secret` too, so
  they can unseal the keyring key and read the saved passwords. Only disk
  encryption covers that case.
- They do not learn the account password. It is not stored, and the wrap
  costs Argon2id per guess.

**Never protected:** a running, signed-in session, and root on a running
device.

**The recovery copy is an offline password verifier.** Anyone who has
`login.wrap` (or `login.wrap.prev`) can guess at the account password, at
one Argon2id run (64 MiB) per guess. The state folder therefore holds a
`.deja-dup-ignore` file, which Deja Dup (42.1 and later), GNOME's backup
tool, honours by leaving the folder out. The files are also marked
`user.xdg.robots.backup=false` (freedesktop Common Extended Attributes), but
few tools read that; any other backup or sync should exclude
`~/.local/state/luma-keyring`. `CACHEDIR.TAG` is not used: the folder is not
a cache, and cleaners delete tagged folders. A restore onto new
hardware without it loses saved passwords unless the old disk comes along.
When the password a person types is weak (libpwquality's `pwscore` below 50),
Luma says so and recommends a stronger one.

## Rolling back

A luma-keyring older than 0.2 does not know the slots. After a rollback the
keyring stays locked and the older "locked with an older password" window
appears. Two ways out:

- **Standalone script.** `luma-keyring-recover-standalone` is installed at
  `/usr/share/luma-keyring/`, which a rollback takes away, so luma-keyring
  also keeps a copy at `~/.local/state/luma-keyring/luma-keyring-recover`
  (written at enrolment, refreshed at session start). It is kept in the
  source tree at `src/luma-keyring/tools/`. It needs only
  python3-cryptography, python3-gobject and systemd-creds; run it in the
  person's session. It tries every seal (`login.cred`, `login.cred.new`),
  and a seal that opens but holds a key the keyring refuses counts as not
  opening. It then asks for the password and tries every wrap
  (`login.wrap`, `login.wrap.new`, `login.wrap.prev`, versions 2 and 3).
  The first key the keyring takes re-keys it to the login password.
- **Without the script.** `systemd-creds --user --name=luma-login-keyring
  decrypt - - < ~/.local/state/luma-keyring/login.cred` prints the key. Paste it
  as the "Older password" in the older window, which re-keys the keyring to
  the login password.

## References

- LUKS2 on-disk format (keyslots wrapping one volume key):
  https://gitlab.com/cryptsetup/LUKS2-docs
- Apple Platform Security, FileVault (volume key, recovery key):
  https://support.apple.com/guide/security/volume-encryption-with-filevault-sec4c6dc1b6e/web
- BitLocker key protectors (TPM plus recovery password):
  https://learn.microsoft.com/windows/security/operating-system-security/data-protection/bitlocker/
- RFC 9106, Argon2 (section 4, parameter choice):
  https://www.rfc-editor.org/rfc/rfc9106
- OWASP Password Storage Cheat Sheet (Argon2id parameters):
  https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html
- NIST SP 800-38D, GCM: https://csrc.nist.gov/pubs/sp/800/38/d/final
- python-cryptography, Argon2id and AESGCM:
  https://cryptography.io/en/latest/hazmat/primitives/key-derivation-functions/#argon2id
- systemd-creds(1), user-scoped credentials, `--with-key=auto`,
  `--tpm2-pcrs=`:
  https://www.freedesktop.org/software/systemd/man/latest/systemd-creds.html
- XDG Base Directory Specification (`~/.local/state`):
  https://specifications.freedesktop.org/basedir-spec/latest/
- freedesktop Common Extended Attributes (`user.xdg.robots.backup`):
  https://www.freedesktop.org/wiki/CommonExtendedAttributes/
- The Linux-PAM Module Writers' Guide (`pam_sm_chauthtok`,
  `PAM_UPDATE_AUTHTOK`, `pam_get_item`):
  https://www.linux-pam.org/Linux-PAM-html/Linux-PAM_MWG.html
- crypt(3) and `crypt_rn`, libxcrypt:
  https://man7.org/linux/man-pages/man3/crypt.3.html
- JSON User Records, the privileged section (`hashedPassword`), and
  userdbctl(1): https://systemd.io/USER_RECORD/,
  https://www.freedesktop.org/software/systemd/man/latest/userdbctl.html
- Deja Dup, folders holding `.deja-dup-ignore` are left out:
  https://gitlab.gnome.org/World/deja-dup/-/issues/112
- systemd.exec(5) (`LimitCORE=`), prctl(2) (`PR_SET_DUMPABLE`):
  https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html,
  https://man7.org/linux/man-pages/man2/prctl.2.html
- TPM PCR usage (PCR 7, Secure Boot state), UAPI Group:
  https://uapi-group.org/specifications/specs/linux_tpm_pcr_registry/
- pam_systemd_loadkey(8):
  https://www.freedesktop.org/software/systemd/man/latest/pam_systemd_loadkey.html
- pam_gdm and the LUKS passphrase at automatic login:
  https://bugzilla.gnome.org/show_bug.cgi?id=769950,
  https://bugzilla.redhat.com/show_bug.cgi?id=2150649
- GNOME Keyring and automatic login (the empty-password advice):
  https://wiki.archlinux.org/title/GNOME/Keyring
