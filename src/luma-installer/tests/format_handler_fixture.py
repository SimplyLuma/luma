"""Tests that exercise the Android Mod's app-format handler, as installed."""
import json
import os
from pathlib import Path
import sys
import tempfile
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
# The package build copies luma_android into tests/dependencies; a source
# tree has it beside the installer.
ANDROID_PACKAGES = [path for path in (HERE / "dependencies/luma_android",
                                      HERE.parents[1] / "luma-android/luma_android") if path.is_dir()]
DROP_IN = {"kind": "android", "name": "Android", "mod": "Android on Luma",
           "module": "luma_android.app_format", "desktop_prefix": "waydroid."}


def install_android_mod(test):
    """Register an Android drop-in, as the Mod installs it, for this test."""
    directory = tempfile.TemporaryDirectory()
    test.addCleanup(directory.cleanup)
    (Path(directory.name) / "android.json").write_text(json.dumps(DROP_IN))
    environment = patch.dict(os.environ, {"LUMA_APP_FORMAT_HANDLERS": directory.name})
    environment.start()
    test.addCleanup(environment.stop)
    if ANDROID_PACKAGES and str(ANDROID_PACKAGES[0].parent) not in sys.path:
        sys.path.append(str(ANDROID_PACKAGES[0].parent))
    stub = sys.modules.get("luma_android")
    if stub is not None and ANDROID_PACKAGES:
        paths = list(getattr(stub, "__path__", []))
        if str(ANDROID_PACKAGES[0]) not in paths:
            stub.__path__ = [*paths, str(ANDROID_PACKAGES[0])]
