#!/bin/bash
# parity.sh usual|held PERSON DIR, then parity.sh compare DIR: in a test computer, whether a session with the hold gives apps all that the usual one does. As root,
# half a minute after a sign-in of each kind. What is known to be missing stands here with its reason: a line goes away with its cure, none is added without one.
set -eu
ALLOWED='wayland wl_fixes|wayland wp_drm_lease_device_v1|wayland wp_fifo_manager_v1|wayland wp_commit_timing_manager_v1' # a desktop's own affair, or worse with it: see OFFERED
ALLOWED+='|wayland zwp_tablet_manager_v2|wayland gtk_shell1|wayland luma_borrow_manager_v1|wayland wp_color_manager_v1|wayland wp_color_representation_manager_v1|wayland xx_session_manager_v1|wayland zwlr_layer_shell_v1|wayland zxdg_(ex|im)porter_v1' # TODO before it is on for everybody
ALLOWED+='|env (GNOME_SETUP_DISPLAY|XAUTHORITY|DESKTOP_SESSION|GDMSESSION|GDM_LANG|SHLVL|PWD|USERNAME|XDG_SESSION_EXTRA_DEVICE_ACCESS)' # of the sign-in's own program
ALLOWED+='|unit (gnome-session.target|gnome-session-x11-.*|org.gnome.SettingsDaemon.XSettings.service|org.freedesktop.IBus.session.GNOME.service)' # the first waits for ever, everything it asks for is there; X11 settings: TODO
case $1 in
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
     as x "$2" systemctl --user show-environment | sed -n 's/^\([A-Z_a-z0-9]*\)=.*/env \1/p'
     as x "$2" systemctl --user show-environment | sed -n 's/^PATH=//p' | tr : '\n' | sed 's/^/path /'
     as x "$2" systemctl --user list-units --plain --no-legend --state=active --type=service,target | awk '$1 !~ /^(app-|dbus-|run-)|@/ {print "unit", $1}'
   } | sort -u > "$3/$1"; [ "$(grep -c ^wayland "$3/$1")" -gt 10 ] || { echo "parity: $1: nobody is signed in"; exit 1; } ;;
 compare) l=$(comm -23 "$2/usual" "$2/held" | grep -vxE "$ALLOWED" || true)
   [ -z "$l" ] || { echo "missing on the hold:"; echo "$l"; exit 1; }; echo "parity: good" ;;
 *) echo "parity.sh usual|held PERSON DIR | compare DIR"; exit 2 ;;
esac
