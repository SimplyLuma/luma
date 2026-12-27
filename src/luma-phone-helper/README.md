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

A piece counts once it is on the storage and a record of it is too. Records are at the end of `userdata`; each has a checksum, and a torn one ends the list. After a pulled cable or a restart the computer asks `getvar luma-state` and goes on. `luma-finish` reads the whole image back, and the record that says "done" is the last thing written.

The slot step decides from what is on the phone, not from memory: write the slot that isn't active, give it one try, let the system that starts be the proof, then write the other one. The slot in use is never half-written, unless the phone has only one usable slot; then `boot-slots.json` says `"fallback": false` and `boot.img` beside it is the way back.

## Android versions

`phones/<phone>/android/*.json` has one file per known version: the vendor build's fingerprint, the modem software, and the files with size and SHA-256. Another version is another file and no new code. An unknown version is refused before anything is erased.

## Tests

`cargo test` cuts the power at every write and flush, loses or tears what was not flushed, and goes on from what is left. The slot step is played against a model of the phone's first bootloader stage.

`tests/vm` runs the programs in a virtual machine with emulated UFS storage, tokay's partition tables, an emulated USB cable and the ordinary `fastboot` program:

    tests/vm/mkphone.py STOCK WORK/phone
    tests/vm/mkimage.py small WORK/small
    tests/vm/run.py WORK answers whole cable power slots slotpower

STOCK is a folder with files of a factory image you already have. They stay on your machine: never commit them or put them into a log.
