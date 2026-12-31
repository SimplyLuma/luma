#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# luma-qrtr-hw-gate: H4/QRTR post-flash hardware gate for reatoll.
#
# MANUAL DIAGNOSTIC - run as root on the phone after a build/flash that
# includes the H4 fixes (diag-router DCI drain, luma-uim-select quiescent
# no-SIM, bounded QRTR probe backoff, kernel net/qrtr/ns.c notification
# fix). This script is deliberately NOT referenced by any systemd unit:
# it must never run automatically.
#
# Usage: sh /usr/sbin/luma-qrtr-hw-gate.sh [window_seconds]   (default 600)
# Exit 0 = PASS, 1 = FAIL. Temporary tracing state is removed on every exit
# path (trap on EXIT/INT/TERM); any cleanup failure is a hard FAIL and is
# reported as possible diagnostic residue. This gate fails closed: a missing
# prerequisite, command error, malformed counter, or tracing/setup failure is
# a FAIL, never a SKIP or empty PASS.
#
# Gates:
#   G1  no sustained kernel QRTR error stream over the observation window
#       ("failed to send del client cmd" / "failed while handling packet" /
#       "failed to send bye cmd" - the exact H4 signatures).
#   G2  diag-router server queues drain: after synthetic client close
#       cycles, no local server socket may sit at rmem >= rcvbuf
#       (temporary kprobe on qrtr_local_enqueue, removed afterwards).
#   G3  luma-uim-select.service NRestarts is stable across 40 s (no
#       crash-loop; no-SIM must be a quiescent active(exited) state).
#
# Kprobe fetch-arg offsets (+784 port, +244 rcvbuf, +192 rmem on %x0) were
# verified against the deployed sm7125 kernel (head 7312d6fb) during H4
# diagnosis; re-verify them if the kernel's qrtr_local_enqueue changes.
set -u
WINDOW=${1:-600}
# The override exists for synthetic, unprivileged regression tests. The
# shipped manual invocation uses the fixed kernel tracefs path.
T=${LUMA_QRTR_TRACING_DIR:-/sys/kernel/tracing}
ERRPAT='failed to send del client cmd|failed while handling packet|failed to send bye cmd'
FAIL=0
KP=""

fail() {
  echo "luma-qrtr-hw-gate: FAIL: $*" >&2
  FAIL=1
}

die() {
  fail "$@"
  exit 1
}

# Remove only a probe whose registration actually succeeded.  Never clear KP
# here: the caller clears it after success, while the EXIT trap retains it for
# a retry after a failed disable/unregister write.
cleanup() {
  [ -n "$KP" ] || return 0
  CLEANUP_RC=0
  if [ -e "$T/events/gate/qstate/enable" ]; then
    if [ ! -w "$T/events/gate/qstate/enable" ] || \
       ! echo 0 > "$T/events/gate/qstate/enable" 2>/dev/null; then
      echo "luma-qrtr-hw-gate: FAIL: cannot disable the temporary kprobe" >&2
      CLEANUP_RC=1
    fi
  fi
  if [ ! -w "$T/kprobe_events" ] || \
     ! echo '-:gate/qstate' >> "$T/kprobe_events" 2>/dev/null; then
    echo "luma-qrtr-hw-gate: FAIL: cannot unregister the temporary kprobe" >&2
    CLEANUP_RC=1
  fi
  return "$CLEANUP_RC"
}

# The verdict is emitted only after EXIT cleanup has succeeded or failed.
# Disabling the EXIT trap before exiting prevents recursive trap invocation.
finish() {
  STATUS=$?
  trap - EXIT
  trap '' HUP INT TERM
  if cleanup; then
    KP=""
  else
    fail "G2 cleanup failed; diagnostic residue may remain"
    STATUS=1
  fi
  if [ "$STATUS" -eq 0 ] && [ "$FAIL" -eq 0 ]; then
    echo "VERDICT: PASS"
    exit 0
  fi
  echo "VERDICT: FAIL"
  exit 1
}
trap finish EXIT
trap 'exit 1' HUP INT TERM

[ "$(id -u 2>/dev/null)" = "0" ] || die "must run as root"
case "$WINDOW" in
  ''|*[!0-9]*) die "window must be a positive integer" ;;
esac
[ "$WINDOW" -gt 0 ] 2>/dev/null || die "window must be a positive integer"
for command in systemctl journalctl python3 grep awk cat head; do
  command -v "$command" >/dev/null 2>&1 || die "required command is absent: $command"
done

# Verify every required unit and tracing file before any observation sleep
# or socket trigger. is-active accepts active/exited for the UIM oneshot.
for unit in luma-diag-router.service luma-uim-select.service; do
  systemctl cat "$unit" >/dev/null 2>&1 || die "required unit is absent: $unit"
  systemctl is-active --quiet "$unit" >/dev/null 2>&1 || die "required unit is not active: $unit"
done
[ -d "$T" ] || die "tracefs directory is absent: $T"
[ -e "$T/kprobe_events" ] && [ ! -d "$T/kprobe_events" ] && [ -w "$T/kprobe_events" ] || \
  die "kprobe_events is absent or unwritable: $T/kprobe_events"
[ -e "$T/trace" ] && [ ! -d "$T/trace" ] && [ -r "$T/trace" ] && [ -w "$T/trace" ] || \
  die "trace is absent, unreadable, or unwritable: $T/trace"

