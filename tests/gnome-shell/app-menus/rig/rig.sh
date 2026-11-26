#!/bin/bash
# rig.sh SCENARIO [KEY=VALUE...]: headless Luma Shell (patched mutter + Luma
# gnome-shell, presentation sources from /srv/ssd-build/app-menus-insets/repo) runs
# tests/gnome-shell/presentation/run.sh with PRESENTATION_AUTOMATION=SCENARIO.
# RIG_X11=1 runs it without --no-x11 (Xwayland). PRESENTATION_*, RIG_NAME
# and RIG_X11 from the environment or KEY=VALUE args pass
# through. Rebuilds mutter/gnome-shell only when their patches changed.
# Usage: ssh luma-build 'luma-heavy nice bash /srv/ssd-build/app-menus-insets/rig.sh tests/gnome-shell/presentation/initial-configure.js'
set -uo pipefail
[ $# -ge 1 ] || { echo "usage: rig.sh SCENARIO [PRESENTATION_X=Y...]"; exit 2; }
C=app-menus-insets-rig scenario=$1; shift
envs=()
while IFS= read -r kv; do envs+=(-e "$kv"); done < <(env | grep -E "^(PRESENTATION_|RIG_NAME=|RIG_X11=|MUTTER_DEBUG)")
for kv in "$@"; do envs+=(-e "$kv"); done
[ "$(podman inspect -f '{{.State.Running}}' $C 2>/dev/null)" = true ] || podman start $C >/dev/null 9>&-
podman exec "${envs[@]}" $C python3 /x/reap.py bash /x/inner.sh "$scenario" > /srv/ssd-build/app-menus-insets/last-rig.log 2>&1
rc=$?
grep -E '^(PASS|FAIL|RIG-FAIL|PREP-FAIL|mutter rebuilt|gnome-shell re-prepared|out:)' /srv/ssd-build/app-menus-insets/last-rig.log | tail -40
[ $rc = 0 ] || { grep -vE '^(PASS|FAIL)' /srv/ssd-build/app-menus-insets/last-rig.log | tail -5; echo "RIG rc=$rc (full: /srv/ssd-build/app-menus-insets/last-rig.log)"; }
exit $rc
