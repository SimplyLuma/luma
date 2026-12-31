#!/bin/sh
# Started by luma-esim after a verified profile enable/disable. The CP loads
# the newly enabled profile only after a card power cycle on stack 0 (the
# tmo2 switch): stop ModemManager, SET_SIM_CARD_POWER 0/1, start it again and
# let the radio unit switch the radio back on. The SIT helper's output is
# discarded (it prints modem identifiers).
log() { echo "luma-fold-esim-switch: $*"; }
# luma-esim starts this only without a call; one may have begun since, an emergency call above all.
# Luma's call guard answers for all phones; an OS without it: does ModemManager list one that is not over? No answer
# counts as a call for two minutes.
guard=${LUMA_CALL_GUARD:-/usr/libexec/luma-call-guard}
silent=0
calling() {
	[ ! -x "$guard" ] || { "$guard" busy >/dev/null; return; }
	calls=$(timeout 20 mmcli -m any --voice-list-calls 2>/dev/null) || { silent=$((silent + 1)); [ $silent -le 24 ]; return; }
	silent=0
	echo "$calls" | grep '/Call/' | grep -qv '(terminated)'
}
while calling; do log "waiting for the end of a call"; sleep 5; done
log "reloading the card after a profile switch"
systemctl stop ModemManager.service
timeout -s KILL 120 python3 /var/lib/luma-fold/modem/luma-fold-modem-sit.py --slot-map --sim-cycle >/dev/null 2>&1
log "card power cycle finished (status $?)"
systemctl start ModemManager.service
systemctl try-restart luma-fold-modem-radio.service
log "ModemManager restarted"
