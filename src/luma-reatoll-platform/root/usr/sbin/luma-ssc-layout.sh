#!/bin/bash
# Rebuild the hexagonrpc layout for the SSC sensors protection domain
# (/run is a tmpfs: msm-firmware-loader remounts sensors/registry and
# socinfo/ every boot, the full layout has to be rebuilt every boot).
set -e
ROOT=/run/msm-firmware-loader/hexagonrpc
MNT=/run/msm-firmware-loader/mnt
mkdir -p "$ROOT/sensors/persist"
ln -sfn "$MNT/vendor/etc/sensors/sns_reg_config" "$ROOT/sensors/sns_reg.conf"
ln -sfn "$MNT/vendor/etc/sensors/config" "$ROOT/sensors/config"
ln -sfn "$MNT/persist/sensors/registry/registry" "$ROOT/sensors/registry"
if [ ! -d "$ROOT/sensors/persist/registry" ]; then cp -a "$MNT/persist/sensors/registry" "$ROOT/sensors/persist/registry"; fi
rm -f "$ROOT/socinfo"
if [ -d /usr/share/device-realme-reatoll/socinfo ]; then ln -s /usr/share/device-realme-reatoll/socinfo "$ROOT/socinfo"; else ln -s /sys/devices/soc0 "$ROOT/socinfo"; fi
rm -f "$ROOT/dsp"; ln -s "$MNT/dsp" "$ROOT/dsp"
if [ -d "$MNT/vendor/etc/acdbdata" ]; then rm -f "$ROOT/acdb"; ln -s "$MNT/vendor/etc/acdbdata" "$ROOT/acdb"; fi

