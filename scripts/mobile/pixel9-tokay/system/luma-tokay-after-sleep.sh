#!/bin/sh
# The always-on chip forgets its sensor clients in system sleep: the next
# sampling request times out, so rotation and lift-to-wake stay dead. A new
# client works at once.
m=/var/lib/luma-fold/modules
[ -e $m/aoc-usf-iio.ko ] || exit 0
systemctl stop iio-sensor-proxy.service
rmmod aoc_gesture_wake aoc_usf_iio
for k in aoc-usf-iio aoc-gesture-wake; do insmod $m/$k.ko; done
systemctl start --no-block iio-sensor-proxy.service
