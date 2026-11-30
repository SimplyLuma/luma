# SPDX-License-Identifier: MPL-2.0
"""Runs the browser crypto (web/beam-crypto.mjs) under Node against the same vectors
and the Python room-code derivation. Skipped when node is not installed."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from luma_beam_web import spake2
from tests.vectors import RFC9382

HERE = Path(__file__).resolve().parent


@unittest.skipUnless(shutil.which("node"), "node not installed")
class JsInterop(unittest.TestCase):
    def test_browser_crypto(self):
        data = {
            "rfc9382": [{k: (v.decode() if isinstance(v, bytes) else v) for k, v in vec.items()} for vec in RFC9382],
            "password_scalars": {c: format(spake2.password_scalar(c), "x") for c in ("000000", "482913", "48 29 13", "9999")},
        }
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            json.dump(data, f)
            f.flush()
            run = subprocess.run(["node", str(HERE / "crypto.test.mjs"), f.name], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("beam-crypto: ok", run.stdout)


if __name__ == "__main__":
    unittest.main()
