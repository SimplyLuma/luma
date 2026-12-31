# DBG-USB-SERIAL-01 - r13r7-beta1 development register

<!-- SPDX-License-Identifier: Apache-2.0 -->

Status: registered for the provisional r13r7-beta1 development line. The f1r2
kernel/module static evidence and clean packaging rehearsal passed under
Davide's approved GNU-build-ID-only exception; byte reproducibility is false.
The official debug image, final repository lifecycle, deployment and hardware
acceptance remain separate pending gates. This document
is not a complete static-pass claim, a hardware pass claim, or approval for a
public or final image.

Current selected pins: f1r2 Image.gz SHA-256
3ec1d4ad19b13e5763b13df14cb053e19e031b44a5176759b6883b8ee25bb317
(15,795,335 bytes), DTB SHA-256
e2e41e7e323fc5347500a9f2f45752952c238692ddc7488dc2b77de8498a7779,
806-row module manifest SHA-256
9f98d3b0f52034854701d2c7aabecaa93a38492942d6a19b76db0050cbe796e0,
and g_serial.ko.zst row
1294abdec7b2ba2d284f586ebc574e7293736d91f412a4366d313753341f2de1.
The f1r1/f1r2 loaded Images differ only in the 20-byte GNU build-ID descriptor;
the confirmed cause is unpinned PYTHONHASHSEED changing A6XX generator set
iteration order. This exception does not qualify the serial gadget, debug image,
or any hardware row.

## Security and privilege model

The post-boot interface is the standard serial-getty@ttyGS0.service with the
registered drop-in below. agetty uses --autologin root, so the shell is root and
requires no password. Anyone with physical USB access can read kernel logs and
obtain that root shell. Keep the phone physically controlled, keep SELinux
enforcing, and do not ship this package or boot image in a public/final image.
The normal console=tty0 remains; the debug builder adds console=ttyGS0,115200,
so both consoles are intentional and recorded. No pmos.debug-shell, SysRq,
watchdog, sysctl, host udev rule, or host helper is registered.

## Registered components and one-change removal

| Component | Exact source or artifact location | Removal requirement |
| --- | --- | --- |
| Kernel config | Linux luma/config/sm7125.fragment, luma/reatoll/7.2.15-luma1/sm7125-reatoll-parity.fragment, and the final generated Beta .config: CONFIG_U_SERIAL_CONSOLE=y, CONFIG_USB_G_SERIAL=m, CONFIG_USB_CONFIGFS_ACM=y, CONFIG_USB_CONFIGFS_SERIAL=y, CONFIG_USB_F_ACM=y, CONFIG_USB_CONFIGFS=y | Review the final config and remove only debug-owned options; retain shared USB/NCM/ACM options still required normally. |
| Serial module payload | kernel/drivers/usb/gadget/legacy/g_serial.ko.zst from the same Beta build; packaging/rpm/kernel-modules-luma-reatoll-r13r7-beta1.modules.sha256; the module RPM and the exact payload read back from the boot image | Remove the initramfs payload and, if unused, the module/manifest entry; rebuild and reverify ABI. |
| Official builder debug path | Luma scripts/mobile/build-reatoll-boot-image.sh --debug --g-serial; generated /usr/lib/modules/g_serial.ko, /hooks-extra/51-reatoll-debug-console.sh, /usr/libexec/luma-reatoll-debug-usb-serial and console=ttyGS0,115200 | Build the non-debug image and remove the hook, helper, module payload and cmdline addition; retire or gate the builder debug path. |
| Donor ramdisk cleaner | scripts/mobile/clean-reatoll-donor-ramdisk.py and the original/cleaned hash pins in scripts/mobile/build-reatoll-boot-image.sh | Remove the cleaner and its pins with the donor-cleaning change; retain the original evidence outside git and reverify every retained entry. |
| Early hook source | src/luma-reatoll-debug/initramfs/51-reatoll-debug-console.sh | Delete it with the builder overlay entry and its static/hardware tests. |
| Configfs helper | src/luma-reatoll-debug/root/usr/libexec/luma-reatoll-debug-usb-serial, installed as /usr/libexec/luma-reatoll-debug-usb-serial and embedded in the debug initramfs | Delete the source, RPM payload and initramfs payload together. |
| Persistent helper unit | src/luma-reatoll-debug/root/usr/lib/systemd/system/luma-reatoll-debug-usb-serial.service; RPM link /usr/lib/systemd/system/getty.target.wants/luma-reatoll-debug-usb-serial.service | Delete the unit and enablement link. |
| Persistent root getty | src/luma-reatoll-debug/root/usr/lib/systemd/system/serial-getty@ttyGS0.service.d/10-luma-reatoll-debug.conf; RPM link /usr/lib/systemd/system/getty.target.wants/serial-getty@ttyGS0.service -> ../serial-getty@.service | Delete the drop-in and enablement link; do not resurrect luma-serial-console.service. |
| Package recipe and builder | packaging/rpm/luma-reatoll-debug.spec and scripts/packages/build-luma-reatoll-debug.sh | Remove them with the package and regenerate repository metadata. |
| Documentation and tests | docs/mobile/reatoll-debug-usb-serial-01.md, devices/realme/reatoll/INSTALL.md, docs/mobile/reatoll-r13r7-beta1.md, devices/realme/reatoll/tests/, scripts/mobile/tests/test-luma-reatoll-debug-helper.sh, scripts/devices/test-reatoll-repository.sh and the kit provenance bundle | Update docs/tests in the same removal change and add negative checks for the absent gadget, console token, hook, helper, module and getty. |
| Host side | No host helper, udev rule or permission change is created. The current phone USB/fastboot host is the local build workstation, with a second host used for WiFi SSH deploys. The host node is normally /dev/ttyACM0. If USB is intentionally passed to the second host, its node is normally root:uucp and capture/send commands require sudo. | Archive this register and remove any temporary capture logs created during qualification. |

