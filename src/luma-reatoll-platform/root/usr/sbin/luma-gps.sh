#!/bin/sh
# luma-gps: bring up GNSS (ADSP LOC via QRTR) and stream NMEA to a unix socket.
# Luma port of nura gps-loc-start.sh (reference: realme-6-pro-nura).
#
# H4/QRTR remediation: the LOC-service lookup used up to 90 qrtr-lookup
# invocations at 0.5 Hz (each opens and closes a QRTR socket) and then
# exited 1, which qcom-gps.service (Restart=always, RestartSec=5) turned
# into an infinite restart loop whenever the LOC service was absent - the
# same sustained-churn class as the luma-uim-select crash-loop. Now the
# lookup is bounded with capped backoff (at most 7 lookups over <= 126 s,
# sleeps 2, 4, 8, 16, 32, 64) and an absent LOC service exits with the
# dedicated quiescent status 69, which the unit lists in
# RestartPreventExitStatus= so it is never restarted. Normal operation
# (LOC service present) is unchanged: same port extraction, same engine
# unlock, same gnssmon|nmea-sock pipeline, and any other exit status still
# restarts after RestartSec=5.
set -u
SOCK=/var/run/gps-nmea.sock

P=""
i=0
delay=2
while [ $i -lt 7 ]; do
  P=$(qrtr-lookup 2>/dev/null | awk '$1==16 {print $5; exit}')
  [ -n "$P" ] && break
  i=$((i+1))
  if [ $i -lt 7 ]; then
    sleep $delay
    delay=$((delay * 2))
    [ $delay -gt 64 ] && delay=64
  fi
done
if [ -z "$P" ]; then
  echo "luma-gps: LOC service not found after bounded backoff (7 lookups); exiting 69 (quiescent - see RestartPreventExitStatus=69 in qcom-gps.service)" >&2
  exit 69
fi
echo "luma-gps: LOC service on qrtr port $P"

# GNSS engine unlock (QMI_LOC GET/SET_ENGINE_LOCKED, idempotent)
/usr/sbin/qraw "$P" 59 >/dev/null 2>&1
/usr/sbin/qraw "$P" 58 01040001000000 >/dev/null 2>&1
echo "luma-gps: engine unlock sent"

rm -f "$SOCK"
exec /usr/sbin/gnssmon "$P" | /usr/sbin/nmea-sock "$SOCK"
