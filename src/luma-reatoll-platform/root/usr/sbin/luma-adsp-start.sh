#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Start the ADSP remoteproc once firmware staging is done (sysinit).
# The ADSP must NOT auto-boot at kernel init (qcom,no-auto-boot on the
# reatoll ADSP DT node): the DSP opens the apr_audio_svc glink channel
# right after handover and never retries; at kernel init the kernel-side
# glink edge + apr listener can attach too late, which flakes audio on
# ~40-50% of boots (M2). Starting from sysinit collapses the race to the
# ms-scale window that warm restarts always win.
set -eu

for r in /sys/class/remoteproc/remoteproc*/; do
	[ -f "$r/name" ] || continue
	if [ "$(cat "$r/name")" = "adsp" ]; then
		if [ "$(cat "$r/state")" = "offline" ]; then
			echo start > "$r/state"
		fi
		exit 0
	fi
done

echo "luma-adsp-start: no adsp remoteproc found" >&2
exit 0
