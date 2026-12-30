#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Hold Super while dragging and two windows swap places: GNOME Shell headless
# with two virtual monitors, 1920x1200 at 1 and 2560x1440 at another scale,
# real GTK 3, GTK 4, Qt 6 and terminal windows on Wayland and Xwayland, and a
# real pointer and keyboard (driver.js). Needs a Luma OS tree, or Fedora 44
# with the Luma gnome-shell and mutter, gtk3, gtk4, qt6-qtbase-gui,
# python3-gobject, Xwayland, luma-terminal, mesa-dri-drivers and dbus-daemon;
# no GPU, display server or logind session.
#
#   run.sh OUTDIR [EXTENSION]
#
# EXTENSION is an extension source to use in place of the installed one, with
# the schema of the shortcuts beside it (patches/tiling-shell). LUMA_SWAP_ONLY
# names cases (tiles,look,...); LUMA_SWAP_SIDE_SCALE the second scale (1.25);
# LUMA_SWAP_LAYOUT_MODE=2 has physical pixels, as without fractional scaling.
# Writes shell.log and result.json; fails when a check does, and when there
# are none.
set -uo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH= cd -- "$here/../../.." && pwd)
out=$1
extension=${2:-}

if [ "$(id -u)" = 0 ] && [ ! -S /run/dbus/system_bus_socket ]; then
  mkdir -p /run/dbus
  dbus-daemon --system --fork
fi
rm -rf "$out"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings" "$out/data/gnome-shell/extensions" "$out/schemas"
chmod 0700 "$out/runtime"
if [ -n "$extension" ]; then
  cp -r "$extension" "$out/data/gnome-shell/extensions/tilingshell@ferrarodomenico.com"
  glib-compile-schemas "$out/data/gnome-shell/extensions/tilingshell@ferrarodomenico.com/schemas"
  cp "$repo/patches/tiling-shell/org.projectluma.tiling.gschema.xml" "$out/schemas/"
  glib-compile-schemas "$out/schemas"
  export GSETTINGS_SCHEMA_DIR="$out/schemas"
fi
keyfile=$out/config/glib-2.0/settings/keyfile
cat /etc/dconf/db/luma.d/* >"$keyfile" 2>/dev/null || :
cat >>"$keyfile" <<'KEYFILE'

[org/gnome/shell]
welcome-dialog-last-shown-version='999'
disable-user-extensions=false
enabled-extensions=['tilingshell@ferrarodomenico.com']

[org/gnome/desktop/interface]
enable-animations=true
KEYFILE
env -u DISPLAY -u WAYLAND_DISPLAY \
  XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" XDG_DATA_HOME="$out/data" \
  XDG_STATE_HOME="$out/state" XDG_CACHE_HOME="$out/cache" \
  GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none NO_AT_BRIDGE=1 \
  LUMA_SWAP_OUT="$out" LUMA_SWAP_APP="$here/app.py" \
  dbus-run-session -- timeout "${LUMA_SWAP_TIMEOUT:-1500}" gnome-shell --headless \
  --wayland-display swap-test --virtual-monitor 1920x1200 --virtual-monitor 2560x1440 \
  --automation-script="$here/driver.js" >"$out/shell.log" 2>&1
python3 - "$out" <<'PY'
import json, re, sys
out = sys.argv[1]
log = open(f"{out}/shell.log", errors="replace").read()
for line in re.findall(r"^INFO .*$", log, re.M):
    print(line)
try:
    results = json.load(open(f"{out}/result.json"))["results"]
except FileNotFoundError:
    sys.exit("no result: see shell.log")
bad = [r for r in results if not r["ok"]]
for r in bad:
    print(f"FAIL {r['name']} -- {r['detail']}")
errors = re.findall(r"^.*JS ERROR.*$", log, re.M)
for line in errors[:10]:
    print(line)
print(f"{len(results) - len(bad)} passed, {len(bad)} failed, {len(errors)} errors in the log")
sys.exit(1 if bad or errors or not results else 0)
PY
