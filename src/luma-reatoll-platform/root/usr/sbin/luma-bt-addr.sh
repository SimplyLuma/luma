#!/bin/sh
# Luma reatoll: WCN3990 BT comes up HCI_UNCONFIGURED (zero BD address from the
# distro crnv21.bin NVM template) and is then invisible to bluez (mgmt hides
# unconfigured controllers). Set the public address (same placeholder nura used)
# before bluetoothd starts. Idempotent: skips if a controller is already listed.
# Hardened: every btmgmt call is timeout-wrapped so this can never block boot.
i=0
while [ $i -lt 30 ] && [ ! -e /sys/class/bluetooth/hci0 ]; do
  sleep 1
  i=$((i+1))
done
[ -e /sys/class/bluetooth/hci0 ] || exit 0
n=0
while [ $n -lt 3 ]; do
  if timeout 5 btmgmt info 2>/dev/null | grep -q "Index list with 0 items"; then
    timeout 5 btmgmt --index 0 public-addr 02:00:F6:12:45:11 && break
    sleep 3
  else
    break
  fi
  n=$((n+1))
done
exit 0
