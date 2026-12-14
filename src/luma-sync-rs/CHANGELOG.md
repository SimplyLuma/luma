# Changelog

## 0.2.0 (unreleased)

- Calls have a timeout (15 s; `Client::with_timeout`). Without an answer by then they fail with
  `ErrorKind::TimedOut`; a write may still have happened.
- `Client` opens stores and subscribes to several zones. It replaces the free function `subscribe`.
- `Signals` follow a restarted portal and say so (`Event::Changed { missed: true, .. }`). `recv_timeout` and
  `stopper` are new. Events waiting to be read are folded together.
- `fetch_changes` takes a `limit` (0: the service's default).
- The cargo feature `fake`: Sync in memory, with several devices, for an app's tests.
- `resolve_siblings` and `delete` answer `Conflict` when a version came that this client hasn't been given; nothing
  is lost.
- `StatusInfo::account`: changes when another Luma account signs in on the device, joined to Sync or not. The fake's
  `FakeDevice::sign_in` does that, with the service's rules. An `Event::StatusChanged` read after a later answer of
  `Store::status` carries that one.
- `Changes::reset`: the token was from before the zone was reset, so start over.
- New: `request_asset`, `pin_asset`, `evict_asset`.
- New, with version 2 of the portal: `Client::other_state`, `Client::merged` and `Client::set_device_files`, for an app that
  merges another device's state of its folder itself. The fake's side: `FakeDevice::set_other_state` and `device_files`.
- New, with version 2 of the portal: `Client::left_out`, the large files that are only on another device. The fake's side:
  `FakeDevice::set_left_out`.
- A process that found no session bus tries again on the next call.
- The crate ships the Apache-2.0 text.
