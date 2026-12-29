# luma-connect-sync

Phase 1 of ADR-054 (`docs/decisions/054-connect-sync.md`): two computers keep
the same apps and the same closed-app state, end-to-end encrypted, through
the Luma Connect Hub's `/api/sync/v1/` (website repo,
`deploy/hub/connect-sync/`). It runs as a user service.

## What it syncs

- **Apps installed** (zone `apps`): one record per Flatpak (remote name and
  URL, branch, hold) and per ADR-052 store app (id, package, userland, the
  vendor hosts it needed). The receiving computer installs Flatpaks with
  `--user` from a remote it already trusts at the same URL, and rebuilds
  store apps from its own repositories for that userland with its own
  installer (`store_rebuild.py`); no binary, repository file, key or command
  comes from the record. A store app that needed a vendor's repository is
  listed, not installed. The set is a union: removing an
  app on one device doesn't remove it elsewhere.
- **App data** (zone `appdata:<owner>:<app>`, owner = the Flatpak remote's
  URL and signing keys, or the store app's userland; an app from an unsigned
  source stays on its device): the app's data folder
  (`~/.var/app/<id>`, or the ADR-052 data folder), its host dconf path, and,
  through the `portal:<owner>:<app>` record, the secret portal's per-app secret, so
  `data/keyrings/` opens on the other device. Snapshots are taken only when
  the app has been closed for 20 s; an incoming snapshot is built beside the
  folder and swapped in by rename while the app is closed. Caches, `tmp/`,
  locks, sockets, `Singleton*`, `*.pid`, `.flatpak-info`, shader caches and
  files over 1 GB never sync (`data/sync/exclude.d`). Apps that sync
  themselves are on `data/sync/deny.d`. 2 GB per folder unless opted in.
  Each app has a switch; turning it off keeps local data.

Wi-Fi networks (`wifi.py`, through NetworkManager) and keyring items that apps
mark syncable (`passwords.py`: the `luma:sync` = `1` attribute, or a schema in
`data/sync/keychain.d`) sync too. Wi-Fi is on for every class; passwords are
off on a TV, which never reads the computers' and handhelds' items. Networks
marked `luma-sync wifi this-device-only NAME` stay on their device.

Not in Phase 1: browser (its switch is stored), the third-party API, phones
and TVs.

## Live co-editing (luma-coeditd)

`luma-coeditd` (org.projectluma.Coedit1, D-Bus activated, gone a minute after
the last document closes) carries live edits of a document open on two of the
account's devices: Notes pages and Viola's open tabs (`coedit.py`,
`coedit_service.py`). It
holds one WebSocket to the Hub's relay (`GET /api/sync/v1/live`, website repo
`deploy/hub/connect-sync/sync/live.mjs`): one request per connection, none per
frame. Rooms are HMACs under the naming key; frames are XChaCha20-Poly1305
under HKDF(ASK, app, document) with account, room, epoch, kind and sending
device in the associated data. Apps batch their Yjs updates (100 ms, one in
flight); presence goes out at most five times a second and is never stored.
A durable copy of each document is a record of the zone `coedit:<app id>`.
Callers: Notes and Viola in their Flatpak sandboxes (app id from
`.flatpak-info`); rooms are per app id. Viola sends its own state CRDT deltas
(not Yjs) in room `tabs`, and commits the durable copy a few seconds after the
last change. luma-hop (on the host, known by its executable) has one room,
`signals`, for Hop's sealed connection offers; nothing in it is stored.
luma-borrowd has the same in a room of its own (known by its setgid group,
`callers.is_borrowd`; it is hidden from /proc).

## Keys

`crypto.py` and `account.py` carry the full description. In short:

| Key | Where | Primitive |
| --- | --- | --- |
| Device identity and envelope keys | `systemd-creds --user` sealed files in `~/.local/share/luma/sync/keys/` (`keystore.py`); never the login keyring | Ed25519, X25519 |
| Account key bundle (ASK, naming key, recovery keys' public halves, members, removed devices, signer) | sealed files as above; on the Hub only as HPKE envelopes, one per device and one for the recovery key | HPKE X25519 / HKDF-SHA256 / ChaCha20-Poly1305 (python-cryptography), Ed25519-signed from epoch 2 |
| Zone keys, one per zone and key generation | Hub, wrapped under HKDF(ASK) | XChaCha20-Poly1305 (libsodium) |
| Records and blobs | Hub | XChaCha20-Poly1305 with a format byte, associated data binding account, zone, name, generation, version |
| Names, zone ids | | HMAC-SHA256 under the naming key |
| Blob ids | | HMAC-SHA256 under the zone key of the generation |
| Recovery key | the person; sealed on the device that made it, for Settings > Show… | 24 BIP-39 words, Argon2id (64 MiB, 3 passes) → X25519 envelope key and Ed25519 auth key |

The wire format is `docs/operations/connect-sync-wire.md` (format 2).

Joining: the new device commits to its half of the code; the first member
online posts the approvers' half (the same on every member, derived from the
ASK); the new device keeps the first half it sees and reveals once; the
approver checks the reveal opens the commitment; both show six digits over
the whole transcript. The person confirms on the new device that both codes
matched (`ConfirmJoin`, `luma-sync join-confirm yes`). The approver
checks the code and wraps the key from one and the same request, answers at
most one open request per device and three new ones a day, and shows a card
for each. The approver signs a membership statement and the envelope; the new
device accepts only an envelope from a member that matches its code, after
the person's confirmation. Members are the signed bundle plus signed statements, never the
Hub's list.

