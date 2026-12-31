#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Kit 0.6.17: bounded sensor-readiness check for iio-sensor-proxy.
# The SSC sns_registry race at boot can make the first enumeration partial
# (HasAccelerometer false while proximity/light are up) and the proxy then
# stays partial for the whole boot. This check runs as ExecStartPost: while
# the unit is already active, so nothing that orders after the proxy is
# delayed. On timeout it exits 1, systemd marks the unit failed and
# Restart=always (50-reatoll-boot.conf, RestartSec=3) re-enumerates until
# the gate is satisfied.
#
# The gate is HasAccelerometer and nothing else. That is the whole contract,
# not an abbreviation of a "full sensor set": the accelerometer is the
# property mutter reads when the shell is built (panel-orientation-managed),
# so an enumeration that brings up every other sensor and no accelerometer
# is exactly the failure this check exists to catch.
# The other two are left out on purpose:
#  - light is never requested by this device at all. The reatoll udev rule
#    enables only ssc-accel and ssc-proximity (81-ssc-reatoll-sensors.rules,
#    the upstream rule lists ssc-light and ssc-compass but the binary has to
#    be told to use them), so a light gate could never turn true and would
#    burn the start limit on every boot.
#  - proximity is not part of the gate because nothing the greeter draws
#    depends on it: it is the in-call screen blanking sensor. A proxy that
#    restarts until a property the sensor core reports late becomes true
#    stops at StartLimitBurst (20 bursts / 300 s), and a stopped
#    iio-sensor-proxy loses the accelerometer too, which is the 0.6.17-1
#    outage. Gate what the consumer needs; let the next enumeration pick up
#    the rest.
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
echo "luma-sensor-ready: HasAccelerometer still false after ${ATTEMPTS} attempts, failing the unit so Restart=always re-enumerates" >&2
exit 1
