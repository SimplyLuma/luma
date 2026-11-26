#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
set -eu
export PRESENTATION_SOURCE=${PRESENTATION_SOURCE:-/source}
export PRESENTATION_OUT=${PRESENTATION_OUT:-/out}
export HOME=/tmp/presentation-home XDG_RUNTIME_DIR=/tmp/presentation-run
mkdir -p "$HOME/.config/glib-2.0/settings" "$HOME/.local/share/applications" "$XDG_RUNTIME_DIR" "$PRESENTATION_OUT" /tmp/presentation-schemas
chmod 700 "$XDG_RUNTIME_DIR"
cp "$PRESENTATION_SOURCE/src/luma-shell-state/"*.gschema.xml /tmp/presentation-schemas/
glib-compile-schemas --strict /tmp/presentation-schemas
if [ -n "${PRESENTATION_WIDGETS_LIB:-}" ]; then
    export GI_TYPELIB_PATH="$PRESENTATION_WIDGETS_LIB${GI_TYPELIB_PATH:+:$GI_TYPELIB_PATH}"
    export LD_LIBRARY_PATH="$PRESENTATION_WIDGETS_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/grid.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/widget-resize.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/home-preferences.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/compact-layout.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/density.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/home-catalog.js"
gjs -m "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/status-glyphs.js"
export GSETTINGS_SCHEMA_DIR=/tmp/presentation-schemas
export LIBGL_ALWAYS_SOFTWARE=1 LUMA_MUTTER_ALLOW_SOFTWARE_BLUR=1
# Only inside this networkless, capability-free test container; screenshot
# encoding otherwise attempts an unavailable nested user namespace.
mkdir -p /tmp/presentation-bin
install -m 0755 "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/container-image-loader" /tmp/presentation-bin/bwrap
export PATH=/tmp/presentation-bin:$PATH
cat > "$HOME/.config/glib-2.0/settings/keyfile" <<'EOF'
[org/gnome/shell]
enabled-extensions=@as []
disable-user-extensions=true
welcome-dialog-last-shown-version='999'
EOF
if [ "${PRESENTATION_LUMA_LOOK:-0}" = 1 ]; then
    # Luma's face and icons, as a device has them (google-figtree-fonts,
    # 99-luma-figtree-fonts.conf, font-name 'Figtree 11', icon-theme 'Prairie').
    # Without them the rig answers "Figtree" with Noto Sans (conform text
    # measures large) and Luma's status glyphs with image-missing.
    mkdir -p "$HOME/.local/share/fonts" "$HOME/.config/fontconfig/conf.d" "$HOME/.local/share/icons"
    install -m 0644 "$PRESENTATION_SOURCE/assets/fonts/figtree/Figtree.ttf" "$HOME/.local/share/fonts/"
    install -m 0644 "$PRESENTATION_SOURCE/packaging/fontconfig/99-luma-figtree-fonts.conf" "$HOME/.config/fontconfig/conf.d/"
    fc-cache -f "$HOME/.local/share/fonts" >/dev/null 2>&1 || true
    ln -sfn "$PRESENTATION_SOURCE/assets/icon-theme/Prairie" "$HOME/.local/share/icons/Prairie"
    printf "[org/gnome/desktop/interface]\nfont-name='Figtree 11'\nicon-theme='Prairie'\n" >> "$HOME/.config/glib-2.0/settings/keyfile"
fi
if [ -n "${PRESENTATION_SCALE:-}" ]; then
    # A phone's integer UI scale (the Fold's outer panel is 360x808 at 3),
    # applied from the start like a device's own monitor scale.
    printf "[org/gnome/desktop/interface]\nscaling-factor=uint32 %s\n" "$PRESENTATION_SCALE" \
        >> "$HOME/.config/glib-2.0/settings/keyfile"
fi
if [ "${PRESENTATION_FRACTIONAL:-0}" = 1 ]; then
    # Fractional monitor scales (logical layout), as Luma's tablets use.
    printf "[org/gnome/mutter]\nexperimental-features=['scale-monitor-framebuffer', 'xwayland-native-scaling']\n" \
        >> "$HOME/.config/glib-2.0/settings/keyfile"
fi
if [ -n "${PRESENTATION_INITIAL_MODE:-}" ]; then
    # Start the session already in this presentation, as a phone or tablet does.
    printf "[org/project-luma/shell-state]\npresentation-mode='%s'\n" "$PRESENTATION_INITIAL_MODE" \
        >> "$HOME/.config/glib-2.0/settings/keyfile"
