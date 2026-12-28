<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# luma-reatoll-platform

Realme 6 Pro (reatoll) platform services, packaged as the noarch
luma-reatoll-platform RPM (packaging/rpm/luma-reatoll-platform.spec) for the
device repository.

- msm-firmware-loader, from postmarketOS (MIT): mounts the stock firmware
  partitions, including the dynamic vendor partition inside super (mapped
  by make-dynpart-mappings), and points the kernel firmware loader at the
  blobs, so the ADSP, CDSP, modem, venus, zap shader and touch firmware are
  read from the phone instead of shipped.
- The FastRPC udev rule and the systemd drop-ins that order the hexagonrpcd
  servers after the firmware loader.
- The enablement of rmtfs, tqftpserv, pd-mapper and the hexagonrpcd
  servers (the units come from their packages).

The Qualcomm userspace daemons pd-mapper and hexagonrpcd are built from
linux-msm sources (packaging/rpm/pd-mapper.spec, hexagonrpcd.spec);
tqftpserv is the shared luma-qcom-userspace package.

## Haptics

The quiet-profile tuning ships as
`root/usr/share/feedbackd/themes/realme,reatoll.json`. feedbackd's native
device-theme lookup selects it from the kernel's `realme,reatoll` compatible
and merges it over `default`; the file therefore uses `"name": "$device"`.
No custom GSettings theme default or feedbackd patch is needed.

The button-pressed pulse is 100 ms at magnitude 1.0, count 1. Real Shell
key tests on 2026-12-18 found 20 ms at 0.8 imperceptible and confirmed
100 ms at 1.0; every other feedback entry keeps its existing tuning.

## Power and suspend (2026-12-16, user decision: suspend ENABLED)

- Suspend is s2idle (`/sys/power/mem_sleep` = `[s2idle]`) and works; the
  luma-base dev guard `nosuspend.service` (sleep block) stays DISABLED on
  this device - kit preset `99-luma-reatoll.preset` pins
  `disable nosuspend.service` so no preset-all can re-enable it.
- Wake path is the POWER BUTTON (pwrkey wakeup enabled, PDC present).
- The `88c000.serial` UART wakeup is disabled at every boot by
  `luma-uart-wakeup-off.service` (sysinit): wake IRQ 144 (msmgpio 41) fired
  ~0.5-1.2 s after each suspend entry and woke the phone instantly.
- WoWLAN magic-packet is armed (`iw phy phy0 wowlan enable magic-packet`)
  but ath10k_snoc does NOT wake on it - remote wake over WiFi is not
  available; use the power button.
- Evidence: 5/20 suspend soak cycles clean 2026-12-16 (wake OK, no new oops,
  remoteprocs unchanged, wlan0 reconnects after resume; log on the dev
  host <internal-host> `~/suspend-soak-*.log`, script `~/suspend-soak.sh`).
  Still open: cycles 6-20, touch-to-wake, incoming-call wake (needs real
  calls, M6).

## Building (source-only tree)

`reatoll-platform.tar` is NOT committed: docs/devices.md keeps `src/` and
`packaging/` source-only and tools/check-devices.py refuses archives there.
`scripts/mobile/build-reatoll-platform.sh` assembles the tar from this `root/` tree
(sorted, owner 0) into the rpmbuild SOURCES directory and builds
`packaging/rpm/luma-reatoll-platform.spec` on a native Fedora 44 AArch64 builder:

    scripts/mobile/build-reatoll-platform.sh [output-dir]

The spec's Source0 is that generated tar; %prep unpacks it and %build
compiles gnssmon, qraw, nmea-sock and q6voiced (vendored tinyalsa) from
the committed sources. The mobile data profile is not part of the tree
either: luma-mobile-profile.service creates it at run time (see
devices/realme/reatoll/INSTALL.md).
