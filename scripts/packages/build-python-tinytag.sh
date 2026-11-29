#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-tinytag (audio metadata, for pyatv's RAOP streaming) from its
# PyPI sdist (packaging/rpm/python-tinytag.spec).
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
exec bash "$repo_root/scripts/packages/pypi-rpm.sh" python-tinytag "$PYTHON_TINYTAG_NEVRA" \
  https://files.pythonhosted.org/packages/source/t/tinytag/tinytag-2.3.2.tar.gz \
  021d711cdbdbf840d3b67b976cb34dadc58d2fcfd490eb74ef9602b37b991414
