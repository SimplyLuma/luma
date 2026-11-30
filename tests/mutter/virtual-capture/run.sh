#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Headless test of windows hidden from capture on virtual monitors (patches/
# mutter 0057 on top of 0042), the monitors Beam's Extend and Stage add with
# org.gnome.Mutter.ScreenCast RecordVirtual. GNOME Shell on one virtual
# 1280x720 screen with PipeWire and WirePlumber; a window hidden through
# LumaUI's luma_window_set_hidden_from_capture() and a control window, each
# one solid colour (the window-capture test's client), are moved onto a
# second, recorded virtual monitor. The stream is read as shared memory and
# as linear DMA-bufs (window-capture's capture.c) and counted pixel by
# pixel; a paint probe on each window actor tells which views painted it
# and how many capture paints it was in. Needs Fedora 44 with gnome-shell
# and the Mutter under test, a GPU render node (/dev/dri/renderD*: Mutter
# only records DMA-buf streams on a hardware render device), gtk4-devel,
# wayland-devel, dbus-daemon, pipewire, wireplumber, pipewire-gstreamer,
# gstreamer1-plugins-base-devel and cairo-devel; no display server or
# logind session.
#
#   run.sh OUTDIR [luma|stock]
#
# "stock" expects a Mutter whose virtual streams copy the view: the hidden
# window is in the DMA-buf stream. result.json has every check and every
# recording's pixel counts; the exit status is the number of failures.
set -euo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
kit=$here/../window-capture
repo=$(CDPATH= cd -- "$here/../../.." && pwd)
out=$1
expect=${2:-luma}
rm -rf "$out/runtime"
mkdir -p "$out/build" "$out/runtime" "$out/config/glib-2.0/settings" "$out/data"
chmod 0700 "$out/runtime"
rm -f "$out"/*.png "$out"/*.log "$out"/*.stop "$out/result.json" "$out/driver-trace.txt"

gcc -O2 -Wall -Wextra -Werror -Wno-unused-parameter "$kit/capture.c" \
  $(pkg-config --cflags --libs gio-2.0 gstreamer-1.0 gstreamer-app-1.0 gstreamer-video-1.0 cairo) \
  -o "$out/build/capture"

protocol=$repo/src/luma-platform/protocols/luma-window-capture-v1.xml
wayland-scanner client-header "$protocol" "$out/build/luma-window-capture-v1-client-protocol.h"
wayland-scanner private-code "$protocol" "$out/build/luma-window-capture-v1-client-protocol.c"
gcc -O1 -Wall -Wextra -Werror -Wno-unused-parameter -DLUMA_HAVE_WAYLAND \
  -I"$out/build" -I"$repo/src/luma-platform/ui" \
  "$kit/client.c" "$repo/src/luma-platform/ui/luma-window-capture.c" \
  "$out/build/luma-window-capture-v1-client-protocol.c" \
  $(pkg-config --cflags --libs gtk4 wayland-client) -o "$out/build/client"

cat >"$out/config/glib-2.0/settings/keyfile" <<'KEYFILE'
[org/gnome/shell]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
enable-animations=false
KEYFILE

rpm -q mutter gnome-shell gtk4 pipewire mesa-dri-drivers >"$out/packages.txt" 2>&1 || :

status=0
env -u DISPLAY -u WAYLAND_DISPLAY \
  XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" \
  XDG_DATA_HOME="$out/data" GSETTINGS_BACKEND=keyfile GSK_RENDERER=cairo \
  GTK_A11Y=none NO_AT_BRIDGE=1 MUTTER_DEBUG=screen-cast \
  LUMA_CAPTURE_OUT="$out" LUMA_CAPTURE_BIN="$out/build/capture" \
  LUMA_CAPTURE_CLIENT="$out/build/client" LUMA_CAPTURE_EXPECT="$expect" \
  dbus-run-session -- sh -c '
    pipewire >"$LUMA_CAPTURE_OUT/pipewire.log" 2>&1 &
    sleep 1
    wireplumber >"$LUMA_CAPTURE_OUT/wireplumber.log" 2>&1 &
    sleep 1
    exec timeout 600 gnome-shell --headless --virtual-monitor 1280x720 \
      --automation-script="'"$here"'/driver.js"' \
  >"$out/shell.log" 2>&1 || status=$?

python3 - "$out/result.json" "$status" <<'PY'
import json, sys
path, status = sys.argv[1], int(sys.argv[2])
try:
    result = json.load(open(path))
except FileNotFoundError:
    print(f"no result: gnome-shell exited with {status}")
    sys.exit(1)
failed = [r for r in result["results"] if not r["ok"]]
for r in result["results"]:
    print(("PASS " if r["ok"] else "FAIL ") + r["name"] + ("  -- " + r["detail"] if not r["ok"] else ""))
print(f"{len(result['results']) - len(failed)} passed, {len(failed)} failed")
sys.exit(min(len(failed), 100))
PY
