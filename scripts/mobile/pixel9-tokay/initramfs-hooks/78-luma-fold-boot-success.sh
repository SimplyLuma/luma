#!/bin/sh
# Tensor Pixels: the first bootloader stage counts down the slot's retry_count
# in devinfo on every boot that isn't marked successful. At zero it goes back
# to the other slot when that one is marked successful, else to fastboot.
# Android's boot-control HAL marks the boot; Luma has none, so a runtime unit
# marks the slot the bootloader chose (its "active" bit, not the command line:
# the same image runs in both slots) once the system has been up two minutes.
# devinfo v3: ab_data at offset 48, 4 bytes per slot: retry_count, then flags
# (bit0 unbootable, bit1 successful, bit2 active, bit3 fastboot_ok).
# /var/lib/luma-tokay/slot-hold keeps a slot on trial: nothing is marked.
[ -d /sysroot/etc ] || exit 0
mkdir -p /run/luma-fold /run/systemd/system/multi-user.target.wants
cat > /run/luma-fold/boot-success.sh <<"SH"
#!/bin/sh
[ ! -e /var/lib/luma-tokay/slot-hold ] || { echo "slot on trial, not marked"; exit 0; }
d=$(readlink -f /dev/disk/by-partlabel/devinfo)
[ -b "$d" ] && [ "$(head -c 4 $d)" = DEVI ] || exit 0
fl() { od -An -j $1 -N 1 -t u1 $d | tr -d " "; }
if [ $(($(fl 49) & 4)) -ne 0 ]; then s=a o=48; elif [ $(($(fl 53) & 4)) -ne 0 ]; then s=b o=52; else exit 0; fi
f=$(fl $((o + 1)))
[ $((f & 3)) -eq 2 ] && exit 0
nf=$(( (f | 2) & ~1 ))
printf "$(printf '\\%03o\\%03o' 7 $nf)" | dd of=$d bs=1 seek=$o count=2 conv=notrunc,fsync status=none
echo "marked slot $s successful ($(od -An -j $o -N 2 -t x1 $d | tr -d ' '))"
SH
chmod 0755 /run/luma-fold/boot-success.sh
cat > /run/systemd/system/luma-fold-boot-success.timer <<"UNIT"
[Unit]
Description=Mark the booted slot successful
[Timer]
OnBootSec=120
UNIT
cat > /run/systemd/system/luma-fold-boot-success.service <<"UNIT"
[Unit]
Description=Mark the booted slot successful
[Service]
Type=oneshot
ExecStart=/run/luma-fold/boot-success.sh
UNIT
ln -sf ../luma-fold-boot-success.timer /run/systemd/system/multi-user.target.wants/
