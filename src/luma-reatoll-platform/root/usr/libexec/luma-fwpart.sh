# SPDX-License-Identifier: MIT
# One slot and mount resolver for the firmware partitions that
# msm-firmware-loader mounts under /run/msm-firmware-loader/mnt.
#
# Sourced by msm-firmware-loader.sh (which creates the mounts) and by
# luma-ssc-layout.sh (which links the hexagonrpc tree into them). Both must
# name a partition the same way or the layout points at paths that do not
# exist.
#
# The loader is generic postmarketOS code: it appends the active A/B slot
# suffix to the partitions that carry one (vendor_a, dsp_a, modem_a,
# bluetooth_a) and mounts the rest under their plain GPT name (persist,
# apnhlos, RADIO). The reatoll (RMX2061) is A-only: super holds the
# unsuffixed logical partitions (the stock recovery.fstab lists system_ext,
# product, vendor and odm with the 'logical' flag and no slot suffix), so on
# this phone ab_get_slot returns nothing and every mount is unsuffixed.
#
# luma-ssc-layout.sh used to hardcode the unsuffixed spelling while the
# loader computed it. The two only agreed because reatoll has no slot
# suffix: any boot that carries androidboot.slot_suffix (a vendor bootloader
# that passes it, a shared rootfs on an A/B port) made the loader mount
# vendor_a/dsp_a while the layout script built every symlink against
# vendor/dsp and failed the registry copy under set -e, taking
# hexagonrpcd-ssc down with it. Both sides resolve through this file now.

LUMA_FW_BASEDIR=${LUMA_FW_BASEDIR:-/run/msm-firmware-loader}
LUMA_FW_MNT=${LUMA_FW_MNT:-$LUMA_FW_BASEDIR/mnt}

# The active slot suffix, empty on a non-A/B device: qbootctl when the
# control tool is installed, the kernel command line otherwise.
luma_ab_get_slot() {
	_luma_slot=
	if command -v qbootctl > /dev/null 2>&1; then
		_luma_slot=$(qbootctl -a 2>/dev/null | sed -n 's/.*Active slot: *\(_[ab]\)/\1/p')
	fi
	if [ -z "$_luma_slot" ] && [ -r /proc/cmdline ]; then
		_luma_slot=$(sed -n 's/.*androidboot\.slot_suffix=\(_[ab]\).*/\1/p' /proc/cmdline)
	fi
	printf '%s' "$_luma_slot"
}

# The mounted directory of partition NAME: the suffixed mount when it
# exists, the plain name otherwise. Prints the path it decided on and
# returns 1 when that path is not a directory (the caller decides whether a
# missing partition is fatal).
luma_fwpart() {
	_luma_slot=$(luma_ab_get_slot)
	for _luma_dir in "$LUMA_FW_MNT/$1$_luma_slot" "$LUMA_FW_MNT/$1"; do
		if [ -d "$_luma_dir" ]; then
			printf '%s' "$_luma_dir"
			return 0
		fi
	done
	printf '%s' "$LUMA_FW_MNT/$1$_luma_slot"
	return 1
}

# A path on the persist partition. The loader makes a second, fastrpc
# idmapped mount when persist is mode 600 (the SSC server is unprivileged
# and cannot read the plain mount there), so prefer that one when present.
luma_persist_path() {
	for _luma_dir in "$LUMA_FW_MNT/persist-fastrpc" "$LUMA_FW_MNT/persist"; do
		if [ -e "$_luma_dir/$1" ]; then
			printf '%s' "$_luma_dir/$1"
			return 0
		fi
	done
	return 1
}
