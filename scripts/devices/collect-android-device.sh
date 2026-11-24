#!/system/bin/sh
# SPDX-License-Identifier: Apache-2.0
#
# Run as root in a device's own Android before installing Luma. It only reads
# the device; everything it writes goes to one new folder in shared storage:
#
#   /sdcard/luma-device/<device>-<UTC time>/
#     partitions/<name>.img  the boot pieces an ABL install writes or a return to
#                            Android needs: boot, dtbo, vendor_boot, init_boot and
#                            vbmeta, both slots (missing names are skipped)
#     firmware/              copies of the firmware Android loads (the modem
#                            partition's image/ folder, /vendor/firmware, /odm/firmware)
#     fdt.dtb                the device tree the bootloader gave Android
#     by-name.txt            every partition name and its block device
#     getprop.txt, cmdline.txt, slot.txt
#     SHA256SUMS
#
# Shared storage is erased when Luma is installed: copy the folder to a
# computer first (adb pull, or USB file transfer) and keep it private (it
# holds the device's serial number). Restore a partition from it with
# `fastboot flash <name> partitions/<name>.img`.
#
# usage: sh collect-android-device.sh [PARTITION...]
set -eu

[ "$(id -u)" = 0 ] || { echo "collect-android-device: run as root" >&2; exit 1; }
blocks=/dev/block/by-name
[ -d "$blocks" ] || { echo "collect-android-device: no $blocks" >&2; exit 1; }

if [ "$#" -eq 0 ]; then
  set -- boot_a boot_b dtbo_a dtbo_b vendor_boot_a vendor_boot_b init_boot_a init_boot_b \
         vbmeta_a vbmeta_b vbmeta_system_a vbmeta_system_b
fi
for name in "$@"; do
  case "$name" in
    *[!a-z0-9_]*|'') echo "collect-android-device: bad partition name $name" >&2; exit 2 ;;
  esac
done

device=$(getprop ro.product.device | tr -cd 'A-Za-z0-9_-')
out=/sdcard/luma-device/${device:-device}-$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$out/partitions" "$out/firmware"

ls -l "$blocks" >"$out/by-name.txt"
getprop >"$out/getprop.txt"
cat /proc/cmdline >"$out/cmdline.txt"
getprop ro.boot.slot_suffix >"$out/slot.txt"
[ -r /sys/firmware/fdt ] && cat /sys/firmware/fdt >"$out/fdt.dtb"

for name in "$@"; do
  if [ -e "$blocks/$name" ]; then
    dd if="$blocks/$name" of="$out/partitions/$name.img" bs=1048576 2>/dev/null
    echo "read $name"
  else
    echo "skipped $name (not on this device)"
  fi
done

for dir in /vendor/firmware_mnt/image /vendor/firmware /odm/firmware; do
  [ -d "$dir" ] || continue
  target="$out/firmware$dir"
  mkdir -p "$target"
  cp -R "$dir/." "$target/"
  echo "copied $dir"
done

(cd "$out" && find . -type f ! -name SHA256SUMS | sort | while read -r f; do sha256sum "$f"; done >SHA256SUMS)
echo "done: $out ($(du -sh "$out" | cut -f1)). Copy it to a computer before installing Luma."
