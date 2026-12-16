#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# X11 windows with a minimum size larger than their tile: run min-trace.js in a
# headless Shell. Expects tests/tiling-shell/window-memory at /wm/test and this
# directory at /wm/min inside a Fedora 44 container with the Luma Shell and
# Mutter, Xwayland, gtk3, python3-gobject, python3-xlib, xterm and xeyes.
#   run.sh [extension-source-dir]   (MIN_TRACE_ONLY=xlib,gtk3,xterm,xeyes;
#                                    MIN_TRACE_N launches per client, default 20)
# Exits non-zero when any check fails, and when nothing was checked at all.
set -u
out=${WM_OUT:-/wm/out-min}
WM_SCRIPT=/wm/min/min-trace.js WM_OUT=$out MIN_TRACE_DIR=/wm/min WM_TIMEOUT=${WM_TIMEOUT:-3600} \
  bash /wm/test/run.sh "${1:-}" >/dev/null 2>&1
log=$out/shell.log
grep -E '\[mintrace\] ' "$log" | sed 's/.*\[mintrace\] //'
done_line=$(grep -c '\[mintrace\] DONE ' "$log")
failed=$(grep -c '\[mintrace\] FAIL ' "$log")
passed=$(grep -c '\[mintrace\] PASS ' "$log")
if [ "$done_line" -ne 1 ] || [ "$passed" -eq 0 ] || [ "$failed" -ne 0 ]; then
  echo "min-trace: $passed passed, $failed failed, finished $done_line time(s)" >&2
  exit 1
fi
echo "min-trace: $passed passed"