fi
if [ "${PRESENTATION_DESKTOP_DRAG_ONLY:-0}" = 1 ] || [ "${PRESENTATION_OPTIONS_ONLY:-0}" = 1 ]; then
    sed -i "s/enabled-extensions=@as \[\]/enabled-extensions=['tilingshell@ferrarodomenico.com','tiling-toggle@project-luma.local']/; s/disable-user-extensions=true/disable-user-extensions=false/" "$HOME/.config/glib-2.0/settings/keyfile"
fi
if [ "${PRESENTATION_OPTIONS_ONLY:-0}" = 1 ]; then
    cat >> "$HOME/.config/glib-2.0/settings/keyfile" <<'EOF'
[org/gnome/desktop/interface]
icon-theme='Prairie'
EOF
fi
# dconf, as on a device. The settings are written as a keyfile above and
# compiled into the dconf user database: the keyfile backend lets one
# process's write revert another's (each rewrites the whole file from its
# own copy), and the Shell and luma-shell-state-service both write.
unset GSETTINGS_BACKEND
mkdir -p "$HOME/.config/dconf"
dconf compile "$HOME/.config/dconf/user" "$HOME/.config/glib-2.0/settings"
for fixture in graphical terminal hidden; do
  terminal=false; hidden=false; name='Graphical fixture'
  if [ "$fixture" = terminal ]; then terminal=true; name='Terminal command fixture'; fi
  if [ "$fixture" = hidden ]; then hidden=true; name='Hidden fixture'; fi
  cat > "$HOME/.local/share/applications/org.example.$fixture.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=$name
Exec=true
Icon=application-x-executable
Terminal=$terminal
NoDisplay=$hidden
EOF
done
for index in {1..64}; do
  cat > "$HOME/.local/share/applications/org.example.Grid$index.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Grid fixture $index
Exec=true
Icon=application-x-executable
EOF
done
for fixture in A B; do
  cat > "$HOME/.local/share/applications/org.example.Split$fixture.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Split fixture $fixture
Exec=python3 $PRESENTATION_SOURCE/tests/gnome-shell/presentation/window.py --application-id org.example.Split$fixture --title Split$fixture --no-decorations
Icon=application-x-executable
EOF
done
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=/tmp/presentation-system-bus
# Isolated fixture bus, not the host system bus. A system-config daemon drops
# UID, which is deliberately forbidden by the container's empty capability set.
dbus-daemon --session --fork --nopidfile --address="$DBUS_SYSTEM_BUS_ADDRESS"
dbus-send --system --print-reply --dest=org.freedesktop.DBus / org.freedesktop.DBus.GetId
# PRESENTATION_FAKE_DEVICES=1: a battery, Wi-Fi and a modem (python-dbusmock)
# so the status bar draws its indicators in captures.
mock_pids=()
if [ -n "${PRESENTATION_FAKE_DEVICES:-}" ]; then
  for template in upower networkmanager modemmanager; do
    python3 -m dbusmock --system --template "$template" > "$PRESENTATION_OUT/mock-$template.log" 2>&1 &
    mock_pids+=($!)
  done
  python3 "$PRESENTATION_SOURCE/tests/gnome-shell/presentation/fake-devices.py"
fi
# Setters answer only the Shell and Settings; the AppKit fixture drives the
# presentation itself, so the service (not the fixture) names it trusted.
export LUMA_SHELL_STATE_TRUSTED="$PRESENTATION_SOURCE/tests/gnome-shell/presentation/appkit-window.py"
timeout "${PRESENTATION_TIMEOUT:-120}" dbus-run-session -- bash -c '
  python3 "$PRESENTATION_SOURCE/src/luma-shell-state/luma-shell-state-service" > "$PRESENTATION_OUT/state.log" 2>&1 &
  state=$!
  trap "kill $state 2>/dev/null || true" EXIT
  monitors=(--virtual-monitor "${PRESENTATION_MONITOR:-1280x800}")
  if [ -n "${PRESENTATION_SECOND_MONITOR:-}" ]; then monitors+=(--virtual-monitor "$PRESENTATION_SECOND_MONITOR"); fi
  gnome-shell --headless --no-x11 "${monitors[@]}" \
    --automation-script="${PRESENTATION_AUTOMATION:-$PRESENTATION_SOURCE/tests/gnome-shell/presentation/native.js}"
' > "$PRESENTATION_OUT/shell.log" 2>&1
[ ${#mock_pids[@]} -eq 0 ] || kill "${mock_pids[@]}" 2>/dev/null || true
python3 - "$PRESENTATION_OUT/results.json" <<'PY'
import json,sys
checks=json.load(open(sys.argv[1]))
for check in checks:
    print(('PASS' if check['ok'] else 'FAIL'),check['name'],check['detail'])
assert checks and all(item['ok'] for item in checks)
PY
