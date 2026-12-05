#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Lay out the Luma GTK 3 theme as Flatpak's own theme extension,
# org.gtk.Gtk3theme.NAME (NAME Luma or Luma-dark), ready for
# flatpak build-export --runtime on branch 3.22:
#
#   gtk3-theme-extension.sh OUTPUT_DIR NAME
#
# Every Flatpak runtime that carries GTK 3 (org.freedesktop.Platform,
# org.gnome.Platform, org.projectluma.Platform) mounts org.gtk.Gtk3theme.*
# at share/runtime/share/themes/NAME/gtk-3.0 and downloads the one named by
# the host's gtk-theme (download-if=active-gtk-theme). The files are the
# installed theme's own (src/luma-shell-state: gtk.css, gtk-dark.css,
# luma-common.css, gtk3-assets), so a sandboxed GTK 3 application draws the
# same CSS as a host one; only the toolkit contracts of patches/gtk3 (identity,
# work-surface islands, maximized frame) stay host-only.
set -euo pipefail
[ "$#" -eq 2 ] || { printf 'usage: %s OUTPUT_DIR NAME\n' "$0" >&2; exit 2; }
out=$1 name=$2
theme=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)/src/luma-shell-state
case $name in
  Luma) main=gtk.css ;;
  Luma-dark) main=gtk-dark.css ;;
  *) printf 'error: unknown GTK 3 theme %s\n' "$name" >&2; exit 1 ;;
esac
[ ! -e "$out" ] || { printf 'error: %s exists\n' "$out" >&2; exit 1; }
install -d -m 0755 "$out/files/assets"
# The light theme carries its dark variant for prefer-dark applications, as
# the installed theme does; Luma-dark is dark either way.
install -m 0644 "$theme/$main" "$out/files/gtk.css"
install -m 0644 "$theme/gtk-dark.css" "$out/files/gtk-dark.css"
install -m 0644 "$theme/luma-common.css" "$out/files/luma-common.css"
install -m 0644 "$theme"/gtk3-assets/*.svg "$out/files/assets/"
cat >"$out/metadata" <<META
[Runtime]
name=org.gtk.Gtk3theme.$name
META
