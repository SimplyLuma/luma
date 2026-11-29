#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Build python3-srptools (SRP-6a, for pyatv's HAP pairing) from its PyPI sdist
# (packaging/rpm/python-srptools.spec).
set -euo pipefail
repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
# shellcheck disable=SC1091
. "$repo_root/config/desktop/inputs.env"
exec bash "$repo_root/scripts/packages/pypi-rpm.sh" python-srptools "$PYTHON_SRPTOOLS_NEVRA" \
  https://files.pythonhosted.org/packages/source/s/srptools/srptools-1.0.1.tar.gz \
  7fa4337256a1542e8f5bb4bed19e1d9aea98fe5ff9baf76693342a1dd6ac7c96
