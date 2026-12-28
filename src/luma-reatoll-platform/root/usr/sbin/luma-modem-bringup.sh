#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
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
#
# H4/QRTR remediation: the two QMI reachability waits below used up to
# 45 + 45 qmicli invocations at 1 Hz (each opens and closes two QRTR
# sockets -> a DEL_CLIENT broadcast per close). The unit is a oneshot
# without Restart=, so this was a one-time boot burst rather than the
# sustained flood proven for luma-uim-select - but it is the same churn
# class, so both waits now use bounded capped backoff: at most 6
# invocations per wait over <= 62 s (sleeps 2, 4, 8, 16, 32), ~7x fewer
# probes in the modem-unreachable case, with a slightly longer total
# window so slow modems keep their chance. The remoteproc registration
# wait is sysfs-only (no QRTR sockets) and is unchanged.
# LUMA_BRINGUP_LOG_DIR / LUMA_REMOTEPROC_SYSFS override the log dir and
# the remoteproc sysfs dir (defaults unchanged) so the synthetic tests in
# devices/realme/reatoll/tests/ can run unprivileged.
LOG_DIR=${LUMA_BRINGUP_LOG_DIR:-/var/lib/luma-bringup}
REMOTEPROC_SYSFS=${LUMA_REMOTEPROC_SYSFS:-/sys/class/remoteproc}
mkdir -p "$LOG_DIR"
exec >>"$LOG_DIR/modem-bringup.log" 2>&1
echo "=== $(date -Iseconds) modem-bringup v4 start"
MODEM_RPROC=""
CDSP_RPROC=""
waited=0
while [ $waited -lt 60 ]; do
  for r in "$REMOTEPROC_SYSFS"/remoteproc*; do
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

# qmi_wait <attempts>: poll `qmicli -d qrtr://0 --uim-noop` with capped
# exponential backoff (sleeps 2, 4, 8, 16, 32 s). Sets QMI_WAIT_USED to the
# number of invocations made; returns 0 when QMI became reachable, 1 when
# the attempt budget is exhausted. Bounded: no 1 Hz probe loop.
QMI_WAIT_USED=0
qmi_wait() {
  qw_attempts=$1
  qw_n=1
  qw_delay=2
  QMI_WAIT_USED=0
  while [ "$qw_n" -le "$qw_attempts" ]; do
    QMI_WAIT_USED=$qw_n
    if qmicli -d qrtr://0 --uim-noop >/dev/null 2>&1; then
      return 0
    fi
    if [ "$qw_n" -lt "$qw_attempts" ]; then
      sleep "$qw_delay"
      qw_delay=$((qw_delay * 2))
      [ "$qw_delay" -gt 32 ] && qw_delay=32
    fi
    qw_n=$((qw_n + 1))
  done
  return 1
}

if ! qmi_wait 6; then
  # Second chance: the modem may have booted before qrtr_smd was up.
  echo "QMI unreachable after first start ($QMI_WAIT_USED attempts); cycling the modem once more"
  echo stop > "$MODEM_RPROC/state" 2>/dev/null
  sleep 3
  echo start > "$MODEM_RPROC/state"
  if ! qmi_wait 6; then
    echo "FAIL: modem QMI not reachable after bounded backoff ($QMI_WAIT_USED attempts)"
    exit 3
  fi
fi
echo "modem QMI reachable after $QMI_WAIT_USED attempt(s) (bounded backoff)"
echo "=== $(date -Iseconds) modem-bringup v4 end"
exit 0
