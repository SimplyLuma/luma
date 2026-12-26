#!/bin/sh
# Hand this unit's factory calibration to the CS40L26 driver. It lives in the
# persist partition, which is only ever read: mounted once without recovery,
# then kept in $c. Without it the driver stays on the device tree's defaults.
c=/var/lib/luma-tokay/haptics.cal
for d in /sys/bus/i2c/devices/*-0043; do [ -e "$d/f0_stored" ] && break; done
[ -e "$d/f0_stored" ] || exit 0
if [ ! -s $c ]; then
	m=$(mktemp -d /run/luma-persist.XXXXXX)
	mount -t f2fs -o ro,norecovery,nosuid,nodev,noexec /dev/disk/by-partlabel/persist "$m" || exit 1
	cat "$m/haptics/cs40l26.cal" > $c.new && mv $c.new $c
	umount "$m"; rmdir "$m"
fi
f() { sed -n "s/^$1: *//p" $c; }
hex() { v=$(f "$1"); case $v in ''|*[!0-9A-Fa-f]*) return 1;; esac; echo "0x$v" > "$d/$2"; }
hex f0_measured f0_stored; hex redc_measured redc_stored; hex q_measured q_stored
# v_*: weakest and strongest level in percent; one ceiling for all effects
max=100
for k in v_tick v_click v_long; do
	set -- $(f $k); case $2 in ''|*[!0-9]*) ;; *) [ "$2" -lt $max ] && max=$2;; esac
done
echo $max > "$d/gain_limit"
