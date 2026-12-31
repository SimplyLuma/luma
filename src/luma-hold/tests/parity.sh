#!/bin/bash
# parity.sh app PERSON (an app "Parity" in their search, to be opened there), parity.sh usual|held PERSON DIR, then parity.sh compare DIR: in a test computer, whether a session with the hold gives apps all that the usual one does. As root,
# half a minute after a sign-in of each kind, with that app opened, by nothing but the Shell; the held one after changes of desktop too, back in Prairie. What is known to be missing stands here with its reason: a line goes away with its cure, none is added without one.
set -eu
ALLOWED='wayland wl_fixes|wayland wp_drm_lease_device_v1|wayland wp_fifo_manager_v1|wayland wp_commit_timing_manager_v1' # a desktop's own affair, or worse with it: see OFFERED
ALLOWED+='|wayland luma_borrow_manager_v1|wayland wp_color_manager_v1|wayland wp_color_representation_manager_v1|wayland xx_session_manager_v1|wayland zxdg_(ex|im)porter_v1' # TODO before it is on for everybody
ALLOWED+='|(env|app) (GNOME_SETUP_DISPLAY|XAUTHORITY|DESKTOP_SESSION|GDMSESSION|GDM_LANG|SHLVL|PWD|USERNAME|XDG_SESSION_EXTRA_DEVICE_ACCESS)(=.*)?' # of the sign-in's own program
ALLOWED+='|(env|app) XDG_SESSION_DESKTOP=gnome' # the hold's own names, prairie and gnome: Mods has to know them first. TODO
ALLOWED+='|app (JOURNAL_STREAM|MANAGERPID|MANAGERPIDFDID|WAYLAND_DISPLAY=wayland-0)' # the Shell is no service of the person's here; its apps get the hold by the display's other name
ALLOWED+='|unit (gnome-session-x11-.*|org.gnome.SettingsDaemon.XSettings.service|org.freedesktop.IBus.session.GNOME.service)' # X11 apps get their settings and letters from luma-xsettings and luma-x11-letters, which only run beside one; every Shell starts an ibus of its own here, asked for below
case $1 in
 app) d=$(getent passwd "$2" | cut -d: -f6)/.local/share/applications; runuser -u "$2" -- mkdir -p "$d"
   printf '[Desktop Entry]\nType=Application\nName=Parity\nExec=bash -c "cp /usr/bin/sleep /tmp/luma-parity; exec /tmp/luma-parity 900"\n' | runuser -u "$2" -- tee "$d/luma-parity.desktop" >/dev/null ;;
 usual | held) u=$(id -u "$2"); mkdir -p "$3"; as() { runuser -u "$2" -- env XDG_RUNTIME_DIR="/run/user/$u" WAYLAND_DISPLAY=wayland-0 DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$u/bus" "${@:3}"; }
   { as x "$2" python3 - <<'P'
import os, socket, struct
s = socket.socket(socket.AF_UNIX); s.settimeout(5); s.connect(os.environ["XDG_RUNTIME_DIR"] + "/wayland-0")
s.sendall(struct.pack("<IHHI", 1, 1, 12, 2) + struct.pack("<IHHI", 1, 0, 12, 3)); b, done = b"", False
while not done:
    b += s.recv(65536)
    while len(b) >= 8:
        o, op, n = struct.unpack("<IHH", b[:8])
        if len(b) < n: break
        m, b = b[8:n], b[n:]
        if (o, op) == (2, 0): print("wayland", m[8:8 + struct.unpack("<I", m[4:8])[0] - 1].decode())
        done |= o == 3
P
     # what services are told, and what an app has that the Shell has opened; of those that are never the same twice the name counts
     { as x "$2" systemctl --user show-environment | grep -E '^[A-Z_a-z0-9]+=' | sed 's/^/env /'
       for p in $(pgrep -u "$u" -x luma-parity); do tr '\n\0' ' \n' < "/proc/$p/environ" 2>/dev/null | grep -E '^[A-Z_a-z0-9]+=' | sed 's/^/app /' || true; done
     } | grep -v '^[a-z]* PATH=' | sed -E 's/^([a-z]+ (.*_(ID|PID|TOKEN|STREAM|WATCH|WRITE|VTNR)|MANAGERPID.*|XAUTHORITY|GNOME_SETUP_DISPLAY|_))=.*/\1/'
     as x "$2" timeout 5 ibus engine | sed 's/^/ibus /'
     as x "$2" systemctl --user show-environment | sed -n 's/^PATH=//p' | tr : '\n' | sed 's/^/path /'
     as x "$2" systemctl --user list-units --plain --no-legend --state=active --type=service,target | awk '$1 !~ /^(app-|dbus-|run-)|@/ {print "unit", $1}'
   } | sort -u > "$3/$1"; [ "$(grep -c ^wayland "$3/$1")" -gt 10 ] || { echo "parity: $1: nobody is signed in"; exit 1; }
   grep -q '^app ' "$3/$1" || { echo "parity: $1: no app is open that the Shell has started"; exit 1; } ;;
 compare) l=$(comm -23 "$2/usual" "$2/held" | grep -vxE "$ALLOWED" || true)
   [ -z "$l" ] || { echo "missing on the hold:"; echo "$l"; exit 1; }; echo "parity: good" ;;
 *) echo "parity.sh app PERSON | usual|held PERSON DIR | compare DIR"; exit 2 ;;
esac
