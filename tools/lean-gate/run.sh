#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# The whole gate on one installed nightly: run.sh DISK.qcow2 SSH-KEY OUT-DIR [LAST.json]
# DISK is an installation (one person, root reachable with the key) that is only read: everything is written to an
# overlay in OUT-DIR, about 7 GB, removed at the end. Needs KVM, 6 GB of free memory, port 2470 (PORT=) and about 45
# minutes in which nothing else heavy runs here. Ends 1 when a figure is over its budget.
set -euo pipefail
disk=$(realpath "$1") key=$(realpath "$2") out=$(realpath -m "$3") last=${4:+$(realpath "$4")}
here=$(dirname "$(realpath "$0")") port=${PORT:-2470}
mkdir -p "$out"; cd "$out"
ssh=(ssh -i "$key" -p "$port" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=20 -o ServerAliveInterval=10 root@127.0.0.1)
guest() { "${ssh[@]}" "$@" </dev/null; }
pid=
stop() { [ -n "$pid" ] && kill "$pid" 2>/dev/null && wait "$pid" 2>/dev/null; rm -f -- "$out/disk.qcow2" "$out/vars.fd"; }
trap stop EXIT
start() {
  qemu-system-x86_64 -name lean-gate -M q35,accel=kvm -cpu host -smp 2 -m 4096 \
    -drive if=pflash,format=raw,readonly=on,file=/usr/share/edk2/ovmf/OVMF_CODE.fd -drive if=pflash,format=raw,file=vars.fd \
    -drive file=disk.qcow2,if=virtio,format=qcow2,cache=none,aio=native,discard=unmap,throttling.bps-read=262144000,throttling.bps-write=125829120,throttling.iops-read=8000,throttling.iops-write=4000 \
    -netdev "user,id=n,restrict=on,hostfwd=tcp:127.0.0.1:$port-:22" -device virtio-net-pci,netdev=n \
    -device virtio-vga,xres=1920,yres=1080 -device virtio-tablet-pci -device virtio-keyboard-pci -device virtio-rng-pci \
    -audiodev none,id=a -device intel-hda -device hda-duplex,audiodev=a \
    -display none -serial file:serial.log >qemu.log 2>&1 </dev/null &
  pid=$!
}
answers() { for _ in $(seq 100); do guest true 2>/dev/null && return; kill -0 "$pid"; sleep 5; done; echo "lean-gate: the guest does not answer" >&2; exit 1; }
{ date -u +%FT%TZ; uptime; ps -eo pcpu,args --sort=-pcpu | head -8 | cut -c1-120; } >beside.txt
qemu-img create -q -f qcow2 -F qcow2 -b "$disk" disk.qcow2
cp /usr/share/edk2/ovmf/OVMF_VARS.fd vars.fd
start; answers
# The first start sets the apps up; it is over when systemd says so.
guest 'systemctl is-system-running --wait >/dev/null; person=$(getent passwd 1000 | cut -d: -f1); home=$(getent passwd 1000 | cut -d: -f6)
  sed -i "s/^\[daemon\]/[daemon]\nAutomaticLoginEnable=True\nAutomaticLogin=$person/" /etc/gdm/custom.conf
  install -d -o 1000 -g 1000 "$home/.config" "$home/.local/state/luma-setup"
  printf yes >"$home/.config/gnome-initial-setup-done"; printf done >"$home/.local/state/luma-setup/welcome-done"
  chown -R 1000:1000 "$home/.config" "$home/.local"; restorecon -R "$home"; sync'
# The person's first sign-in is another thing than every later one: once before the measurement.
guest 'systemctl --no-block reboot' || true; sleep 20; answers; guest 'systemctl is-system-running --wait >/dev/null' || true; sleep 60
status=0
python3 "$here/lean-gate.py" measure --ssh "${ssh[*]}" --out now.json
python3 "$here/lean-gate.py" check now.json ${last:+--base "$last"} | tee verdict.txt || status=$?
{ date -u +%FT%TZ; uptime; } >>beside.txt
guest 'systemctl --no-block poweroff' || true
for _ in $(seq 60); do kill -0 "$pid" 2>/dev/null || break; sleep 1; done
exit "$status"