Revoking a device makes a new ASK chained to the old one, signed by the
remover, listing the removed device for good, and new zone key generations;
devices refuse to write with an older one (for every zone they have seen). If
the removed device held the recovery words, the recovery key is replaced too:
the new words stay sealed on the device that replaced them, and `GetState`
shows `new_recovery_key` until the person reads them (`RevealRecoveryKey`,
`luma-sync recovery-key`) and acknowledges. A device that joined with
the old words while the removal was pending doesn't get the new key.

Every request that changes something on the Hub is signed with the device
key (sealed, unreadable to apps), so the Luma Connect token in `device.json`,
which apps with home access can read, can't change or delete synced data.

## org.projectluma.ConnectSync1

Session bus, `/org/projectluma/ConnectSync1`; the full interface with the
JSON shapes is `data/org.projectluma.ConnectSync1.xml`. Settings, the shell
(approval card, status island), Valet and the launcher use it:

- state: `GetState`, `SetEnabled`, `SetCategory`, `SyncNow`, signal `StateChanged`
- the dock: `GetDock`, `SetDock` ("Use the same dock as your other computers": the dock's apps, position and look follow a dock group, computers, phones, tablets or TVs; off keeps this device's own; turning it back on asks which dock to keep when they differ)
- turning on: `BeginSetup` (words and three positions to check), `FinishSetup`, `CancelSetup`, `RevealRecoveryKey` (polkit `org.projectluma.connect-sync.reveal-recovery-key`)
- this device joining: `RequestJoin`, `GetJoin`, `CancelJoin`, `JoinWithRecoveryKey`, signal `JoinChanged`
- other devices joining: `ListJoinRequests`, `ApproveJoin`, `DenyJoin`, signals `JoinRequested`, `JoinCleared`
- app data: `ListApps`, `SetAppEnabled`, `DeleteAppData`, `ApplyPending`, `Quiesce`, `ListConflicts`, signal `AppsChanged`
- devices: `ListDevices`, `RemoveDevice`
- restore: `GetRestore`, `GetAppState`, signal `RestoreChanged`

Errors are `org.projectluma.ConnectSync1.Error.<Code>` with a plain message
(`WrongKey`: "That key doesn't match this account").

Callers in a sandbox (Flatpak, ADR-052 store apps and capsules, snaps) are
refused on every method. Setup, join, approval, removal, recovery,
delete-everything and Continue calls answer only GNOME Shell (or Phosh), which
must also own `org.gnome.Shell` (`sm.puri.Phosh`), and Settings
(`gnome-control-center`, owning `org.gnome.Settings`). `luma_connect_sync/callers.py` names the caller by its
process, never by its cgroup: the uid and pidfd from the bus broker
(`GetConnectionCredentials`), then the cgroup, security label, filesystem
namespace and executable from `/proc`, the executable compared by inode with the
root-owned file. The pidfd is checked before and after the `/proc` reads, so a
pid reused mid-check is refused; without a pidfd those calls are refused.
`luma-sync` works in-process and doesn't go through the service. Test machines
can allow another root-owned program (for example `/usr/bin/gdbus`) with a
root-owned `/etc/luma/connect-sync/callers.d/*.conf`, one absolute path per
line; nothing ships there. This keeps out sandboxes; it isn't a boundary against
the person's own unsandboxed programs, which can read the keystore anyway, or
send a call and then exec the Shell or Settings under the same pid. Closing
that needs an OS-level identity (an SELinux domain for the trusted programs) or
a Shell-issued token, planned with the shared caller-identity library.
`ApproveJoin`, `RemoveDevice`, `DeleteAppData` and
`SetEnabled(false)` need polkit `org.projectluma.connect-sync.manage`
(`auth_self_keep`), `RevealRecoveryKey` needs
`org.projectluma.connect-sync.reveal-recovery-key`. The bus name is never
queued for. `JoinRequested` carries no code; callers read it with
`ListJoinRequests`.

## Records for Luma's own host apps

