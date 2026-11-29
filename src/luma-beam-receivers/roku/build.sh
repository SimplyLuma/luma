#!/usr/bin/env bash
# SPDX-License-Identifier: MPL-2.0
# Builds the Roku channel package: roku/build.sh OUT_DIR -> OUT_DIR/luma-beam-roku.zip
# (sideload in developer mode, or upload to the Roku Developer Dashboard). Artwork comes
# from store/make-assets.sh (ImageMagick + Figtree). Checks the BrightScript with
# BrighterScript's compiler when `npx` is available (BSC=0 skips).
set -euo pipefail
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
out=$(mkdir -p "$1" && cd "$1" && pwd)
work=$(mktemp -d); trap 'rm -rf "$work"' EXIT
mkdir -p "$work/pkg/images"
cp -R "$here/manifest" "$here/source" "$here/components" "$work/pkg/"
"$here/../store/make-assets.sh" "$work/art" >/dev/null
cp "$work/art/roku-icon-hd.png" "$work/pkg/images/icon_hd.png"
cp "$work/art/roku-icon-fhd.png" "$work/pkg/images/icon_fhd.png"
cp "$work/art/roku-splash-fhd.png" "$work/pkg/images/splash_fhd.png"
if [ "${BSC:-1}" != 0 ] && command -v npx >/dev/null; then
  (cd "$work/pkg" && npx --yes brighterscript@0.73.6 --rootDir . --createPackage false --diagnosticLevel warn)
fi
rm -f "$out/luma-beam-roku.zip"
(cd "$work/pkg" && zip -q -r "$out/luma-beam-roku.zip" manifest source components images)
echo "$out/luma-beam-roku.zip"
