#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# usage: build-tokay-images.sh PIXEL9 PROGRAMS OUT [helper] [luma]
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
# The test image's own settings, without running its last line.
eval "$(cd "$pixel9" && grep '^export PROBE_CMDLINE=\|^export PROBE_MODULES=\|^export PROBE_EXTRA_CONFIG=' "$last" |
	sed "s,candidates/,$pixel9/candidates/,g; s,probe/luma,$pixel9/probe/luma,g")"
# The old g_ffs gadget keeps FunctionFS for itself, and with it built in nobody
# else can make a fastboot interface.
options="$PROBE_EXTRA_CONFIG --disable USB_FUNCTIONFS" modules=$PROBE_MODULES cmdline=$PROBE_CMDLINE

[ $# -gt 0 ] || set -- helper luma
for image; do case $image in
helper)
	rm -rf "$out/helper-root"
	"$here/tokay-helper-root.sh" "$out/helper-root" "$programs/luma-phone-helper"
	export PROBE_W=/dev/shm/phone-install-helper PROBE_VERSION=luma-tokay-phone-helper PROBE_INITRAMFS_DIR=$out/helper-root
	# A panic goes to the bootloader (luma.diag_panic is on by default), never into Android.
	export PROBE_CMDLINE="quiet loglevel=3 vt.global_cursor_default=0 clk_ignore_unused pd_ignore_unused exynosdrm.oneshot=0 exynosdrm.pkt_go=1 printk.devkmsg=on reboot=warm panic=5 luma.diag_restart=0"
	export PROBE_MODULES= PROBE_EXTRA_CONFIG="$options --disable MFD_CS40L50_I2C --disable INPUT_CS40L50_VIBRA"
	;;
luma)
	rm -rf "$out/luma-root"
	"$here/tokay-luma-root.sh" "$pixel9/inputs/tokay-luma-initramfs-arm5-dev" "$out/luma-root" "$programs/luma-phone-first-start"
	export PROBE_W=/dev/shm/phone-install-luma PROBE_VERSION=luma-tokay-install PROBE_INITRAMFS_DIR=$out/luma-root
	export PROBE_CMDLINE=$cmdline
	# Wi-Fi and vibration last: a fault there must not keep the others from loading. GPS is off.
	export PROBE_MODULES="${modules/gnss-kepler/} brcmfmac brcmfmac-wcc cs40l50-i2c cs40l50-vibra"
	export PROBE_EXTRA_CONFIG="$options --module BRCMFMAC --module MFD_CS40L50_I2C --module INPUT_CS40L50_VIBRA"
	;;
*) echo "unknown image $image" >&2; exit 2 ;;
esac
	rm -rf "$out/$image.new"
	bash "$pixel9/probe/build-tokay.sh" "$pixel9/probe" "$out/$image.new"
	rm -rf "${out:?}/$image"; mv "$out/$image.new" "$out/$image"
done
