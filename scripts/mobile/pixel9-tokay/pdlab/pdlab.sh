#!/bin/bash
# On the phone, as root: pdlab.sh off|on|dump|status NAME...   PREP=1|2|3  IGN=0x30xx  TMO=5000
# One domain at a time, watchdog armed, log synced before each step (a hang or panic still leaves the last line).
D=/sys/kernel/debug/luma-pd; H=$(dirname "$(readlink -f "$0")"); L=$H/pdlab.log; c=$1; shift
busctl set-property org.freedesktop.systemd1 /org/freedesktop/systemd1 org.freedesktop.systemd1.Manager RuntimeWatchdogUSec t 60000000
[ -d $D ] || insmod $H/pdlab.ko || exit 1
[ $c = status ] && { cat $D/status; exit; }
echo ${PREP:-0} > $D/prep; echo $((${IGN:-0})) > $D/ignore_qch; echo ${TMO:-5000} > $D/timeout_us
for n in "$@"; do
 echo "$(date -u +%T) $(cut -c1-8 /proc/sys/kernel/random/boot_id) $c $n prep=${PREP:-0} ign=${IGN:-0} start" >> $L; sync $L
 dmesg --clear
 if [ $c = dump ]; then echo $n > $D/dump; cat $D/dump | tee -a $L; else echo $n > $D/$c; echo "rc=$?" >> $L; sleep 2; fi
 { dmesg | grep -E "luma-pd|SError|fault|acpm|ACPM" ; grep "^$n " $D/status; } | tee -a $L; sync $L
done
