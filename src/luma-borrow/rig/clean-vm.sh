#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# One untouched VM of a nightly for the packages and borrow-try.sh: clean-vm.sh new | up | down | root CMD | put DIR | keys KEY... | shot FILE | rm
# $V: base.qcow2 (a link, only ever read), base.vars, key
V=${V:-/srv/ssd-build/borrow-c/try}; cd "$V" || exit 1; P=2311
ssh_() { timeout "${T:-120}" ssh -i key -p $P -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5 root@127.0.0.1 "$@"; }
c=$1; shift
case $c in
  new) rm -f d.qcow2 vars.fd; qemu-img create -q -f qcow2 -F qcow2 -b "$V/base.qcow2" d.qcow2; cp base.vars vars.fd ;;
  up) kill -0 "$(cat pid 2>/dev/null)" 2>/dev/null || nice -n 5 qemu-system-x86_64 -name borrow-try -M q35,accel=kvm,smm=on -cpu host -smp 4 -m 4G -global driver=cfi.pflash01,property=secure,value=off \
      -drive if=pflash,format=raw,readonly=on,file=/usr/share/edk2/ovmf/OVMF_CODE.fd -drive if=pflash,format=raw,file=vars.fd -drive file=d.qcow2,if=virtio,format=qcow2,cache=unsafe,discard=unmap \
      -netdev user,id=n,hostfwd=tcp:127.0.0.1:$P-:22 -device virtio-net-pci,netdev=n -device virtio-vga -device virtio-tablet-pci -device virtio-keyboard-pci -display none \
      -serial file:serial.log -qmp unix:qmp,server,nowait -daemonize -pidfile pid </dev/null || exit 1
      [ -n "${NOWAIT:-}" ] || for _ in $(seq 90); do T=8 ssh_ true </dev/null 2>/dev/null && exit 0; sleep 2; done; [ -n "${NOWAIT:-}" ] ;;
  down) T=15 ssh_ poweroff </dev/null; for _ in $(seq 40); do kill -0 "$(cat pid)" 2>/dev/null || break; sleep 1; done; kill "$(cat pid)" 2>/dev/null; rm -f pid ;;
  root) ssh_ "$@" </dev/null ;;
  put) tar c -C "$1" . | ssh_ "rm -rf /home/borrow-try; mkdir -p /home/borrow-try; tar x -C /home/borrow-try; ls /home/borrow-try" ;;
  keys|shot) for a in "$@"; do [ $c = shot ] && python3 "$(dirname "$0")/qmp.py" "$V/qmp" shot "$a" || python3 "$(dirname "$0")/qmp.py" "$V/qmp" key "$a"; done ;;
  rm) kill "$(cat pid)" 2>/dev/null; sleep 1; rm -f d.qcow2 vars.fd pid qmp serial.log ;;
esac
