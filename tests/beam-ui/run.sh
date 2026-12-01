#!/bin/bash
# Inside a Luma Shell image (gnome-shell >= 1.luma.230): the real Shell headless with a Beam
# overlay (/ov/ui, /ov/theme, /ov/icons), mock_beam1.py on its session bus, probe.js driving it.
#   podman run ... -v tests/beam-ui:/h:ro -v OVERLAY:/ov:ro -v XMLDIR:/xml:ro -v OUT:/out \
#     -e TAG=.. -e MODE=dark|light -e POSTURE=desktop|phone|tv -e MONITOR=1280x800 IMAGE bash /h/run.sh
set -u
export XDG_RUNTIME_DIR=/tmp/run; rm -rf $XDG_RUNTIME_DIR; mkdir -m 700 -p $XDG_RUNTIME_DIR
export HOME=/tmp/home; rm -rf $HOME; mkdir -p $HOME/.config/glib-2.0/settings
if [ -d /n/schemas ]; then rm -rf /tmp/schemas; cp -r /n/schemas /tmp/schemas; glib-compile-schemas /tmp/schemas; export GSETTINGS_SCHEMA_DIR=/tmp/schemas; fi
mkdir -p /usr/share/backgrounds/luma; cp -f /w/*.png /usr/share/backgrounds/luma/   # the Design Center wallpapers the reference draws on (the image ships other files under these names)
{ cat /n/luma.d/0* 2>/dev/null; printf '\n[org/gnome/shell]\nwelcome-dialog-last-shown-version='"'"'999'"'"'\n'; } > $HOME/.config/glib-2.0/settings/keyfile
export GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1
export XDG_CURRENT_DESKTOP=GNOME XDG_SESSION_TYPE=wayland GDK_BACKEND=wayland
# The run writes inside the container and copies to $OUT at the end: the mock writes its call
# log before each reply, so a slow $OUT disk would delay the replies the probe times.
DEST=${OUT:-/out}; export OUT=/tmp/beam-out; rm -rf "$OUT"; mkdir -p "$OUT" "$DEST"
export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=/ov/ui:/org/gnome/shell/theme=/ov/theme"
[ -d /ov/icons ] && cp /ov/icons/*.svg /usr/share/icons/hicolor/scalable/status/ && gtk-update-icon-cache -q /usr/share/icons/hicolor 2>/dev/null
mkdir -p /run/dbus; [ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null
rm -rf /run/systemd/seats
timeout ${TIMEOUT:-240} dbus-run-session -- bash -c "
  python3 /h/mock_beam1.py --xml /xml/org.projectluma.Beam1.xml --log $OUT/$TAG-calls.json > $OUT/$TAG-mock.log 2>&1 &
  exec gnome-shell --force-animations --headless --no-x11 --virtual-monitor ${MONITOR:-1280x800} --automation-script=/h/probe.js" > "$OUT/shell-$TAG.log" 2>&1
rc=$?; cp -a "$OUT"/. "$DEST"/
echo "exit $rc"; tail -1 "$DEST/$TAG.txt" 2>/dev/null
