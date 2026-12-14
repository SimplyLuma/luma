#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# run-app-state-gate.sh COMMIT [SEEDS] [PART..] [accept=KIND,..]   the whole gate on one commit; waits, shows the table; the last line is
#                                          GATE-GREEN or GATE-RED with the number of faults. Started again it goes on where it was, or waits with the one that runs.
# run-app-state-gate.sh start|table|stop COMMIT [SEEDS]    without waiting | the table as it is now | end it, what is done stays
# For a build machine with systemd, podman and luma-heavy (one lock for heavy jobs, waits while the machine is hot). The gate runs in
# chunks, each of which takes the lock anew, so that other work gets its turn; never on more than CORES (4).
# ROOT holds trees/COMMIT (src/luma-connect-sync as of that commit, with guide.md, and stops-done: scenarios of stops that needn't run),
# olds/base (the version before whole states), olds/43 47 49 safe 50 51 (released ones), units/luma_43 luma_97, and runs/COMMIT. IMAGE has python3,
# python3-cryptography and what the package check needs. Histories live in memory only, the root is read-only: just the finished
# pieces and the table are written to the disk.
set -eu
root=${ROOT:-/srv/ssd-build/appsync-proof} image=${IMAGE:-localhost/appsync-proof:1} cores=${CORES:-4} do=wait
case $1 in start|table|stop|run) do=$1; shift ;; esac
commit=$1; shift
seeds=200; case ${1:-} in [0-9]*) seeds=$1; shift ;; esac
unit=appsync-gate-$commit out=$root/runs/$commit tree=$root/trees/$commit olds="43 47 49 safe 50 51"

chunk() {       # NUMBER PART..
    [ ! -e "$out/stop" ] || exit 1
    luma-heavy podman run --rm --init --name "$unit" --cpus "$cores" --network none -u 1000 -w /tree -v "$tree:/tree:ro,z" -v "$root/olds:/olds:ro,z" \
        -v "$root/units:/units:ro,z" -v "$out:/out:z" --read-only --tmpfs /tmp:size=8g,mode=1777,notmpcopyup --tmpfs /home/conform:size=1g,mode=0777,notmpcopyup \
        -e HOME=/home/conform -e TMPDIR=/tmp -e PYTHONPATH=.:tests -e PYTHONDONTWRITEBYTECODE=1 -e CORES="$cores" -e LUMA_OLD_SYNC=/olds/base -e LUMA_OLD_TREES=/olds \
        -e LUMA_43=/units/luma_43 -e LUMA_97=/units/luma_97 -e LUMA_SAFE=/olds/51 -e LUMA_STOPS=all -e LUMA_ANEW_SEEDS=200 -e LUMA_SYNC_GUIDE=/tree/guide.md -e STOPS_DONE="$(cat "$tree/stops-done" 2> /dev/null || :)" \
        "$image" nice -n 15 python3 -W ignore tests/app_state_gate.py /out "$@" || :         # faults are in the table
}

case $do in
table) cat "$out/table.txt"; exit ;;
stop) touch "$out/stop"; systemctl stop "$unit"; exit ;;
run)
    accept=$(printf '%s\n' "$@" | grep '^accept=' || :)
    if [ -n "$(printf '%s\n' "$@" | grep -v '^accept=' || :)" ]; then
        chunk "$seeds" "$@" final
    else
        older=$(printf 'older@%s ' $olds)
        n=0; while [ $n -lt "$seeds" ]; do n=$((n + 40)); [ $n -le "$seeds" ] || n=$seeds; chunk $n profiles account $older $accept; done
        chunk 1 suite mutants $accept
        for i in 0 1 2 3 4 5; do chunk 1 stops stops@50 group=$i/6 $accept; done
        chunk "$seeds" profiles account $older suite mutants stops stops@50 $accept final
    fi
    case $(tail -n 1 "$out/table.txt") in GATE-*) ;; *) echo "GATE-RED 1: no result" >> "$out/table.txt" ;; esac
    exit ;;
esac
if ! systemctl is-active -q "$unit"; then
    [ -d "$tree/tests" ] || { echo "no tree of $commit" >&2; exit 2; }
    for each in base $olds; do [ -d "$root/olds/$each/luma_connect_sync" ] || { echo "no older version $each" >&2; exit 2; }; done
    mkdir -p "$out"; rm -f "$out/stop"; echo "$commit" > "$out/commit"; [ ! -e "$out/table.txt" ] || sed -i '/^GATE-/d' "$out/table.txt"
    chown -R 1000:1000 "$out"
    systemctl reset-failed "$unit" 2> /dev/null || :
    systemd-run -q --unit "$unit" --collect -p TimeoutStopSec=60 -p ExecStop="/bin/sh -c 'touch $out/stop; /usr/bin/podman stop -t 5 $unit || :'" \
        -E ROOT="$root" -E IMAGE="$image" -E CORES="$cores" -E PATH="$PATH" sh "$tree/tests/run-app-state-gate.sh" run "$commit" "$seeds" "$@"
fi
[ $do = wait ] || { echo "$unit"; exit; }
while systemctl is-active -q "$unit"; do sleep 30; done
[ ! -e "$out/table.txt" ] || cat "$out/table.txt"
case $(tail -n 1 "$out/table.txt") in GATE-GREEN) ;; GATE-RED*) exit 1 ;; *) echo "GATE-RED 1: ended early, start it again to go on"; exit 1 ;; esac
