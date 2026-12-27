
# --- installed phones (scripts/mobile/phone-install/resize-installed.sh) ---
# resize2fs refuses a file system that was mounted since its last full check,
# and the installer mounted this one to put the firmware in: without the check
# Luma would stay as small as its image. Only while there is room to grow.
resize_root_filesystem() {
	local partition have size
	find_root_partition partition
	touch /etc/mtab
	check_filesystem "$partition"
	[ "$(get_partition_type "$partition")" = ext4 ] || return 0
	have=$(od -An -tu4 -j 1028 -N 4 "$partition" | tr -d ' ')
	size=$(($(blockdev --getsize64 "$partition") / 4096))
	[ $((size - have)) -gt 32768 ] || return 0
	echo "luma: growing from $have to $size blocks" > /dev/kmsg
	e2fsck -fp "$partition"
	[ $? -lt 4 ] && resize2fs -f "$partition" || echo "luma: not grown" > /dev/kmsg
}
