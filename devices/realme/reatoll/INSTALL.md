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
  a boot image and a blank dtbo image.

## Back up first

The install rewrites `userdata` and, in place, `boot` and `dtbo`. Copy
anything you want to keep before starting.

## Installing

1. Boot the phone to the bootloader: power it off, then hold Volume Down
   while plugging it into the host. `fastboot devices` must list it.
2. Write everything in one pass, in this order:

```console
fastboot flash userdata luma-nightly-<build>-aarch64-disk.sparse
fastboot flash boot luma-realme-reatoll-boot.img
fastboot flash dtbo dtbo-blank.bin
fastboot boot luma-realme-reatoll-boot.img
```

   `userdata` receives the OS image, `boot` the boot image (kernel, device
   tree, initramfs), and `dtbo` is blanked: Luma ships a complete device
   tree in the boot image and stock overlays written for Android must not
   apply to it.

Never start Luma with `fastboot reboot`: always boot the image explicitly,
as above. A normal restart from the bootloader lets the phone's rollback
logic decide what to load, and the first start must come from the image you
just wrote.

## What is never written

The phone has no A/B slots: there is one `boot` and one `dtbo`, with the
stock `bootbak` and `dtbobak` kept untouched as the rollback pair. The
identity and calibration partitions are preserved: `modemst1` and
`modemst2` hold the modem settings including the IMEI, `fsg`, `fsc` and
`persist` hold carrier and sensor data, and the `oppo*` partitions hold
Oplus calibration and reserve data. No Luma step erases or formats any of
them; if a tool asks you to, stop. Luma writes an AVB hash footer on its own
boot image and never changes `vbmeta`.

## Firmware

Luma does not ship firmware. The device's blobs (Wi-Fi, Bluetooth, modem,
GPU, video, display, touch and the fingerprint and keymaster trust
applications) stay on the phone in the firmware store and are only listed
in `firmware.manifest`. Every file's SHA-256 is pinned in
`firmware.manifest`; until a release exists there is nothing to
install.

## Updates

Experimental devices get OS and app updates but no hardware updates. When
the port is qualified and a first release is tagged, this guide links the
real image names and the `devices/README.md` table lists them.
