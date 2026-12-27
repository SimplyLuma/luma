#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Install Luma from its medium beside another system, on one partition and
# without a /boot of its own, in a disposable VM (never on hardware).
#
#   verify-beside-system.sh --iso ISO --repo REPO --commit COMMIT --work DIR
#                           [--firmware bios|uefi]
#
# REPO holds COMMIT, the medium's release; its own GRUB modules make the other
# system: a partition with an os-release and a BIOS GRUB that only says it
# started. Nothing is downloaded. With --firmware uefi the other system is a
# loader in the EFI system partition the installation has to leave alone.
#
# Checked: Luma starts from its own entry; an update is staged, starts from its
# own entry and keeps the right paths; an installation with the wrong paths is
# repaired by luma-boot-hidden-menu; an update that cannot start is tried three
# times, then the previous release runs again; and on BIOS Luma's menu starts
# the other system. DIR gets checks.txt, the serial logs and the disk (removed
# at the end unless LUMA_KEEP_VM=1). Needs KVM, about 13 GB in DIR and 6 GB of memory.
# ATLAS_APPEND adds installer boot options, e.g. inst.updates=.

set -euo pipefail

iso='' repo='' commit='' work='' firmware=bios
while [ "$#" -gt 0 ]; do
  case "$1" in
    --iso) iso=$(realpath "${2:?}"); shift 2 ;;
    --repo) repo=$(realpath "${2:?}"); shift 2 ;;
    --commit) commit=${2:?}; shift 2 ;;
    --work) mkdir -p "${2:?}"; work=$(realpath "$2"); shift 2 ;;
    --firmware) firmware=${2:?}; shift 2 ;;
    *) printf 'usage: %s --iso ISO --repo REPO --commit COMMIT --work DIR [--firmware bios|uefi]\n' "$0" >&2; exit 2 ;;
  esac
done
[ -n "$iso" ] && [ -n "$repo" ] && [ -n "$commit" ] && [ -n "$work" ] || { echo 'verify-beside-system: --iso, --repo, --commit and --work are required' >&2; exit 2; }
case "$firmware" in bios|uefi) ;; *) echo "unknown --firmware: $firmware" >&2; exit 2 ;; esac
for tool in qemu-system-x86_64 qemu-img xorriso ostree grub2-mkimage mke2fs mkfs.vfat mcopy sfdisk ssh ssh-keygen python3; do
  command -v "$tool" >/dev/null || { echo "verify-beside-system: $tool is missing" >&2; exit 2; }
