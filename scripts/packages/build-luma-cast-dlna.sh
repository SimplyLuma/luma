#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Build the luma-cast-dlna and luma-cast-backend-common noarch RPMs in a Fedora 44 builder.
#   scripts/packages/build-luma-cast-dlna.sh [outdir]
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKENDS="$REPO_ROOT/src/luma-cast/backends"
SPEC="$REPO_ROOT/packaging/rpm/luma-cast-dlna.spec"
NAME=luma-cast-dlna
VERSION="$(awk '/^Version:/ {print $2; exit}' "$SPEC")"
OUTDIR="${1:-$REPO_ROOT/build/$NAME}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
SRC="$WORK/$NAME-$VERSION"
mkdir -p "$WORK"/{SOURCES,SPECS,BUILD,RPMS,SRPMS} "$SRC/LICENSES"
cp -r "$BACKENDS/dlna" "$BACKENDS/common" "$SRC/"
cp "$REPO_ROOT/src/luma-cast/LICENSES/MPL-2.0.txt" "$SRC/LICENSES/"
find "$SRC" -name __pycache__ -prune -exec rm -rf {} +
tar -C "$WORK" -czf "$WORK/SOURCES/$NAME-$VERSION.tar.gz" "$NAME-$VERSION"
cp "$SPEC" "$WORK/SPECS/"
rpmbuild --define "_topdir $WORK" -ba "$WORK/SPECS/$(basename "$SPEC")"
mkdir -p "$OUTDIR"
cp "$WORK"/RPMS/noarch/*.rpm "$WORK"/SRPMS/*.rpm "$OUTDIR"/
( cd "$OUTDIR" && sha256sum ./*.rpm > SHA256SUMS )
ls -la "$OUTDIR"
