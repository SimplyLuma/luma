#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# M2: load the patched qcom_q6v5_pas (honors qcom,no-auto-boot on the ADSP node)
# in place of the blacklisted stock module. The patched module ships in the
# kernel-modules-luma-reatoll package at the standard modules path; the
# blacklist only stops alias-driven auto-load, an explicit modprobe by name
# loads it. Dependency modules are the stock ones.
set -eu
if grep -q "^qcom_q6v5_pas " /proc/modules; then
    exit 0
fi
for dep in qcom_q6v5 qcom_common qcom_sysmon qcom_pil_info; do
    modprobe "$dep" 2>/dev/null || true
done
modprobe qcom_q6v5_pas