done
cd "$work"
rm -f checks.txt ./*.serial.log monitor.sock
failures=0 pid=
marker=LUMA-GATE-OTHER-SYSTEM-STARTED
port=$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1", 0)); print(s.getsockname()[1])')

pass() { printf 'PASS  %s\n' "$1" | tee -a checks.txt; }
bad() { printf 'FAIL  %s\n' "$1" | tee -a checks.txt; failures=$((failures + 1)); }
check() { local text=$1; shift; if "$@" >>check-output.log 2>&1; then pass "$text"; else bad "$text"; fi; }
stop_vm() { if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; pid=; fi; }
finish() {
  local status=$?
  stop_vm
  [ "${LUMA_KEEP_VM:-0}" = 1 ] || rm -rf disk.qcow2 disk.raw part*.img vmlinuz initrd.img vars.fd key key.pub other
  exit "$status"
}
trap finish EXIT

# --- The disk: partition 1 is the other system, partition 2 an empty ext4. ---
rm -rf other disk.raw disk.qcow2 part1.img
mkdir -p other/tree
truncate -s 48G disk.raw
if [ "$firmware" = bios ]; then
  mkdir -p other/tree/etc other/tree/boot/grub2/i386-pc other/modules
  printf 'NAME="Gate Other System"\nPRETTY_NAME="Gate Other System"\n' >other/tree/etc/os-release
  printf 'serial --unit=0 --speed=115200\nterminal_output serial console\necho %s\nsleep 600\n' "$marker" >other/tree/boot/grub2/grub.cfg
  ostree checkout --repo="$repo" -U --subpath=/usr/lib/grub/i386-pc "$commit" other/modules/i386-pc
  grub2-mkimage -d other/modules/i386-pc -O i386-pc -p '(hd0,msdos1)/boot/grub2' -o other/tree/boot/grub2/i386-pc/core.img \
    biosdisk part_msdos ext2 normal configfile serial terminal echo sleep
  truncate -s 512M part1.img
  mke2fs -q -t ext4 -d other/tree part1.img
  printf 'label: dos\nstart=2048, size=1048576, type=83\nstart=1050624, type=83\n' | sfdisk --quiet disk.raw
else
  truncate -s 512M part1.img
  mkfs.vfat -F 32 part1.img >/dev/null
  printf '%s\n' "$marker" >other/tree/grubx64.efi
  mcopy -i part1.img -s other/tree ::/EFI
  printf 'label: gpt\nstart=2048, size=1048576, type=C12A7328-F81F-11D2-BA4B-00A0C93EC93B\nstart=1050624, type=0FC63DAF-8483-4772-8E79-3D69D8477DE4\n' | sfdisk --quiet disk.raw
  cp "${ATLAS_UEFI_VARS:-/usr/share/edk2/ovmf/OVMF_VARS.fd}" vars.fd
fi
dd if=part1.img of=disk.raw bs=1M seek=1 conv=notrunc,sparse status=none
truncate -s 46G part2.img
mke2fs -q -t ext4 -E lazy_itable_init=1 part2.img
dd if=part2.img of=disk.raw bs=1M seek=513 conv=notrunc,sparse status=none
truncate -s 48G disk.raw
rm -f part1.img part2.img
qemu-img convert -O qcow2 disk.raw disk.qcow2
rm -f disk.raw

# --- The VM. ---
start_vm() { # LOG [qemu arguments]
  local log=$1; shift
  local -a args=(-machine q35,accel=kvm -cpu host -smp 4 -m 6144 -display none -vga std -no-user-config
    -device ahci,id=ahci -drive if=none,id=disk,file=disk.qcow2,format=qcow2,cache=unsafe,discard=unmap
    -device ide-hd,drive=disk,bus=ahci.0,bootindex=1 -device virtio-rng-pci
    -netdev "user,id=net,hostfwd=tcp:127.0.0.1:$port-:22" -device virtio-net-pci,netdev=net
    -monitor unix:monitor.sock,server=on,wait=off -serial "file:$log")
  if [ "$firmware" = uefi ]; then
    args+=(-drive "if=pflash,format=raw,readonly=on,file=${ATLAS_UEFI_CODE:-/usr/share/edk2/ovmf/OVMF_CODE.fd}"
      -drive if=pflash,format=raw,file=vars.fd)
  fi
  qemu-system-x86_64 "${args[@]}" "$@" </dev/null >>qemu.log 2>&1 &
  pid=$!
}
vm_ended() { # SECONDS
  local end=$((SECONDS + $1))
  while kill -0 "$pid" 2>/dev/null; do [ "$SECONDS" -lt "$end" ] || return 1; sleep 2; done
  pid=
}
monitor() { # each argument is one command for QEMU's monitor
  python3 - "$@" <<'PY'
import socket, sys, time
monitor = socket.socket(socket.AF_UNIX)
monitor.connect("monitor.sock")
for command in sys.argv[1:]:
    monitor.sendall((command + "\n").encode())
    time.sleep(0.3)
PY
}
keys() { monitor "${@/#/sendkey }"; }
guest() {
  ssh -q -p "$port" -i key -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no \
    -o UserKnownHostsFile=/dev/null root@127.0.0.1 "$@"
}
wait_ssh() {
  local end=$((SECONDS + ${1:-300}))
  while [ "$SECONDS" -lt "$end" ]; do guest true 2>/dev/null && return 0; sleep 4; done
  return 1
}
power_off() { guest 'systemctl poweroff' 2>/dev/null || true; vm_ended 300 || { bad 'the VM did not power off'; stop_vm; }; }

# --- Install: the answers of a person who picks partition 2 for / and no /boot. ---
rm -f key key.pub
ssh-keygen -q -t ed25519 -N '' -f key
esp=
[ "$firmware" = bios ] || esp='part /boot/efi --fstype=efi --onpart=sda1 --noformat'
cat >beside.ks <<K
text
lang en_US.UTF-8
keyboard us
timezone UTC --utc
network --bootproto=dhcp --device=link --activate
$esp
part / --fstype=ext4 --onpart=sda2
# GATE-ONLY: the first boot does not unpack or download apps; it saves 5 GB here.
# A kernel panic restarts at once and is seen on the serial port.
bootloader --timeout=1 --append="panic=1 console=tty0 console=ttyS0 systemd.mask=luma-app-baseline.service systemd.mask=luma-app-baseline-fetch.service systemd.mask=luma-openh264.service"
firstboot --disable
user --name=luma-gate --lock
rootpw --lock
# GATE-ONLY: root over SSH with a per-run key.
sshkey --username=root "$(cat key.pub)"
services --enabled=sshd
poweroff
%include /usr/share/anaconda/interactive-defaults.ks
K
xorriso -osirrox on -indev "$iso" -extract /images/pxeboot/vmlinuz vmlinuz -extract /images/pxeboot/initrd.img initrd.img >/dev/null 2>&1
chmod u+w vmlinuz initrd.img
printf 'beside.ks\n' | cpio -o -H newc --quiet | gzip >>initrd.img
volid=$(blkid -o value -s LABEL "$iso")
printf 'info  installing %s beside another system (%s)\n' "$commit" "$firmware" | tee -a checks.txt
start_vm install.serial.log -drive "if=none,id=medium,file=$iso,format=raw,readonly=on,media=cdrom" -device ide-cd,drive=medium,bus=ahci.1 \
  -kernel vmlinuz -initrd initrd.img -no-reboot \
  -append "inst.stage2=hd:LABEL=$volid inst.ks=file:/beside.ks inst.text console=ttyS0 inst.notmux ${ATLAS_APPEND:-}"
if vm_ended 3600; then pass 'the installation finished'; else bad 'the installation did not finish'; exit 1; fi

# --- Luma's own entry. ---
right_paths='! grep -hE "^(linux|initrd) " /boot/loader/entries/*.conf | grep -vqE "^(linux|initrd) /boot/ostree/" && test "$(ostree config --repo=/ostree/repo get sysroot.bootprefix)" = true'
start_vm first.serial.log
if wait_ssh; then pass "Luma starts from its own entry"; else bad "Luma does not start from its own entry"; exit 1; fi
check '/boot is part of the root file system' guest 'test "$(stat -c %d /boot)" = "$(stat -c %d /sysroot)"'
check "it was started by Luma's GRUB" guest 'grep -Eq "^BOOT_IMAGE=\(hd0,[a-z]+2\)/boot/ostree/" /proc/cmdline'
check 'the boot entries name /boot, and OSTree keeps doing so' guest "$right_paths"
if [ "$firmware" = bios ]; then
  check "the other system is in Luma's menu" guest "grep -q \"^menuentry 'Gate Other System'\" /boot/grub2/custom.cfg"
else
  check "the other system's loader is untouched" guest "grep -qx $marker /boot/efi/EFI/grubx64.efi"
  check 'UEFI needs no entries for other systems' guest 'test ! -e /boot/grub2/custom.cfg'
fi

# --- An installation from before the fix. ---
guest 'unshare -m bash -c "mount -o remount,rw /sysroot; mount -o remount,rw /boot; ostree config --repo=/ostree/repo unset sysroot.bootprefix; sed -i -E \"s#^(linux|initrd) /boot/#\\1 /#\" /boot/loader/entries/*.conf"' || bad 'the old state could not be made'
check 'the old, wrong state is there to repair' guest 'grep -q "^linux /ostree/" /boot/loader/entries/*.conf'
check 'luma-boot-hidden-menu runs' guest 'systemctl restart luma-boot-hidden-menu.service'
check 'it repaired the boot entries' guest "$right_paths"

# --- An update that cannot start: three tries, then the previous release. ---
# Nothing unmounts /boot here at shutdown, so the units that arm the boot
# counter in ExecStop= must be stopped by final.target. 1: it cannot go on.
broken_update() {
  local panics end
  check 'greenboot judged the update healthy' guest 'for _ in $(seq 1 100); do
    systemctl is-active -q greenboot-healthcheck.service && ! grub2-editenv list | grep -q ^boot_counter= && exit 0; sleep 3; done; exit 1'
  guest 'bash -s' >>check-output.log 2>&1 <<'G' || { bad 'the broken update could not be staged'; return 0; }
set -e
d=$(mktemp -d /var/tmp/gate-broken.XXXXXX)
mkdir -p "$d/usr/lib/systemd"
printf '#!/usr/bin/sh\nexit 1\n' >"$d/usr/lib/systemd/systemd"
find "$d" -exec chmod 0755 {} +
# No SELinux labels: relabelling the tree takes minutes, and this release ends
# before a policy is loaded.
unshare -m bash -ec "mount -o remount,rw /sysroot
  ostree commit --repo=/ostree/repo -b gate/broken --tree=ref=gate/update --tree=dir=$d --bootable --add-metadata-string=version=gate-broken
  ostree admin deploy --stage --os=luma gate/broken"
G
  guest 'systemctl reboot' 2>/dev/null || true
  # Up again with panics behind it; five tries without a rollback are enough.
  end=$((SECONDS + 420)) panics=0
  while [ "$SECONDS" -lt "$end" ]; do
    panics=$(grep -ac 'Attempted to kill init' update.serial.log || true)
    [ "$panics" -lt 5 ] || break
    if [ "$panics" -gt 0 ] && guest true 2>/dev/null; then break; fi
    sleep 3
  done
  check "a broken update is tried three times (tried $panics times)" test "$panics" = 3
  if [ "$panics" -ge 5 ]; then bad 'the previous release does not come back'; return 1; fi
  check 'then the previous release runs and is the default' guest 'for _ in $(seq 1 40); do
    status=$(ostree admin status)
    printf "%s\n" "$status" | head -n 1 | grep -q "^\*" && printf "%s\n" "$status" | grep -A1 "^\*" | grep -q "Version: gate-update" && exit 0; sleep 3; done; exit 1'
  return 0
}

# --- An update: a new deployment, finalized when the computer goes down. ---
guest 'bash -s' >>check-output.log 2>&1 <<'G' || bad 'the update could not be staged'
set -e
booted=$(ostree admin status | awk '/^\*/ { print $3; exit }')
unshare -m bash -ec "mount -o remount,rw /sysroot
  ostree commit --repo=/ostree/repo -b gate/update --tree=ref=${booted%.*} --bootable --add-metadata-string=version=gate-update
  ostree admin deploy --stage --os=luma gate/update"
