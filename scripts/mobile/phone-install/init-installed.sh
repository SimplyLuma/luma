
# --- installed phones (scripts/mobile/phone-install/init-installed.sh) ---
# No shell and no network over USB, no key that opens one.
debug_shell() { :; }
check_keys() { :; }
export_logs() { :; }
setup_usb_network() { :; }
start_unudhcpd() { :; }
fail_halt_boot() {
	echo "luma: this start failed, once more in 10 s" > /dev/kmsg
	sleep 10
	/bin/busybox reboot -f
	while :; do sleep 60; done
}

# Nobody is there to answer questions about the file system, and nothing on the
# screen would ask them: repair what can be repaired, and go on.
check_filesystem() {
	[ "$(get_partition_type "$1")" = ext4 ] || return 0
	e2fsck -p "$1" && return 0
	[ $? -lt 4 ] || { echo "luma: repairing the file system" > /dev/kmsg; e2fsck -fy "$1"; }
}
