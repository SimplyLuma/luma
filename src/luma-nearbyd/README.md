# luma-nearbyd

The nearby service of ADR-059 and ADR-060: trust, reach, discovery and QUIC
sessions, shared by Nearby sharing (Hand) and Beam. Contract: `docs/beam/`
(`api.md`, `routes.md`, `protocol-outline.md`).

- `luma-nearbyd --service` serves `org.projectluma.Nearby1` (D-Bus activated
  user service `luma-nearbyd.service`; never in the greeter or first-boot setup).
- `luma-nearby <command>` is the command line (`luma-nearby help`).

State lives in `$XDG_STATE_HOME/luma-nearbyd` (`keys.json`, `trust.json`,
`settings.json`, mode 0600). Test switches: `LUMA_NEARBY_STATE_DIR`,
`LUMA_NEARBY_DISCOVERY` (`avahi`, `dir:<path>`, `none`), `LUMA_NEARBY_BLE` (`1`, `0`;
default on unless discovery is `dir:` or `none`), `LUMA_NEARBY_NAME`,
`LUMA_NEARBY_KIND`, `LUMA_NEARBY_PORT`.

BLE (`src/discovery/ble.rs`) talks to BlueZ on the system bus: one broadcast
`LEAdvertisement1` per token slot while reach is not *Nobody*, and an LE scan filtered
to the Luma UUID while discovering. It uses the first powered adapter, never powers one
on, and gives presence only: a device heard over BLE keeps its LAN addresses, and
`radios` lists every radio it is heard on.

`cargo test` runs the unit tests and `tests/loopback.rs`: two daemons on private
session buses find each other as the person's devices, pair as strangers with a
one-time code, and find each other again as saved devices.
