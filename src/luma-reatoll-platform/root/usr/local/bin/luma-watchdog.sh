#!/bin/sh
# luma-watchdog v3: NON-BLOCKING wedge witness (replaces v2, 2026-12-13).
#
# v2 lesson (wedge #3, 2026-12-13 ~14:18 UTC): the tick died with the phone
# -- last snapshot 14:17:49, the 14:18:15 tick never ran -- so the wedge
# scope includes the systemd system-timer path, or the tick hung inside its
# own run (v2 ended with a blocking sync -f, its only blocking call). v3:
#   - never syncs: appends land in page cache; the power-button reboot is
#     a clean shutdown (proven wedges #1-#3) and flushes them. Worst case
#     a battery-pull freeze loses the last <=25 s of entries -- acceptable.
#   - records its own tick gap: if the previous snapshot header is 40 s to
#     7 days old, the next tick says so -- timer/scheduler starvation
#     becomes explicit evidence instead of a silent hole (the >7 d filter
#     rejects broken-RTC clock-jump artifacts).
#   - logs the DSI panel DPMS state: wedges #1-#3 all happened with the
#     screen off; this makes the display-idle correlation testable.
#   - bounds the log: above 10 MB it keeps the newest 20k lines.
# All probes are read-only /proc, /sys and ps -- nothing that blocks on a
# healthy kernel. NOT the journal: journald loses system data to the
# broken-RTC clock chaos (wedge #2). Native luma-crash-evidence was checked
# and does not apply here (Intel ACPI BERT decoder; condition unmet on
# reatoll, and post-mortem, not a live witness).

LOG=/var/log/luma-watchdog.log

# tick-gap detection (v3)
gap=""
prev=$(grep -a '^--- luma-watchdog' "$LOG" 2>/dev/null | tail -1 | cut -d' ' -f3)
if [ -n "$prev" ]; then
  p=$(date -d "$prev" +%s 2>/dev/null)
  n=$(date +%s)
  if [ -n "$p" ] && [ -n "$n" ]; then
    age=$((n - p))
    if [ "$age" -gt 40 ] && [ "$age" -lt 604800 ]; then
      gap="gap: PREVIOUS TICK ${age}s AGO (timer starvation or hung tick)"
    fi
  fi
fi

{
echo "--- luma-watchdog $(date -Is) boot=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)"
[ -n "$gap" ] && echo "$gap"
echo "uptime: $(cut -d' ' -f1 /proc/uptime 2>/dev/null)s dpms: $(cat /sys/class/drm/card*-DSI-*/dpms 2>/dev/null | tr '\n' ' ')"
echo "loadavg: $(cat /proc/loadavg)"
echo "psi: $(grep -h full /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io 2>/dev/null | tr '\n' ' ')"
d="$(ps -eo pid,stat,comm | awk '$2 ~ /^D/ {print $1, $2, $3}' | tr '\n' ';')"
echo "dstate: ${d:-none}"
for p in sshd gdm gnome-shell; do
  pid="$(pgrep -x -o "$p")"
  if [ -n "$pid" ]; then
    echo "proc: $p pid=$pid state=$(awk '{print $3}' /proc/$pid/stat 2>/dev/null) wchan=$(cat /proc/$pid/wchan 2>/dev/null)"
  else
    echo "proc: $p MISSING"
  fi
done
frozen="$(find /sys/fs/cgroup -name cgroup.freeze -exec sh -c 'test "$(cat "$1" 2>/dev/null)" = 1 && echo "$1"' _ {} \; 2>/dev/null | head -5 | tr '\n' ';')"
echo "frozen: ${frozen:-none}"
} >> "$LOG" 2>&1

# bound the log: keep the newest 20k lines above 10 MB
sz=$(stat -c %s "$LOG" 2>/dev/null || echo 0)
if [ "$sz" -gt 10485760 ]; then
  tail -n 20000 "$LOG" > "$LOG.tmp" 2>/dev/null && mv "$LOG.tmp" "$LOG"
fi
# v3: NO sync -- a blocking sync is what could silence the witness (wedge #3).
