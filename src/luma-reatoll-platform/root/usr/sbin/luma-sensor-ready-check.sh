#!/bin/bash
# Kit 0.6.17: bounded sensor-readiness check for iio-sensor-proxy.
# The SSC sns_registry race at boot can make the first enumeration partial
# (HasAccelerometer false while proximity/light are up) and the proxy then
# stays partial for the whole boot. This check runs as ExecStartPost: while
# the unit is already active, so nothing that orders after the proxy is
# delayed. On timeout it exits 1, systemd marks the unit failed and
# Restart=always (50-reatoll-boot.conf, RestartSec=3) re-enumerates until
# the full sensor set is up.
#
# Loop-counter based, NOT bash SECONDS: the phone has no RTC and the wall
# clock steps forward ~49-54 s into boot at the first NTP sync; a SECONDS
# deadline would expire at the step (the 0.6.15 bootguard trap). sleep(1)
# is monotonic, so the iteration count bounds the real wait.

ATTEMPTS=25
i=0
while [ "$i" -lt "$ATTEMPTS" ]; do
  if busctl get-property net.hadess.SensorProxy /net/hadess/SensorProxy net.hadess.SensorProxy HasAccelerometer 2>/dev/null | grep -q "true"; then
    exit 0
  fi
  i=$((i + 1))
  sleep 1
done
echo "luma-sensor-ready: HasAccelerometer still false after ${ATTEMPTS} attempts" >&2
exit 1
