#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Luma audio boot guard v3.1 (2026-12-11): auto-recovery for the APR audio flake.
# The ADSP sometimes never opens the apr_audio_svc glink channel at boot
# (~4/10 boots) -> no apr bus, no q6 module autoload, no soundcard.
# Session-34 verdict (staged experiment, bootguard v2): the flake is
# DSP-INTERNAL - restarting hexagonrpcd-adsp-rootpd alone does NOT fix it,
# only a full ADSP remoteproc cycle does. v3 therefore skips the userspace
# stage and goes straight to the ADSP cycle + snd-sm8250 rebind.
# v3.1: resolve the ADSP remoteproc BY NAME, never by number - the numbering
# shifted when the modem got qcom,no-auto-boot (adsp=remoteproc1 now) and the
# hardcoded remoteproc2 cycled the CDSP instead, killing audio AND sensors.
# Recovery is verified in production (4/4 flakes recovered).
# Every run is logged to /var/lib/luma-bringup/audio-bootguard.log.
TAG=luma-audio-bootguard
LOG=/var/lib/luma-bringup/audio-bootguard.log
SND=/sys/bus/platform/drivers/snd-sm8250
RPROC=""
for r in /sys/class/remoteproc/remoteproc*; do
  [ "$(cat "$r/name" 2>/dev/null)" = "adsp" ] && RPROC="$r"
done

log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) $*" >> "$LOG"; echo "$*" | systemd-cat -t "$TAG" 2>/dev/null || true; }
wait_card() { local d=$((SECONDS + $1)); while [ $SECONDS -lt $d ]; do grep -q Realme /proc/asound/cards 2>/dev/null && return 0; sleep 2; done; return 1; }

mkdir -p /var/lib/luma-bringup
if [ -z "$RPROC" ]; then log "FAIL: no adsp remoteproc found"; exit 1; fi
if wait_card 90; then log "OK: soundcard present"; exit 0; fi
log "MISSING: no soundcard 90s after boot - ADSP cycle (flake is DSP-internal, session-34 verdict)"
# Self-sufficient recovery: the ADSP opens apr_audio_svc only with
# qrtr_smd loaded (session 57); make sure it is there before cycling.
modprobe qrtr_smd 2>/dev/null || true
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
