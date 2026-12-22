<!-- SPDX-License-Identifier: Apache-2.0 -->
# Realme 6 Pro (reatoll)

Experimental profile for the 2020 Realme 6 Pro, RMX2061 (Qualcomm SM7125,
Snapdragon 720G). No Luma image has been released for it yet: this guide
records the intended flow so early testers know what will be asked of them.
Nothing is qualified hardware yet; do not use a phone you cannot afford to
lose.

## Requirements

- A Realme 6 Pro (RMX2061) with an unlocked bootloader. Unlocking is done
  with Realme's official unlock procedure and wipes the phone; Luma does not
  provide or bypass it.
- A host with `fastboot` (the `android-tools` package) and a USB-C cable.
- The generic phone userdata image of an ARM build, plus this device's kit:
  a boot image, the device kit sparse image and a blank dtbo image.

## Back up first

The install rewrites `userdata` and, in place, `boot` and `dtbo`. Copy
anything you want to keep before starting.

## Installing

1. Boot the phone to the bootloader: power it off, then hold Volume Down
   while plugging it into the host. `fastboot devices` must list it.
2. Write everything in one pass, in this order:

```console
fastboot flash userdata luma-nightly-<build>-aarch64-disk.sparse
fastboot flash userdata luma-realme-reatoll-kit.sparse
fastboot flash boot luma-realme-reatoll-boot.img
fastboot flash dtbo dtbo-blank.bin
fastboot boot luma-realme-reatoll-boot.img
```

   `userdata` receives the OS image and then the device kit (the signed
   device repository the first boot layers), `boot` the boot image (kernel, device
   tree, initramfs), and `dtbo` is blanked: Luma ships a complete device
   tree in the boot image and stock overlays written for Android must not
   apply to it.

Never start Luma with `fastboot reboot`: always boot the image explicitly,
as above. A normal restart from the bootloader lets the phone's rollback
logic decide what to load, and the first start must come from the image you
just wrote.

## The device kit before adoption

The device kit repository is development-signed while the port is
experimental: the first boot refuses to layer it automatically, because
kit signatures are verified against the Luma OS Release key of the base
image. Until the port is adopted, apply it by hand, from the graphical
session or over the USB serial console of the debug boot image (the
release boot image carries no console, as the porting guide requires):

1. Boot the release image and apply the kit from the graphical session
   (touch works from the first boot), or boot the debug image variant
   with `fastboot boot` and log in on the serial console; then copy the
   kit repository and the development key onto the phone (for example
   with adb over the serial gadget, or by mounting the kit LumaBoot
   filesystem).
