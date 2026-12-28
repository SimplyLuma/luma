#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Rebuild the hexagonrpc layout for the SSC sensors protection domain
# (/run is a tmpfs: msm-firmware-loader remounts sensors/registry and
# socinfo/ every boot, the full layout has to be rebuilt every boot).
#
# The partition directories come from /usr/libexec/luma-fwpart.sh, the same
# resolver msm-firmware-loader.sh mounts with. The loader is generic and
# appends the active A/B slot suffix (vendor_a, dsp_a), while this script
# used to hardcode the unsuffixed spelling: that only worked because the
# reatoll has no slot suffix, and on any suffixed boot every link below
# pointed at a path the loader never created and the registry copy failed
# the unit under set -e.
#
# Runs as root (ExecStartPre=+ in hexagonrpcd-ssc.service): it creates
# directories under the root-owned /run tmpfs and copies the registry out of
# the persist mount. The server itself runs as fastrpc, so the registry tree
# it rewrites while the SSC registry initialises is handed to that user.
set -e
. /usr/libexec/luma-fwpart.sh
ROOT="$LUMA_FW_BASEDIR/hexagonrpc"
VENDOR=$(luma_fwpart vendor) || :
DSP=$(luma_fwpart dsp) || :
PERSIST=$(luma_persist_path sensors/registry/registry) || PERSIST="$LUMA_FW_MNT/persist/sensors/registry/registry"

mkdir -p "$ROOT/sensors/persist"
ln -sfn "$VENDOR/etc/sensors/sns_reg_config" "$ROOT/sensors/sns_reg.conf"
ln -sfn "$VENDOR/etc/sensors/config" "$ROOT/sensors/config"
# The live registry is read through the fastrpc-idmapped persist mount when
# the loader made one (persist is mode 600 on some devices and the server is
# unprivileged); the copy below is read as root, which always can.
ln -sfn "$PERSIST" "$ROOT/sensors/registry"
if [ ! -d "$ROOT/sensors/persist/registry" ]; then cp -a "$LUMA_FW_MNT/persist/sensors/registry" "$ROOT/sensors/persist/registry"; fi
# The SSC registry service unlinks, recreates and renames files next to the
# registry directory while it initialises (hexagonfs write paths), so the
# writable tree belongs to the user the daemon runs as.
if id -u fastrpc > /dev/null 2>&1; then chown -R fastrpc:fastrpc "$ROOT/sensors/persist"; fi
rm -f "$ROOT/socinfo"
if [ -d /usr/share/device-realme-reatoll/socinfo ]; then ln -s /usr/share/device-realme-reatoll/socinfo "$ROOT/socinfo"; else ln -s /sys/devices/soc0 "$ROOT/socinfo"; fi
rm -f "$ROOT/dsp"; ln -s "$DSP" "$ROOT/dsp"
if [ -d "$VENDOR/etc/acdbdata" ]; then rm -f "$ROOT/acdb"; ln -s "$VENDOR/etc/acdbdata" "$ROOT/acdb"; fi
