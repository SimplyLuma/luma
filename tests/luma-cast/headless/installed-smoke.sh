#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Inside session.sh with CAST_INSTALLED=1: the packaged command, D-Bus activation, a cast, and stop.
set -e
command -v luma-cast
luma-cast list --wait 3
luma-cast start "Loopback TV" --mode screen --audio local
sleep 3
luma-cast status
luma-cast stop
sleep 1
luma-cast remembered
gsettings get org.projectluma.cast default-audio
