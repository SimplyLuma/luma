#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# On luma-build: build the RCS instance images under the shared heavy-job lock.
# One-shot container (--rm, attached), so no conmon outlives luma-heavy's lock; it runs in
# luma-heavy.slice so the thermal guard can freeze it.
# P is the project directory with src/, ccache/, out/ and a Luma checkout in luma/.
# CCACHE puts the compiler cache elsewhere (the SSD); the tree itself may stay on the HDD.
# KEYS is the Luma Android release-key directory. It is mounted read-only inside the tree for the
# build only; the keys never leave luma-build. Without it the build falls back to test-keys.
set -euo pipefail
P=${P:-/srv/dev-storage/projects/rcs-android16}
mkdir -p "$P/out-logs"
# Terminal state for watchers: written on every exit, success or failure, by the trap.
MARK=$P/out-logs/BUILD-STATUS
echo "BUILD-QUEUED $(date -u +%FT%TZ)" > "$MARK"
trap 'exit 143' TERM INT
trap 'rc=$?; if [ $rc -eq 0 ]; then echo "BUILD-DONE $(date -u +%FT%TZ)" > "$MARK"; else echo "BUILD-FAILED rc=$rc $(date -u +%FT%TZ)" > "$MARK"; fi' EXIT
avail=$(df --output=avail -B1G "$P" | tail -1 | tr -d ' ')
[ "$avail" -ge 300 ] || { echo "need 300G free on $P, have ${avail}G"; exit 1; }
CCACHE=${CCACHE:-$P/ccache}
CCACHE_MAX=${CCACHE_MAX:-80G}
mkdir -p "$CCACHE"
cavail=$(df --output=avail -B1G "$CCACHE" | tail -1 | tr -d ' ')
[ "$cavail" -ge $(( 100 + ${CCACHE_MAX%G} )) ] || { echo "ccache cap ${CCACHE_MAX} would leave under 100G free on $CCACHE"; exit 1; }
KEYS=${KEYS:-/srv/luma-build/android-release-keys}
keymount=()
if [ -f "$KEYS/releasekey.pk8" ]; then
  mkdir -p "$P/src/vendor/lineage-priv/luma-keys-ro"
  keymount=(-v "$KEYS:/src/vendor/lineage-priv/luma-keys-ro:ro")
fi
systemctl is-active -q luma-os-nightly.service luma-os-media.service && { echo "nightly running"; exit 1; }
mkdir -p "$P/out" "$P/out-logs"
common=(--rm --network none --security-opt label=disable -e JOBS="${JOBS:-12}" -e CCACHE_MAX="$CCACHE_MAX" ${LUMA_LUNCH:+-e LUMA_LUNCH=$LUMA_LUNCH}
  -v "$P/src:/src" "${keymount[@]}" -v "$CCACHE:/ccache" -v "$P/out:/out" -v "$P/luma:/luma:ro")
# Preflight outside the heavy lock: integrate, lunch and dumpvars fail config errors in minutes.
[ -n "${SKIP_PREFLIGHT:-}" ] || nice -n 10 podman run "${common[@]}" localhost/luma-android16-builder:3 bash /luma/scripts/android/android16/build.sh preflight
# GO: hold here, outside the heavy lock, until this file exists (the coordinator creates it when a
# multi-hour build won't block a nightly or the merge queue). luma-heavy's lock is not fair.
if [ -n "${GO:-}" ]; then
  echo "BUILD-WAITING-GO $(date -u +%FT%TZ)" > "$MARK"
  until [ -e "$GO" ]; do sleep 300; done
  echo "BUILD-QUEUED $(date -u +%FT%TZ)" > "$MARK"
fi
luma-heavy podman run "${common[@]}" --cgroup-parent luma-heavy.slice --memory 44g --cpus "${CPUS:-12}" \
  localhost/luma-android16-builder:3 bash /luma/scripts/android/android16/build.sh
# fsck.erofs cannot extract SELinux labels onto the project disk, so check the image as the kernel sees
# it: a read-only loop mount in a private mount namespace (gone when the check exits).
if ! nice unshare -m --propagation private sh -c 'm=$(mktemp -d) && mount -o ro,loop -t erofs "$1/out/system.img" "$m" && { python3 "$2" "$m" check; r=$?; umount "$m"; rmdir "$m"; exit $r; }' sh "$P" "$(dirname "$0")/acls.py"; then
  rm -f "$P/out/SHA256SUMS"; echo "system.img carries POSIX ACLs"; exit 1
fi
