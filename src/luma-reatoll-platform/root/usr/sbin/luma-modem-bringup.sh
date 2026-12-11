#!/bin/sh
# Luma reatoll deterministic modem bring-up v3 (session 52, DT no-auto-boot era).
# With qcom,no-auto-boot on the modem DT node the modem does NOT auto-boot.
# This script loads qrtr_smd FIRST (modem offline = safe window), then starts
# the modem with rmtfs/tqftpserv already serving: the first instance mounts
# EFS immediately and never hits the DOG "stalled initialization" crash, so
# no crash/restart storm ever touches glink with qrtr_smd live.
# FALLBACK: if the modem is already running (DT property not in effect), run
# the v2 dance instead: wait out the first-instance crash, stop modem+cdsp,
# load qrtr_smd, restart. LAW: never load qrtr_smd while a modem crash/restart
# storm is in flight.
LOG=/var/lib/luma-bringup/modem-bringup.log
mkdir -p /var/lib/luma-bringup
exec >>"$LOG" 2>&1
echo "=== $(date -Iseconds) modem-bringup v3 start"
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
STATE=$(cat "$MODEM_RPROC/state" 2>/dev/null)
echo "modem initial state: $STATE"
if [ "$STATE" = "offline" ]; then
  # Clean path: no-auto-boot in effect, modem never started.
  modprobe qrtr_smd 2>/dev/null
  lsmod | grep -q qrtr_smd || { echo "FAIL: qrtr_smd not loaded"; exit 2; }
  echo start > "$MODEM_RPROC/state"
  count=0
  while [ $count -lt 45 ]; do
    qmicli -d qrtr://0 --uim-noop >/dev/null 2>&1 && break
    sleep 1; count=$((count+1))
  done
  echo "modem QMI reachable after ${count}s"
  [ $count -ge 45 ] && { echo "FAIL: modem QMI not reachable (clean path)"; exit 3; }
  echo "=== $(date -Iseconds) modem-bringup v3 end (clean path)"
  exit 0
fi
# Fallback path: modem auto-booted (DT property missing) -> v2 dance.
echo "modem not offline; falling back to v2 crash-window dance"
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
if [ $count -ge 45 ]; then echo "FAIL: modem QMI not reachable (fallback path)"; exit 3; fi
echo "=== $(date -Iseconds) modem-bringup v3 end (fallback path)"
