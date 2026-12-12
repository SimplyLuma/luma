# luma-sync

Connect Sync for apps in Rust: an app's own data, the same on every device of
the person's Luma account, end-to-end encrypted. A small blocking client of the
`org.projectluma.portal.Sync` portal (ADR-057) on `zbus`, with no GTK and no
async runtime in its API. It works in any Flatpak runtime.

The developer guide is `docs/developer/platform/connect-sync.md`; the API docs
are `cargo doc --open`.

```rust
use luma_sync::{Client, OnConflict, Put};

let saves = Client::portal().store("saves")?;
let base = saves.get("slot1")?.map(|r| r.version).unwrap_or_default();
saves.put(&[Put { name: "slot1", value: b"level 3", base: &base }], OnConflict::KeepBoth)?;
```

Without the portal (another OS, an older Luma) `status()` answers
`Unavailable` and the other calls fail with `ErrorKind::Unavailable`. Keep the
app's own data as usual and let Sync mirror it.

## Adding it

It isn't on crates.io yet. Copy this folder into your project, for example as
`vendor/luma-sync-rs`, and depend on it by path:

```toml
[dependencies]
luma-sync = { path = "vendor/luma-sync-rs" }
```

## Testing your app

The `fake` feature is Sync in memory, with several devices, for your tests:

```toml
[dev-dependencies]
luma-sync = { path = "vendor/luma-sync-rs", features = ["fake"] }
```

Write your app against a `Client`: it runs the same on `Client::portal()` and
on `Fake::new().device("Laptop", DeviceClass::Computer).client()`.

## This crate's tests

```sh
cargo test --all-features
```

needs no bus. The portal tests talk to a python-dbusmock stand-in of the portal
(`tests/templates/luma_portal_sync.py`) on a private session bus, on Linux:

```sh
pip install python-dbusmock   # or: dnf install python3-dbusmock
dbus-run-session --config-file=tests/session.conf -- cargo test -- --ignored
```
