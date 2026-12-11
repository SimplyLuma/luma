#!/bin/sh
# luma-gps: bring up GNSS (ADSP LOC via QRTR) and stream NMEA to a unix socket.
# Luma port of nura gps-loc-start.sh (reference: realme-6-pro-nura).
set -u
SOCK=/var/run/gps-nmea.sock

P=""
i=0
while [ $i -lt 90 ]; do
  P=$(qrtr-lookup 2>/dev/null | awk '$1==16 {print $5; exit}')
  [ -n "$P" ] && break
  sleep 2
  i=$((i+1))
done
if [ -z "$P" ]; then
  echo "luma-gps: LOC service not found" >&2
  exit 1
fi
echo "luma-gps: LOC service on qrtr port $P"

# GNSS engine unlock (QMI_LOC GET/SET_ENGINE_LOCKED, idempotent)
/usr/sbin/qraw "$P" 59 >/dev/null 2>&1
/usr/sbin/qraw "$P" 58 01040001000000 >/dev/null 2>&1
echo "luma-gps: engine unlock sent"

rm -f "$SOCK"
exec /usr/sbin/gnssmon "$P" | /usr/sbin/nmea-sock "$SOCK"
