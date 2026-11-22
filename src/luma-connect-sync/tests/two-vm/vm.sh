#!/bin/bash
# vm.sh WORKDIR start NAME PORT [BASE] | stop NAME | ssh NAME CMD... | tunnel NAME HUBPORT
# Each VM is a qcow2 overlay of base.qcow2 (or BASE), with SSH on 127.0.0.1:PORT.
set -euo pipefail
work=$1 action=$2 name=$3
port() { cat "$work/$name.port"; }
case "$action" in
start)
  p=$4 base=${5:-$work/base.qcow2}
  [ -f "$work/$name.qcow2" ] || qemu-img create -q -f qcow2 -b "$base" -F qcow2 "$work/$name.qcow2"
  # firmware.env (written after the install): CODE=<OVMF code file> CODE_FORMAT= VARS=<base vars copy> VARS_FORMAT=
  . "$work/firmware.env"
  [ -f "$work/$name.vars" ] || cp "$VARS" "$work/$name.vars"
  echo "$p" > "$work/$name.port"
  systemd-run --unit="connect-sync-vm-$name" --collect -p KillMode=mixed -- nice -n 10 qemu-system-x86_64 -name "connect-sync-$name" \
    -machine q35,accel=kvm -cpu host -smp 4 -m 4096 \
    -drive if=pflash,format="$CODE_FORMAT",readonly=on,file="$CODE" \
    -drive if=pflash,format="$VARS_FORMAT",file="$work/$name.vars" \
    -drive file="$work/$name.qcow2",if=virtio,format=qcow2,cache=unsafe,discard=unmap \
    -netdev user,id=n0,hostfwd=tcp:127.0.0.1:"$p"-:22 -device virtio-net-pci,netdev=n0 \
    -device virtio-vga -display none -vnc "127.0.0.1:$((p - 41500 + 70))" \
    -device qemu-xhci -device usb-tablet -object rng-random,id=rng0,filename=/dev/urandom -device virtio-rng-pci,rng=rng0 \
    -serial file:"$work/$name.serial.log"
  ;;
stop) systemctl stop "connect-sync-vm-$name" "connect-sync-tunnel-$name" 2>/dev/null || true ;;
ssh) shift 3; exec ssh -q -p "$(port)" -i "$work/key" -o BatchMode=yes -o ConnectTimeout=10 -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR root@127.0.0.1 "$@" ;;
tunnel)
  # The VM reaches the local Hub as http://127.0.0.1:3100 (plain http only to its own loopback).
  systemctl stop "connect-sync-tunnel-$name" 2>/dev/null || true
  systemd-run --unit="connect-sync-tunnel-$name" --collect -p Restart=always -p RestartSec=5 -- ssh -N -p "$(port)" -i "$work/key" -o BatchMode=yes \
    -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -R "3100:127.0.0.1:$4" root@127.0.0.1
  ;;
esac