G
power_off
start_vm update.serial.log
if wait_ssh; then
  check 'the update starts from its own entry' guest 'ostree admin status | grep -A1 "^\*" | grep -q "Version: gate-update"'
  check 'the update kept the right paths' guest "$right_paths"
  entries=$(guest 'ls /boot/loader/entries/*.conf | wc -l')
  if broken_update; then power_off; else stop_vm; fi
else
  bad 'the updated system does not start from its own entry'
  stop_vm
  entries=2
fi

# --- The other system, through Luma's menu (it stays open once a key is pressed). ---
if [ "$firmware" = bios ]; then
  found=no
  for try in 1 2 3; do
    rm -f monitor.sock
    start_vm other.serial.log
    until [ -S monitor.sock ]; do sleep 0.2; done
    # Harmless before the menu and on its first line; stops the countdown.
    for _ in $(seq 1 $((8 + try * 6))); do keys up; done
    down=()
    for _ in $(seq 1 "$entries"); do down+=(down); done
    monitor "screendump $work/other-menu-$try.ppm"
    keys "${down[@]}" ret
    for _ in $(seq 1 20); do grep -aq "$marker" other.serial.log && { found=yes; break; }; sleep 1; done
    [ "$found" = yes ] || monitor "screendump $work/other-failed-$try.ppm"
    stop_vm
    [ "$found" = no ] || break
  done
  check "Luma's menu starts the other system" test "$found" = yes
fi

if [ "$failures" -eq 0 ]; then echo 'verify-beside-system: pass' | tee -a checks.txt; else echo "verify-beside-system: $failures failed" | tee -a checks.txt; exit 1; fi
