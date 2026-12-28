<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# reatoll device fixes

Systemd services, packages, and initramfs sources that fix device-specific
issues on the Realme 6 Pro (SM7125, reatoll) running Luma OS.

## Package-owned state

| Fix | Authoritative source and deployed owner |
|-----|------------------------------------------|
| Boot logger | Exactly one `luma-boot-logger.service` in `luma-reatoll-platform`, enabled through its packaged `multi-user.target.wants` symlink; `UMask=0077` and seven-day rotation |
| Fingerprint | `luma-reatoll-platform` owns the no-idle-exit, Goodix device/state-path, and QSEE tuning drop-ins; the cleaned `libfprint` RPM owns the driver source; no heal service or timer is shipped |
| rmtfs | `rmtfs-reatoll` owns the binary and the `rmtfs.service.d/10-oppostanvbk.conf` drop-in with `ExecStart=/usr/sbin/rmtfs-reatoll -r -P -s -v` |
| Mobile profile | `luma-reatoll-platform` owns `luma-mobile-profile` and its sysinit unit; the profile is generated from the SIM at runtime, not committed |
| Bluetooth | `luma-reatoll-platform` owns `luma-bt-addr.sh` and its enabled unit; the address is runtime-generated, locally administered, per-device, and root-only seeded |
| Display cutout | `luma-reatoll-platform` installs the canonical `display-geometry.json`; `luma-android-runtime` reads the safe inset support |
| Device layer | `luma-update` owns `luma-device-layer`, its unit, and the preset that enables it; the generic phone image must contain that package rather than a manually placed copy |
| Binder / Waydroid | `luma-android-runtime` owns Binder compat, the policy generator, Waydroid integration, and FP6-only hardware gates; the reatoll generator test proves FP6 helpers stay off |
| Kernel modules | `kernel-modules-luma-reatoll` owns the pinned module payload; external `/var/lib/luma-modules` bind-mount appliers are not part of the repo boot path |
| Initramfs | `scripts/mobile/build-reatoll-boot-image.sh` and the pinned native init script own the OSTree resolver/prepare-root overlay; v24 `/etc` writers and GDM masks are not reproduced |

Fedora 44 expands `%{_sbindir}` to `/usr/bin`, so the rmtfs RPM payload is
installed there by the spec macro. The drop-in intentionally retains the
validated `/usr/sbin/rmtfs-reatoll` path; this requires the target's usr-merge
`/usr/sbin -> bin` compatibility symlink. The Fedora 44 builder has that
symlink, and the build checks the actual macro-selected binary. A staging
deployment must verify the same alias and `systemctl cat rmtfs.service` before
claiming runtime path validation; the command was not changed blindly.

The boot logger's `ExecStart` retains the proven single-quote + `%%s` form:
systemd turns `%%` into `%` and passes `$(date +%s)` to the inner shell. The
legacy double-quote/backslash-dollar form is rejected by regression tests and
spec checks.

The old `51-goodixfp-devallow.conf` is intentionally retired: the packaged
`50-reatoll-goodixfp.conf` already owns the required device nodes and state
paths. `10-luma-no-idle-exit.conf` comes from the canonical desktop config.
The QSEE environment pins are defense-in-depth and migration protection for
older deployed drivers; the cleaned driver source removes the high-level
healing functions, gates, call sites, repeated-claim reset branch, and
write-only TA-dead latch rather than merely compiling them out. `GQ_FAST_WARM=0`
keeps claim-start 1014+1015 enumeration from being skipped; legacy
`GQ_GF_REOPEN=2` retains only first-claim reset on older drivers, while the
cleaned source no longer has a repeated-claim reset mode.

## Backed-up stale-file migration

`luma-reatoll-platform` and `rmtfs-reatoll` each ship an allow-listed Python
migration and invoke it from `%post` at deployment. The scripts:

1. select only exact known legacy files and symlinks;
2. refuse directories, special files, and backup-path symlink escapes;
3. back up and verify every selected item in the scriptlet before removing
   anything (persistence across reboot is separately gated below);
4. store backups mode `0700` under
   `/var/lib/luma-reatoll-migration/<platform-or-rmtfs>/<timestamp>-<pid>/`;
5. leave unrelated administrator files untouched and return nonzero if backup
   or migration fails. Under rpm-ostree, a `%post` failure aborts the
   deployment; plain dnf can instead report a scriptlet error while leaving
   the package installed, so callers must check the transaction result rather
   than assuming identical behavior.

