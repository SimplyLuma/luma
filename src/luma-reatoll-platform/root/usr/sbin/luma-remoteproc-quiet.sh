#!/bin/bash
# Boot safety for the known glink smem tx crash: qrtr_smd must never be
# loaded while the modem or the CDSP edge is running. Stop both before
# hexagonrpcd-ssc loads qrtr-smd. The modem only stops quickly once it has
# hit its watchdog crash (recovery disabled here, the userspace it expects
# is not there yet), so wait for the crash dog first; a stop while it is
# running blocks the sysfs write.
set +e
M=/sys/class/remoteproc/remoteproc0
if [ -d "$M" ]; then
  echo disabled > "$M/recovery" 2>/dev/null
  for i in $(seq 1 40); do
    grep -q crashed "$M/state" && break
    grep -q offline "$M/state" && break
    sleep 2
  done
  grep -q offline "$M/state" || echo stop > "$M/state" 2>/dev/null
fi
C=/sys/class/remoteproc/remoteproc1
if [ -d "$C" ] && ! grep -q offline "$C/state"; then
  echo stop > "$C/state" 2>/dev/null
fi
exit 0