The phone 88c000.serial UART wakeup service is unrelated and is not part of
this register. Legacy g_serial is not insmodded by the registered helper:
the legacy composite driver would claim the sole UDC and exclude NCM. The
pinned g_serial.ko payload remains in the official --debug --g-serial flow for
register compatibility and independent hash verification; the functional
serial path is configfs acm.GS0 linked beside ncm.usb0 on the same g1/UDC.
This is the recorded Beta coexistence design, not a claim that legacy and NCM
can bind the same controller simultaneously. The configfs instance name
acm.GS0 does not select the tty number: the kernel allocates the first free
line. The helper therefore reads port_num after function creation and before
linking, requires literal port_num=0, refuses a pre-existing ttyGS0, and checks
sysfs plus the character device after rebinding. A wrong-port allocation rolls
back instead of silently exposing ttyGS1 or another port. Debug setup is
fail-open: the early hook continues boot if the helper or timeout is unavailable.
This can preserve boot while leaving serial unavailable; a rollback critical
error can also leave USB changed, so NCM/SSH coexistence remains a hardware gate.
On a helper error,
rollback unbinds the UDC before changing configfs, removes only the link and
function directory created by that invocation, restores the original UDC and
checks that the network function remains linked. If the UDC cannot be unbound,
rollback leaves the current configuration untouched and records a critical
error rather than removing a live configfs link.

The separate manual donor debug-shell path in
scripts/mobile/fp6-native-init-functions.sh still uses acm.usb0. It is not part
of DBG-USB-SERIAL-01 and no coexistence claim is made for it. The normal
approved Beta flow must not invoke pmos.debug-shell; any future use of that path
needs a separate design, tests and approval.

## Host and phone verification

Kernel/module static prerequisite, verified on 2026-12-21: f1r2 independent
verification passed all 806 modules at 13:36:21Z and manual review passed at
13:39:02Z, with no q6afe format-warning recurrence and an empty complete R9
module-path diff. This proves the selected module payload identity only; it is
not an early-boot, serial-shell, NCM-coexistence or other hardware pass.

