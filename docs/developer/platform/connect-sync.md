---
title: Connect Sync for apps
summary: Keep your app's own data the same on every device of the person's Luma account, end-to-end encrypted. The model, statuses, approval, limits, and the API for C, Python, JavaScript, Vala, Rust and D-Bus.
order: 4
section: Platform
---

# Connect Sync for apps

Connect Sync for apps keeps your app's own data the same on every device of
the person's Luma account: a save made on the TV is there on the laptop, the
phone and the tablet. The data is end-to-end encrypted. Luma can't read it,
and nor can anyone who runs or breaks into Luma's servers. You run no server
and hold no keys or accounts.

> **Approval.** Sync is open to accounts Luma has approved. Your app's users
> need an approved account for their data to sync. Until then, every call works
> on the device and writes wait. Your app needs Luma's approval too
> ([register your app](#register-your-app)).

Four things have to be true on a device before your app's data leaves it: Luma
approved your app, the person's account is approved for Sync, the device is
signed in to it, and Sync is on there (Settings › Connect). Until then the
[status](#statuses) says which one is missing.

The decision record is [ADR-057](../../decisions/057-connect-sync-for-apps.md).

## How it works

Your app talks to the `org.projectluma.portal.Sync` portal, like any other
portal. The portal names your app from its sandbox and its signed origin,
never from anything your app says, and passes the call to the person's Sync
service on the device. The service holds every key, encrypts your records and
sends them to the person's other devices. Your app sees plaintext over its own
D-Bus connection and assets as read-only file descriptors.

Every call answers at once from the device. Reads come from a local mirror.
Writes are on disk before they return and leave when Sync can send them. Your
app can write and quit.

An app can only reach its own data. It can't name another app's zones, learn
who the person is, reach another person, or send anything but its own records.

## The model

- **Zone**: a short label your app picks, such as `saves` or `library`. Labels
  match `[a-z0-9][a-z0-9._-]{0,31}`. Open one store per zone.
- **Record**: a name (UTF-8, at most 255 bytes) and a value (opaque bytes, at
  most 256 KiB) with a version. Values are yours: JSON, CBOR, your own format.
  Luma never parses them.
- **Version and base**: every write names the version it was made over, its
  *base*. Use `""` (or `NULL`) for a record that shouldn't exist yet.
- **Asset**: a file attached to a record under a name, at most 32 per record
  ([how to write one](#records-with-files)).
  *Inline* assets (up to 64 MiB) travel with the record. *On-demand* assets
  (up to 16 GB) stay on the device that has them; their name and size sync
  everywhere.
- **Lease**: marks a record as in use on one device for up to an hour,
  renewable. It's advisory: it never blocks a write. Use it to say "Playing on
  Living room TV". The record doesn't have to exist.
- **Siblings**: when two devices write over the same base, nothing is lost.
  The newer write becomes current and the other is kept as a sibling, labelled
  with its device and time ("from Living room TV, 21:04"), until your app
  resolves them. A record has at most four versions.
- **Outbox**: writes made while Sync can't send them wait on the device and
  leave later. They count against your app's quota. [What a write's answer
  means](#offline-writes).
- **Changes and tokens**: `Changed` is a nudge with no data. Call
  `FetchChanges` with your saved token. The token is yours: the service never
  advances it. Save the next token only after you have applied the records, so
  a crash just fetches the same records again. Your own writes come back too,
  sometimes more than once: skip a version you already have.
- **Reset**: when another account signed in, or a zone was deleted, restored from
  Settings, or lost on this device, a token from before can't say what went.
  `FetchChanges` then answers no records, `next_token` `""` and `more` true, so
  fetching on from the next token starts over. First look whose data it is now:
  [another account's copy is put aside](#when-the-account-changes). Only if the
  account is the same is a record you have that doesn't come simply not in Sync
  any more. Stop showing it as synced and keep your own copy; when it next
  changes, write it with base `""`.

### What your app does

1. Open a store for each zone and subscribe. A device starts fetching a zone
   when your app subscribes to it or writes in it; reading alone doesn't.
2. On start and on every `Changed`, fetch changes from your saved token, apply
   them, then save the new token.
3. Write with the version you last saw as the base.
4. When a record has siblings, show them and let the person choose, then call
   `ResolveSiblings`.
5. Show the status line (below). Never block on it.

`Changed` can name a record in `siblings` that has none any more, or a new one.
Read the record before you ask the person anything.

### Records with files

Writing a value and writing an asset are separate calls, and each makes a new
version. Give a changed file a new asset name, and write in this order:

1. `PutAsset` under a new name, over the current version.
2. `Save` a value that names that asset, over the version `PutAsset` answered.
3. `RemoveAsset` the old one, over the version `Save` answered.

To read, take the record, then open the asset its value names with that
record's version. On `fetching`, wait for `AssetChanged` and open it again. An
empty value means the asset got there first and the value is on its way.

### Offline writes

A write doesn't wait for the network, and neither does its answer. With status
`available` it answers `saved`, also on a train with no connection: the service
doesn't say that the device is offline. The record in the answer carries the
`QUEUED` flag until the write has left.

What you can rely on after `saved` or `queued`:

- The write is on disk. It survives your app closing and the device
  restarting, and it leaves on its own.
- It isn't on other devices yet. If you show "Synced" for one record, read the
  record again and look for `QUEUED`. `Changed` comes when a `queued` write has
  left, but not for a `saved` one.
- It can still meet another device's write. Both are kept, and `Changed` names
  the record.

The outcome `queued` means that the status held the write back (`off`,
`no-account`, `offered` and the others in the table below). When Sync stops
working for the account, a write made before the service has noticed still
answers `saved`. It waits like the others, and `StatusChanged` follows.

### Calls that time out

The service answers within 10 seconds, plus 2 minutes to copy an asset. After
`TimedOut` it may still finish the write. Read the record before you write it
again: if it holds your value and the `MINE` flag, the write happened, and its
version is your next base.

### Keep your own data

Treat Sync as a mirror of data your app already keeps. Write to your own files
as you always would and write the same change to Sync. Your app then works the
same when Sync is off, on another distribution, or with an older Luma.

The `LumaSync-1` library does this for you: with no portal it keeps the zone
in your app's own data folder and answers `unavailable`. The Rust crate keeps
nothing itself; without the portal it answers `unavailable` and your app's own
files are all there is.

## Statuses

`GetStatus` says whether your app's data leaves the device. Show one quiet line
for it and keep working whatever it says.

| Status | Meaning | What writes do | What to show |
| --- | --- | --- | --- |
| `available` | The data syncs. | Saved, and sent in the next cycle. | Nothing, or "Synced". |
| `off` | The person turned Sync off. | Kept and queued. | "Sync is off." |
| `no-account` | This device isn't in Sync: not signed in, or the account isn't approved for Sync yet. | Kept and queued. | "Saved on this device." |
| `not-allowed` | The person turned sync off for your app. | Kept and queued. | "Sync is off for this app." |
| `offered` | The person hasn't answered the offer to sync your app yet. | Kept and queued. | Nothing; Luma shows the offer. |
| `not-approved` | Luma hasn't approved your app, this zone label, or this publisher's build. | Kept and queued. | "Saved on this device." |
| `suspended` | Luma paused your app's approval. | Saved on this device only (`local`). | "Saved on this device." |
| `revoked` | Luma withdrew your app's approval. | Saved on this device only (`local`). | "Saved on this device." |
| `unverified` | Your app's publisher can't be verified: an unsigned or local build. | Refused; nothing is stored. | Nothing. Keep your own data. |
| `unavailable` | There is no Sync portal: another distribution, an older Luma. | No sync. | Nothing. |

When several apply, the first of these wins: `revoked`, `suspended`,
`unverified`, `unavailable`, `not-approved`, `no-account`, `off`,
`not-allowed`, `offered`, `available`.

**These are normal states, not errors.** An account Luma hasn't approved for
Sync is `no-account` on that device: the device can't join Sync, so writes stay
on it and wait. A device that had joined reads `no-account` too once the Hub
stops admitting its account, or the person removed the device from Luma
Connect. An idle device can take up to five minutes to notice; `StatusChanged`
tells your app. Being offline never changes the status. The Hub's answer
(`not_enabled`) never
reaches your app; the person sees it in Settings › Connect. Never ask the
person to fix a status from inside your app, and never stop working because of
one.

A zone label Luma hasn't approved gives that zone `not-approved` while your
app's other zones sync. When writes are held back by a limit, the status still
says `available` and the usage names the limit (`limited_by`).

`StatusChanged` tells your app when the status changes.

**A stopped app reads `suspended` first.** When Luma withdraws an approval,
devices report `suspended` for up to a day, then `revoked`. Treat the two
alike: writes are `local` in both. They stay on the device. The data that had
synced is deleted a while after an approval is withdrawn, never while it is
only paused.

What happens next depends on which one it is:

- **Paused** (`suspended`): Luma can restore the approval. You don't register
  again. The status goes back to `available`, and the local writes go out,
  oldest first and as far as your app's limits allow, and keep both versions.
- **Withdrawn** (`revoked`): this is final for that approval; Luma can't
  restore it. The developer program shows the reason. Fix the cause, then
  [register the app again](#register-your-app). Luma reviews it as a new
  application, and the app stays `revoked` until then.
  - If it is approved for the same publisher, the local writes go out as above.
    What had synced is gone from Sync, so write your app's own copy again with
    base `""`.
  - If you don't register again, ship an update that stops using Sync. Your
    app keeps working from its own files.

## When the account changes

Another Luma account can sign in while your app runs. Each account has its own
data, its own unsent writes and its own permission on the device.

The rule for your app: **what it holds belongs to the account it got it from.** On
a [reset](#how-it-works) or `AccountChanged`, look at `account`. When it is another
one:

- Put your copy aside under the old `account`. Don't delete it.
- Open the copy you have of the new account, or start empty, and fetch.
- Changes that Sync hasn't taken yet stay with the old copy. Send them when that
  account is back.
- Never write the old copy to the new account, unless the person asks for exactly
  that.

The Rust, C and GObject libraries hold back what comes too late:

- Writes and reads fail with `AccountChanged`, and nothing is stored. The first
  fetch answers a reset, whatever its token; the first `list` fails.
- After that, a fetch from `""` to the end gives your app the new account's data
  and lets its calls for that zone through. So does a `list` from the start to the
  end. Calling `status()` (`refresh_status` in C and Python) does it at once, for
  every zone.
- An app that only uses `get` and `put` has to call `status()`: until then it
  stays refused, unless the first account comes back.

They can't know what your app shows or has on disk. After one of these, what you
write goes to the new account. So change the copy first, or in the same step.

- **`""`:** nobody has signed in on this device yet. Go on as usual: your writes
  wait, and go to the first person who signs in and uses your app.

Every sign-in has its own value, whether Sync is on for it or not, and keeps it
when the person turns Sync on later. One exception: someone who signs out and in
again is a new sign-in until they join Sync, because the device can't tell who it
is before. When they join, `account` goes back to the value they had, and what
was written in between is among their records.

Signed out, `account` stays the last one, and writes wait for that account. The
value is made for your app on this device: it doesn't say who the person is, and
it can't be compared with another device's or another app's.

Rust:

```rust
/// What the app keeps of one account. A real app has a file for each.
#[derive(Default)]
pub struct Copy {
    account: String,
    token: String,
    pub records: BTreeMap<String, (Vec<u8>, String)>, // name: value and version
    unsent: BTreeMap<String, Vec<u8>>,
}

pub struct App {
    saves: Store,
    pub copy: Copy,
    aside: HashMap<String, Copy>, // the other accounts'
}

impl App {
    /// Takes the copy of the account signed in now; another account's is put aside.
    fn open(&mut self) -> Result<()> {
        let Some(now) = self.saves.status()?.account else { return Ok(()) }; // no portal, or an older Luma
        if self.copy.account.is_empty() {
            self.copy.account = now; // made before anybody had signed in: theirs
        } else if self.copy.account != now {
            let next = self.aside.remove(&now).unwrap_or(Copy { account: now, ..Copy::default() });
            let last = std::mem::replace(&mut self.copy, next);
            self.aside.insert(last.account.clone(), last);
        }
        Ok(())
    }

    /// On start, on every `Changed` and `StatusChanged`, and after `AccountChanged`.
    pub fn fetch(&mut self) -> Result<()> {
        self.open()?;
        loop {
            let changes = self.saves.fetch_changes(&self.copy.token, 0)?;
            if changes.reset() {
                self.open()?;
                self.copy.token.clear();
                continue;
            }
            for r in changes.records {
                match r.version.is_empty() {
                    true => self.copy.records.remove(&r.name),
                    false => self.copy.records.insert(r.name, (r.value, r.version)),
                };
            }
            self.copy.token = changes.next_token; // and save the copy
            if !changes.more {
                return self.send();
            }
        }
    }

    /// The person changed something. It stays with this account's copy until Sync has it.
    pub fn save(&mut self, name: &str, value: &[u8]) -> Result<()> {
        self.copy.unsent.insert(name.to_owned(), value.to_vec());
        self.send()
    }

    fn send(&mut self) -> Result<()> {
        for (name, value) in self.copy.unsent.clone() {
            let base = self.copy.records.get(&name).map(|(_, version)| version.clone()).unwrap_or_default();
            let result =
                self.saves.put(&[Put { name: &name, value: &value, base: &base }], OnConflict::KeepBoth)?.remove(0);
            if result.outcome != Outcome::TooManySiblings {
                self.copy.unsent.remove(&name);
                self.copy.records.insert(name, (result.record.value, result.record.version));
            }
        }
        Ok(())
    }
}
```

C:

```c
/* Takes the copy of the account signed in now; the last one's stays in its file. */
static void
game_open (Game *game)
{
  g_autofree char *now = NULL;

  luma_sync_store_refresh_status_sync (game->store, NULL, NULL);
  now = luma_sync_store_get_account (game->store);      /* NULL: no portal, or an older Luma */
  if (now != NULL && g_strcmp0 (now, game->copy->account) != 0)
    game->copy = game_copy_for (game, now);
}

static void
game_fetch (Game *game)
{
  gboolean more = TRUE;

  game_open (game);
  while (more)
    {
      g_autoptr(LumaSyncChanges) changes = luma_sync_store_fetch_changes (game->store, game->copy->token, NULL, NULL);

      if (changes == NULL)
        return;
      if (luma_sync_changes_get_reset (changes))
        {
          game_open (game);
          g_clear_pointer (&game->copy->token, g_free);
          continue;
        }
      game_apply (game, luma_sync_changes_get_records (changes));
      g_set_str (&game->copy->token, luma_sync_changes_get_token (changes));    /* and save the copy */
      more = luma_sync_changes_get_more (changes);
    }
  game_send_unsent (game);
}
```

The same in Python is [below](#python). Without a library, through the portal:

```python
def open_copy(bus, game):
    status, = bus.call_sync('org.freedesktop.portal.Desktop',
                            '/org/freedesktop/portal/desktop',
                            'org.projectluma.portal.Sync', 'GetStatus', None,
                            None, Gio.DBusCallFlags.NONE, 15000, None).unpack()
    now = status.get('account')
    if now is not None and now != game.copy.account:
        game.copy = game.copy_for(now)  # a file for each account
```

Without a library, also name the account: pass that value as the option `account`
to `Save`, `Delete`, `PutAsset` and `FetchChanges`. When another one is signed in,
the call answers `AccountChanged`. From the first such call on, the calls without
options that change something (`DeleteZone`, `RemoveAsset`, `ResolveSiblings`,
`Lease`, `Release`, `PinAsset`, `EvictAsset`) answer it too, until a call has named
the new account. An app that names none gets `Failed` for every call but
`GetStatus`, `Subscribe` and `FetchChanges` until it asks for the status.

Nobody can see for you:

- values you computed from the old data and write after you called `status()` or
  fetched everything, for example on another thread;
- your own files from an earlier run, written before you fetched or compared
  `account`.

## Declare that your app syncs

Add the zone labels your app uses to its AppStream metainfo, separated by
spaces:

```xml
<custom>
  <value key="org.projectluma.ApplicationContract">0.2</value>
  <value key="org.projectluma.sync">saves library</value>
</custom>
```

The install sheet then says "Syncs its data with your devices", and installing
turns sync on for your app. The declaration is yours; the decision is the
person's. An app installed without it, from the command line for example, gets
one quiet offer the first time it calls: "Let *App* sync its data with your
devices?" Until the person answers, the status is `offered` and writes wait.
There is never a blocking prompt.

The offer is a notification with **Allow** and **Not now**. It is shown once
per device and account; **Not now** turns sync off for your app (`not-allowed`).
The answer counts for the account signed in. For a test
device you can answer it from a terminal, which sets the same switch:

```sh
flatpak permission-set luma sync com.example.App on     # or off
flatpak permission-remove luma sync com.example.App     # no answer: `offered`
```

Two things differ from a tap on **Allow**:

- The service isn't told. Writes that already wait leave with your app's next
  write, or within five minutes.
- `permission-remove` brings back the status `offered`, not the notification.
  Answer with `permission-set` again.

## Sign your app

Sync knows your app by its signed origin. The service checks the signature on
the Flatpak commit your app runs against the publisher keys Luma approved for
it.

- Publish from a **signed Flatpak remote**: the Luma remote, or your own remote
  with a GPG signing key.
- An unsigned remote, a remote with `gpg-verify=false`, a local
  `flatpak-builder --install` build or a bundle without a key is
  `unverified`: every call but `GetStatus` is refused and nothing is stored, so
  nothing unverified can later move into your real zones.
- The same app ID from another remote or signed by another key is another app
  to Sync. It sees none of your data.
- You can rotate signing subkeys freely. A new primary key is a new publisher
  to Sync and needs a new approval.

Build into a repository signed with your key, then install from it:

```sh
flatpak-builder --repo=repo --gpg-sign=KEYID --force-clean build com.example.App.yml
flatpak build-update-repo --gpg-sign=KEYID repo
gpg --export KEYID > key.gpg
flatpak remote-add --user --gpg-import=key.gpg my-apps repo
flatpak install --user my-apps com.example.App
```

The `org.projectluma.Platform//44` runtime and its SDK come from the Luma
remote. On another distribution, add it first:

```sh
flatpak remote-add --if-not-exists luma https://dl.simplyluma.com/luma.flatpakrepo
flatpak install luma org.projectluma.Platform//44 org.projectluma.Sdk//44
```

## Register your app

No app syncs until Luma approves it. Register in the developer program at
[`simplyluma.com/connect/developer/sync`](https://simplyluma.com/connect/developer/sync).
You need a developer program account first ([the developer program](../publishing/developer-program.md)).

The registration asks for:

- **App ID**, with proof that you control it, as for publishing
  ([app IDs and namespaces](../publishing/app-ids-and-namespaces.md)).
- **Publisher**: your Flatpak remote's URL and the public key that signs it,
  not only its fingerprint. Give the remote's `.flatpakrepo`, or the key from
  `gpg --armor --export KEYID`. Apps on the Luma remote use Luma's.
- **Zone labels**, and for each one what it holds ("game saves", "the
  library: titles, collections, last played").
- **Expected size** per person.
- A **contact** for problems.

Luma then reviews the app: the publisher, the labels, what they hold, and a
test install of your signed build. Approval names your exact publisher and the
approved labels, so a lookalike from another remote isn't approved. It reaches
devices within a few hours, usually within seconds. Luma can lower your limits,
pause the approval (`suspended`) or withdraw it (`revoked`). The developer
program shows your app's state and its usage.

Until approval, everything works on the device and writes wait in the outbox,
so you can build and test your app the whole time.

## Limits

Per app, per account:

| Limit | Value |
| --- | --- |
| Records | 100 MB of record data, 100,000 records |
| Inline assets | 1 GB in all |
| Zones | 16 |
| Outbox | 64 MB waiting per device (values and write data) |
| All apps together | half of the account's 10 GB |

Per call and per item:

| Limit | Value |
| --- | --- |
| Name | 255 bytes |
| Value | 256 KiB |
| Records per call | 100 |
| Assets per record | 32 |
| Inline asset | 64 MiB |
| On-demand asset | 16 GB |
| Versions per record | 4 (the current one and three siblings) |
| Lease | 1 to 3,600 seconds |
| Leases held | 64 |

Per device: each app sends at most 120 writes and 20 MB an hour after
coalescing (bursts of 600 writes and 256 MB), and makes at most 600 calls a
minute with 4 in flight. Writes to one record that haven't left yet leave as
one version, so saving often costs little. Over a limit, writes wait in the
outbox and reads keep working. A refused call is a typed error that names the
limit (`Quota` with `record_bytes`, `RateLimited` with `rate_writes`).

## Computers, phones and TVs

Your app runs on every device class from one build, and Sync reaches all of
them.

- `GetStatus` tells you this device's class: `computer`, `handheld` or `tv`.
- Every record carries its writer: a handle stable for your app only, the
  device's class and the name the person gave it. Show it: "from Living room
  TV, 21:04".
- Take a lease while something is in use, and read it on other devices:
  "Paused on Living room TV". Leases are advisory; offer "Continue here" and
  take it over.
- **No secrets in Sync.** Passwords and tokens go in the Secret portal
  (libsecret), which syncs only through the person's keyring and never to a
  TV. Sync has no secret type.
- Limiting a zone to some device classes isn't available yet. The `classes`
  option is refused with `NotSupported`.

## Conflicts never lose data

- A write over a stale base keeps both versions by default (`kept-both`).
- Ask for `on_conflict: fail` to get the current value back instead
  (`conflict`) and merge yourself. This applies only to a write answered while
  your app waits: a queued write always keeps both.
- A fifth version is refused with `too-many-siblings`. A queued write that
  would make one is held on the device (`held`) until you resolve.
- A delete over a stale base never wins. It answers `conflict`.
- `Delete` removes a record with its siblings, but only versions your app has
  been given. It also answers `conflict` when there is one it hasn't, such as a
  save that arrived since you last read the record. Nothing changed: show the
  record that comes with the answer and let the person decide again. Don't
  repeat the call on your own, because the answer has now given you that
  version.
- A queued delete that finds a version on the Hub it wasn't made over is
  dropped, and the record comes back in changes with every version, marked
  `delete-dropped`.
- `ResolveSiblings` keeps the chosen version under a new version, with its
  original writer and time. When the version you name was replaced meanwhile it
  answers `conflict`, or `too-many-siblings` when the record is full.
- `ResolveSiblings` replaces only versions your app has been given. It also
  answers `conflict` when there is one it hasn't, such as a save that arrived
  while the person was choosing. Nothing changed: show the record that comes
  with the answer and let the person choose again. Don't repeat the call on
  your own, because the answer has now given you that version.
- What counts as given: `Get`, `List`, `FetchChanges` and write results on this
  connection, and every record from before a token you fetch from. Another
  process of your app counts for itself. The service forgets the answers (not
  the tokens) when it restarts, so a `conflict` may hold nothing new.
- `DeleteZone` is kept for 30 days in Settings, where the person can restore
  it.

## What not to sync

- **Files the person owns**: photos, videos, documents, music, ROMs, downloads.
  Those belong in their folders, not in your app's zone.
- **Large things you can fetch again**: caches, thumbnails you can rebuild,
  downloaded catalogues.
- **Secrets**: use the Secret portal.
- **Per-device state**: window sizes, the last folder opened on this machine.

On-demand assets are for large items your app made that the person may want
elsewhere, such as a big save state. Today only their name and size sync;
`OpenAsset` on another device answers `not-here` with where the bytes are. The
bytes will move device to device later, without a change to your app.

## Languages

| Language | Use |
| --- | --- |
| C | `luma-sync-1` (`#include <luma-sync.h>`, `pkg-config luma-sync-1`) |
| Python, JavaScript (GJS), Vala | GObject introspection `LumaSync-1` |
| Rust | the [`luma-sync`](../../../src/luma-sync-rs/) crate, a small blocking client of the portal with no GTK |
| Anything else | the D-Bus interface below |

`LumaSync-1` is part of `luma-developer-platform` and ships in the
`org.projectluma.Platform//44` runtime. It needs GIO only. The Rust crate works
in any runtime, so a game on another runtime can use it.

The crate isn't on crates.io yet; don't take one of that name from there. Copy
the [`luma-sync-rs`](../../../src/luma-sync-rs/) folder into your project and
note the commit you took it from:

```toml
[dependencies]
luma-sync = { path = "vendor/luma-sync-rs" }
```

### Python

```python
import gi
gi.require_version('LumaSync', '1')
from gi.repository import GLib, LumaSync

store = LumaSync.SyncStore.new('saves')
record = store.get('slot1', None)
base = record.get_version() if record else None
result = store.put_sync('slot1', GLib.Bytes.new(b'level 3'), base,
                        LumaSync.SyncConflictPolicy.KEEP_BOTH, None)
if result.get_outcome() == LumaSync.SyncOutcome.KEPT_BOTH:
    show_siblings(result.get_record())

store.connect('changed', lambda store: apply_changes(store))
store.subscribe(None, lambda store, res: store.subscribe_finish(res))
```

The introspected types keep the `Sync` prefix: `LumaSync.SyncStore`,
`SyncRecord`, `SyncStatus`, `SyncConflictPolicy`, `SyncOutcome`. JavaScript and
Vala use the same names.

The examples below go on with `store` and these imports. Calls that end in
`_sync`, and calls with no other form, answer from the device without waiting
for the network. Every call can raise `GLib.Error`.

**Delete.** Name the version the person saw. `CONFLICT` means there is one your
app hasn't been given; nothing was deleted.

```python
record = store.get('slot1', None)
result = store.remove_sync('slot1', record.get_version(), None)
if result.get_outcome() == LumaSync.SyncOutcome.CONFLICT:
    ask_again(result.get_record())
```

In changes, a deleted record has an empty version:

```python
def open_copy():
    """The copy of the account signed in now; the last one's stays in its file."""
    global copy
    store.refresh_status_sync(None)
    now = store.get_account()           # None: no portal, or an older Luma
    if copy is None or now not in (None, copy.account):
        copy = copy_for(now or '')

def fetch():
    open_copy()
    while True:
        changes = store.fetch_changes(copy.token, None)
        if changes.get_reset():
            open_copy()
            copy.token = None
            continue
        for record in changes.get_records():
            if record.get_version():
                copy.keep(record)
            else:
                copy.forget(record.get_name())
        copy.token = changes.get_token()
        copy.save()
        if not changes.get_more():
            return

copy = None
store.connect('changed', lambda store: fetch())
store.connect('notify::status', lambda *_: fetch())
store.connect('notify::account', lambda *_: fetch())
```

`copy_for` is yours: it loads the copy you keep for that account, or an empty one
([When the account changes](#when-the-account-changes)).

**Files.** In the order of [Records with files](#records-with-files):

```python
save = GLib.Bytes.new(b'a large save')
first = store.put_asset_bytes('slot2', 'save-1', save, None,
                              LumaSync.SyncAssetFlags.NONE, None)
second = store.put_sync('slot2', GLib.Bytes.new(b'save-1'),
                        first.get_record().get_version(),
                        LumaSync.SyncConflictPolicy.KEEP_BOTH, None)

record = second.get_record()
for name in record.get_asset_names():
    print(name, record.get_asset_size(name))
asset = store.open_asset_sync('slot2', 'save-1', record.get_version(), None)
if asset.get_state() == LumaSync.SyncAssetState.HERE:
    data = asset.read_all(None).get_data()
```

`put_asset_sync` takes a file descriptor instead of bytes; use it for large
files. `SyncAssetFlags.ON_DEMAND` makes an on-demand asset. `remove_asset`
takes the record, the asset's name and the base. While an asset is `FETCHING`,
wait for `asset-changed`:

```python
store.connect('asset-changed', lambda store, record, name, state, done, total:
              show_progress(record, name, state, done, total))
```

**Leases.**

```python
lease = store.lease('slot2', 600, False, None)          # seconds, take over
if lease.get_active() and not lease.get_mine():
    print('Playing on', lease.get_holder().get_name())
    lease = store.lease('slot2', 600, True, None)       # "Continue here"
store.get_lease('slot2', None)                          # only look
store.release('slot2', None)
```

The whole sample app is in
[`examples/sync-counter`](../../../examples/sync-counter/).

### Rust

```rust
use luma_sync::{Client, Event, OnConflict, Put};

let sync = Client::portal();
let saves = sync.store("saves")?;
let base = saves.get("slot1")?.map(|r| r.version).unwrap_or_default();
let results = saves.put(&[Put { name: "slot1", value: b"level 3", base: &base }], OnConflict::KeepBoth)?;

let signals = sync.subscribe(&["saves", "library"])?;
let stopper = signals.stopper();
std::thread::spawn(move || {
    for event in signals {
        match event {
            // On your main thread: `fetch` from "When the account changes", for both.
            Event::Changed { .. } | Event::StatusChanged(_) => ask_main_thread_to_fetch(),
            _ => {}
        }
    }
});
// When the app closes:
stopper.stop();
```

Calls block. Each waits 15 seconds (2 minutes more for `put_asset`), or what
`Client::with_timeout` says, and then fails with `ErrorKind::TimedOut`. Keep
them off the thread that draws.

`Signals` is an iterator that blocks; `recv_timeout` waits only so long. Events
you haven't read are folded together, so there is at most one `Changed` per
zone.

### What `changed` tells you

All languages get the same signal, but not the same details:

| Language | `changed` carries | So, when it comes |
| --- | --- | --- |
| C, Python, JavaScript, Vala | The detail `reset` (connect to `changed::reset` to hear only those). `siblings` follows, once for each record that gained or lost siblings. | Fetch from your saved token, and read again (`get_lease`) every lease you show. |
| Rust | `siblings`, `leases`, `reset` and `missed` | Fetch. Read the leases it names, or every lease you show if `missed`. |
| D-Bus | `siblings`, `leases` and `reset` | Fetch. Read the leases it names. |

You don't need `reset` to be safe. A saved token from before a reset answers
with no records, `""` and `more`, and fetching on starts over
([Reset](#how-it-works)).

### When the portal or the service restarts

An update can restart either one while your app runs. Writes aren't lost. A
call made at that moment can fail; try it again.

| Language | What your app does |
| --- | --- |
| C, Python, JavaScript, Vala | Nothing. The subscription stays, and `changed` comes if something was missed. |
| Rust | Nothing. The crate subscribes again and sends `Changed` with `missed` for each zone. |
| D-Bus | Nothing, if you match signals on the name `org.freedesktop.portal.Desktop`, not on its unique name (`:1.42`). |

## Test your app

With the Rust crate, turn on the `fake` feature for your tests. It is Sync in
memory, with as many devices as you need. Write your code against a `Client`;
it runs the same on `Client::portal()` and on a fake device.

```toml
[dev-dependencies]
luma-sync = { path = "vendor/luma-sync-rs", features = ["fake"] }
```

```rust
use luma_sync::{fake::Fake, DeviceClass, Status};

let fake = Fake::new();
let laptop = fake.device("Laptop", DeviceClass::Computer);
let tv = fake.device("Living room TV", DeviceClass::Tv);
let (on_laptop, on_tv) = (MyApp::new(laptop.client()), MyApp::new(tv.client()));

on_laptop.save("level 3");
on_tv.save("level 4");
fake.sync_all();
assert_eq!(on_tv.choices().len(), 2); // both were kept

laptop.set_status(Status::Off);       // writes wait
```

Nothing moves between devices until the test calls `sync` or `sync_all`, and
leases run out only with `Fake::advance`. A device can also fail or time out
the next call, restart its portal, or lose its store. The fake has no quotas or
rate limits; use `fail_next` to try those errors. The crate's documentation
lists what else it leaves out.

In other languages, test against a stand-in for the portal on a private bus.
The crate's own tests have one for python-dbusmock:
[`luma_portal_sync.py`](../../../src/luma-sync-rs/tests/templates/luma_portal_sync.py).

## D-Bus reference

Interface `org.projectluma.portal.Sync`, version 1, on bus name
`org.freedesktop.portal.Desktop`, object `/org/freedesktop/portal/desktop`.
Every Flatpak can reach it; no `--talk-name` is needed. Dictionaries may gain
keys within version 1: ignore keys you don't know.

All times are milliseconds since the Unix epoch, UTC (`_ms`), from the clock
that orders versions.

### Methods

| Method | Answer |
| --- | --- |
| `GetStatus() → a{sv} status` | [Status](#status) |
| `Subscribe(as zones)` | Starts `Changed` and `AssetChanged` for those zones, and `StatusChanged` |
| `Save(s zone, a(says) records, a{sv} options) → aa{sv} results` | One [result](#result) per record. `records` are `(name, value, base)`. Option `on_conflict`: `keep-both` (default) or `fail` |
| `Delete(s zone, a(ss) records, a{sv} options) → aa{sv} results` | `records` are `(name, base)` |
| `FetchChanges(s zone, s token, a{sv} options) → aa{sv} records, s next_token, b more` | Changed [records](#record) since `token` (`""`: everything). Option `limit` (`x`, default 200, at most 500). `next_token` `""` with `more`: the zone was reset, start over |
| `Get(s zone, s name) → b found, a{sv} record` | The current version with its siblings, values included |
| `List(s zone, s after, u limit) → aa{sv} records, s next` | In name order; `next` is `""` on the last page |
| `PutAsset(s zone, s record, s name, h fd, s base, a{sv} options) → a{sv} result` | `fd`: a sealed memfd or a regular file outside FUSE; the service copies it. Option `on_demand` (`b`) |
| `RemoveAsset(s zone, s record, s name, s base) → a{sv} result` | |
| `OpenAsset(s zone, s record, s name, s version) → s state, a{sv} info` | `version` `""` is the current one; any live sibling works. [Asset states](#asset-states) |
| `RequestAsset(s zone, s record, s name) → s state, a{sv} info` | Ask for an on-demand asset's bytes |
| `PinAsset(s zone, s record, s name, b pinned) → s state, a{sv} info` | Keep an asset's bytes here |
| `EvictAsset(s zone, s record, s name) → s state, a{sv} info` | Let them go (at most 3 re-requests a day per asset) |
| `Lease(s zone, s record, u seconds, b take_over) → a{sv} lease` | 1 to 3600 seconds. Without `take_over`, another device's lease stays. Answers who holds it as far as this device knows: `mine` can come before another holder is known, and `Changed` with `leases` corrects it |
| `Release(s zone, s record) → a{sv} lease` | Answers who holds it now: the other device, if you give up a take-over that hadn't left |
| `GetLease(s zone, s record) → a{sv} lease` | Reads it without taking it |
| `ResolveSiblings(s zone, s record, s keep) → a{sv} result` | `keep` is the version the person chose. `conflict` when there is a version your app hasn't been given |
| `DeleteZone(s zone)` | On every device; restorable in Settings for 30 days |

`Save`, `Delete`, `PutAsset` and `FetchChanges` also take the option `account`
(`s`): [whose data](#when-the-account-changes) the call is for.

Property `version` (`u`): `1`.

### Signals

| Signal | Meaning |
| --- | --- |
| `Changed(s zone, a{sv} details)` | Fetch from your token. `details` may hold `siblings` (`as`, records that gained or lost siblings), `leases` (`as`, records whose lease changed) and `reset` (`b`, fetch from `""`: the zone was reset, or the service restarted, as with an update) |
| `AssetChanged(s zone, s record, s name, a{sv} progress)` | `state` (`s`, an asset state), `done` and `total` (`x`, bytes) |
| `StatusChanged(a{sv} status)` | The new [status](#status) |

Signals reach only your app's connection, after it called `Subscribe`.
`Changed` is never sent for a write your app waited for: the answer already
says what happened. If your app runs twice on one device, the other copy does
get it: read the record again before you write, or you write over an old
version and both are kept.

### Record

| Key | Type | Meaning |
| --- | --- | --- |
| `name` | `s` | |
| `version` | `s` | `""` for a deleted record |
| `value` | `ay` | |
| `time_ms` | `x` | When it was written |
| `flags` | `u` | [Record flags](#record-flags) |
| `assets` | `aa{sv}` | Each `name` (`s`), `size` (`t`), `flags` (`u`, [asset flags](#asset-flags)) |
| `siblings` | `aa{sv}` | Other live versions, as records |
| `writer` | `a{sv}` | [Device](#device) that wrote it |
| `resolved_by` | `a{sv}` | [Device](#device) that resolved siblings into it, if any |

### Device

| Key | Type | Meaning |
| --- | --- | --- |
| `handle` | `s` | Stable for your app only |
| `name` | `s` | The name the person gave it |
| `class` | `s` | `computer`, `handheld`, `tv`, or `""` |
| `mine` | `b` | This device |

### Result

| Key | Type | Meaning |
| --- | --- | --- |
| `name` | `s` | |
| `outcome` | `s` | [Outcome](#outcomes) |
| `record` | `a{sv}` | The record now; for `conflict` and `too-many-siblings`, the current one with its siblings |

### Outcomes

| Outcome | Meaning |
| --- | --- |
| `saved` | Written over your base, on this device. Also the answer while [offline](#offline-writes): the record then has the `QUEUED` flag |
| `kept-both` | Your base was stale; both versions are kept |
| `conflict` | Your base was stale and you asked `fail`, or a delete or resolve met a version you haven't been given; nothing changed |
| `too-many-siblings` | It would make a fifth version; nothing changed |
| `queued` | The status holds writes back (`off`, `no-account`, `offered`, …). Kept on the device; leaves when Sync can send it, as keep-both |
| `local` | Kept on this device only (`suspended`, `revoked`) |

### Lease

| Key | Type | Meaning |
| --- | --- | --- |
| `record` | `s` | |
| `holder` | `a{sv}` | [Device](#device); absent when there is no lease |
| `until_ms` | `x` | `0` when there is no lease |
| `mine` | `b` | This device holds it |
| `active` | `b` | An unexpired lease exists |

### Status

| Key | Type | Meaning |
| --- | --- | --- |
| `status` | `s` | [Status](#statuses) |
| `device` | `a{sv}` | This [device](#device), with your app's handle |
| `device_class` | `s` | `computer`, `handheld` or `tv` |
| `usage` | `a{sv}` | `record_bytes`, `asset_bytes`, `records`, `assets`, `zones`, `held`, `outbox_bytes` (`x`), `limited_by` (`s`, the limit holding writes back, or `""`) |
| `limits` | `a{sv}` | `record_bytes`, `asset_bytes`, `zones`, `records`, `transit_bytes`, `relay_bytes_month`, `writes_per_hour`, `upload_bytes_per_hour`, `outbox_bytes` (`x`) |
| `account` | `s` | Changes when [another account](#when-the-account-changes) signs in; `""` until somebody has signed in on this device |
| `labels` | `as` | Zone labels Luma approved for your app |
| `zones` | `a{sv}` | Each of your zones on this device and its status (`s`) |

`usage`, `limits`, `account`, `labels` and `zones` are absent for `unverified`.

### Asset states

`here` (`info` has `fd`, a read-only descriptor of a private copy, `size`
(`t`) and `flags` (`u`)), `not-here` (`where`, for people: "On Dell XPS 14 · offline", and
`holder`), `fetching`, `gone`.

### Record flags

| Flag | Value | Meaning |
| --- | --- | --- |
| `DELETED` | 1 | Deleted (in changes) |
| `QUEUED` | 2 | This device's write is waiting to leave |
| `HELD` | 4 | A queued write is held until you resolve siblings |
| `DELETE_DROPPED` | 8 | A queued delete lost to a version from another device |
| `SIBLING` | 16 | A sibling, not the current version |
| `MINE` | 32 | Written by this device |
| `LOCAL_ONLY` | 64 | Written, or not sent yet, when Luma stopped your app. Stays on this device, and leaves as keep-both if your app is approved again |

### Asset flags

| Flag | Value | Meaning |
| --- | --- | --- |
| `ON_DEMAND` | 1 | On-demand (without it: inline) |
| `HERE` | 2 | The bytes are on this device |
| `PINNED` | 4 | Pinned here |

### Errors

`org.projectluma.portal.Sync.Error.*`. For `Quota` and `RateLimited`, the
message starts with the limit's name: `record_bytes: …`.

| Error | Meaning |
| --- | --- |
| `Invalid` | A malformed label, name or version |
| `TooLarge` | Over a size cap |
| `BadDescriptor` | Not a sealed memfd or a regular file outside FUSE, or it changed while copied |
| `TimedOut` | The call or the copy ran past its deadline. [A write may still happen](#calls-that-time-out) |
| `NotFound` | No such record |
| `Refused` | Your app's status doesn't allow it (`unverified`) |
| `Quota` | Over a quota: `record_bytes`, `asset_bytes`, `zones`, `records`, `outbox_bytes`, `held_bytes` |
| `RateLimited` | Too many calls or writes; try later |
| `AccountChanged` | [Another account](#when-the-account-changes) is signed in than the one the call is for; nothing was stored |
| `Failed` | Something else went wrong |
| `NotSupported` | An option this Luma doesn't keep yet, such as `classes` |

When the portal itself is missing, calls fail with
`org.freedesktop.DBus.Error.ServiceUnknown`, `UnknownInterface` or
`UnknownMethod`. Treat those as `unavailable`.
