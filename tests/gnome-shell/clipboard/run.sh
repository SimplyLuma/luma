#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Headless test of Universal Clipboard's shell half (ADR-062, patches/gnome-shell
# 0409 lumaClipboard.js) on a real Mutter: copies made in the Shell and by a
# Wayland client reach Connect Sync (a stand-in on a private bus), secrets and
# password apps don't, and a copy from another device is put on the clipboard
# for apps to paste, only when it is newer than the last copy made here.
# Needs Fedora 44 with gnome-shell,
# python3-gobject, mesa-dri-drivers and dbus-daemon, and a system bus without
# logind (in a container: dbus-daemon --system --fork; rm -rf /run/systemd/seats).
#
#   run.sh OUTDIR [lumaClipboard.js]
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH= cd -- "$here/../../.." && pwd)
out=$1
module=${2:-}
rm -rf "$out"; mkdir -p "$out/runtime" "$out/config" "$out/module"; chmod 0700 "$out/runtime"
if [ -n "$module" ]; then
  cp "$module" "$out/module/lumaClipboard.js"
else
  python3 - "$repo/patches/gnome-shell/0409-universal-clipboard.patch" "$out/module/lumaClipboard.js" <<'PY'
import sys
lines, take = [], False
for line in open(sys.argv[1]):
    if line.startswith("+++ "):
        take = line.strip() == "+++ b/js/ui/lumaClipboard.js"
        continue
    if take and line.startswith("diff --git"):
        break
    if take and line.startswith("+"):
        lines.append(line[1:])
open(sys.argv[2], "w").write("".join(lines))
PY
fi
sed -i -e "s#from '\./#from 'resource:///org/gnome/shell/ui/#" "$out/module/lumaClipboard.js"
rpm -q mutter gnome-shell >"$out/packages.txt" 2>&1 || :
env -u DISPLAY -u WAYLAND_DISPLAY XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" \
  GSETTINGS_BACKEND=memory LIBGL_ALWAYS_SOFTWARE=1 NO_AT_BRIDGE=1 \
  CLIP_OUT="$out" CLIP_MODULE="$out/module/lumaClipboard.js" CLIP_FAKE="$here/fake-sync.py" \
  dbus-run-session -- timeout 300 gnome-shell --headless --wayland --virtual-monitor 1280x800 \
    --wayland-display=luma-clip --automation-script="$here/driver.js" >"$out/shell.log" 2>&1 || :
python3 - "$out/result.json" <<'PY'
import json, sys
try:
    results = json.load(open(sys.argv[1]))["results"]
except FileNotFoundError:
    print("no result"); sys.exit(1)
failed = [r for r in results if not r["ok"]]
for r in results:
    print(("PASS " if r["ok"] else "FAIL ") + r["name"] + ("" if r["ok"] else "  -- " + r["detail"]))
print(f"{len(results) - len(failed)} passed, {len(failed)} failed")
sys.exit(min(len(failed), 100))
PY
