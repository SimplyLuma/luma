#!/bin/bash
# signin.sh PERSON: as root in a test computer, some seconds after this person has signed in on the hold: do the portals know the desktop, and offer what it has?
set -eu; u=$(id -u "$1"); rt=/run/user/$u; r() { runuser -u "$1" -- env XDG_RUNTIME_DIR=$rt DBUS_SESSION_BUS_ADDRESS=unix:path=$rt/bus "${@:2}"; }
[ "$(systemctl is-active "luma-hold@$u.service")" = active ] || { echo "$1 is not on the hold"; exit 2; }
want=$(r "$1" systemctl --user show-environment | grep ^XDG_CURRENT_DESKTOP=); bad=0
offered=$(r "$1" busctl --user --timeout=30 introspect org.freedesktop.portal.Desktop /org/freedesktop/portal/desktop)
p=$(r "$1" systemctl --user show xdg-desktop-portal.service -p MainPID --value); e=$(tr '\0' '\n' < "/proc/$p/environ")
grep -qx "$want" <<<"$e" && grep -q ^WAYLAND_DISPLAY= <<<"$e" || { echo "the portal started before it could be told the desktop"; bad=1; }
for i in Secret ScreenCast Screenshot FileChooser OpenURI Notification Settings; do grep -q "^org.freedesktop.portal.$i " <<<"$offered" || { echo "not offered: $i"; bad=1; }; done
[ $bad = 0 ] && echo "signin: good, ${want#*=}"; exit $bad
