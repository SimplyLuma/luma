#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Two Luma computers in two VMs with a line between them: real sign-in, SELinux enforcing, a compositor that asks for the
# setgid group, luma-hop-auth, Connect Sync against its tests' Hub, luma-borrow-view.
#   vms.sh up | install | account | line clean|cut|slow MS | do pc|surface CMD (as the person) | root pc|surface CMD
#          | shot pc|surface FILE | down
# Needs in $V: key, base.qcow2 (a Luma image, only read), share/ (rpm/*.rpm, files/ laid over /, sync-tests/).
set -u
V=${V:-/srv/ssd-build/borrow-c/vm}; cd "$V" || exit 1
port() { [ "$1" = pc ] && echo 2301 || echo 2302; }
ip() { [ "$1" = pc ] && echo 10.77.0.1 || echo 10.77.0.2; }
root() { m=$1; shift; timeout "${T:-120}" ssh -i key -p "$(port "$m")" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=5 root@127.0.0.1 "$@" </dev/null; }
person() { m=$1; shift; root "$m" "runuser -u tester -- env XDG_RUNTIME_DIR=/run/user/1000 DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus WAYLAND_DISPLAY=wayland-0 HOME=/home/tester $(printf '%q ' "$@")"; }

case "${1:-}" in
  up)
    for m in pc surface; do
      mkdir -p $m; [ -f $m/pid ] && kill -0 "$(cat $m/pid)" 2>/dev/null && continue
      [ -f $m/d.qcow2 ] || qemu-img create -q -f qcow2 -F qcow2 -b "$V/base.qcow2" $m/d.qcow2
      [ -f $m/vars.fd ] || cp /usr/share/edk2/ovmf/OVMF_VARS.fd $m/vars.fd
      if [ $m = pc ]; then n=1 p=2303 far=2305; else n=2 p=2304 far=2306
        [ -f wire.pid ] && kill -0 "$(cat wire.pid)" 2>/dev/null || { python3 "$(dirname "$0")/wire.py" "$V/delay" </dev/null >/dev/null 2>&1 & echo $! > wire.pid; sleep .5; }; fi
      nice -n 5 qemu-system-x86_64 -name borrow-c-$m -M q35,accel=kvm -cpu host -smp "${CPUS:-2}" -m "${MEM:-2G}" \
        -drive if=pflash,format=raw,readonly=on,file=/usr/share/edk2/ovmf/OVMF_CODE.fd -drive if=pflash,format=raw,file=$m/vars.fd \
        -drive file=$m/d.qcow2,if=virtio,format=qcow2,cache=unsafe \
        -netdev user,id=n,hostfwd=tcp:127.0.0.1:$(port $m)-:22 -device virtio-net-pci,netdev=n,mac=52:54:00:77:01:0$n \
        -netdev dgram,id=p,local.type=inet,local.host=127.0.0.1,local.port=$p,remote.type=inet,remote.host=127.0.0.1,remote.port=$far -device virtio-net-pci,netdev=p,mac=52:54:00:77:02:0$n \
        -virtfs local,path="$V/share",mount_tag=w,security_model=none,readonly=on \
        -device virtio-vga -device virtio-tablet-pci -device virtio-keyboard-pci -display none \
        -audiodev none,id=a -device intel-hda -device hda-output,audiodev=a \
        -serial file:$m/serial.log -qmp unix:$m/qmp,server,nowait -daemonize -pidfile $m/pid </dev/null || exit 1
    done
    for m in pc surface; do
      for _ in $(seq 60); do T=8 root $m true 2>/dev/null && break; sleep 2; done
      root $m "hostnamectl hostname $m; nmcli -t c delete line >/dev/null 2>&1; i=\$(ip -o link | grep 52:54:00:77:02 | cut -d: -f2 | tr -d ' '); nmcli -t c add type ethernet con-name line ifname \$i ipv4.method manual ipv4.addresses $(ip $m)/24 ipv6.method link-local >/dev/null; nmcli -t c up line >/dev/null; echo \$i > /run/line; echo $m: \$i \$(getenforce) \$(rpm -q mutter gnome-shell)" || exit 1
    done ;;
  install)
    for m in pc surface; do T=300 root $m "mkdir -p /var/w; mountpoint -q /var/w || mount -t 9p -o trans=virtio,version=9p2000.L,ro,msize=512000 w /var/w; bash /var/w/install.sh"; done ;;
  account)
    person pc python3 /var/w/joined.py hub; person surface python3 /var/w/joined.py door; sleep 2
    person pc python3 /var/w/joined.py first && T=200 person surface python3 /var/w/joined.py second "$(person pc cat /home/tester/.rig/words)" ;;
  line)
    # The image has no tc: `slow MS` delays the cable itself, each way; lost packets are rig.sh's business.
    [ "${2:-}" = slow ] && { echo "${3:-0}" > "$V/delay"; sleep .6; exit; }
    for m in pc surface; do
      case ${2:-} in clean) q=true ;; cut) q="nft add table inet rig; nft add chain inet rig in '{ type filter hook input priority -300; }'; nft add rule inet rig in iifname \$i drop" ;; *) exit 2 ;; esac
      root $m "i=\$(cat /run/line); nft delete table inet rig 2>/dev/null; $q" || exit 1
    done ;;
  do) shift; person "$@" ;;
  root) shift; root "$@" ;;
  shot) python3 "$(dirname "$0")/qmp.py" "$V/$2/qmp" shot "$3" ;;
  hands) m=$2; shift 2; python3 "$(dirname "$0")/qmp.py" "$V/$m/qmp" "$@" ;;
  down) for m in pc surface; do [ -f $m/pid ] && { T=15 root $m poweroff; sleep 5; kill "$(cat $m/pid)" 2>/dev/null; rm -f $m/pid; }; done; [ -f wire.pid ] && kill "$(cat wire.pid)" 2>/dev/null; rm -f wire.pid; true ;;
  *) sed -n 3,9p "$0"; exit 2 ;;
esac
