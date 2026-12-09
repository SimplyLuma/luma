#!/bin/sh
# M2: load the patched qcom_q6v5_pas (honors qcom,no-auto-boot on the ADSP node)
# in place of the blacklisted stock module. Dependency modules are the stock ones.
set -eu
if grep -q "^qcom_q6v5_pas " /proc/modules; then
    exit 0
fi
for dep in qcom_q6v5 qcom_common qcom_sysmon qcom_pil_info; do
    modprobe "$dep" 2>/dev/null || true
done
insmod /etc/luma-modules/qcom_q6v5_pas.ko
