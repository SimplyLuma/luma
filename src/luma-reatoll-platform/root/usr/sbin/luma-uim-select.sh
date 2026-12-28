#!/bin/sh
# Luma reatoll UIM selection - provisions the primary GW SIM session at boot
# (pattern from postmarketOS msm-modem-uim-selection + nura msm-modem-uim-selection)
#
# H4/QRTR remediation (luma-project/build/h4-qrtr-remediation-report.md §7.2):
# - No SIM present is a QUIESCENT outcome: log it and exit 0, so
#   Restart=on-failure never fires and the unit converges to active(exited)
#   instead of crash-looping (was: exit 2 -> restart every ~31 s; the journal
#   restart counter was 589+ at diagnosis time). After inserting a SIM, re-run
#   manually: systemctl restart luma-uim-select.service
# - Every qmicli retry loop is bounded with capped exponential backoff
#   (was: 45 + 15 invocations at 1 Hz). Each qmicli run opens and closes two
#   QRTR sockets, so 1 Hz probing sustained ~2 DEL_CLIENT broadcasts/sec.
# - LUMA_BRINGUP_LOG_DIR overrides the log directory (default unchanged); it
#   lets the synthetic tests in devices/realme/reatoll/tests/ run unprivileged
#   without touching /var/lib.
LOG_DIR=${LUMA_BRINGUP_LOG_DIR:-/var/lib/luma-bringup}
mkdir -p "$LOG_DIR"
exec >>"$LOG_DIR/uim-select.log" 2>&1
echo "=== $(date -Iseconds) uim-select start"
QMI="qmicli -d qrtr://0"

# wait_backoff <attempts> <initial-delay> <max-delay> <command...>
# Run <command> until it exits 0, at most <attempts> times, sleeping
# initial-delay * 2^n (capped at max-delay) between attempts. Returns 0 on
# success, 1 when the attempt budget is exhausted. The total wait is bounded
# by the attempt count and the delay cap - no unbounded 1 Hz probe loop.
wait_backoff() {
  wb_attempts=$1
  wb_delay=$2
  wb_max=$3
  shift 3
  wb_n=1
  while [ "$wb_n" -le "$wb_attempts" ]; do
    if "$@" >/dev/null 2>&1; then
      return 0
    fi
    if [ "$wb_n" -lt "$wb_attempts" ]; then
      echo "attempt $wb_n/$wb_attempts failed; retrying in ${wb_delay}s"
      sleep "$wb_delay"
      wb_delay=$((wb_delay * 2))
      [ "$wb_delay" -gt "$wb_max" ] && wb_delay=$wb_max
    fi
    wb_n=$((wb_n + 1))
  done
  return 1
}

# Modem (QMI) reachability. Was: 45 invocations at 1 Hz. Now: at most 6
# invocations over <= 62 s (sleeps 2, 4, 8, 16, 32). $QMI is intentionally
# word-split into the command argv.
if ! wait_backoff 6 2 32 $QMI --uim-noop; then
  echo "FAIL: no modem after bounded backoff (6 attempts)"
  exit 1
fi
echo "modem reachable"

# Card presence. Was: 15 invocations at 1 Hz. Now: at most 5 invocations
# over <= 30 s (sleeps 2, 4, 8, 16). qmicli exits 0 even when no card is
# present, so the loop condition is the card-status output, not the rc.
count=0
delay=2
CARDS=""
while [ "$count" -lt 5 ]; do
  CARDS=$($QMI --uim-get-card-status 2>&1)
  if echo "$CARDS" | grep -Fq "Card state: 'present'"; then
    break
  fi
  count=$((count + 1))
  if [ "$count" -lt 5 ]; then
    echo "no card present yet (attempt $count/5); retrying in ${delay}s"
    sleep "$delay"
    delay=$((delay * 2))
    [ "$delay" -gt 16 ] && delay=16
  fi
done
echo "$CARDS" | grep -E "Primary GW|Card state|Application state|PIN1 state" | head -6
if ! echo "$CARDS" | grep -Fq "Card state: 'present'"; then
  if echo "$CARDS" | grep -Fq "Card state:"; then
    # The modem answered with a card status that has no present card:
    # genuine no-SIM outcome -> QUIESCENT exit 0 (H4/QRTR fix), so
    # Restart=on-failure does not fire and the unit stays active(exited)
    # instead of restart-looping forever.
    echo "QUIESCENT: no SIM present; nothing to provision, exiting 0 (unit will not restart-loop)"
    echo "=== $(date -Iseconds) uim-select end (no SIM present)"
    exit 0
  fi
  # qmicli never returned a card status at all (modem stopped answering):
  # infrastructure failure, not "no SIM" -> non-zero exit so the unit may
  # retry, bounded by StartLimitIntervalSec/StartLimitBurst in the unit.
  echo "FAIL: no card status from modem (qmicli returned none); exiting 1"
  exit 1
fi
if ! echo "$CARDS" | grep -Eq "Primary GW:.*session doesn't exist"; then
  echo "session already selected, deactivating first"
  $QMI --uim-change-provisioning-session="activate=no,session-type=primary-gw-provisioning"
fi
SLOT=$(echo "$CARDS" | grep "Card state: 'present'" -m1 -B1 | head -n1 | cut -c7-7)
AID=$(echo "$CARDS" | grep "usim (2)" -m1 -A3 | tail -n1 | awk "{print \$1}")
echo "selecting AID=$AID on slot=$SLOT"
if [ -z "$AID" ] || [ -z "$SLOT" ]; then echo "FAIL: could not parse slot/AID"; exit 3; fi
$QMI --uim-change-provisioning-session="slot=$SLOT,activate=yes,session-type=primary-gw-provisioning,aid=$AID"
echo "provisioning done rc=$?"
sleep 3
$QMI --uim-get-card-status 2>&1 | grep -E "Primary GW|Application state|PIN1 state" | head -4
echo "=== $(date -Iseconds) uim-select end"
