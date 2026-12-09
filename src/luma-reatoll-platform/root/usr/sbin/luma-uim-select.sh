#!/bin/sh
# Luma reatoll UIM selection - provisions the primary GW SIM session at boot
# (pattern from postmarketOS msm-modem-uim-selection + nura msm-modem-uim-selection)
LOG=/var/lib/luma-bringup/uim-select.log
mkdir -p /var/lib/luma-bringup
exec >>"$LOG" 2>&1
echo "=== $(date -Iseconds) uim-select start"
QMI="qmicli -d qrtr://0"
count=0
while [ $count -lt 45 ]; do
  if $QMI --uim-noop >/dev/null 2>&1; then break; fi
  sleep 1; count=$((count+1))
done
echo "modem reachable after ${count}s"
if ! $QMI --uim-noop >/dev/null 2>&1; then echo "FAIL: no modem"; exit 1; fi
count=0
CARDS=""
while [ $count -lt 15 ]; do
  CARDS=$($QMI --uim-get-card-status 2>&1)
  if echo "$CARDS" | grep -Fq "Card state: 'present'"; then break; fi
  sleep 1; count=$((count+1))
done
echo "$CARDS" | grep -E "Primary GW|Card state|Application state|PIN1 state" | head -6
if ! echo "$CARDS" | grep -Fq "Card state: 'present'"; then echo "FAIL: no SIM present"; exit 2; fi
if ! echo "$CARDS" | grep -Eq "Primary GW:.*session doesn't exist"; then
  echo "session already selected, deactivating first"
  $QMI --uim-change-provisioning-session="activate=no,session-type=primary-gw-provisioning"
fi
SLOT=$(echo "$CARDS" | grep "Card state: 'present'" -m1 -B1 | head -n1 | cut -c7-7)
AID=$(echo "$CARDS" | grep "usim (2)" -m1 -A3 | tail -n1 | awk "{print \$1}")
echo "selecting AID=$AID on slot=$SLOT"
if [ -z "$AID" ] || [ -z "$SLOT" ]; then echo "FAIL: could not parse slot/AID"; exit 3; fi
$QMI --uim-change-provisioning-session="slot=$SLOT,activate=yes,session-type=primary-gw-provisioning,aid=$AID"
echo "provisioning done rc=$?"
sleep 3
$QMI --uim-get-card-status 2>&1 | grep -E "Primary GW|Application state|PIN1 state" | head -4
echo "=== $(date -Iseconds) uim-select end"