The platform list covers the known old boot logger, heal units, cal-stage
no-op, Wi-Fi-MAC unit, and fprintd drop-ins in both the observed legacy
location and the standard systemd location. The rmtfs script covers only its
two known override paths. Temporary-root tests cover dry-run, regular files,
symlinks, idempotence, unrelated-file preservation, and failure atomicity.
**No migration has been run on the phone.** Actual deployment and reboot
remain a later explicitly authorized phase. In particular, rpm-ostree's
`/etc` three-way-merge behavior is **unverified**: a deployment can
re-materialize a deleted legacy file from the base deployment even after a
successful `%post`. Separately, scriptlet-time `/var` is not guaranteed to be
the same persistent boot-time `/var` on an rpm-ostree client, so backup
survival and usability across reboot are also **unverified**. A staging
deployment must inspect both that legacy files stay absent and that the
recorded backups exist and are readable after reboot. `STAGING-DEPLOYMENT.md`
now supplies pre-captured backup manifests and fail-closed absence/hash checks;
synthetic persistent-`/var`, ephemeral-scriptlet-`/var`, and re-materialized-
`/etc` models pass their expected accept/reject controls. These models do not
prove rpm-ostree behavior. If either phone property fails, the migration must
move to a packaged first-boot oneshot (with a persistent backup location)
rather than claiming that `%post` deletion or backup durability is persistent.

## WiFi MAC — packaged stable-ssid default

`luma-wifi-mac.service` and every shared hardcoded address remain removed.
The pinned Fedora SRPM `NetworkManager-1.56.1-2.fc44.src.rpm` already ships
`22-wifi-mac-addr.conf` with:

```ini
match-device=type:wifi
wifi.cloned-mac-address=stable-ssid
```

The Luma spec patch preserves that source, install rule, and `%files` ownership.
See `patches/NetworkManager/README.md` for the exact SRPM and config hashes and
the patched-spec evidence. `scripts/packages/build-networkmanager.sh` now
checks both settings in the built RPM payload. No duplicate reatoll config or
new unit is needed, and no NetworkManager rebuild was run in this phase because
its canonical Podman builder is unavailable.

This establishes package intent, not hardware behavior. Later authorized phone
tests must verify two reboots and two networks: the cloned address must be
stable per SSID, differ across networks, remain locally administered, and never
be a fixed shared address in source or on the interface.

## QRTR / H4 remains unresolved

**NEEDS MAINTAINER DECISION.** An earlier “known harmless” / “dead SMD”
conclusion is not supported by kernel-side proof in the current tree. Existing
bring-up notes themselves describe a glink transmit crash, while services
load `qrtr_smd` directly. The kernel owner must reproduce the flood/crash,
identify the transport and client lifetimes, and either land a fix or document
evidence before the issue is called harmless. Log rate-limiting is not a
substitute for that diagnosis.

## External deployment boundaries

No external kit, initramfs, phone, PR, or Git ref was changed by these edits.
The native repo initramfs deliberately does not reproduce v24's SSH-key
injection, external module bind-mounts, GDM masks, boot-logger writer, or
cal-stage placeholder. Debug SSH provisioning must use a separate explicit
local input; no key material belongs in the repo. The old external appliers
must be retired by their owner rather than copied into the release path.

A full signed-repository kit build, actual `rpm-ostree override replace` and
install transactions, and base-image proof that `luma-update` and
`luma-android-runtime` are present remain external gates. Development-key
acceptance is now implemented in source behind the separate root-owned
experimental opt-in in `DEV-KEY-OPT-IN.md`, with mocked and real synthetic-key
tests; it is not deployed or phone-validated, and release verification remains
first and mandatory. `luma-mod-data` now derives the stateroot `/var` from
`rpm-ostree status --json` instead of resolving `/boot` through
`ostree admin --print-current-dir`; synthetic VFAT layouts prove a verified
checkout succeeds and tampering never flips `current`. Phone proof and the
separate `boot.automount` mask deployment remain pending.
Fingerprint physical-finger tests, Bluetooth pairing, Wi-Fi stability,
SIM-present modem identity/persistence, QRTR diagnosis, and Waydroid
end-to-end validation are later hardware gates, not static-test claims. Camera
capture and orientation were live-verified 6/6 on 2026-12-26 (viewfinders
portrait `720x1280`; saved stills upright); see the camera status update in
`BUILD.md` and `MAINTAINER-ACTIONS.md`.
