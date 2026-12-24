#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# run.sh OUT CASE: the emergency button and keypad in a headless Shell, as
# root in a container WITHOUT network and devices (podman run --network none),
# against a simulated modem on a private bus. No case can place a real call:
# fake-phone.py refuses any other bus and any machine with a modem device.
# OUT must be a new directory.
#
# CASE: lock | nomodem | laptop | greeter | setup
# EMERGENCY_OVERLAY: js/ui, js/gdm and theme loaded over the installed Shell.
# EMERGENCY_CORE: src/prairie-core, EMERGENCY_CALL: src/luma-emergency-call. EMERGENCY_SIZE: 402x874.
# EMERGENCY_SETUP: src/luma-setup, for the setup case.
# EMERGENCY_LANG, EMERGENCY_SCHEME (prefer-dark), EMERGENCY_TEXT (1.0).
# EMERGENCY_SHOTS=1 only takes pictures.
set -u
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$1; case=$2
mkdir "$out" || { echo "OUT must be new"; exit 1; }
[ "$(ls /sys/class/net)" = lo ] || { echo "REFUSED: run it with --network none"; exit 1; }
base=$(mktemp -d /tmp/emergency-test.XXXXXX)
mkdir -p "$base/run" "$base/home/.config/glib-2.0/settings" "$base/home/.local/share/dbus-1/services"
chmod 700 "$base/run"
export HOME=$base/home XDG_DATA_HOME=$base/home/.local/share XDG_RUNTIME_DIR=$base/run GSETTINGS_BACKEND=keyfile LIBGL_ALWAYS_SOFTWARE=1
export XDG_SESSION_TYPE=wayland LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1
export LANG=${EMERGENCY_LANG:-en_US.UTF-8} EMERGENCY_OUT=$out EMERGENCY_CASE=$case EMERGENCY_SHOTS=${EMERGENCY_SHOTS:-}
unset WAYLAND_DISPLAY DISPLAY
cat > "$HOME/.config/glib-2.0/settings/keyfile" <<K
[org/gnome/shell]
welcome-dialog-last-shown-version='999'
[org/gnome/desktop/interface]
color-scheme='${EMERGENCY_SCHEME:-prefer-dark}'
text-scaling-factor=${EMERGENCY_TEXT:-1.0}
cursor-blink=false
[org/gnome/desktop/background]
picture-uri='file://${EMERGENCY_WALLPAPER:-/usr/share/backgrounds/luma/luma-prism.png}'
picture-uri-dark='file://${EMERGENCY_WALLPAPER:-/usr/share/backgrounds/luma/luma-prism.png}'
[org/gnome/desktop/session]
idle-delay=uint32 0
[org/gnome/desktop/a11y/applications]
screen-keyboard-enabled=${EMERGENCY_OSK:-false}
K
if [ -n "${EMERGENCY_OVERLAY:-}" ]; then
  export G_RESOURCE_OVERLAYS="/org/gnome/shell/ui=$EMERGENCY_OVERLAY/js/ui:/org/gnome/shell/gdm=$EMERGENCY_OVERLAY/js/gdm:/org/gnome/shell/theme=$EMERGENCY_OVERLAY/theme"
fi
cat > "$base/bus.conf" <<B
<!DOCTYPE busconfig PUBLIC "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN" "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig><type>session</type><listen>unix:path=$base/bus</listen><auth>EXTERNAL</auth><policy context="default">
<allow send_destination="*" eavesdrop="true"/><allow eavesdrop="true"/><allow own="*"/></policy></busconfig>
B
dbus-daemon --config-file="$base/bus.conf" --fork
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=$base/bus
modem=modem; chassis=handset
[ "$case" = nomodem ] && modem=none
[ "$case" = laptop ] && chassis=laptop
modem=${EMERGENCY_MODEM:-$modem}; chassis=${EMERGENCY_CHASSIS:-$chassis}
: > "$out/calls.log"
python3 "$here/fake-phone.py" "$out/calls.log" "$chassis" "$modem" > "$out/phone.log" 2>&1 &
python3 "$here/../session-restore/fake-logind.py" --uid 0 --user root --log "$out/logind.log" > /dev/null 2>&1 &
sleep 1.5
grep REFUSED "$out/phone.log" && exit 1
# The service under test, activated as on a phone.
if [ -n "${EMERGENCY_CALL:-}" ]; then
  printf '#!/bin/bash\necho started >> %s/service.log\nPYTHONPATH=%s exec python3 %s/emergency_call.py 2>> %s/service.log\n' \
    "$out" "$EMERGENCY_CORE" "$EMERGENCY_CALL" "$out" > "$base/service"
  chmod 755 "$base/service"
  printf '[D-BUS Service]\nName=org.projectluma.EmergencyCall1\nExec=%s/service\n' "$base" \
    > "$HOME/.local/share/dbus-1/services/org.projectluma.EmergencyCall1.service"
fi
mode=
case $case in
  # The Shell makes its screen shield only with a seat and a display manager.
  lock | nomodem | laptop) mkdir -p /run/systemd/seats ;;
  greeter) mode=--mode=gdm ;;
  setup) mode=--mode=initial-setup; mkdir -p /usr/share/gnome-shell/modes
    echo '{"parentMode":"restrictive","stylesheetName":"gnome-shell.css","hasWindows":true,"components":["networkAgent","polkitAgent"],"panel":{"left":[],"center":[],"right":[]}}' \
      > /usr/share/gnome-shell/modes/initial-setup.json ;;
esac
timeout ${EMERGENCY_TIMEOUT:-300} dbus-run-session -- gnome-shell $mode --headless --no-x11 \
  --virtual-monitor "${EMERGENCY_SIZE:-402x874}" --automation-script="$here/probe.js" > "$out/shell.log" 2>&1
kill $(jobs -p) 2>/dev/null
cat "$out/result.txt" 2>/dev/null || { echo "no result"; tail -20 "$out/shell.log"; exit 1; }
! grep -q FAIL "$out/result.txt"
