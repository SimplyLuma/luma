# Boot images for the phone installer

    build-tokay-images.sh PIXEL9 PROGRAMS OUT [helper] [luma]

`tokay-helper-root.sh OUT HELPER` makes the initramfs of the helper image: the helper program, `phones/tokay` and nothing else. It is only ever started with `fastboot boot`.

`tokay-luma-root.sh IN OUT FIRST_START` turns the initramfs of a Pixel 9 test image into the one that is installed on people's phones. It stops when a file in OUT has the digest of a file of Google's.

Both are embedded into the kernel by the Pixel 9 build script.

## What differs from the image the test phones run

Compared with `luma-tokay-arm10-dev`. What isn't here is the same.

### Command line

| Word | Test phones | Installed | Why |
|---|---|---|---|
| `enforcing=0` | yes | gone | SELinux enforces, as the system's own configuration says |
| `ignore_loglevel` | yes | gone | it put every kernel message on the screen |
| `quiet loglevel=3` | | new | only what stops the kernel is shown |
| `vt.global_cursor_default=0` | | new | no cursor on the black screen |
| `systemd.show_status=false`, `plymouth.enable=0` | | new | without a splash picture both write every service on the screen |
| `systemd.journald.forward_to_kmsg=1` | yes | gone | it copied the journal into the kernel's memory for debugging |
| `printk.devkmsg=on` | yes | gone (helper: yes) | no limit for messages of programs; the helper reads the Wi-Fi driver's |
| `systemd.setenv=WLR_RENDERER=pixman` | yes | gone | from the time before the GPU driver |

`androidboot.slot_suffix=_a` stays and is not the phone's slot: libostree follows `ostree=/ostree/root.a` only with it. `systemd.mask=systemd-pstore.service` stays, or every warm restart leaves a copy of the last kernel messages in `/var`. The build refuses a command line with `enforcing=`, `selinux=`, `lsm=` or anything called debug.

### Kernel

`BRCMFMAC=m`, `MFD_CS40L50_I2C=m`, `INPUT_CS40L50_VIBRA=m`: both drivers ask for their firmware when they start, and it is on the root file system now. `USB_FUNCTIONFS` (the old g_ffs gadget, not `USB_CONFIGFS_F_FS`) is off: built in, it keeps FunctionFS for itself. `DEVMEM`, `PM_DEBUG`, `PM_SLEEP_DEBUG` and `PM_ADVANCED_DEBUG` are off: physical memory as a file, and sleep that can be told to stop halfway. No GPS module.

### Initramfs and units

| What | Change | Why |
|---|---|---|
| Google's firmware, the recorded GPS start | gone | comes from the phone's own Android |
| root shell on the screen, over USB serial and telnet, with a volume key or after a failed start; network over USB | gone | nobody else's way into a phone. A failed start restarts after 10 s |
| growing Luma to the whole storage | checks the file system first | the installer mounted it, and `resize2fs` then refuses: Luma would have stayed at 12 GB |
| a damaged file system | repaired without asking | the question was invisible, and waited for a volume key for ever |
| `luma-fold-usbnet`, `-debug`, `-autoreboot`, `-diag`, `-touchlog`, `-testclean`, `-gpu` hooks, `luma-fold-modem-test`, lab SSH key | gone | test access and test tools |
| Phosh and its preload shims, `luma-fold-labels.service` | gone | the image signs in with GDM and GNOME Shell; its labels are set earlier now |
| `99-luma-labels.sh`, `luma-labels` | new | see below |
| `luma-phone-first-start.service` | new | Luma's own boot image goes into the boot slots, once |
| `luma-fold-boot-success.service` | started by `/bin/sh` | from `/run` directly it would stay in systemd's SELinux domain |
| `85-luma-fold-firmware.sh` | only sets the path | nothing is copied any more |
| modem scripts | Android's slot from the installer's note | it isn't always the first one |
| ModemManager | always the copy in the boot image | the system's own has an SELinux domain that may not talk to `sit-proxy` |
| `deviceinfo_super_partitions` | empty | named a partition of another phone |

### SELinux

The hooks write units, rules and programs into the system before SELinux has a policy, so none of it has a label, and nobody but systemd may read it. `99-luma-labels.sh` runs last and lets the system's own `setfiles` label `/etc` by its policy and `/var/lib/luma-fold` and `/var/lib/luma-tokay` by `luma-labels`: programs `bin_t`, so that they run as ordinary services and not in systemd's domain, kernel modules `modules_object_t`, libraries `lib_t`. No policy is changed, and nothing is permissive.

### Signature

The AVB footer is signed with AOSP's public test key, as on the Pixel 8 Pro: the bootloader refuses an image without a footer, and on an unlocked phone no key counts. It protects nothing. What protects the installation are the signed catalogue and the digests in it.
