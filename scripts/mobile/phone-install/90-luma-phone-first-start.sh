#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# The installed Luma's slot step (src/luma-phone-helper): from /run, because
# it belongs to this boot image and not to the system.
[ -f /sysroot/ostree/deploy/luma/var/lib/luma-phone/receipt.json ] || [ -f /sysroot/var/lib/luma-phone/receipt.json ] || exit 0
mkdir -p /run/luma-phone /run/systemd/system/multi-user.target.wants
cp -r /luma-phone/config /luma-phone/luma-phone-first-start /run/luma-phone/
cp /luma-phone/luma-phone-first-start.service /run/systemd/system/
ln -sf ../luma-phone-first-start.service /run/systemd/system/multi-user.target.wants/luma-phone-first-start.service
exit 0
