#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Build the luma-cast-miracast RPM (GPL-3.0-or-later payload) in a Fedora 44 builder.
#   scripts/packages/build-luma-cast-miracast.sh [outdir]
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SRC_DIR="$REPO_ROOT/src/luma-cast/backends/miracast"
SPEC="$REPO_ROOT/packaging/rpm/luma-cast-miracast.spec"
NAME=luma-cast-miracast
VERSION="$(awk '/^Version:/ {print $2; exit}' "$SPEC")"
OUTDIR="${1:-$REPO_ROOT/build/$NAME}"
WORK="$(mktemp -d)"; trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK"/{SOURCES,SPECS,BUILD,RPMS,SRPMS} "$WORK/$NAME-$VERSION"
cp -r "$SRC_DIR"/. "$WORK/$NAME-$VERSION/"
# The backend's build-time copy of the core's interface (MPL-2.0, read by gdbus-codegen only)
cp "$REPO_ROOT/src/luma-cast/data/dbus/org.projectluma.Cast1.Backend.xml" "$WORK/$NAME-$VERSION/data/"
find "$WORK/$NAME-$VERSION" \( -name __pycache__ -o -name build \) -prune -exec rm -rf {} +
tar -C "$WORK" -czf "$WORK/SOURCES/$NAME-$VERSION.tar.gz" "$NAME-$VERSION"
cp "$SPEC" "$WORK/SPECS/"
rpmbuild --define "_topdir $WORK" -ba "$WORK/SPECS/$(basename "$SPEC")"
mkdir -p "$OUTDIR"
cp "$WORK"/RPMS/*/*.rpm "$WORK"/SRPMS/*.rpm "$OUTDIR"/
( cd "$OUTDIR" && sha256sum ./*.rpm > SHA256SUMS )
ls -la "$OUTDIR"
