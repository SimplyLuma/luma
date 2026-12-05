#!/usr/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Luma health check (ADR-030 section 6): the shell of the graphical session
# found by the display-manager check (the person's session, or the greeter's)
# answers on D-Bus. Which name to ask comes from the session provider's file in
# /usr/lib/luma-os/session-shells.d (GNOME Shell for the default session).
set -euo pipefail
# greenboot 0.16 restarts the computer whenever a required check fails, update
# or not, so this check enforces only on the trial boots of a newly finalized
# deployment (luma-update's helper, docs/os/luma-update.md) and reports without
# failing on every other boot.
. /usr/lib/luma-update/luma-greenboot-common.sh
# A machine its owner has set to boot without a graphical session (for
# example multi-user.target) is not unhealthy for lacking one.
if [ "$(systemctl get-default)" != graphical.target ]; then
  printf 'Luma: default target is %s; no graphical session is expected\n' "$(systemctl get-default)"
  exit 0
fi

# conf_value FILE KEY: the value of KEY= in a session-provider file, read as data.
conf_value() {
  sed -n "s/^$2=//p" "$1" | head -n 1
}

timeout=${LUMA_HEALTH_SHELL_TIMEOUT:-180}
deadline=$(($(luma_uptime) + timeout))
last=
while [ "$(luma_uptime)" -lt "$deadline" ]; do
  if session=$(/usr/libexec/luma-os/graphical-session); then
    read -r id class type user uid <<<"$session"
    bus="/run/user/$uid/bus"
    if [ -S "$bus" ]; then
      as_user=(timeout 15 setpriv --reuid="$uid" --regid="$(id -g "$user")" --clear-groups
        env DBUS_SESSION_BUS_ADDRESS="unix:path=$bus" busctl --user --timeout=10)
      # Which session this is: loginctl's Desktop when the display manager set
      # it, and the desktop the session exported to its user manager.
      current=$("${as_user[@]}" get-property org.freedesktop.systemd1 /org/freedesktop/systemd1 \
          org.freedesktop.systemd1.Manager Environment 2>/dev/null \
        | grep -o 'XDG_CURRENT_DESKTOP=[^"]*' | head -n 1 | cut -d= -f2) || current=
      shell=$(/usr/libexec/luma-os/session-shell \
        "$(loginctl show-session "$id" -p Desktop --value 2>/dev/null || true)" "$current")
      label=$(conf_value "$shell" Label)
      name=$(conf_value "$shell" BusName)
      path=$(conf_value "$shell" ObjectPath)
      property=$(conf_value "$shell" Property)
      if [ -n "$property" ]; then
        query=(get-property "$name" "$path" "$(conf_value "$shell" Interface)" "$property")
      else
        query=(call "$name" "${path:-/}" org.freedesktop.DBus.Peer Ping)
      fi
      if version=$("${as_user[@]}" "${query[@]}" 2>&1); then
        version=$(sed 's/^s //' <<<"$version")
        printf 'Luma: %s%s answers in the %s session of %s\n' \
          "$label" "${version:+ $version}" "$class" "$user"
        exit 0
      fi
      last=$version
    else
      last="no session bus at $bus"
    fi
  else
    last='no graphical session'
  fi
  sleep 3
done
luma_check_failed "Luma: ${label:-the session shell} did not answer on D-Bus within ${timeout}s: $last"
