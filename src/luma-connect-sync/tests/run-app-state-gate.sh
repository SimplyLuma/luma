#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# run-app-state-gate.sh COMMIT NUMBER [PART...] [accept=KIND,..]   (CORES=2: no more than two) the whole gate on one commit, in the background
# run-app-state-gate.sh wait COMMIT       until it ends, then the table     | table COMMIT | stop COMMIT
# For a build machine with systemd and podman. ROOT holds trees/COMMIT (src/luma-connect-sync as of that commit), old (the
# version before whole states) and runs/COMMIT; IMAGE has python3, python3-cryptography and what the package check needs. Each commit's run is a unit and a container of its own; started again, it goes on.
# Histories live in memory only, the root is read-only: just the finished pieces and the table are written to the disk.
# While the machine's thermal guard holds everything, a run waits.
set -eu
root=${ROOT:-/srv/ssd-build/appsync-proof} image=${IMAGE:-localhost/appsync-proof:1}
case $1 in
wait) while systemctl is-active -q "appsync-gate-$2"; do sleep 30; done; cat "$root/runs/$2/table.txt"; exit ;;
table) cat "$root/runs/$2/table.txt"; exit ;;
stop) systemctl stop "appsync-gate-$2"; exit ;;
esac
commit=$1 unit=appsync-gate-$1
shift
[ -d "$root/trees/$commit/tests" ] || { echo "no tree of $commit" >&2; exit 2; }
mkdir -p "$root/runs/$commit"
echo "$commit" > "$root/runs/$commit/commit"
chown -R 1000:1000 "$root/runs/$commit"
systemctl reset-failed "$unit" 2> /dev/null || true
systemd-run -q --unit "$unit" --collect -p TimeoutStopSec=60 -p ExecStop="/usr/bin/podman stop -t 5 $unit" \
    sh -c 'while [ "$(systemctl show luma-heavy.slice -p FreezerState --value)" = frozen ]; do sleep 60; done; exec "$@"' sh \
    podman run --rm --init --name "$unit" --cpus "${CORES:-12}" --network none -u 1000 -w /tree -v "$root/trees/$commit:/tree:ro,z" -v "$root/old:/old:ro,z" \
    -v "$root/runs/$commit:/out:z" --read-only --tmpfs /tmp:size=11g,mode=1777,notmpcopyup \
    --tmpfs /home/conform:size=1g,mode=0777,notmpcopyup -e HOME=/home/conform -e TMPDIR=/tmp -e PYTHONPATH=.:tests \
    -e PYTHONDONTWRITEBYTECODE=1 -e CORES="${CORES:-12}" -e LUMA_OLD_SYNC=/old "$image" nice -n 15 python3 -W ignore tests/app_state_gate.py /out "$@"
echo "$unit"
