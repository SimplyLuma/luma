#!/bin/sh
# Pixel 9 device files on the shared ARM image, installed from the boot image
# every boot so the OS commit is the same on every ARM device: Wi-Fi power
# saving, the AoC quantum floor, thermal and CPU-cap rules, the IMS and AoC
# audio watchdogs, Mutter's frame-thread floor, vibration, the sleep guard and
# the USB-C power rule. Updates follow the shared default: this boot image
# serves every nightly.
d=/luma-fold/tokay-system; e=/sysroot/etc
[ -d $d ] && [ -d $e ] || exit 0
put() { mkdir -p "$(dirname "$2")"; cmp -s "$1" "$2" || install -m "$3" "$1" "$2"; }
put $d/50-luma-tokay-wifi-powersave.conf $e/NetworkManager/conf.d/50-luma-tokay-wifi-powersave.conf 0644
put $d/60-luma-tokay-aoc-quantum.conf $e/pipewire/pipewire.conf.d/60-luma-tokay-aoc-quantum.conf 0644
put $d/60-luma-tokay-thermal.rules $e/udev/rules.d/60-luma-tokay-thermal.rules 0644
put $d/60-luma-tokay-x4-cap.conf $e/tmpfiles.d/60-luma-tokay-x4-cap.conf 0644
mkdir -p $e/systemd/system/multi-user.target.wants
for w in ims aoc-audio; do
	put $d/luma-tokay-$w-watchdog.sh /sysroot/var/lib/luma-tokay/$w-watchdog.sh 0755
	put $d/luma-tokay-$w-watchdog.service $e/systemd/system/luma-tokay-$w-watchdog.service 0644
	ln -sfn ../luma-tokay-$w-watchdog.service $e/systemd/system/multi-user.target.wants/luma-tokay-$w-watchdog.service
done
[ -d $e/dconf/db/luma.d ] && put $d/20-luma-tokay-frames $e/dconf/db/luma.d/20-luma-tokay-frames 0644
# Vibration: calibration and udev rule, and the theme feedbackd picks by device
put $d/71-luma-tokay-haptics.rules $e/udev/rules.d/71-luma-tokay-haptics.rules 0644
put $d/luma-tokay-haptics.service $e/systemd/system/luma-tokay-haptics.service 0644
put $d/luma-tokay-haptics.sh /sysroot/var/lib/luma-tokay/haptics.sh 0755
put $d/google,tokay.json /sysroot/var/usrlocal/share/feedbackd/themes/google,tokay.json 0644
# The driver may still be loading when the initramfs goes away: keep its files on
# disk too, and bind it once more if it missed them
for f in /usr/lib/firmware/cs40l26*; do put $f /sysroot/var/lib/luma-fold/firmware/${f##*/} 0644; done
put $d/luma-tokay-haptics-retry.sh /sysroot/var/lib/luma-tokay/haptics-retry.sh 0755
put $d/luma-tokay-haptics-retry.service $e/systemd/system/luma-tokay-haptics-retry.service 0644
ln -sfn ../luma-tokay-haptics-retry.service $e/systemd/system/multi-user.target.wants/luma-tokay-haptics-retry.service
# Sleep: off again after two failed wakes
put $d/luma-tokay-sleep-guard.sh /sysroot/var/lib/luma-tokay/sleep-guard.sh 0755
put $d/luma-tokay-after-sleep.sh /sysroot/var/lib/luma-tokay/after-sleep.sh 0755
for u in guard notify mark; do
	w=multi-user; [ $u = mark ] && w=sleep
	put $d/luma-tokay-sleep-$u.service $e/systemd/system/luma-tokay-sleep-$u.service 0644
	mkdir -p $e/systemd/system/$w.target.wants
	ln -sfn ../luma-tokay-sleep-$u.service $e/systemd/system/$w.target.wants/luma-tokay-sleep-$u.service
done
# USB-C: power accessories, not laptops
put $d/luma-tokay-usb-power.sh /sysroot/var/lib/luma-tokay/usb-power.sh 0755
put $d/72-luma-tokay-usb-power.rules $e/udev/rules.d/72-luma-tokay-usb-power.rules 0644
for t in service timer; do put $d/luma-tokay-usb-power.$t $e/systemd/system/luma-tokay-usb-power.$t 0644; done
mkdir -p $e/systemd/system/timers.target.wants
ln -sfn ../luma-tokay-usb-power.timer $e/systemd/system/timers.target.wants/luma-tokay-usb-power.timer
# Older boot images turned automatic downloads off here; the owner's own
# choice is a different file content and stays
u=$e/luma/update.conf
[ -e $u ] && grep -q "^# Phones download updates only when asked" $u && rm -f $u
echo "luma-tokay: device files installed" > /dev/kmsg
exit 0
