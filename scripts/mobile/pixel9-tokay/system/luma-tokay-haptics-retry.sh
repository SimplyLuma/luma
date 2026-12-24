#!/bin/sh
# The motor driver loads its firmware in the background while the initramfs
# hands over to the real root, and loses files that are gone at that moment.
# It then refuses to run the motor. Bind it again, now with the files on disk.
b=/sys/bus/i2c/drivers/cs40l50
grep -qs cs40l26_vibra /sys/class/input/event*/device/name && exit 0
for d in $b/*-0043; do
	[ -e "$d" ] || exit 0
	n=${d##*/}; echo "$n" > $b/unbind; echo "$n" > $b/bind
done
for i in 1 2 3 4 5 6 7 8 9 10; do
	sleep 1
	grep -qs cs40l26_vibra /sys/class/input/event*/device/name && exit 0
done
exit 1
