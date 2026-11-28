#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Inside session.sh: cast with sound to the receiver; check the per-session sink, the default
# output switch and restore, and that audio frames reach the backend.
luma() { python3 -m luma_cast.cli "$@"; }
before=$(pw-metadata -n default 0 default.configured.audio.sink 2>/dev/null | grep -o "value:'[^']*'")
echo "default before: ${before:-<none>}"
luma list --wait 2 >/dev/null
luma start "Loopback TV" --mode screen --audio receiver
# The sound output moves to the cast once the session is streaming; software
# encoding in a build container can take several seconds to get there.
for i in $(seq 1 60); do
  luma status 2>/dev/null | grep -q "^streaming" && break
  sleep 0.5
done
sleep 1
echo "--- nodes"; pw-cli ls Node | grep -E 'node.name|node.description|media.class' | grep -B1 -A1 luma_cast
echo "--- default while casting: $(pw-metadata -n default 0 default.configured.audio.sink | grep -o "value:'[^']*'")"
timeout 4 gst-launch-1.0 -q audiotestsrc wave=sine freq=880 is-live=true ! audio/x-raw,rate=48000,channels=2 ! pipewiresink 2>&1 | tail -2
luma status
gdbus call --session -d org.projectluma.Cast1.Backend.Loopback -o /org/projectluma/Cast1/Backend -m org.projectluma.Cast1.Loopback.GetStats | grep -o "'audio-frames': <uint32 [0-9]*>"
luma stop
sleep 2
echo "--- default after: $(pw-metadata -n default 0 default.configured.audio.sink 2>/dev/null | grep -o "value:'[^']*'")"
pw-cli ls Node | grep -c luma_cast || true
