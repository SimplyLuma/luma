#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# before: Fedora packages (/root/rpms-stock). after: Luma RPMs from CI (/root/rpms).
# after-dev: patched wpa_supplicant built in the VM, stock NetworkManager.
set -euo pipefail
v=$1
systemctl stop NetworkManager wpa_supplicant 2>/dev/null || true
umount /usr/sbin/wpa_supplicant 2>/dev/null || true
case $v in
  before|after-dev) rpm -U --oldpackage --replacepkgs --nodeps /root/rpms-stock/*.rpm ;;
  after) rpm -U --oldpackage --replacepkgs --nodeps /root/rpms/*.rpm ;;
esac
[ $v = after-dev ] && mount --bind /usr/local/sbin/wpa_supplicant-luma /usr/sbin/wpa_supplicant
systemctl start NetworkManager
sleep 3
q=$(rpm -q NetworkManager wpa_supplicant)
echo "$q"
case $v in
  after) echo "$q" | grep -q 'NetworkManager-1.56.1-2.luma.2' && echo "$q" | grep -q 'wpa_supplicant-2.11-9.luma.1' ;;
  *) ! echo "$q" | grep -q luma ;;
esac
