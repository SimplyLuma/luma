#!/bin/sh
# Sleep with a way back. "enter" leaves a mark before system sleep, "leave"
# clears it after a good wake, "boot" finds a mark when the phone never came
# back. Two in a row and this boot keeps sleep off and says so.
s=/var/lib/luma-tokay/sleep; mkdir -p $s
n=$(cat $s/failed 2>/dev/null || echo 0)
case $1 in
enter)
	date -u +%FT%TZ > $s/asleep; sync -d $s/asleep
	# A line the network refuses keeps the modem retrying and ends the sleep
	# every few seconds, and nothing can arrive on it. The radio stays on for
	# emergency calls. Once a line has registered here, the modem always
	# wakes the phone: out of coverage must not cost a call.
	w=enabled
	# ModemManager lets go of the modem before this runs: ask its log.
	case $(timeout 5 journalctl -b -q -u ModemManager -o cat -r -n 1 -g 'registration state changed' | sed 's/.*-> *//; s/).*//') in
	home*|roaming*) touch $s/line-ok ;;
	idle|denied) [ -e $s/line-ok ] || w=disabled ;;
	esac
	m=/sys/bus/platform/devices/modem/power/wakeup; [ ! -w $m ] || echo $w > $m ;;
leave) rm -f $s/asleep; echo 0 > $s/failed ;;
boot)
	if [ -e $s/asleep ]; then
		n=$((n + 1)); echo $n > $s/failed
		echo "$(cat $s/asleep) did not wake ($n in a row)" >> $s/log
		mv $s/asleep $s/last-failure
		[ -r /sys/fs/pstore/console-ramoops-0 ] && tail -c 65536 /sys/fs/pstore/console-ramoops-0 > $s/last-console
	fi
	[ "$n" -ge 2 ] || exit 0
	systemctl mask --runtime suspend.target sleep.target systemd-suspend.service
	touch /run/luma-tokay-sleep-off
	echo "luma-tokay: sleep is off, the last $n wakes failed" > /dev/kmsg ;;
notify)
	[ -e /run/luma-tokay-sleep-off ] || exit 0
	exec systemd-run -q --machine=luma@ --user notify-send -a Settings "Sleep is turned off" \
		"This phone didn't wake up twice in a row. It stays on until sleep is fixed." ;;
on) echo 0 > $s/failed; rm -f $s/asleep /run/luma-tokay-sleep-off
	systemctl unmask --runtime suspend.target sleep.target systemd-suspend.service ;;
esac
