#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Headless test of double tap to wake (patches/mutter 0060). Runs GNOME Shell
# on a virtual 1920x1080 monitor with the Mutter under test, maps a Clutter
# virtual touchscreen to it, turns the screens off through DisplayConfig's
# PowerSaveMode and checks with the core idle monitor which touches count as
# activity (driver.js). Needs Fedora 44 with gnome-shell and that Mutter,
# mesa-dri-drivers and dbus-daemon, and a running system bus; no GPU, display
# server or logind. Without logind, /run/systemd/seats must not exist (GNOME
# Shell then uses its dummy login manager). In a Fedora 44 container, as root:
#   dnf install gnome-shell mesa-dri-drivers dbus-daemon python3 mutter*.rpm
#   rm -rf /run/systemd/seats; mkdir -p /run/dbus; dbus-daemon --system --fork
#
#   run.sh OUTDIR
#
# The shell log and result.json land in OUTDIR; the exit status is the number
# of failures.
set -euo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings" "$out/data"
chmod 0700 "$out/runtime"
rm -f "$out"/*.log "$out/result.json"

cat >"$out/config/glib-2.0/settings/keyfile" <<'KEYFILE'
[org/gnome/shell]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
enable-animations=false
KEYFILE

rpm -q mutter gnome-shell >"$out/packages.txt" 2>&1 || :

status=0
env -u DISPLAY -u WAYLAND_DISPLAY \
  XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" \
  XDG_DATA_HOME="$out/data" GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 \
  GTK_A11Y=none NO_AT_BRIDGE=1 LUMA_WAKE_OUT="$out" \
  dbus-run-session -- timeout 300 gnome-shell --headless \
  --virtual-monitor 1920x1080 --automation-script="$here/driver.js" \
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
