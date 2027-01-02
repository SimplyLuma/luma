#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# panels-off.sh USER: see README.md.
set -uo pipefail
user=${1:?the person who is signed in}
uid=$(id -u "$user")
as_user() {
  setpriv --reuid="$uid" --regid="$(id -g "$user")" --init-groups env \
    XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" "$@"
}
shell_pid() { pgrep -u "$uid" -x gnome-shell | head -1; }
crashes=0
for run in $(seq "${RUNS:-5}"); do
  for _ in $(seq 60); do
    pid=$(shell_pid)
    [ -n "$pid" ] && [ "$(ps -o etimes= -p "$pid")" -ge 10 ] && break
    sleep 1
  done
  [ -n "$pid" ] || { echo "no Shell of $user"; exit 2; }
  as_user gdbus call --session -d org.gnome.Mutter.DisplayConfig -o /org/gnome/Mutter/DisplayConfig \
    -m org.freedesktop.DBus.Properties.Set org.gnome.Mutter.DisplayConfig PowerSaveMode '<3>' > /dev/null || exit 2
  sleep 2
  kill -TERM "$pid"
  for _ in $(seq 60); do kill -0 "$pid" 2> /dev/null || break; sleep 0.5; done
  sleep 2
  if coredumpctl list --no-pager --no-legend "$pid" > /dev/null 2>&1; then
    echo "run=$run CRASH"; crashes=$((crashes + 1))
  else
    echo "run=$run clean"
  fi
  systemctl reset-failed gdm; systemctl restart gdm; sleep 3
done
echo "$crashes of ${RUNS:-5} crashed"
[ "$crashes" = 0 ]
