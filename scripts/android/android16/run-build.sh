#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# On luma-build: build the RCS instance images under the shared heavy-job lock.
# One-shot container (--rm, attached), so no conmon outlives luma-heavy's lock; it runs in
# luma-heavy.slice so the thermal guard can freeze it.
# P is the project directory with src/, ccache/, out/ and a Luma checkout in luma/.
set -euo pipefail
P=${P:-/srv/dev-storage/projects/rcs-android16}
mkdir -p "$P/out-logs"
# Terminal state for watchers: written on every exit, success or failure, by the trap.
MARK=$P/out-logs/BUILD-STATUS
rm -f "$MARK"
trap 'rc=$?; if [ $rc -eq 0 ]; then echo "BUILD-DONE $(date -u +%FT%TZ)" > "$MARK"; else echo "BUILD-FAILED rc=$rc $(date -u +%FT%TZ)" > "$MARK"; fi' EXIT
avail=$(df --output=avail -B1G "$P" | tail -1 | tr -d ' ')
[ "$avail" -ge 300 ] || { echo "need 300G free on $P, have ${avail}G"; exit 1; }
systemctl is-active -q luma-os-nightly.service luma-os-media.service && { echo "nightly running"; exit 1; }
mkdir -p "$P/out" "$P/ccache" "$P/out-logs"
common=(--rm --network none --security-opt label=disable -e JOBS="${JOBS:-12}" ${LUMA_LUNCH:+-e LUMA_LUNCH=$LUMA_LUNCH}
  -v "$P/src:/src" -v "$P/ccache:/ccache" -v "$P/out:/out" -v "$P/luma:/luma:ro")
# Preflight outside the heavy lock: integrate, lunch and dumpvars fail config errors in minutes.
nice -n 10 podman run "${common[@]}" localhost/luma-android16-builder:1 bash /luma/scripts/android/android16/build.sh preflight
luma-heavy podman run --rm --network none --security-opt label=disable \
  --cgroup-parent luma-heavy.slice --memory 44g --cpus "${CPUS:-12}" -e JOBS="${JOBS:-12}" ${LUMA_LUNCH:+-e LUMA_LUNCH=$LUMA_LUNCH} \
  -v "$P/src:/src" -v "$P/ccache:/ccache" -v "$P/out:/out" -v "$P/luma:/luma:ro" \
  localhost/luma-android16-builder:1 bash /luma/scripts/android/android16/build.sh