Clean packaging prerequisite, verified on 2026-12-21: the development-only
debug RPM is cafe84253c9fce4926cb1bbd2ee26e8217cb9add497218f50a8ff598bfc8c2bb
(10,425 bytes), its SRPM is
06bf00e1e06583839a3661428781e609df59230716e05dcd0fc82d16e1c77b28 (16,543
bytes), and the corrected debug spec is
57649ea530a09326c87c2418061799e81fb98aeeb393918ebd0185131ceb4d60. Helper
source and RPM payload both hash to
3c21657c58502a29e293a2e1b4c4d6aba0db349b868b8b01c3c2ce66b7f6eb1a. The module
RPM is 3b1c7c9d46cd2295cca906dac27705f75879fdd1129abff1825fc7e69743bc0b and
its SRPM is b6c742d9c662cb159b7e25dfadcc88ec827d9b7a89934d5cf67ad94e6b37c50e.
Independent module RPM and SRPM inventories matched all 820 f1r2 regular files
with zero diff lines and no extra files, symlinks or boot artifacts. These are
local verification packages only; the official debug image, final repository
metadata, installation, deployment and serial hardware tests remain unrun.

Pinned-donor static prerequisite, verified on 2026-12-20: donor boot SHA-256
57fce6b35be033c619b3eb101c3ae1eba2c416fb1d0ac02555c85a03f6cffd5a and ramdisk
SHA-256 46946c93447b0a8b01765d27d2e7232421c4a95d79f2b5892c350d095a83f763
match the builder pins. Davide approved the narrow 2026-12-20 cleaning exception:
the registered cleaner removes only the dormant nested r.cpio containing the
DBG-AGENT remote-command loop, preserves all 350 retained newc entries byte for
byte, and produces the cleaned cpio/ramdisk hashes recorded in the Beta guide.
The outer /init and /init_2nd.sh do not execute that nested archive; this is not
a claim that the original donor was safe to ship. Original and cleaned evidence
are donor-check-20261220T1610Z.L5qprG and donor-clean-20261220T.B7ZU3S. Its
AArch64 BusyBox 1.38.0 was executed under qemu with
the extracted initramfs as sysroot; the applet list contains timeout and
timeout --help runs. /init sets PATH and runs busybox --install -s before stage
2, so the command link exists before /hooks-extra. Stage 2 calls
setup_usb_network before run_hooks /hooks-extra, and run_hooks has no debug
shell pause. This is static donor evidence only, not an early-boot hardware
pass. The external record is donor-timeout-verification-20261220.txt.

Host capture on the local build host USB topology (authorized root session):
sudo cat /dev/ttyACM0
Host bidirectional terminal: sudo screen /dev/ttyACM0 115200
When using the legacy second-host USB passthrough instead, the same sudo requirement
applies because its node is normally root:uucp. Record any topology change;
do not add a host helper or permission rule as an unregistered workaround.
Phone device check: test -c /dev/ttyGS0
Phone gadget readback: cat /sys/kernel/config/usb_gadget/g1/UDC and list
/sys/kernel/config/usb_gadget/g1/configs/c.1; both acm.GS0 and ncm.usb0 must
remain linked and the UDC must remain a600000.usb. Also read
/sys/kernel/config/usb_gadget/g1/functions/acm.GS0/port_num and require 0; the
instance name alone is not proof of ttyGS0.
Phone service check: systemctl status luma-reatoll-debug-usb-serial.service
serial-getty@ttyGS0.service

Early boot: open the host port before flashing/rebooting, send
DBG-USB-SERIAL-01-PING during the registered two-second hook window, and
require the response DBG-USB-SERIAL-01-EARLY-OK:DBG-USB-SERIAL-01-PING plus
kernel/initramfs output. With no input, the hook logs that it is continuing and
boot proceeds unattended. Post-boot and after a second reboot, require a real
character device, host /dev/ttyACM*, readable kernel logs, and an actual
command/response such as printf 'DBG-USB-SERIAL-01:%s\n' "$(uname -r)".
Record the exact service and root privilege result; console= alone is not proof
of a shell. Verify USB NCM/SSH simultaneously, with no UDC steal, ACM
disappearance, UFS stall or witness regression.

Later final-release removal defaults to removing every row above in one
reviewable change, rebuilding from a new frozen head, updating provenance and
the parity matrix, and proving normal boot, absent serial gadget/console/getty,
continued USB networking and critical-device behavior.
