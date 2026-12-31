#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# M6: load the q6voice port modules (MVM/CVS/CVP + VoiceMMode1 DAI).
# Registers APR drivers and the voice DAI component; the card probe defers
# until the voice DAI component registers. No-op without the voice DT nodes.
#
# Boot-race law (session 49): this unit starts at sysinit.target, which can
# run before the sound card probe has loaded q6afe. q6voice.ko needs
# q6afe_get_port_id + q6core_get_svc_api_info, so wait for q6afe (up to
# 60 s) before modprobing; the card probe re-runs once the component
# registers. Kit form (kernel-modules reattoll1.10): the modules live in
# the canonical module tree, so plain modprobe replaces the zstd+insmod
# bind-mount overlay dance.
set -eu
modprobe q6core 2>/dev/null || true
modprobe q6core 2>/dev/null || true
modprobe q6afe 2>/dev/null || true
i=0
while [ $i -lt 60 ]; do
    grep -q ' q6afe ' /proc/modules && break
    sleep 1
    i=$((i+1))
done
for m in q6voice_common q6mvm q6cvs q6cvp q6voice q6voice_dai; do
    modprobe $m 2>/dev/null || true
done
