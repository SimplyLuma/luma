#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Boot a throwaway VM with an emulated USB host and device controller
# (dummy_hcd) and run one script in it as root.
#
#   run.sh ROOTFS SHARE SCRIPT [args...]
#
# ROOTFS  a directory with a Linux userland (read-only, changes go to memory)
# SHARE   a directory mounted read-write at /w in the VM
# SCRIPT  a path inside /w
#
# The host kernel is booted, so its modules must be installed. Nothing is
# loaded into or plugged into the host itself. Needs KVM and virtiofsd.
set -eu
rootfs=$1 share=$2; shift 2
kver=${KVER:-$(uname -r)} mem=${VM_MEM:-6G}
tmp=$(mktemp -d "$share/vm.XXXXXX"); trap 'kill $(jobs -p) 2>/dev/null || true; rm -rf "$tmp"' EXIT
i=$tmp/initrd; mkdir -p "$i"/{bin,mod,proc,sys,dev,root,ro,rw}
cp "$rootfs/usr/bin/busybox" "$i/bin/busybox"
n=100
for m in virtiofs overlay libcomposite usb_f_fs dummy_hcd; do
  modprobe -S "$kver" --show-depends "$m" | awk '$1=="insmod"{print $2}' | while read -r ko; do
    base=$(basename "$ko" .xz); ls "$i"/mod/*-"$base" >/dev/null 2>&1 && continue
    xz -dc "$ko" > "$i/mod/$(printf %03d $(( $(ls "$i/mod" | wc -l) )))-$base"
  done
done
printf '%q ' "$@" > "$tmp/cmd"
cat > "$i/init" <<'I'
#!/bin/busybox sh
/bin/busybox --install -s /bin
mount -t proc p /proc; mount -t sysfs s /sys; mount -t devtmpfs d /dev
for m in /mod/*; do case $m in *dummy_hcd*) insmod $m is_super_speed=${SS:-1} num=2 ;; *) insmod $m ;; esac; done
mount -t virtiofs -o ro rootfs /ro; mount -t tmpfs -o size=70% t /rw; mkdir /rw/u /rw/w
mount -t overlay -o lowerdir=/ro,upperdir=/rw/u,workdir=/rw/w o /root
mkdir -p /root/w; mount -t virtiofs share /root/w
for d in proc sys dev; do mkdir -p /root/$d; mount --move /$d /root/$d; done
mkdir -p /root/dev/shm /root/dev/pts; mount -t tmpfs t /root/dev/shm; mount -t devpts p /root/dev/pts
mount -t configfs c /root/sys/kernel/config; mount -t tmpfs t /root/run; mount -t tmpfs t /root/tmp
ip link set lo up
cat > /root/run/go <<'G'
export SYSTEMD_IGNORE_CHROOT=1 HOME=/root PATH=/usr/bin:/usr/sbin:/bin; cd /w
[ -x /usr/lib/systemd/systemd-udevd ] && { /usr/lib/systemd/systemd-udevd --daemon; udevadm trigger; udevadm settle; }
sh -c "$(cat /w/$VMTMP/cmd)"; echo $? > /w/$VMTMP/status; sync
G
chroot /root /bin/sh /run/go </root/dev/null
echo o > /root/proc/sysrq-trigger; sleep 5
I
sed -i "s|\$VMTMP|$(basename "$tmp")|g; s|\${SS:-1}|${VM_SUPERSPEED:-1}|" "$i/init"; chmod +x "$i/init"
(cd "$i" && find . | cpio -o -H newc --quiet | zstd -q -1 > "$tmp/initrd.img")
/usr/libexec/virtiofsd --socket-path="$tmp/ro.sock" --shared-dir="$rootfs" --sandbox=none --log-level=off & 
/usr/libexec/virtiofsd --socket-path="$tmp/rw.sock" --shared-dir="$share" --sandbox=none --log-level=off &
for _ in $(seq 50); do [ -S "$tmp/ro.sock" ] && [ -S "$tmp/rw.sock" ] && break; sleep .1; done
timeout "${VM_TIMEOUT:-600}" nice qemu-system-x86_64 -enable-kvm -cpu host -smp "${VM_CPUS:-4}" -m "$mem" \
  -object memory-backend-memfd,id=m,size="$mem",share=on -numa node,memdev=m \
  -kernel "/boot/vmlinuz-$kver" -initrd "$tmp/initrd.img" -append "console=ttyS0 quiet panic=-1 loglevel=3" \
  -chardev socket,id=c0,path="$tmp/ro.sock" -device vhost-user-fs-pci,chardev=c0,tag=rootfs \
  -chardev socket,id=c1,path="$tmp/rw.sock" -device vhost-user-fs-pci,chardev=c1,tag=share \
  -nic none -display none -no-reboot -serial stdio </dev/null || true
exit "$(cat "$tmp/status" 2>/dev/null || echo 99)"
