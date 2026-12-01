#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Nearby's Shell surfaces (patches/gnome-shell 0418) in a headless Luma Shell
# against mock-hand.py: Quick Options › Nearby, the receive card, progress in
# the lip and the done banner. Writes OUTDIR/checks-<mode>-<posture>.json
# (every check must be ok), geometry-<mode>-<posture>.json, one PNG per
# surface and conform/<mode>[-phone]/<state>.png for lumaui-conform.
#
#   run.sh OUTDIR                     desktop 1280x800, dark and light
#   POSTURE=phone run.sh OUTDIR       phone 400x860 (needs the logind stand-in)
#   OVERLAY=dir run.sh OUTDIR         G_RESOURCE_OVERLAYS root (js/ui, data/theme,
#                                     data/icons) instead of the installed Shell
#   THUMBS=dir run.sh OUTDIR          life-hero-writing.jpg, life-sync-terrace.jpg,
#                                     life-ari-street.jpg as the offer's thumbnails,
#                                     at the card's display size (thumbs.py)
#   BACKDROPS=dir run.sh OUTDIR       prism.png, meadow.png (Design Center wallpapers/)
#                                     and dell-desk.jpg (mockups/hop/img/): the
#                                     pictures the reference draws each surface over,
#                                     so translucent surfaces are captured over the
#                                     same backdrop (flat colour without it)
#   PHOTOS_ICON=file run.sh OUTDIR    the Photos app icon (Design Center icons/
#                                     luma-v4-photos.svg): an image/jpeg handler, so
#                                     the done banner shows where the photos went
#
# Inside a Fedora container with the Luma gnome-shell and mutter RPMs,
# Figtree and the Prairie icon theme installed (as hop-surfacing).
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
posture=${POSTURE:-desktop}
monitor=1280x800
[ "$posture" = phone ] && monitor=400x860
rm -rf "$out/runtime" "$out/config" "$out/data"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings" "$out/data/applications"
if [ -n "${PHOTOS_ICON:-}" ]; then
  printf '[Desktop Entry]\nType=Application\nName=Photos\nExec=true %%U\nIcon=%s\nMimeType=image/jpeg;\n' "$PHOTOS_ICON" \
    >"$out/data/applications/org.projectluma.Photos.desktop"
  printf '[Default Applications]\nimage/jpeg=org.projectluma.Photos.desktop\n' >"$out/config/mimeapps.list"
fi
chmod 0700 "$out/runtime"
overlay=()
[ -n "${OVERLAY:-}" ] && overlay=(G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$OVERLAY/js/ui:/org/gnome/shell/theme=$OVERLAY/data/theme:/org/gnome/shell/icons=$OVERLAY/data/icons")
mkdir -p /run/dbus
[ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null || :
logind=
if [ "$posture" != desktop ]; then
  mkdir -p /run/systemd/seats
  python3 "$here/../session-restore/fake-logind.py" --log "$out/logind.log" & logind=$!
  sleep 2
fi
for mode in ${MODES:-dark light}; do
  scheme=$([ "$mode" = dark ] && echo prefer-dark || echo prefer-light)
  backdrop=$([ "$mode" = dark ] && echo '#0f1218' || echo '#808080')
  picture=
  [ -n "${BACKDROPS:-}" ] && picture="file://$BACKDROPS/$([ "$mode" = dark ] && echo prism.png || echo meadow.png)"
  cat >"$out/config/glib-2.0/settings/keyfile" <<KEYFILE
[org/gnome/shell]
welcome-dialog-last-shown-version='999'

[org/gnome/desktop/interface]
enable-animations=false
font-name='Figtree 11'
color-scheme='$scheme'
icon-theme='Prairie'

[org/gnome/desktop/background]
picture-uri='$picture'
picture-uri-dark='$picture'
picture-options='$([ -n "$picture" ] && echo zoom || echo none)'
color-shading-type='solid'
primary-color='$backdrop'
KEYFILE
  log="$out/mock-$mode-$posture.log"
  : >"$log"
  env -u DISPLAY -u WAYLAND_DISPLAY "${overlay[@]}" \
    XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" XDG_DATA_HOME="$out/data" XDG_STATE_HOME="$out/state" \
    GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1 GTK_A11Y=none NO_AT_BRIDGE=1 \
    NEARBY_OUT="$out" NEARBY_MODE="$mode" NEARBY_POSTURE="$posture" NEARBY_MOCK_LOG="$log" \
    NEARBY_THUMBS="${THUMBS:-}" NEARBY_BACKDROPS="${BACKDROPS:-}" \
    dbus-run-session -- bash -c '
      python3 "$0/mock-hand.py" &
      sleep 1
      timeout 200 gnome-shell --headless --virtual-monitor "$1" --automation-script="$0/driver.js"' \
      "$here" "$monitor" >"$out/shell-$mode-$posture.log" 2>&1 || :
done
[ -n "$logind" ] && kill "$logind"
python3 - "$out" <<'PY'
import json, glob, sys
bad = 0
files = sorted(glob.glob(sys.argv[1] + "/checks-*.json"))
for f in files:
    for c in json.load(open(f)):
        if not c["ok"]:
            bad += 1
            print("FAIL", f.rsplit("/", 1)[1], c["name"], c["detail"][:200])
print("check files:", len(files), "checks failed:", bad)
sys.exit(1 if bad or not files else 0)
PY
