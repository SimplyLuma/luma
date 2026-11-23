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

- A computer with `fastboot` and `adb` (Android platform tools).
- A USB-C data cable.
- From the same Luma build: the generic phone image
  `luma-nightly-<build>-aarch64-disk.sparse` and the Retroid Pocket 6 kit
  (`luma-rp6-<version>-boot.img`, `luma-rp6-<version>-kit.sparse`,
  `dtbo-blank.img`, `collect-android-device.sh`, `FLASH.txt`, `SHA256SUMS`).

Check the downloads:

```sh
sha256sum -c SHA256SUMS
```

## 1. Back up from Android

Do this first, in Android, before anything else. It only reads the device. It
saves the boot pieces Luma writes (`boot`, `dtbo`) and the ones a return to
Android needs, the firmware Android loads, and the device's partition list,
into one folder. With it, every step below can be undone.

1. Copy `collect-android-device.sh` (in the kit) to the device's shared
   storage (`/sdcard`), by USB file transfer or `adb push`.
2. Run it as root: with Retroid's **Run script as root** setting (the one
   ROCKNIX's install uses), or `adb shell su -c 'sh /sdcard/collect-android-device.sh'`.
   It ends with `done: /sdcard/luma-device/<name>`.
3. Copy that folder to the computer **now**; installing Luma erases shared
   storage. Keep it private: it holds the device's serial number.

```sh
adb pull /sdcard/luma-device
```

## 2. Start the bootloader

1. Turn the Retroid Pocket 6 off.
2. Hold **Volume Down** and press **Power** until the fastboot screen appears.
3. Connect it to the computer and check that it answers and is unlocked:

```sh
fastboot devices
fastboot getvar unlocked
```

`unlocked: yes` means you can go on. If it says `no`, run
`fastboot flashing unlock` and confirm on the device; that erases the device.

## 3. Try the kernel first (nothing is written)

This starts the Luma kernel from memory only. Android and everything on the
device stay as they are:

```sh
fastboot boot luma-rp6-<version>-boot.img
```

The screen should light up with the kernel's boot messages or the Luma
loading screen. Luma itself cannot start yet (it is not installed), so the
start stops there. Hold **Power** for about ten seconds to turn the device off;
it starts Android again as before.

If the screen stays black, the bootloader probably applied Android's device
tree overlays (`dtbo`) to Luma's device tree. Blank them and try again; this
writes only the two `dtbo` slots, and Android starts again once they are
restored from your backup:

```sh
fastboot flash dtbo_a dtbo-blank.img
fastboot flash dtbo_b dtbo-blank.img
fastboot boot luma-rp6-<version>-boot.img
```

To go back to Android after this, put the saved overlays back:

```sh
fastboot flash dtbo_a luma-device/<name>/partitions/dtbo_a.img
fastboot flash dtbo_b luma-device/<name>/partitions/dtbo_b.img
fastboot reboot
```

If it is still black, stop here, restore `dtbo` as above and keep Android.

## 4. Flash Luma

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

## 5. First start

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
`boot`, `dtbo` and the rest of what Luma used, and Android's storage starts
empty. Your backup from step 1 also holds the original `boot` and `dtbo`
images of both slots (`fastboot flash boot_a luma-device/<name>/partitions/boot_a.img`,
and so on).
