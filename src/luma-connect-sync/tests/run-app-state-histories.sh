#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# run-app-state-histories.sh quick                       the package check's set, under a minute
# run-app-state-histories.sh long ADAPTER FROM TO [JOBS] [OPTIONS...]    e.g. long new 0 2000 8 out=/tmp
# PYTHON names the interpreter; LUMA_OLD_SYNC a tree of 9723d6d8's src/luma-connect-sync (adds the profile "older").
cd "$(dirname "$0")/.." || exit 2
export PYTHONPATH=.:tests PYTHONDONTWRITEBYTECODE=1
python=${PYTHON:-python3} mode=${1:-quick}
run() { "$python" tests/app_state_histories.py "$@"; }
if [ "$mode" = quick ]; then
    # without files over the limit: there the model itself still gives a false alarm (rule, large, seed 89)
    ordinary=profile=plain,offline,accidents,clocks,disks,lost,person,fresh bad=0
    for set in "rule 0 150" "decide 0 150" "new 0 6"; do run $set $ordinary || bad=1; done
    exit $bad
fi
name=$2 from=$3 to=$4 jobs=${5:-4}
shift; shift; shift; shift; [ $# -gt 0 ] && shift
step=$(( (to - from + jobs - 1) / jobs )) pids= bad=0
for job in $(seq 0 $((jobs - 1))); do
    first=$((from + job * step)) last=$((from + (job + 1) * step))
    [ "$last" -gt "$to" ] && last=$to
    nice "$python" tests/app_state_histories.py "$name" "$first" "$last" "$@" & pids="$pids $!"
done
for pid in $pids; do wait "$pid" || bad=1; done
exit $bad
