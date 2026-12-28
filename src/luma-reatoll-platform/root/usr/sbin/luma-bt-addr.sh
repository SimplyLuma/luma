#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Configure the WCN3990 with a runtime-local, locally administered unicast
# address before bluetoothd starts. No fixed or donor address is shipped.
# The address is generated once from /dev/urandom and reused from a mode-0600
# file under /var so pairing remains stable across reboots. An administrator
# can pre-provision that file with another locally administered unicast value.
# Invalid input and every btmgmt failure are fatal and never print the address.

set -u
umask 077

BTMGMT=${BTMGMT:-btmgmt}
SLEEP=${SLEEP:-sleep}
HCI_SYSFS=${LUMA_BT_ADDR_HCI_SYSFS:-/sys/class/bluetooth/hci0}
STATE_DIR=${LUMA_BT_ADDR_STATE_DIR:-/var/lib/luma-bt-addr}
ADDRESS_FILE=$STATE_DIR/address

fail() {
  echo "luma-bt-addr: $*" >&2
  exit 1
}

valid_address() {
  check_addr=$1
  printf '%s
' "$check_addr" | grep -Eq '^([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}$' || return 1
  check_first=${check_addr%%:*}
  check_dec=$(printf '%d' "0x$check_first" 2>/dev/null) || return 1
  [ $((check_dec & 1)) -eq 0 ] && [ $((check_dec & 2)) -eq 2 ]
}

i=0
while [ "$i" -lt 30 ] && [ ! -e "$HCI_SYSFS" ]; do
  "$SLEEP" 1
  i=$((i+1))
done
[ -e "$HCI_SYSFS" ] || fail "controller did not appear after 30 seconds"

if [ -f "$ADDRESS_FILE" ]; then
  addr=$(head -n 1 "$ADDRESS_FILE" | tr 'A-F' 'a-f')
  valid_address "$addr" || fail "stored address is not locally administered unicast"
else
  mkdir -p "$STATE_DIR" || fail "cannot create runtime state directory"
  chmod 0700 "$STATE_DIR" || fail "cannot protect runtime state directory"
  set -- $(od -An -N6 -tu1 /dev/urandom | tr -s ' ')
  [ "$#" -eq 6 ] || fail "could not read six random bytes"
  first=$1
  shift
  # Set the locally administered bit and clear the multicast bit.
  first=$(( (first | 2) & 254 ))
  addr=$(printf '%02x:%02x:%02x:%02x:%02x:%02x' "$first" "$1" "$2" "$3" "$4" "$5")
  valid_address "$addr" || fail "generated address failed validation"
  printf '%s
' "$addr" > "$ADDRESS_FILE.tmp" || fail "cannot write runtime address"
  chmod 0600 "$ADDRESS_FILE.tmp" || fail "cannot protect runtime address"
  mv "$ADDRESS_FILE.tmp" "$ADDRESS_FILE" || fail "cannot commit runtime address"
fi

n=0
while [ "$n" -lt 3 ]; do
  if timeout 5 "$BTMGMT" --index 0 public-addr "$addr" >/dev/null 2>&1; then
    exit 0
  fi
  n=$((n+1))
  if [ "$n" -lt 3 ]; then
    "$SLEEP" 3
  fi
done
fail "btmgmt rejected the runtime-local address after 3 attempts"
