#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Inside session.sh: list, start a mirror cast, snapshot, stop.
set -x
luma() { python3 -m luma_cast.cli "$@"; }
luma list --wait 2
luma displays
timeout 60 python3 -m luma_cast.cli start "Loopback TV" --mode screen --audio local
sleep 4
luma status
gdbus call --session -d org.projectluma.Cast1.Backend.Loopback -o /org/projectluma/Cast1/Backend \
  -m org.projectluma.Cast1.Loopback.Snapshot "$CAST_OUT/mirror"
gdbus call --session -d org.projectluma.Cast1.Backend.Loopback -o /org/projectluma/Cast1/Backend \
  -m org.projectluma.Cast1.Loopback.GetStats
luma stop
sleep 2
