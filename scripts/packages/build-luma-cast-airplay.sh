#!/bin/bash
# SPDX-License-Identifier: MPL-2.0
# Build the luma-cast-airplay noarch RPM.
#
# Assembles a source tarball from src/luma-cast/backends/airplay plus the repo
# LICENSE.md, then runs rpmbuild. Intended to run inside a Fedora 44 builder
# (the shared build host) with rpm-build installed. Usage:
#   scripts/packages/build-luma-cast-airplay.sh [outdir]
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BACKEND="$REPO_ROOT/src/luma-cast/backends/airplay"
SPEC="$REPO_ROOT/packaging/rpm/luma-cast-airplay.spec"
VERSION="$(awk '/^Version:/ {print $2; exit}' "$SPEC")"
NAME="luma-cast-airplay"
OUTDIR="${1:-$REPO_ROOT/build/luma-cast-airplay}"

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
SRC="$WORK/${NAME}-${VERSION}"
mkdir -p "$SRC"

# Payload: the Python package, tools, data, docs, and the license.
cp -r "$BACKEND/luma_cast_airplay" "$SRC/"
cp -r "$BACKEND/tools" "$SRC/"
cp -r "$BACKEND/data" "$SRC/"
cp "$BACKEND/README.md" "$BACKEND/NOTICE.md" "$SRC/"
cp "$REPO_ROOT/LICENSE.md" "$SRC/"
# Never ship caches.
find "$SRC" -name '__pycache__' -type d -prune -exec rm -rf {} +

mkdir -p "$WORK"/{SOURCES,SPECS,BUILD,RPMS,SRPMS}
tar -C "$WORK" -czf "$WORK/SOURCES/${NAME}-${VERSION}.tar.gz" "${NAME}-${VERSION}"
cp "$SPEC" "$WORK/SPECS/"

rpmbuild --define "_topdir $WORK" -ba "$WORK/SPECS/$(basename "$SPEC")"

mkdir -p "$OUTDIR"
cp "$WORK"/RPMS/noarch/*.rpm "$WORK"/SRPMS/*.rpm "$OUTDIR"/
( cd "$OUTDIR" && sha256sum ./*.rpm > SHA256SUMS )
echo "Built into $OUTDIR:"
ls -la "$OUTDIR"
