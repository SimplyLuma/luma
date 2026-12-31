#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# reatoll camera bring-up: titan_top power, CCI bind, sensor modules, camss bind
# i2c bus numbers are DYNAMIC: resolve clients by modalias, never hardcode bus ids
CAMSS=/sys/devices/platform/soc@0/acb3000.camss
[ -w $CAMSS/power/control ] && echo on > $CAMSS/power/control
for cci in ac4a000.cci ac4b000.cci; do
  [ -e /sys/bus/platform/drivers/i2c-qcom-cci/$cci ] || echo $cci > /sys/bus/platform/drivers/i2c-qcom-cci/bind 2>/dev/null
done
# The rear telephoto driver is s5k3m5: the flashed donor DTB binds
# "samsung,s5k3m5" and the running v24 kernel builds s5k3m5.ko
# (CONFIG_VIDEO_S5K3M5). The never-deployed s5k3m5sx rename (tied to the
# diverged git-tree DTS) is reverted. Report a module that fails to load
# instead of hiding it.
for m in imx471 gc8054 s5kgw1 s5k3m5 gc2375h hi846 bu64253 qcom-camss; do
  modprobe $m 2>/dev/null ||
    echo "luma-camera-bringup: $m did not load" >&2
done
sleep 2
# gc2375h: first probe fails (chip not ready), retry with the dynamically-resolved client
GC=""
for d in /sys/bus/i2c/devices/*/modalias; do
  grep -q "gc2375h" "$d" 2>/dev/null && GC=$(basename $(dirname "$d")) && break
done
if [ -n "$GC" ]; then
  n=0
  while [ $n -lt 5 ] && ! ls /sys/bus/i2c/drivers/gc2375h/ 2>/dev/null | grep -q "^$GC"; do
    echo "$GC" > /sys/bus/i2c/drivers/gc2375h/bind 2>/dev/null
    n=$((n+1))
    sleep 1
  done
fi
# camss can lose the race with camcc at boot: the genpd attach times out
# (-110, "failed to configure power domains") because its camera GDSCs are not
# registered yet, and the driver only gets one shot before the deferred probe
# timeout expires. Retry the bind like the gc2375h probe below.
n=0
while [ $n -lt 8 ] && ! [ -e /sys/bus/platform/drivers/qcom-camss/acb3000.camss ]; do
  echo acb3000.camss > /sys/bus/platform/drivers/qcom-camss/bind 2>/dev/null
  n=$((n+1))
  sleep 1
done
