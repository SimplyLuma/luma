#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# LumaContext's source-order test (src/luma-platform/tests/test-context-sources.c)
# built against GIO alone, plus a compile of luma-context*.c against the real
# LumaUI headers. The meson suite runs the same test in the full build.
set -euo pipefail
: "${SRC:?}" "${EVIDENCE:?}"
ui=$SRC/src/luma-platform/ui
work=$(mktemp -d)
cp "$ui"/luma-context{.c,.h,-private.h} "$SRC/tests/integration/presentation-portal/shim/luma-ui-kit.h" "$work/"
echo 'gboolean luma_ui_tv_posture(void) { return FALSE; }' > "$work/tv.c"
sed -i '1i #include <glib.h>' "$work/tv.c"
{
  gcc -Wall -Wextra -Werror -I"$work" "$SRC/src/luma-platform/tests/test-context-sources.c" \
    "$work/luma-context.c" "$work/tv.c" -o "$work/test-context-sources" $(pkg-config --cflags --libs gio-2.0)
  G_DEBUG=fatal-criticals "$work/test-context-sources" 2>&1
  gcc -fsyntax-only -Wall -Wextra -Werror -I"$ui" "$ui"/luma-context{,-window}.c \
    $(pkg-config --cflags gtk4 libadwaita-1) && echo "PASS luma-context.c and luma-context-window.c compile against LumaUI headers (-Wall -Wextra -Werror)"
  (cd "$SRC/src/luma-platform/portal" && python3 -m unittest discover -s "$SRC/tests/luma-portal" -p 'test_presentation.py' 2>&1 | tail -3)
} | tee "$EVIDENCE/unit.log"
