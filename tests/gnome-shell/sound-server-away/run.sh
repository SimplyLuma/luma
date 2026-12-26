#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-or-later
# run.sh DIRECTORY: away.js with the Gvc in DIRECTORY (Gvc-1.0.typelib and
# libgvc.so), e.g. an installed Shell's /usr/lib64/gnome-shell. Needs gjs and
# pulseaudio; the server is private, with one virtual output.
set -eu
gvc=$(realpath "$1") here=$(dirname "$(realpath "$0")")
runtime=$(mktemp -d /tmp/luma-sound-server-away-XXXXXX)
trap 'rm -rf "$runtime"' EXIT HUP INT TERM
export XDG_RUNTIME_DIR="$runtime" PULSE_SERVER="unix:$runtime/pulse.sock"
export GI_TYPELIB_PATH="$gvc" LD_LIBRARY_PATH="$gvc"
timeout 90 gjs -m "$here/away.js"