# Read and validate the first counter before sampling. An absent property,
# empty value, query error, or non-numeric value must not compare equal to
# another empty value and produce a vacuous PASS.
read_restarts() {
  RESTART_VALUE=$(systemctl show luma-uim-select.service -p NRestarts --value 2>/dev/null) || {
    fail "cannot read luma-uim-select.service NRestarts"
    return 1
  }
  case "$RESTART_VALUE" in
    ''|*[!0-9]*)
      fail "luma-uim-select.service NRestarts is missing or non-numeric: '$RESTART_VALUE'"
      return 1
      ;;
  esac
  return 0
}
read_restarts || exit 1
R1=$RESTART_VALUE

# G1: journalctl is mandatory; fallback to a partial dmesg snapshot would
# hide read failures and is therefore not a valid PASS path.
sleep "$WINDOW" || die "observation-window sleep failed"
if ! JLOG=$(journalctl -k --since "-${WINDOW}s" --no-pager 2>&1); then
  fail "G1 cannot read the kernel journal: $JLOG"
else
  J=$(printf '%s\n' "$JLOG" | grep -cE "$ERRPAT")
  case "$J" in
    ''|*[!0-9]*) fail "G1 could not count kernel QRTR errors" ;;
    *)
      echo "G1 kernel QRTR error lines in ${WINDOW}s: $J"
      [ "$J" -eq 0 ] || fail "G1 sustained kernel QRTR errors observed"
      ;;
  esac
fi

# G2: register and enable the temporary probe, clear the trace, and trigger
# five client close cycles. tracefs rejects a duplicate gate/qstate probe.
# Set KP immediately after successful registration so every later setup
# failure unregisters the probe; a failed registration leaves KP empty.
KPROBE='p:gate/qstate qrtr_local_enqueue+44 port=+784(%x0):u32 rcvbuf=+244(%x0):s32 rmem=+192(%x0):s32'
if ! echo "$KPROBE" >> "$T/kprobe_events" 2>/dev/null; then
  die "G2 kprobe registration failed (offsets may not match this kernel)"
fi
KP=1
if [ ! -d "$T/events/gate/qstate" ] || [ ! -w "$T/events/gate/qstate/enable" ]; then
  die "G2 kprobe event directory/enable is absent or unwritable"
fi
echo > "$T/trace" 2>/dev/null || die "G2 cannot clear the trace"
echo 1 > "$T/events/gate/qstate/enable" 2>/dev/null || die "G2 cannot enable the kprobe"

if ! python3 - <<'EOF'
import ctypes
import time

libc = ctypes.CDLL("libc.so.6", use_errno=True)
for _ in range(5):
    fd = libc.socket(42, 2, 0)          # AF_QIPCRTR, SOCK_DGRAM
    if fd < 0:
        error = ctypes.get_errno()
        raise OSError(error, "AF_QIPCRTR socket creation failed")
    if libc.close(fd) != 0:
        error = ctypes.get_errno()
        raise OSError(error, "AF_QIPCRTR socket close failed")
    time.sleep(0.1)
EOF
then
  fail "G2 synthetic socket trigger/setup failed"
fi
sleep 10 || fail "G2 trace-window sleep failed"
echo 0 > "$T/events/gate/qstate/enable" 2>/dev/null || fail "G2 cannot disable the kprobe"

if ! TRACE=$(cat "$T/trace" 2>/dev/null); then
  fail "G2 cannot read the trace"
else
  EVENTS=$(printf '%s\n' "$TRACE" | grep 'gate:qstate')
  event_status=$?
  if [ "$event_status" -eq 1 ]; then
    fail "G2 trace contains no gate:qstate events; trigger/trace setup was ineffective"
  elif [ "$event_status" -ne 0 ]; then
    fail "G2 cannot search the trace"
  else
    # Validate both fields on every event. Missing or non-numeric fields are
    # a tracing failure, not zero-valued queues that pass vacuously.
    FULL=$(printf '%s\n' "$EVENTS" | awk '
      {
        rcvbuf=""; rmem=""
        for (i=1; i<=NF; i++) {
          if ($i ~ /^rcvbuf=/) {
            value=substr($i, 8)
            if (value !~ /^-?[0-9]+$/) exit 2
            rcvbuf=value+0
          }
          if ($i ~ /^rmem=/) {
            value=substr($i, 6)
            if (value !~ /^-?[0-9]+$/) exit 2
            rmem=value+0
          }
        }
        if (rcvbuf == "" || rmem == "") exit 2
        if (rcvbuf > 0 && rmem >= rcvbuf) print
      }')
    if [ "$?" -ne 0 ]; then
      fail "G2 trace has missing or non-numeric rcvbuf/rmem fields"
    elif [ -n "$FULL" ]; then
      echo "G2 FAIL: full server queues:"
      printf '%s\n' "$FULL" | head -5
      FAIL=1
    else
      echo "G2 no full server queues observed"
    fi
  fi
fi
if cleanup; then
  KP=""
else
  die "G2 cleanup failed; exit trap will retry"
fi

# G3: both samples must be successful, numeric, and identical.
sleep 40 || fail "G3 observation-window sleep failed"
read_restarts || exit 1
R2=$RESTART_VALUE
echo "G3 luma-uim-select NRestarts: $R1 -> $R2"
[ "$R1" -eq "$R2" ] 2>/dev/null || fail "G3 restart counter changed or is invalid"

exit "$FAIL"