`org.projectluma.ConnectSync1.Records` on the same object
(`data/org.projectluma.ConnectSync1.Records.xml`, `luma_connect_sync/records.py`):
`GetZone`, `FetchChanges(zone, token)`, `Put(zone, records)`, `Delete(zone, records)`.
For Luma's own apps that sync from the host (prairie-core-apps' sync worker:
Photos' library, later Notes), which the Sync portal refuses as host callers.
They send and receive plaintext JSON records; the service seals and opens them
with the zone key, pads them (ADR-057 §2.4) and never hands out a key. A write
names the version it replaces; a stale one answers a conflict with the current
value. The caller keeps its own copy and change token, one for each `account`
that `GetZone` names. A call ends for the account it began with; after another
sign-in every connection gets `AccountChanged` until it calls `GetZone` again
(`StateChanged` on `ConnectSync1` says that the sign-in changed, too). Use one
connection for one pass. Callers are judged as on
`ConnectSync1` (sandboxes refused, no list of programs); zones are only those
declared in root-owned `/usr/share/luma/sync/records.d/*.json`
(`{"app": ..., "zones": [...]}`), never a system zone.

## Sync for apps (ADR-057)

`luma_connect_sync/apps_api/` serves `org.projectluma.impl.portal.Sync` at
`/org/projectluma/ConnectSync1/Apps` (`data/org.projectluma.impl.portal.Sync.xml`),
for xdg-desktop-portal's `org.projectluma.portal.Sync` forwarder (patch 0006)
only. Apps use it through `LumaSyncStore` (luma-platform `sync/`).

- `identity.py`: the caller from its pidfd and `/.flatpak-info`; the owner is
  the registry entry whose keys verify the deployed commit's signature (gpgv),
  never the local remote configuration.
- `registry.py`: the signed app registry (minisign, version floor, expiry),
  refreshed every 6 hours and on the Hub's wait hint; no registry, no
  approval. The public key is `/usr/share/luma-connect-sync/registry.pub`;
  a root-owned `/etc/luma-connect-sync/registry.pub` replaces it (test devices).
- `api.py`, `store.py`, `model.py`: one SQLite store per (owner, app); records
  with up to four versions, keep-both by hybrid logical clock, a coalescing
  outbox, leases, inline and on-demand assets (`assets.py`).
- `cycle.py`: the apps part of each sync cycle: fetch, send within quotas and
  rate limits, suspend, revoke and purge, the app directory (`directory.py`),
  removal and the 30-day bin.
- `metrics.py`, `tokens.py`: per-app counters and the daily anonymous report
  with RFC 9578 tokens.

The device–Hub contract is `docs/operations/connect-sync-apps-hub.md`; its
shared vectors are `tests/vectors/` (`tests/make_apps_vectors.py`). Nothing
reaches the network, the registry included, until Sync is turned on.

## Hardening

- Incoming manifests: every path relative and normalised, owner and app
  checked, nothing created below or through a symlink, symlink targets with
  `..` or `/` dropped, piece ids checked, file modes stripped of set-id bits.
- Files are opened beneath the folder one component at a time with
  `O_NOFOLLOW` and checked with `fstat`; incoming files are copied from the
  verified descriptor.
- dconf: only `/<app id as path>/`, and never an app whose path is or holds
  `/org/gnome/desktop/`, `/org/gnome/shell/`, `/org/gnome/mutter/`,
  `/org/gnome/settings-daemon/`, `/org/gnome/terminal/`, `/org/gnome/ptyxis/`,
  `/org/gnome/online-accounts/`, `/org/gnome/crypto/`, `/org/gnome/system/`,
  `/org/gnome/login-screen/`, `/org/freedesktop/`, `/org/projectluma/`,
  `/ca/desrt/` or `/system/`.
- Pieces: files over 1 MiB in fixed 1 MiB blocks padded with random blocks
  to the Padmé size of the file; small files in packs padded to Padmé; no
  compression; uploads in random order; every piece at most 4 MiB.
- Deletions are sealed tombstones naming their writer; a Hub-set deletion
  flag is ignored. Hub answers are capped and redirects are refused.
- A removed device gets new keys and must be approved again; a recovery-key
  join needs the recovery key's signature on the Hub and raises
  `RecoveryJoined` on every member; deleting all synced data needs the
  recovery key.
- A file changed on two devices keeps both: the newer is current, the other
  stays as a labelled sibling record in the app's zone (`ListConflicts`).

## Command line

`luma-sync status | setup | join | requests | approve | deny |
recover | revoke | apps | restore | app on|off|delete | sync | daemon`
(`--help` for details). It needs a Luma Connect sign-in
(`~/.local/share/luma/connect/device.json`).

## Tests

    cd tests && PYTHONPATH=..:. python3 -m unittest discover -p "test_*.py"

They run against `tests/fake_hub.py`, or against a real Hub with
`LUMA_SYNC_TEST_HUB=http://127.0.0.1:PORT` (the website repo's
`deploy/hub/connect-sync/dev-hub.mjs`). They need python-cryptography 50
(the `hpke` module), libsodium, PyGObject and gpg. The apps API suites are
`test_apps_api.py`, `test_apps_reports.py` and `test_apps_vectors.py`. The
two-VM proofs are `tests/two-vm/proof.py` (ADR-054) and
`tests/two-vm/apps_proof.py` (ADR-057).
