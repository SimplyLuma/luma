#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Renders store and channel artwork: make-assets.sh OUT_DIR. Needs ImageMagick and the
# repository's Figtree (assets/fonts/figtree/Figtree.ttf).
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH= cd -- "$here/../../.." && pwd)
out=$(mkdir -p "$1" && cd "$1" && pwd)
font=${FIGTREE:-$repo/assets/fonts/figtree/Figtree.ttf}
fontdir=$(mktemp -d); trap 'rm -rf "$fontdir"' EXIT
cp "$font" "$fontdir/"
export FONTCONFIG_FILE=$fontdir/fonts.conf
printf '<?xml version="1.0"?><fontconfig><dir>%s</dir><include ignore_missing="yes">/etc/fonts/fonts.conf</include></fontconfig>' \
  "$fontdir" >"$FONTCONFIG_FILE"
python3 "$here/art.py" "$out/svg"
render() { magick -background none -density 96 "$out/svg/$1" -resize "$2!" "$out/$3"; }
render icon.svg 512x512 firetv-icon-512.png
render icon.svg 114x114 firetv-icon-114.png
render banner.svg 1280x720 firetv-banner-1280x720.png
render background.svg 1920x1080 firetv-background-1920x1080.png
render background.svg 1920x1080 roku-splash-fhd.png
render roku-icon.svg 540x405 roku-icon-fhd.png
render roku-icon.svg 290x218 roku-icon-hd.png
render roku-icon.svg 336x210 roku-channel-poster-336x210.png
ls "$out"/*.png
