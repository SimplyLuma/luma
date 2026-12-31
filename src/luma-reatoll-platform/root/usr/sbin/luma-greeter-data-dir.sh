#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# gdm-greeter is a systemd DynamicUser (io.systemd.DynamicUser): it only
# resolves while the greeter session is open, so a tmpfiles.d rule cannot
# create its persistent XDG_DATA_HOME at boot (systemd-tmpfiles-setup runs
# before the user exists and fails with "Unknown user"). Wait for the
# user, then create the seat data dir with the same ownership as the
# state and config dirs. See 90-luma-greeter-data-home.
i=0
while [ "$i" -lt 60 ]; do
	getent passwd gdm-greeter >/dev/null 2>&1 && break
	sleep 1
	i=$((i+1))
done
if getent passwd gdm-greeter >/dev/null 2>&1; then
	install -d -m 0700 -o gdm-greeter -g nfsnobody /var/lib/gdm/seat0/data
fi
exit 0
