# luma-phone-helper

The part of Luma's phone installer that runs on the phone. The computer side is `src/luma-phone-install`.

Two static programs:

- **`luma-phone-helper`** is the only program in a boot image that is started with `fastboot boot`. It shows up as a fastboot device again, checks the phone, writes Luma's image to `userdata` in checked pieces, reads it back, and copies the firmware Luma needs from the phone's own Android. No file of the phone's maker is shipped or downloaded.
- **`luma-phone-first-start`** runs in the installed Luma until its boot image is in the boot slots, and answers the computer at the other end of the cable.

## What can be written

`src/guard.rs` is the only file that opens a partition for writing.

1. The first thing the helper does is lock every disk and partition in the kernel, `userdata` included.
2. It compares the partition table with `phones/<phone>/phone.json`: names, sizes, order, and partitions that must not exist. A phone that differs stays locked.
3. Every check has to pass (session, battery, Wi-Fi chip, Android version, every firmware file by its digest, space) before the lock comes off, and it comes off `userdata` only.

Android is read through read-only descriptors by an ext4 reader inside the program. No Android partition is mounted, so nothing can be replayed or repaired by accident.

The installed Luma's slot step has its own short list: `boot_a`, `boot_b`, and two bytes per slot in `devinfo`. The rest of `devinfo` is compared before and after.

## Interruptions

A piece counts once it is on the storage and a record of it is too. Records are at the end of `userdata`; each has a checksum, and a torn one ends the list. After a pulled cable or a restart the computer asks `getvar luma-state` and goes on. `luma-finish` reads the whole image back, and the record that says "done" is the last thing written. A finished image stays as it is when it's begun once more: only the last step, the boot slots, is done again. `luma-begin … new` erases it.

The slot step decides from what is on the phone, not from memory: write the slot that isn't active, give it one try, let the system that starts be the proof, then write the other one. The slot in use is never half-written, unless the phone has only one usable slot; then `boot-slots.json` says `"fallback": false` and `boot.img` beside it is the way back.

## Android versions

`phones/<phone>/android/*.json` has one file per known version: the vendor build's fingerprint, its bootloader and modem software, and the files with size and SHA-256. Another version is another file and no new code, and an entry with the same bootloader and radio in the installer's recipe. An unknown version is refused before anything is erased.

A later stable version without a file is taken when both of these hold (`src/avb.rs`, `src/rule.rs`, `phones/<phone>/rule.json`):

1. **It is the maker's, unchanged.** `vbmeta` has to be signed with the maker's key for this phone, `vbmeta_vendor` with the key named in it, and every block of `vendor` is compared with the signed hash tree while it is read.
2. **It differs little from a listed one.** The same line of monthly releases, a date before the next large release, the same files, and only those on a short list may differ: the audio processor's firmware with the same memory map and the same service names, Wi-Fi and Bluetooth firmware of the same branch for the same chip, numbers in the sensor tables. The modem's sections, load addresses and hardware table are the same.

That is a guess made with care, not a test: it can't promise that sound, calls or mobile data work with a firmware nobody has tried. `"bad"` in the recipe stops a version that turned out not to. Betas and large releases always need a file.

The key for the Pixel 9 has the SHA-256 `acb5a4dd184e2c44cfa6a53d2d5c5e8674c9498a59f8ae8019942ac1fceb1e6c`. It was read from Google's factory images of August and December 2026 (`avbtool info_image`), stands in the bootloader of both (`abl`, which checks `vbmeta` with it), and is the one GrapheneOS's Auditor lists as "Pixel 9, stock system". Every Pixel model has another one.

    phones/new-android-version.py KNOWN.json STOCK > phones/tokay/android/NEW.json
    phones/new-android-rule.py phones/tokay/android/NEW.json STOCK 270305 KEY > phones/tokay/rule.json

An Android that came as an update keeps the marks of that update in `super` for good. They say nothing about whether the update is finished; the digests do.

## Tests

`cargo test` cuts the power at every write and flush, loses or tears what was not flushed, and goes on from what is left. The slot step is played against a model of the phone's first bootloader stage.

`tests/vm` runs the programs in a virtual machine with emulated UFS storage, tokay's partition tables, an emulated USB cable and the ordinary `fastboot` program:

    tests/vm/mkphone.py STOCK WORK/phone
    tests/vm/mkimage.py small WORK/small
    tests/vm/run.py WORK answers whole cable power slots slotpower
    tests/vm/run.py WORK unlisted        with a phone/ made of the newest listed version

`tests/joined` puts the real installer on the other end: its program and its page in Chromium in one virtual machine, the phone in another, a USB 2 cable between them. Only the phone's bootloader is pretended (`luma-pretend-usb`).

    tests/joined/run.py WORK list
    tests/joined/run.py WORK contract plain-native plain-page look 'cable-.*'
    ARM=1 RELEASE=real tests/joined/run.py WORK plain-native

`look` runs `luma-phone-check`, the program for the first real phone, and compares every bit of the storage, `userdata` included. `contract` asks this helper the same list of questions that the installer's pretend phone has to answer (`src/luma-phone-install/pretend/src/contract.rs`). A change to one of them starts there.

STOCK is a folder with files of a factory image you already have. They stay on your machine: never commit them or put them into a log.
