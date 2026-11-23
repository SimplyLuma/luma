#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# before (multi-BSS scenarios; single/g24only kept), after (all), iwd backend (key ones).
R=/root/harness/results
cd /root/harness && python3 -c "import run; run.teardown()"
mkdir -p $R/first-activation
for d in hover choose drop six-wpa2 six-sae multiap; do mv $R/$d-before $R/first-activation/ 2>/dev/null; done
mv $R/*-after $R/first-activation/ 2>/dev/null
rm -f $R/metrics-*.jsonl
bash /root/harness/vm-variant.sh before > $R/variant-before.log 2>&1 || exit 1
bash /root/harness/suite.sh before hover choose drop six-wpa2 six-sae multiap > $R/suite-before.log 2>&1
bash /root/harness/vm-variant.sh after > $R/variant-after.log 2>&1 || exit 1
bash /root/harness/suite.sh after > $R/suite-after.log 2>&1
systemctl stop NetworkManager wpa_supplicant
rpm -Uvh --force --nodeps /root/rpms-stock/*.rpm > $R/variant-iwd.log 2>&1
printf '[device]\nwifi.backend=iwd\n' > /etc/NetworkManager/conf.d/95-iwd.conf
mkdir -p /etc/iwd; printf '[General]\nAddressRandomization=disabled\n' > /etc/iwd/main.conf
systemctl start iwd; systemctl start NetworkManager; sleep 5
bash /root/harness/suite.sh iwd hover choose drop > $R/suite-iwd.log 2>&1
systemctl stop NetworkManager iwd; rm -f /etc/NetworkManager/conf.d/95-iwd.conf; systemctl start NetworkManager
echo campaign done > $R/campaign.done
