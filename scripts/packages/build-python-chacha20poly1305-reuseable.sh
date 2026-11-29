#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-chacha20poly1305-reuseable (for pyatv's encrypted channels) from
# its PyPI sdist (packaging/rpm/python-chacha20poly1305-reuseable.spec).
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
exec bash "$repo_root/scripts/packages/pypi-rpm.sh" python-chacha20poly1305-reuseable \
  "$PYTHON_CHACHA20POLY1305_REUSEABLE_NEVRA" \
  https://files.pythonhosted.org/packages/source/c/chacha20poly1305-reuseable/chacha20poly1305_reuseable-0.13.2.tar.gz \
  dd8be876e25dfc51909eb35602b77a76e0d01a364584756ab3fa848e2407e4ec
