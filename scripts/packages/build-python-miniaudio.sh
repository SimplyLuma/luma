#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-miniaudio (audio decoding, for pyatv's RAOP streaming) from its
# PyPI sdist (packaging/rpm/python-miniaudio.spec). Architecture-specific (cffi).
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
architecture=${LUMA_TARGET_ARCHITECTURE:-$(uname -m)}
case "$architecture" in
  x86_64) expected_nevra=$PYTHON_MINIAUDIO_NEVRA ;;
  aarch64) expected_nevra=$PYTHON_MINIAUDIO_AARCH64_NEVRA ;;
  *) printf 'error: unsupported architecture: %s\n' "$architecture" >&2; exit 1 ;;
esac
exec bash "$repo_root/scripts/packages/pypi-rpm.sh" python-miniaudio "$expected_nevra" \
  https://files.pythonhosted.org/packages/source/m/miniaudio/miniaudio-1.73.tar.gz \
  6652da7e60fabde24d4f3b56c062d4be5f3bfb626818c5a2877f2c782d6e2c4f
