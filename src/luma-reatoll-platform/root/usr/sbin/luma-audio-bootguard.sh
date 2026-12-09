#!/bin/bash
# Luma audio boot guard (2026-12-09): the ADSP sometimes never opens the
# apr_audio_svc glink channel at boot (2/4 boots 2026-12-09) -> no apr bus,
# no q6 module autoload, no soundcard. This guard waits for the soundcard
# after boot and, if missing, restarts the ADSP remoteproc (verified
# recovery) and rebinds the machine driver if needed. Every run is logged
# to /var/lib/luma-bringup/audio-bootguard.log to track recurrence.
TAG=luma-audio-bootguard
LOG=/var/lib/luma-bringup/audio-bootguard.log
RPROC=/sys/class/remoteproc/remoteproc2
SND=/sys/bus/platform/drivers/snd-sm8250

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG"; echo "$*" | systemd-cat -t "$TAG" 2>/dev/null || true; }
wait_card() { local d=$((SECONDS + $1)); while [ $SECONDS -lt $d ]; do grep -q Realme /proc/asound/cards 2>/dev/null && return 0; sleep 2; done; return 1; }

mkdir -p /var/lib/luma-bringup
if wait_card 90; then log "OK: soundcard present"; exit 0; fi
log "MISSING: no soundcard 90s after boot - ADSP restart recovery"
systemctl stop hexagonrpcd-adsp-rootpd hexagonrpcd-ssc
echo stop > "$RPROC/state"; sleep 3
echo start > "$RPROC/state"; sleep 8
systemctl start hexagonrpcd-adsp-rootpd hexagonrpcd-ssc
if wait_card 45; then log "RECOVERED: card up after ADSP restart"; exit 0; fi
log "still missing after ADSP restart - trying snd-sm8250 rebind"
echo sound > "$SND/unbind" 2>/dev/null; sleep 2; echo sound > "$SND/bind" 2>/dev/null
if wait_card 30; then log "RECOVERED: card up after ADSP restart + rebind"; exit 0; fi
log "FAILED: no soundcard after full recovery - manual investigation needed"
exit 1
