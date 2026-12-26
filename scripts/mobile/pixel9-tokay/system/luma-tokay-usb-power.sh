#!/bin/sh
# The USB-C port may power accessories, not laptops. A switched-off laptop
# looks like something to charge, and it emptied this phone overnight. So a
# partner that takes power must be a USB device we can see (a stick, a hub,
# headphones); anything else loses it after a minute, or at once when the
# battery is at 20 % or less, and the port then only takes power: until that
# partner has charged us and left, or for half an hour (a port that only takes
# power can't see a switched-off laptop leave).
p=/sys/class/typec/port0; m=/run/luma-tokay-usb-sink
[ -w $p/port_type ] || exit 0
if [ -e $m ]; then
	if [ -e $p-partner ]; then touch $m.charged; exit 0; fi
	[ -e $m.charged ] || [ -n "$(find $m -mmin +30)" ] || exit 0
	rm -f $m $m.charged; echo dual > $p/port_type
	exit 0
fi
src() { [ -e $p-partner ] && grep -q '\[source\]' $p/power_role; }
low() { [ "$(cat /sys/class/power_supply/max77779fg/capacity)" -le 20 ]; }
dev() { for u in /sys/bus/usb/devices/*-*; do [ -e "$u/idVendor" ] && return 0; done; return 1; }
src || exit 0
low || sleep 60
src || exit 0
if low || ! dev; then
	echo "luma-tokay: USB-C stops powering the other side" > /dev/kmsg
	touch $m; echo sink > $p/port_type
fi
