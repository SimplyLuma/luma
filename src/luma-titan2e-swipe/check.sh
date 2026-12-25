#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
# Run against a fresh build, without a phone or a live graphical session.
set -eu
src=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
cd "${1:?pass the build directory}/work"
export LC_ALL=C.UTF-8 GSETTINGS_BACKEND=memory
unset WAYLAND_DISPLAY
python3 -B test-pad.py
python3 -B test-glide.py
python3 -B test-session.py
python3 -B test-restore.py "$src/install-osk"
cc -Wall -Wextra -Werror -Wno-unused-parameter -I. "$src/test-bridge.c" protocol.c -o test-bridge -lwayland-client
./test-bridge
echo "Input purpose, focus epoch and spacing OK"
for lang in en tr; do
    theme=Adwaita
    if [ "$lang" = tr ]; then theme=Adwaita:dark; fi
    for mode in touch write; do
        LANGUAGE="$lang" GTK_THEME="$theme" dbus-run-session -- xvfb-run -a python3 -B test-ui.py "$mode"
    done
done
dbus-run-session -- xvfb-run -a meson test -C ../stevia-build --no-rebuild
