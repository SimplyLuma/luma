#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Unit test of the application ID Mutter gives a host client from its
# systemd unit (patches/mutter 0058, src/wayland/meta-wayland-client-unit.c).
# Needs gcc and glib2-devel.
#
#   run.sh MUTTER_SOURCE_DIR
#
# MUTTER_SOURCE_DIR is a Mutter tree with the Luma patches applied. The exit
# status is the number of failures.
set -euo pipefail

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
mutter=$1
build=$(mktemp -d)
trap 'rm -rf "$build"' EXIT

: >"$build/config.h"
# shellcheck disable=SC2046
gcc -std=gnu11 -Wall -Werror -o "$build/test" -I"$build" -I"$mutter/src" \
  "$here/test.c" "$mutter/src/wayland/meta-wayland-client-unit.c" \
  $(pkg-config --cflags --libs glib-2.0)
"$build/test"
