#!/bin/sh
# Luma reatoll deterministic modem bring-up v2 (session 52).
# LAW: never load qrtr_smd while modem/cdsp remoteprocs are running.
# LAW 2: the modem's FIRST instance after a cold boot always hits one benign
# fatal crash ~55-80s in (stalled init, same on nura). If qrtr_smd is loaded
# when that crash fires, the crash/restart QRTR storm wedges glink and resets
# the phone. So: WAIT for that first crash to pass BEFORE loading qrtr_smd.
LOG=/var/lib/luma-bringup/modem-bringup.log
mkdir -p /var/lib/luma-bringup
exec >>"$LOG" 2>&1
echo "=== $(date -Iseconds) modem-bringup v2 start"
MODEM_RPROC=""
CDSP_RPROC=""
for r in /sys/class/remoteproc/remoteproc*; do
  n=$(cat "$r/name" 2>/dev/null)
  case "$n" in
    modem) MODEM_RPROC="$r" ;;
    cdsp)  CDSP_RPROC="$r" ;;
  esac
done
echo "modem=$MODEM_RPROC cdsp=$CDSP_RPROC"
[ -z "$MODEM_RPROC" ] && { echo "FAIL: no modem remoteproc"; exit 1; }
# Phase 1: wait for the modem's first-instance crash to fire and be handled
# (remoteproc auto-restarts it). Timeout 180s; proceed anyway if no crash.
waited=0
while [ $waited -lt 180 ]; do
  if dmesg 2>/dev/null | grep -q "handling crash.*in modem"; then
    echo "first-instance crash observed after ${waited}s; letting restart settle"
    sleep 10
    break
  fi
  sleep 5; waited=$((waited+5))
done
[ $waited -ge 180 ] && echo "no first-instance crash within 180s, proceeding"
# Phase 2: the proven dance - stop remoteprocs, load qrtr_smd, start modem
echo stop > "$MODEM_RPROC/state" 2>/dev/null
[ -n "$CDSP_RPROC" ] && echo stop > "$CDSP_RPROC/state" 2>/dev/null
sleep 1
modprobe qrtr_smd || { echo "FAIL: modprobe qrtr_smd"; exit 2; }
sleep 1
echo start > "$MODEM_RPROC/state"
count=0
while [ $count -lt 45 ]; do
  qmicli -d qrtr://0 --uim-noop >/dev/null 2>&1 && break
  sleep 1; count=$((count+1))
done
echo "modem QMI reachable after ${count}s"
[ -n "$CDSP_RPROC" ] && echo start > "$CDSP_RPROC/state" 2>/dev/null
if [ $count -ge 45 ]; then echo "FAIL: modem QMI not reachable"; exit 3; fi
echo "=== $(date -Iseconds) modem-bringup v2 end"
