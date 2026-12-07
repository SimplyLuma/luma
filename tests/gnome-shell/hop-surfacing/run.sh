#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Hop's Shell surfaces (patches/gnome-shell 0423) in a headless Luma Shell
# against mock-services.py: Quick Options › Devices, Hop in (the viewer's
# start), the host indicator, search and Hop in on Glide's card. Writes
# OUTDIR/checks-<mode>-<posture>.json (every check must be ok),
# geometry-<mode>-<posture>.json and one PNG per surface.
#
#   run.sh OUTDIR                     desktop 1280x800, dark and light
#   POSTURE=phone run.sh OUTDIR       phone 400x860 (needs the logind stand-in)
#   EDGES=1 run.sh OUTDIR             Glide's edges on three monitors at mixed
#                                     scales (dark only, no pictures)
#   OVERLAY=dir run.sh OUTDIR         G_RESOURCE_OVERLAYS root (js/ui, data/theme)
#                                     instead of the installed Shell
#   BACKDROPS=dir run.sh OUTDIR       prism.png, meadow.png (Design Center wallpapers/)
#                                     and surface-desk.jpg (mockups/hop/img/): the
#                                     pictures the reference draws each surface over
#                                     (flat colour without it)
#
# Inside a Fedora container with the Luma gnome-shell and mutter RPMs,
# Figtree and the Prairie icon theme installed.
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1
posture=${POSTURE:-desktop}
monitors=(1280x800)
[ "$posture" = phone ] && monitors=(400x860)
[ -n "${EDGES:-}" ] && monitors=(1920x1200 2560x1440 2880x1800)
virtual=()
for m in "${monitors[@]}"; do virtual+=(--virtual-monitor "$m"); done
rm -rf "$out/runtime" "$out/config"
mkdir -p "$out/runtime" "$out/config/glib-2.0/settings"
chmod 0700 "$out/runtime"
overlay=()
[ -n "${OVERLAY:-}" ] && overlay=(G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$OVERLAY/js/ui:/org/gnome/shell/theme=$OVERLAY/data/theme")
# The Shell needs a system bus (AccountsService, logind proxies); a bare
# container has none.
mkdir -p /run/dbus
[ -S /run/dbus/system_bus_socket ] || dbus-daemon --system --fork 2>/dev/null || :
# Hop in starts luma-hop-viewer: in a throwaway container a stand-in records its
# arguments in the mock log as method 'spawn'.
if [ -f /run/.containerenv ] && [ "$(id -u)" = 0 ]; then
  mkdir -p /usr/libexec
  cat >/usr/libexec/luma-hop-viewer <<'VIEWER'
#!/usr/bin/python3
import json, os, sys
with open(os.environ.get("HOP_MOCK_LOG", "/tmp/hop-mock.log"), "a") as f:
    f.write(json.dumps({"service": "viewer", "method": "spawn", "args": sys.argv[1:]}) + "\n")
VIEWER
  chmod 0755 /usr/libexec/luma-hop-viewer
fi
# Prairie icons this change adds, for an image built before them (container root only).
if [ -f /run/.containerenv ] && [ "$(id -u)" = 0 ] && [ -d "${OVERLAY:-}/icons" ]; then
  cp "$OVERLAY"/icons/*.svg /usr/share/icons/Prairie/symbolic/actions/
  gtk-update-icon-cache -qf /usr/share/icons/Prairie 2>/dev/null || rm -f /usr/share/icons/Prairie/icon-theme.cache
fi
logind=
if [ "$posture" != desktop ]; then
  mkdir -p /run/systemd/seats
  python3 "$here/../session-restore/fake-logind.py" --log "$out/logind.log" & logind=$!
  sleep 2
fi
modes=${MODES:-dark light}
[ -n "${EDGES:-}" ] && modes=dark
for mode in $modes; do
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
    XDG_RUNTIME_DIR="$out/runtime" XDG_CONFIG_HOME="$out/config" XDG_STATE_HOME="$out/state" \
    GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1 LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1 GTK_A11Y=none NO_AT_BRIDGE=1 \
    HOP_OUT="$out" HOP_MODE="$mode" HOP_POSTURE="$posture" HOP_MOCK_LOG="$log" HOP_BACKDROPS="${BACKDROPS:-}" \
    HOP_EDGES="${EDGES:+1}" \
    dbus-run-session -- bash -c '
      python3 "$0/mock-services.py" sync glide hop beam &
      sleep 1
      timeout 200 gnome-shell --headless "$@" --automation-script="$0/driver.js"' \
      "$here" "${virtual[@]}" >"$out/shell-$mode-$posture.log" 2>&1 || :
done
[ -n "$logind" ] && kill "$logind"
python3 - "$out" <<'PY'
import json, glob, sys
bad = 0
for f in sorted(glob.glob(sys.argv[1] + "/checks-*.json")):
    for c in json.load(open(f)):
        if not c["ok"]:
            bad += 1
            print("FAIL", f.rsplit("/", 1)[1], c["name"], c["detail"][:200])
print("checks failed:", bad)
sys.exit(1 if bad else 0)
PY
