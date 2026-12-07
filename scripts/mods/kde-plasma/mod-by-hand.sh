#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
#
# mod-by-hand.sh enable|disable : the Mods engine's steps for the kde-plasma Mod, by hand, for test machines
# until the engine installs desktop Mods. The image is /var/lib/luma/mods/available/kde-plasma.raw.
# There is no confext. Disable refuses while a Plasma session runs, then stops every unit the Mod brought
# before its layer goes: units activated for its system D-Bus names (KAuth helpers), their slices, and its
# own system units.
set -u
A=/var/lib/luma/mods/available
case "${1:-}" in
enable)
  mkdir -p /etc/extensions
  ln -sf $A/kde-plasma.raw /etc/extensions/kde-plasma.raw
  systemd-sysext refresh
  busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig
  systemd-sysext status --no-pager; ls /usr/share/wayland-sessions ;;
disable)
  for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
    if [ "$(loginctl show-session "$s" -p Type --value)" = wayland ] &&
       systemctl --user -M "$(loginctl show-session "$s" -p Name --value)@" show-environment |
         grep -qx 'XDG_CURRENT_DESKTOP=KDE'; then
      echo "a Plasma session is running: log out first"; exit 2
    fi
  done
  # What the Mod brought, read from its own image.
  m=$(mktemp -d); mount -o ro,loop "$A/kde-plasma.raw" "$m"
  names=$(cat "$m"/usr/share/dbus-1/system-services/*.service | sed -n 's/^Name=//p')
  units=$(ls "$m/usr/lib/systemd/system" 2>/dev/null)
  umount "$m"; rmdir "$m"
  stopped=
  for n in $names; do
    for u in $(systemctl list-units --all --no-legend --plain "dbus-*-$n@*.service" "dbus-*-$n.service" | awk '{print $1}'); do
      systemctl stop "$u" && stopped="$stopped $u"
    done
    for s in $(systemctl list-units --all --no-legend --plain "system-dbus*$n.slice" | awk '{print $1}'); do
      systemctl stop "$s" && stopped="$stopped $s"
    done
  done
  for u in $units; do
    systemctl is-active -q "$u" && systemctl stop "$u" && stopped="$stopped $u"
  done
  echo "stopped:${stopped:- none}"
  rm -f /etc/extensions/kde-plasma.raw
  [ -n "$(ls -A /etc/extensions)" ] || rmdir /etc/extensions
  systemd-sysext refresh
  busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig
  systemd-sysext status --no-pager; ls /usr/share/wayland-sessions ;;
*) echo "usage: $0 enable|disable" >&2; exit 2 ;;
esac
