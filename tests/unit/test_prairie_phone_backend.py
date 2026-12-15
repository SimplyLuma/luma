#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Phone's backend suite lives with the package, which runs it in %check."""

import sys
import unittest
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "src/prairie-core"
sys.path[:0] = [str(CORE), str(CORE / "tests")]

from test_phone_backend_regression import *  # noqa: E402, F403

if __name__ == "__main__":
    unittest.main()
