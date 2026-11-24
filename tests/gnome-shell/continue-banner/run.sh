#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# The Continue banner in every state of its design (ADR-055; design-center
# mockups/continue), captured from a headless Luma Shell (patches/
# gnome-shell 0395) in dark and light mode: OUTDIR/<state>-<mode>.png and
# banner-<mode>.json with each part's geometry.
#
#   run.sh OUTDIR
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
rm -rf "$out/runtime" "$out/config"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings" "$out/data"
chmod 0700 "$out/runtime"
for mode in ${MODES:-dark light}; do
  scheme=$([ "$mode" = dark ] && echo prefer-dark || echo prefer-light)
  # The conform backdrops: #808080 for light, the reference's dark desktop for dark.
  backdrop=$([ "$mode" = dark ] && echo '#0f1218' || echo '#808080')
  cat >"$out/config/glib-2.0/settings/keyfile" <<KEYFILE
[org/gnome/shell]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
enable-animations=false
color-scheme='$scheme'
icon-theme='Prairie'

[org/gnome/desktop/background]
picture-uri=''
picture-uri-dark=''
picture-options='none'
color-shading-type='solid'
primary-color='$backdrop'
KEYFILE
  # The reference's clock: about 16:20 local, so 14:20 today reads "2 h ago".
  utc=$(date -u +%H:%M); off=$(( 16 * 60 + 20 - (10#${utc%:*} * 60 + 10#${utc#*:}) ))
  (( off > 720 )) && off=$(( off - 1440 )); (( off <= -720 )) && off=$(( off + 1440 ))
  sign=-; (( off < 0 )) && { sign=+; off=$(( -off )); }
  tz=$(printf 'LUMA%s%02d:%02d' "$sign" $(( off / 60 )) $(( off % 60 )))
  env -u DISPLAY -u WAYLAND_DISPLAY TZ="$tz" \
    XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" XDG_DATA_HOME="$out/data" \
    GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 GTK_A11Y=none NO_AT_BRIDGE=1 \
    LUMA_BANNER_OUT="$out" LUMA_BANNER_MODE="$mode" \
    dbus-run-session -- timeout 180 gnome-shell --headless --virtual-monitor 1920x1080 \
      --automation-script="$here/driver.js" >"$out/shell-$mode.log" 2>&1 || :
done
ls "$out"/*.png | wc -l
