<!-- SPDX-License-Identifier: Apache-2.0 -->
# Native eSIM broker

This component provides `org.projectluma.ESim1` below shared Luma Settings.
The same service source builds for desktop and handheld. Linux owns the modem
and eUICC; this component has no Android dependency.

The system bus activates the hardened root service on demand. Polkit authorizes
each operation. Public profile handles are opaque, sender scoped and bound to
an observed inventory generation. Activation codes arrive through an anonymous
file descriptor. Protected lpac selectors never enter process arguments.
Mutation completion requires inventory readback; an uncertain operation is
not retried automatically. Cancel is scoped to the initiating sender.

A download that is refused while the card stays unchanged returns the reason as
an error name (`CodeRefused`, `ConfirmationCodeRequired`, `ServerUnreachable`
and others, listed in `org.projectluma.ESim1.xml`). The text of a server is
never passed on. A failed download is postponed, not rejected, at the server,
so the code is not given up by us.

Public rows also provide an optional `identifier-suffix` display hint containing
the last four selector characters, so Settings can distinguish similarly named
plans without exposing the full ICCID. Suffixes can collide: clients must never
use this hint as a selector or treat it as a stable identity. All mutations still
require the current sender-bound generation and opaque profile handle.

`luma-lpac` is the profile agent: pinned lpac with Luma's protected-input
patches, private to this service, checking download servers against the GSMA
root. Hardware absence must report unavailability.

The way to the eUICC follows the modem that is running:

- `sit-proxy` listening on `/run/sit-proxy/0` (Exynos SIT modems): `sit-lpa`
  owns the channel and runs `luma-esim-sit-relay`, which serves the owned-FD
  wire to lpac. `LUMA_ESIM_SIT_LPA` says where `sit-lpa` is, when it is not
  `/usr/bin/sit-lpa`; `LUMA_ESIM_SIT_PORT` pins a logical stack;
  `LUMA_ESIM_SWITCH_UNIT` is started after a verified switch so the modem
  reloads the card.
- a modem service named in `/usr/lib/luma-esim-broker/transport`;
- otherwise ModemManager's `OpenLumaProfileTransport`.

This source integration is not release qualification. Linux package tests,
both architecture builds, cold activation, physical profile operations,
atomic reservation against IMS calls and the observed debug GIO shutdown failure remain open. See
`docs/research/prairie-core-app-readiness.md` in the repository.
