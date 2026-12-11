#!/bin/sh
# Luma reatoll deterministic modem bring-up v4 (session 57).
# v3 lost the udev-coldplug race once (2026-12-11): the remoteprocs
# register ~1s AFTER this script runs -> "FAIL: no modem remoteproc"
# -> qrtr_smd never loads -> the auto-booting modem hits the DOG
# stalled-init crash storm (one crash every ~40s, recovery loops) and
# the ADSP boots without QRTR -> no apr_audio_svc -> no soundcard, no
# wifi pinctrl supplier, no modem in ModemManager.
# v4 laws:
#  1. WAIT for remoteproc registration (up to 60s) before anything.
#  2. If the modem is already running (auto-boot DT), stop it FIRST
#     (ends any crash storm, protects the EFS age pair), then load
#     qrtr_smd in the safe offline window, then start it. Never wait
#     for a crash to happen.
#  3. qrtr_smd is also loaded at sysinit by luma-qrtr-smd.service
#     (Before=luma-adsp-start) so the ADSP never boots without QRTR.
# LAW: never load qrtr_smd while a modem crash/restart storm is in
# flight (the stop above ends the storm first).
LOG=/var/lib/luma-bringup/modem-bringup.log
mkdir -p /var/lib/luma-bringup
exec >>"$LOG" 2>&1
echo "=== $(date -Iseconds) modem-bringup v4 start"
MODEM_RPROC=""
CDSP_RPROC=""
waited=0
while [ $waited -lt 60 ]; do
  for r in /sys/class/remoteproc/remoteproc*; do
    n=$(cat "$r/name" 2>/dev/null)
    case "$n" in
      modem) MODEM_RPROC="$r" ;;
      cdsp)  CDSP_RPROC="$r" ;;
    esac
  done
  [ -n "$MODEM_RPROC" ] && break
  sleep 1; waited=$((waited+1))
done
echo "modem=$MODEM_RPROC cdsp=$CDSP_RPROC (registration wait ${waited}s)"
[ -z "$MODEM_RPROC" ] && { echo "FAIL: no modem remoteproc after 60s"; exit 1; }
STATE=$(cat "$MODEM_RPROC/state" 2>/dev/null)
echo "modem initial state: $STATE"
if [ "$STATE" != "offline" ]; then
  # Auto-boot in effect: stop the modem now (before the first DOG crash
  # whenever we win that race) so qrtr_smd loads in a safe window.
  echo stop > "$MODEM_RPROC/state" 2>/dev/null
  sleep 3
  echo "modem after stop: $(cat "$MODEM_RPROC/state" 2>/dev/null)"
fi
modprobe qrtr_smd 2>/dev/null
lsmod | grep -q qrtr_smd || { echo "FAIL: qrtr_smd not loaded"; exit 2; }
echo start > "$MODEM_RPROC/state"
count=0
while [ $count -lt 45 ]; do
  qmicli -d qrtr://0 --uim-noop >/dev/null 2>&1 && break
  sleep 1; count=$((count+1))
done
if [ $count -ge 45 ]; then
  # Second chance: the modem may have booted before qrtr_smd was up.
  echo "QMI unreachable after first start; cycling the modem once more"
  echo stop > "$MODEM_RPROC/state" 2>/dev/null
  sleep 3
  echo start > "$MODEM_RPROC/state"
  count=0
  while [ $count -lt 45 ]; do
    qmicli -d qrtr://0 --uim-noop >/dev/null 2>&1 && break
    sleep 1; count=$((count+1))
  done
fi
echo "modem QMI reachable after ${count}s"
[ $count -ge 45 ] && { echo "FAIL: modem QMI not reachable"; exit 3; }
echo "=== $(date -Iseconds) modem-bringup v4 end"
exit 0