2. Apply the packages by hand, the way the porting guide prescribes
   while a port is not adopted: mount the kit LumaBoot filesystem and
   rpm-ostree install ./luma-device-kit/repo/Packages/*.rpm
   Never replace /etc/pki/ostree/luma-release.gpg with the development
   key: that keyring verifies OS updates from the ARM nightly, and the
   first start applies a kit automatically only once Luma adopts the
   port and signs its repository.
3. Reboot once. Updates then follow the device repository URL.

The kit carries the kernel modules, the Adreno 618 GMU and SQE firmware,
the Novatek touch firmware (no stock partition carries it) and the
postmarketOS msm-firmware-loader that reads the ADSP, CDSP, modem and
venus firmware from the stock vendor partition, plus the Qualcomm
remoteproc services (rmtfs, tqftpserv, hexagonrpcd).

## What is never written

The phone has no A/B slots: there is one `boot` and one `dtbo`, with the
stock `bootbak` and `dtbobak` kept untouched as the rollback pair. The
identity and calibration partitions are preserved: `modemst1` and
`modemst2` hold the modem settings including the IMEI, `fsg`, `fsc` and
`persist` hold carrier and sensor data, and the `oppo*` partitions hold
Oplus calibration and reserve data. No Luma step erases or formats any of
them; if a tool asks you to, stop. Luma writes an AVB hash footer on its own
boot image and never changes `vbmeta`.

## Modem identity and the OEM NV partitions

The `rmtfs-reatoll` package (upstream rmtfs 1.3 plus the reatoll patches,
see `patches/rmtfs/README.md` in the luma source repository) serves the
modem's remote filesystem requests. The standard modem partitions
(`modemst1`/`modemst2`, `fsc`, `fsg`, `study`, `tunning`) keep the
stock Android behavior: the modem reads and persists its settings there.

The Oplus identity partitions are treated differently because they carry
the NV/IMEI backups. `oppodycnvbk` and `oppostanvbk` are served from a RAM
shadow: the modem reads a copy made once at open time, its writes to them
are discarded, and no code path writes the block devices. When the modem
asks for `/oppo/oem_partion`, the daemon synthesizes the image the stock
firmware expects (container units read at runtime from the two partitions,
plus a trailer whose `dev4` id comes from the SoC serial number, exactly
like the Android `rmt_storage`); this is what lets the modem restore the
factory-signed IMEI record from its own backup on every boot. The
synthesized image is delivered to the modem through the normal shared-memory
path and is never written to disk.

## Mobile data (any carrier)

No NetworkManager connection is shipped: docs/devices.md requires mobile
data profiles to be created from the SIM at run time, and no carrier
setting may be committed. luma-mobile-profile.service (sysinit, before
NetworkManager) runs /usr/sbin/luma-mobile-profile on first boot and writes
/etc/NetworkManager/system-connections/luma-mobile.nmconnection only when
no profile exists yet:

- no apn= key: NetworkManager asks ModemManager for the bearer settings
  and ModemManager resolves the APN from its operator database using the
  inserted SIM (auto-APN);
- no sim-id=: the profile is not pinned to one SIM ICCID, so any SIM can
  activate it;
- home-only=false: roaming SIMs may connect, not just the SIM's home
  network;
- autoconnect=true with autoconnect-priority=-100: data comes up on its
  own after registration, but Wi-Fi stays preferred whenever both are up.

Inserting a SIM is all that is needed: after registration, NetworkManager
activates the profile and configures the rmnet_ipa0 bearer itself (the
profile exists because this modem leaves the bearer interface
unconfigured after connect; NM applies the carrier IP/gateway/routes).
The generator never overwrites an existing profile, so user edits always
win. If a carrier requires a non-standard APN that ModemManager's database
does not know, set it per-device at runtime:

    nmcli connection modify luma-mobile gsm.apn <apn>

The edit stays local in /etc and survives package upgrades. When testing
data, bind the ping to the interface that holds the bearer IP
(qmapmux0.0@rmnet_ipa0 on this modem), not to rmnet_ipa0 itself.

## Source-built kit packages

The fingerprint packages have offline source-build recipes. The kernel-module
recipe publishes source provenance and verifies and packages a supplied
deployed 1.20 modules_install tree; it does not rebuild that payload. No
source tarball, RPM, ELF file, kernel module or DTB is committed. Run the
recipes on a native Fedora 44 AArch64 builder:

    scripts/packages/build-libfprint-reatoll.sh /tmp/libfprint-reatoll-build
    scripts/packages/build-fprintd-reatoll.sh /tmp/fprintd-reatoll-build
    OUTPUT_DIR=/tmp/reatoll-kmod-rpm \
      scripts/packages/build-kernel-modules-luma-reatoll.sh \
      --kernel /path/to/clean-linux-925382a3f081 \
      --tree /tmp/reatoll-modules

For offline fingerprint builds, set LIBFPRINT_SOURCE_ARCHIVE or
FPRINTD_SOURCE_ARCHIVE to a local copy of the official archive. The
libfprint recipe pins official v1.94.9 plus the realme-6-pro-nura R4
goodixqsee text patch and checks all 11 changed files after patching. The
fprintd recipe uses official v1.94.4. Its package name remains
fprintd-reatoll; the archived phone 1.2 RPM had base name fprintd in its
header despite an identical payload to reatoll1 and old embedded metadata,
so no byte identity with that differently-built RPM is claimed.

The kernel-module packager pins the SimplyLuma/linux PR #12 head
925382a3f081ebb04c33f85c766df577346c8b6f, currently published as
arielrossolato/linux:sm7125 against base luma-7.2, and the SHA-256 hashes of
luma/config/luma.fragment, sm7125.fragment and release.fragment. It requires
a clean worktree, rejects an in-tree .config and both removed full per-device
configs, and resolves a fresh config in its output directory. This proves
fragment resolution only, not equality with the config captured from the
deployed kernel.

The supplied tree must contain the deployed 1.20 payload and exactly 806
modules. Every module hash is verified before and after rpmbuild, including
fastrpc, goodix_fp_tee, tfa9874, q6asm and q6voice-common. The full text
manifest is packaging/rpm/kernel-modules-luma-reatoll-1.20.modules.sha256.
This is deployed-payload verification, not a fresh kernel or module compile;
cross-host binary reproducibility is not claimed. A fresh build using the
commands and fixed /ksrc path in SimplyLuma/linux PR #12 at
luma/reatoll/7.2.15-luma1/BUILD.md, followed by a hardware gate, is required
before claiming that the published source reproduces deployed 1.20.

An explicit upstream exception is still requested for the recovered
boot-860 DTB lineage. The recovered decompiled DTS, one-node patch and helper
are not published, and the in-tree DTS is not a qualified substitute unless
upstream accepts that lineage and hardware validates it.

All three package scripts write PHONE_ACCESSED=false and
PACKAGE_INSTALLED=false. The kernel-module script also writes
DEPLOYED_CONFIG_REPRODUCED=false, FULL_KERNEL_RECOMPILE=false and
HARDWARE_GATE_PASSED=false.

## Firmware

Luma ships no firmware in the OS image. The device kit carries the Adreno
618 GMU and SQE microcode; Wi-Fi and Bluetooth come from the base image
linux-firmware; everything else (modem, ADSP, CDSP, GPU, video, display,
touch and the fingerprint and keymaster trust applications) stays on the
phone in the firmware store and is only listed in `firmware.manifest`.
Every file's SHA-256 is pinned in `firmware.manifest`; until a release
exists there is nothing to install.

## Updates

Experimental devices get OS and app updates but no hardware updates. When
the port is qualified and a first release is tagged, this guide links the
real image names and the `devices/README.md` table lists them.
