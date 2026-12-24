#!/bin/sh
# With luma.fold_wdt=1, let systemd pet the cluster watchdog, so a hard hang
# restarts the phone instead of leaving it dead in a pocket. The longest
# timeout this watchdog takes is between 70 and 90 s.
d=/sysroot/etc/systemd/system.conf.d
[ -d /sysroot/etc/systemd ] || exit 0
if grep -q "luma.fold_wdt=1" /proc/cmdline; then
	mkdir -p $d
	printf "[Manager]\nRuntimeWatchdogSec=60s\nRebootWatchdogSec=60s\n" > $d/90-luma-fold-watchdog.conf
else
	rm -f $d/90-luma-fold-watchdog.conf
fi
