#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
#
# mod-by-hand.sh MOD enable|disable : the Mods engine's steps for a desktop Mod (kde-plasma, cosmic), by hand,
# for test machines until the engine installs desktop Mods. The image is /var/lib/luma/mods/available/MOD.raw.
# There is no confext. Disable refuses while one of the Mod's sessions runs (the DesktopNames of its session
# files), then stops every unit the Mod brought before its layer goes: units activated for its system D-Bus
# names (KAuth helpers), their slices, and its own system units.
set -u
A=/var/lib/luma/mods/available
# Running user managers and session buses read unit and D-Bus service files once; after a merge or unmerge
# they reload, so sessions started later see the Mod's units and services (or no longer see them).
reload_users() {
  for u in $(loginctl list-users --no-legend | awk '{print $2}'); do
    systemctl --user -M "$u@" daemon-reload 2>/dev/null &&
      busctl --user -M "$u@" call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig 2>/dev/null &&
      echo "reloaded user manager and session bus of $u"
  done
}
mod=${1:-}
case $mod in ''|-*|*/*|.*) echo "usage: $0 MOD enable|disable" >&2; exit 2 ;; esac
[ -f "$A/$mod.raw" ] || { echo "no $A/$mod.raw" >&2; exit 2; }
case "${2:-}" in
enable)
  mkdir -p /etc/extensions
  ln -sf "$A/$mod.raw" "/etc/extensions/$mod.raw"
  systemd-sysext refresh
  busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig
  reload_users
  systemd-sysext status --no-pager; ls /usr/share/wayland-sessions ;;
disable)
  # What the Mod brought, read from its own image.
  m=$(mktemp -d); mount -o ro,loop "$A/$mod.raw" "$m"
  desktops=$(cat "$m"/usr/share/wayland-sessions/*.desktop "$m"/usr/share/xsessions/*.desktop 2>/dev/null |
    sed -n 's/^DesktopNames=//p' | tr ';' '\n' | sed '/^$/d' | sort -u)
  names=$(cat "$m"/usr/share/dbus-1/system-services/*.service 2>/dev/null | sed -n 's/^Name=//p')
  units=$(ls "$m/usr/lib/systemd/system" 2>/dev/null)
  umount "$m"; rmdir "$m"
  for s in $(loginctl list-sessions --no-legend | awk '{print $1}'); do
    [ "$(loginctl show-session "$s" -p Type --value)" = wayland ] || continue
    current=$(systemctl --user -M "$(loginctl show-session "$s" -p Name --value)@" show-environment |
      sed -n 's/^XDG_CURRENT_DESKTOP=//p')
    for d in $desktops; do
      case ":$current:" in *":$d:"*) echo "a $d session is running: log out first"; exit 2 ;; esac
    done
  done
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
  rm -f "/etc/extensions/$mod.raw"
  [ -n "$(ls -A /etc/extensions)" ] || rmdir /etc/extensions
  systemd-sysext refresh
  busctl call org.freedesktop.DBus /org/freedesktop/DBus org.freedesktop.DBus ReloadConfig
  reload_users
  systemd-sysext status --no-pager; ls /usr/share/wayland-sessions ;;
*) echo "usage: $0 MOD enable|disable" >&2; exit 2 ;;
esac
