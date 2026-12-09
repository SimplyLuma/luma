#!/bin/bash
# Luma audio boot guard v3 (2026-12-09): auto-recovery for the APR audio flake.
# The ADSP sometimes never opens the apr_audio_svc glink channel at boot
# (~4/10 boots) -> no apr bus, no q6 module autoload, no soundcard.
# Session-34 verdict (staged experiment, bootguard v2): the flake is
# DSP-INTERNAL - restarting hexagonrpcd-adsp-rootpd alone does NOT fix it,
# only a full ADSP remoteproc cycle does. v3 therefore skips the userspace
# stage and goes straight to the ADSP cycle + snd-sm8250 rebind.
# Recovery is verified in production (4/4 flakes recovered).
# Every run is logged to /var/lib/luma-bringup/audio-bootguard.log.
TAG=luma-audio-bootguard
LOG=/var/lib/luma-bringup/audio-bootguard.log
RPROC=/sys/class/remoteproc/remoteproc2
SND=/sys/bus/platform/drivers/snd-sm8250

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG"; echo "$*" | systemd-cat -t "$TAG" 2>/dev/null || true; }
wait_card() { local d=$((SECONDS + $1)); while [ $SECONDS -lt $d ]; do grep -q Realme /proc/asound/cards 2>/dev/null && return 0; sleep 2; done; return 1; }

mkdir -p /var/lib/luma-bringup
if wait_card 90; then log "OK: soundcard present"; exit 0; fi
log "MISSING: no soundcard 90s after boot - ADSP cycle (flake is DSP-internal, session-34 verdict)"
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
