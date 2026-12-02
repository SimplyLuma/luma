# Luma Mobile on the Pixel 8 Pro (experimental)

Support for the Google Pixel 8 Pro (`husky`) is experimental. There is no
published release yet: this guide is for developers testing builds from
source.
Installing Luma **erases everything on the phone**.

## What works

The screen (120 Hz), touch (double-tap to wake), buttons, graphics
acceleration, CPU frequency scaling with thermal limits, battery reporting,
vibration, speakers and microphones work. Motion, pressure, ambient light
and proximity sensors work. Wi-Fi scans and joins networks. Luma boots to
the desktop with SELinux enforcing and can run Android apps.

USB charging works, including fixed USB Power Delivery at 9 V. USB-C
host mode (OTG) works with a tested keyboard. The phone advertises 5 V /
900 mA as a USB power source.

Wi-Fi, Bluetooth, audio, sensors and vibration need firmware that Google
does not allow others to redistribute. It is on the phone's vendor
partition; Luma does not ship it (see `device.toml`).

Graphics acceleration needs Mesa 26.3 or newer (the Mali-G715 is not in
older releases). Until Luma's Mesa is that new, build a private copy with
`scripts/mobile/husky/mesa/build-mesa.sh`; its README explains how it is
installed and switched off.

## Known issues

- Suspend uses s2idle only. Sensors resume after sleep, but standby drain
  is high (about 86 mA in an overnight test). Deep suspend is unavailable.
- Bluetooth headphones can pair and play audio. Playback may stutter
  while Bluetooth discovery is active. Close Settings after pairing.
  A Settings fix is in progress.
- Bluetooth Low Energy devices are not found yet. Classic Bluetooth
  devices, such as most headphones, pair and work.
- The screen may stay dim after the first login. A fix is in progress.
- Compass heading is not available yet. It needs kernel and userspace
  changes and calibration on each phone.
- Calls, SMS and mobile data are unsupported. Cameras, fingerprint
  unlock, GPS/GNSS and programmable USB-PD charging (PPS) are unsupported.

## Before you start

- A Google Pixel 8 Pro (`husky`, not the Pixel 8 or 8a) that can be unlocked.
- A USB-C **data** cable and a computer with `fastboot` (Android platform
  tools, version 35 or newer).
- The generic Luma phone system image, built from the ARM nightly with
  `scripts/mobile/build-phone-userdata.sh`.
- A husky boot image. It carries Google's firmware, which Luma may not
  redistribute, so you build it yourself (see below).
- A backup of everything on the phone.

## Build the boot image

1. Download Google's factory image named in `device.toml`
   (`husky-cp4a.261105.040.a1-factory-03e02c8b.zip`) from
   [Google's factory images page](https://developers.google.com/android/images#husky).
   The page asks you to accept Google's terms.
2. Extract the firmware. The script checks the download against the checksum
   in `device.toml` and needs `unzip`, `simg2img`, `lpunpack` and `debugfs`:

   ```
   scripts/mobile/husky/firmware.py extract \
       --factory husky-cp4a.261105.040.a1-factory-03e02c8b.zip \
       --sha256 03e02c8b011c39546f058af2f9195a7ed0494b74e9dd253c37c576adc8b1a277 \
       --out husky-firmware
   ```

3. Build the boot image from the kernel branch named in `socs/google/zuma/soc.toml`
   with `scripts/mobile/husky/build-boot.sh` (its header lists the inputs). It
   refuses firmware that differs from `firmware.manifest`.

Keep the boot image to yourself: it contains Google's firmware.

## Install

### Step 1. Unlock the bootloader

In Android, turn on Developer options, then **OEM unlocking**. Turn the phone
off, hold **Volume Down** and press **Power** until the Fastboot screen
appears, connect it and run:

```
fastboot flashing unlock
```

Confirm on the phone. Unlocking erases the phone.

### Step 2. Check that it's the right phone

```
fastboot devices
fastboot getvar product
```

Exactly one phone must be listed, and `product` must say `husky`.

### Step 3. Install the system and start Luma

```
fastboot flash userdata luma-phone-userdata.sparse
fastboot boot luma-husky-boot.img
```

The boot image runs from memory and is never written to the phone, so a
restart returns to Google's bootloader and Android's boot partition. Run
`fastboot boot` again to start Luma.

Sign in as **luma** with the password **1234**, then change the password in
Settings right away.

Luma writes only `userdata`. The modem, radio calibration and identity
partitions (`efs`, `efs_backup`, `persist`, `modem_userdata`, `devinfo`), the
bootloader, `boot`, `vbmeta`, `dtbo`, `vendor_boot`, `init_boot` and `super`
are never written, so Google's factory image restores the phone fully.

### Compass

The compass rule ships in the kernel companion RPM
(`scripts/packages/build-kernel-modules-luma-husky.sh --build BUILD_DIR`,
layered with `rpm-ostree install`). It needs a kernel with the IIO
magnetometer labels and an iio-sensor-proxy with the vector compass backend,
and each handset needs its own magnetometer calibration.

## If something goes wrong

- Hold **Power** and **Volume Down** to return to the Fastboot screen.
- If the phone starts Android recovery and offers to wipe data, choose no
  and return to the Fastboot screen.
- If Luma stops responding, the phone's watchdog restarts it after a short
  while, usually into Android recovery. With the phone still on USB,
  `adb reboot bootloader` returns it to the Fastboot screen without
  touching the buttons; then run `fastboot boot` again.
- To go back to Android, flash
  [Google's factory image for the Pixel 8 Pro](https://developers.google.com/android/images#husky)
  with its `flash-all` script.
- Never flash partition tables, relock the bootloader while Luma is installed,
  erase partitions other than `userdata`, or change `vbmeta`.
