# Install Luma on the Retroid Pocket 6

**Experimental.** This build has not been installed on a Retroid Pocket 6 yet.
It may not start. Install it only if you are ready to put Retroid's own
firmware back afterwards.

Luma replaces Android on the device's internal storage. It does not change
the bootloader: the Retroid Pocket 6 keeps its own Android bootloader, and
Luma boots from the device's `boot` partitions like Android does.

## What gets erased

- Everything in Android's user storage: apps, saves, photos, settings.
  Copy what you want to keep before you start.
- Android itself stays on the device but will not start again until you
  reinstall Retroid's firmware (see the last section).

Luma never writes the bootloader (`abl`, `xbl`), `vbmeta`, `vendor_boot`,
`init_boot`, `super`, `persist` or `devinfo`.

## What you need

- A computer with `fastboot` (Android platform tools).
- A USB-C data cable.
- From the same Luma build: the generic phone image
  `luma-nightly-<build>-aarch64-disk.sparse` and the Retroid Pocket 6 kit
  (`luma-rp6-<version>-boot.img`, `luma-rp6-<version>-kit.sparse`,
  `dtbo-blank.img`, `FLASH.txt`, `SHA256SUMS`).

Check the downloads:

```sh
sha256sum -c SHA256SUMS
```

## 1. Start the bootloader

1. Turn the Retroid Pocket 6 off.
2. Hold **Volume Down** and press **Power** until the fastboot screen appears.
3. Connect it to the computer and check that it answers and is unlocked:

```sh
fastboot devices
fastboot getvar unlocked
```

`unlocked: yes` means you can go on. If it says `no`, run
`fastboot flashing unlock` and confirm on the device; that erases the device.

## 2. Try the kernel first (nothing is written)

This starts the Luma kernel from memory only. Android and everything on the
device stay as they are:

```sh
fastboot boot luma-rp6-<version>-boot.img
```

The screen should light up with the kernel's boot messages or the Luma
loading screen. Luma itself cannot start yet (it is not installed), so the
start stops there. Hold **Power** for about ten seconds to turn the device off;
it starts Android again as before. If the screen stays black, stop here and
keep Android.

## 3. Flash Luma

Run these in order, from the folder with the files (they are also in
`FLASH.txt`). The first writes Luma, the second adds the Retroid Pocket 6
packages to it, then both `dtbo` slots get the blank overlay (Android's
overlays must not apply to Luma's device tree) and both `boot` slots get the
Luma kernel:

```sh
fastboot flash userdata luma-nightly-<build>-aarch64-disk.sparse
fastboot flash userdata luma-rp6-<version>-kit.sparse
fastboot flash dtbo_a dtbo-blank.img
fastboot flash dtbo_b dtbo-blank.img
fastboot flash boot_a luma-rp6-<version>-boot.img
fastboot flash boot_b luma-rp6-<version>-boot.img
fastboot --set-active=a
fastboot reboot
```

Never change `vbmeta`: the bootloader shows its "unlocked" warning and goes
on.

## 4. First start

The first start takes a few minutes. Luma grows its storage to the whole
partition, adds the Retroid Pocket 6 packages (kernel modules, firmware) and
restarts once by itself. Then Luma's first-boot setup appears.

## Known gaps

- The second stick and D-pad layout variant ("top D-pad") reads its sticks
  inverted.
- The firmware in this kit is the set ROCKNIX boots the device with, not
  files taken from this device's own Android.
- No updates yet: the Retroid Pocket 6 device repository is not published,
  and `rpm-ostree upgrade` reads it on every update. App updates from Depot
  work.

## Put Android back

Flash Retroid's factory firmware for the Retroid Pocket 6 with Retroid's own
instructions, or install LineageOS for the RP6 with its guide. Both rewrite
`boot`, `dtbo` and the rest of what Luma used.
