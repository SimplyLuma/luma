#!/bin/bash
# Wait for the SSC sensors to be reachable before the greeter starts:
# mutter computes panel-orientation-managed when the shell is built and
# a shell that starts before iio-sensor-proxy has discovered the
# accelerometer leaves auto-rotation dead until the shell restarts.
TIMEOUT=90
for i in $(seq 1 $TIMEOUT); do
  v=$(busctl get-property net.hadess.SensorProxy /net/hadess/SensorProxy net.hadess.SensorProxy HasAccelerometer 2>/dev/null)
  [ "$v" = "b true" ] && exit 0
  sleep 1
done
echo "luma-ssc-sensor-ready: sensors not ready after ${TIMEOUT}s, starting the greeter anyway" >&2
exit 0
