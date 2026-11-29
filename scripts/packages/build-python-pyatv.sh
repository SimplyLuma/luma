#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-pyatv (AirPlay and Apple TV client, for luma-cast-airplay) from
# its PyPI sdist (packaging/rpm/python-pyatv.spec). Its four dependencies Fedora
# 44 lacks are Luma builds: the pinned RPMs staged under build/packages, or
# built from this tree when missing.
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) miniaudio_nevra=$PYTHON_MINIAUDIO_NEVRA ;;
  aarch64) miniaudio_nevra=$PYTHON_MINIAUDIO_AARCH64_NEVRA ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
dependencies=(
  "$repo_root/build/packages/python-srptools/RPMS/noarch/$PYTHON_SRPTOOLS_NEVRA.rpm"
  "$repo_root/build/packages/python-tinytag/RPMS/noarch/$PYTHON_TINYTAG_NEVRA.rpm"
  "$repo_root/build/packages/python-chacha20poly1305-reuseable/RPMS/noarch/$PYTHON_CHACHA20POLY1305_REUSEABLE_NEVRA.rpm"
  "$repo_root/build/packages/python-miniaudio/RPMS/$architecture/$miniaudio_nevra.rpm"
)
for rpm in "${dependencies[@]}"; do
  if [ ! -f "$rpm" ]; then
    package=${rpm#"$repo_root/build/packages/"}
    bash "$repo_root/scripts/packages/build-${package%%/*}.sh"
  fi
done
exec bash "$repo_root/scripts/packages/pypi-rpm.sh" python-pyatv "$PYTHON_PYATV_NEVRA" \
  https://files.pythonhosted.org/packages/source/p/pyatv/pyatv-0.18.0.tar.gz \
  f650807f6d5c15460677152d38c97e83d22ddfe2113d63689e71d9a27b616c35 \
  "${dependencies[@]}"
