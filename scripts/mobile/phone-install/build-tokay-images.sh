#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: build-tokay-images.sh PIXEL9 PROGRAMS OUT [helper] [luma]
#        build-tokay-images.sh PIXEL9 - OUT cmdline     only OUT/luma-cmdline, for the VM
#
# Builds the two boot images of the Pixel 9's installation from the kernel and
# the initramfs of the running test image. PIXEL9 is the Pixel 9 build folder
# (probe/build-tokay.sh of devices/pixel9, inputs/, candidates/), PROGRAMS
# holds the static aarch64 programs. Nothing is written to PIXEL9.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
pixel9=$1 programs=$2 out=$3; shift 3
last=$pixel9/build-tokay-arm10-dev.sh	# kernel branch and options of the phone today
export PROBE_BRANCH=${PROBE_BRANCH:-luma/tokay-arm5} PROBE_DTB=zumapro-tokay PROBE_BOOT_PATCH=auto JOBS=${JOBS:-16}
mkdir -p "$out"
# The kernel options and modules of the test image, without running its last line.
eval "$(cd "$pixel9" && grep '^export PROBE_MODULES=\|^export PROBE_EXTRA_CONFIG=' "$last" |
	sed "s,candidates/,$pixel9/candidates/,g; s,probe/luma,$pixel9/probe/luma,g")"
modules=$PROBE_MODULES
# The old g_ffs gadget keeps FunctionFS for itself, and with it built in nobody
# else can make a fastboot interface. The rest are switches for developers:
# physical memory as a file, and sleep that can be told to stop halfway.
options="$PROBE_EXTRA_CONFIG --disable USB_FUNCTIONFS --disable DEVMEM --disable PM_DEBUG --disable PM_SLEEP_DEBUG --disable PM_ADVANCED_DEBUG"
# The test images' build insists on that file. A copy of it doesn't.
probe=$out/probe
rm -rf "$probe"; mkdir "$probe"
cp "$pixel9"/probe/{build-tokay.sh,init,reboot-bootloader.c} "$probe/"
sed -i 's/ CONFIG_DEVMEM=y / /; s/--enable DEVMEM --enable STRICT_DEVMEM --disable IO_STRICT_DEVMEM//; s/ CONFIG_IO_STRICT_DEVMEM; do/; do/' "$probe/build-tokay.sh"
! grep -q DEVMEM "$probe/build-tokay.sh" || { echo "the kernel build changed: look for DEVMEM" >&2; exit 1; }

# The whole command line, every word with its reason. README.md compares it with
# the test image's.
words() { sed 's/[[:space:]]*#.*//' | tr -s '\n' ' ' | sed 's/^ //; s/ $//'; }
screen="exynosdrm.oneshot=0	# this panel: a command per frame, released by the display
exynosdrm.pkt_go=1
clk_ignore_unused	# clocks and power the bootloader left on and no driver claims yet
pd_ignore_unused
reboot=warm	# keeps the last kernel messages in memory"
luma_cmdline=$(words <<E
quiet	# no kernel text on the screen, only what kills it
loglevel=3
console=tty0
vt.global_cursor_default=0
systemd.show_status=false
plymouth.enable=0	# without a splash it would write every service on the screen
rootwait
ro
init=/init
pmos_rootfsopts=defaults	# the generic phone image, by its file systems
pmos_root_uuid=03797c05-cf87-4eda-adc4-6ce111baf2d3
pmos_boot_uuid=032D-57AD
ostree=/ostree/root.a	# a link; the initramfs points it at the deployment to start
androidboot.slot_suffix=_a	# libostree follows the link only with this; not the phone's slot
systemd.mask=systemd-pstore.service	# or every warm restart leaves a copy of the last messages
$screen
panic=10
luma.diag_restart=0	# a restart starts Luma again, a panic too, and not the Fastboot screen
luma.diag_panic=0
luma.fold_wdt=1	# a hard hang restarts the phone
luma.fold_gpu=1	# Mesa for the Mali GPU from this image
mem_sleep_default=s2idle	# the deep one never wakes
E
)
# A panic goes to the bootloader (luma.diag_panic is on by default), never into Android.
helper_cmdline=$(words <<E
quiet
loglevel=3
vt.global_cursor_default=0
printk.devkmsg=on	# the helper reads the Wi-Fi driver's messages
$screen
panic=5
luma.diag_restart=0
E
)
for line in "$luma_cmdline" "$helper_cmdline"; do
	case " $line " in *" enforcing="* | *" selinux="* | *" lsm="* | *debug* | *ignore_loglevel* | *forward_to_kmsg* | *" init=/bin"*)
		echo "not for anybody's phone: $line" >&2; exit 1 ;;
	esac
done

[ $# -gt 0 ] || set -- helper luma
[ "$1" != cmdline ] || { printf '%s\n' "$luma_cmdline" > "$out/luma-cmdline"; exit; }
for image; do case $image in
helper)
	rm -rf "$out/helper-root"
	"$here/tokay-helper-root.sh" "$out/helper-root" "$programs/luma-phone-helper"
	export PROBE_W=/dev/shm/phone-install-helper PROBE_VERSION=luma-tokay-phone-helper PROBE_INITRAMFS_DIR=$out/helper-root
	export PROBE_CMDLINE=$helper_cmdline
	export PROBE_MODULES= PROBE_EXTRA_CONFIG="$options --disable MFD_CS40L50_I2C --disable INPUT_CS40L50_VIBRA"
	;;
luma)
	rm -rf "$out/luma-root"
	"$here/tokay-luma-root.sh" "$pixel9/inputs/tokay-luma-initramfs-arm5-dev" "$out/luma-root" "$programs/luma-phone-first-start"
	export PROBE_W=/dev/shm/phone-install-luma PROBE_VERSION=luma-tokay-install PROBE_INITRAMFS_DIR=$out/luma-root
	export PROBE_CMDLINE=$luma_cmdline
	# Wi-Fi and vibration last: a fault there must not keep the others from loading. GPS is off.
	export PROBE_MODULES="${modules/gnss-kepler/} brcmfmac brcmfmac-wcc cs40l50-i2c cs40l50-vibra"
	export PROBE_EXTRA_CONFIG="$options --module BRCMFMAC --module MFD_CS40L50_I2C --module INPUT_CS40L50_VIBRA"
	;;
*) echo "unknown image $image" >&2; exit 2 ;;
esac
	rm -rf "$out/$image.new"
	bash "$probe/build-tokay.sh" "$probe" "$out/$image.new"
	! grep -E '^CONFIG_(DEVMEM|PM_DEBUG|USB_FUNCTIONFS)=y' "$out/$image.new/.config" || { echo "$image: still on" >&2; exit 1; }
	rm -rf "${out:?}/$image"; mv "$out/$image.new" "$out/$image"
done
