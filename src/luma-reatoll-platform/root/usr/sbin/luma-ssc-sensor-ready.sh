#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Wait for the SSC sensors to be reachable before the greeter starts:
# mutter computes panel-orientation-managed when the shell is built and
# a shell that starts before iio-sensor-proxy has discovered the
# accelerometer leaves auto-rotation dead until the shell restarts.
#
# This gate FAILS OPEN on purpose (integration review 1.0, P3): after
# TIMEOUT it still exits 0 and the greeter starts with whatever the sensor
# stack managed. Fail-closed would take an exit 1 here AND Requires= in
# gdm.service.d/50-reatoll-sensors.conf, and then a dead SSC protection
# domain (an ADSP or registry regression, the boot race that has actually
# happened) leaves the phone with no greeter at all: no lock screen, no
# session, no local way to read the journal that explains it. Auto-rotation
# that needs a shell restart is a degradation; a phone that boots to a
# black screen is an outage. The gdm drop-in uses Wants= for the same
# reason. Anyone turning this into a fail-closed gate has to answer what the
# user does with a session-less phone first.
TIMEOUT=90
for i in $(seq 1 $TIMEOUT); do
  v=$(busctl get-property net.hadess.SensorProxy /net/hadess/SensorProxy net.hadess.SensorProxy HasAccelerometer 2>/dev/null)
  [ "$v" = "b true" ] && exit 0
  sleep 1
done
echo "luma-ssc-sensor-ready: sensors not ready after ${TIMEOUT}s, starting the greeter anyway (fail-open by design, see the header)" >&2
exit 0
