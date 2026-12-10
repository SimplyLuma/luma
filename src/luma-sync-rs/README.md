# luma-sync

Connect Sync for apps in Rust: an app's own data, the same on every device of
the person's Luma account, end-to-end encrypted. A small blocking client of the
`org.projectluma.portal.Sync` portal (ADR-057) on `zbus`, with no GTK and no
async runtime in its API. It works in any Flatpak runtime.

The developer guide is `docs/developer/platform/connect-sync.md`; the API docs
are `cargo doc --open`.

```rust
use luma_sync::{OnConflict, Put, Store};

let saves = Store::open("saves")?;
let base = saves.get("slot1")?.map(|r| r.version).unwrap_or_default();
saves.put(&[Put { name: "slot1", value: b"level 3", base: &base }], OnConflict::KeepBoth)?;
```

Without the portal (another OS, an older Luma) `status()` answers
`Unavailable` and the other calls fail with `ErrorKind::Unavailable`. Keep the
app's own data as usual and let Sync mirror it.

## Tests

```sh
cargo test
```

runs the parsing and validation tests, which need no bus. The integration test
talks to a python-dbusmock stand-in of the portal
(`tests/templates/luma_portal_sync.py`) on a private session bus, on Linux:

```sh
pip install python-dbusmock   # or: dnf install python3-dbusmock
dbus-run-session --config-file=tests/session.conf -- cargo test -- --ignored
```
