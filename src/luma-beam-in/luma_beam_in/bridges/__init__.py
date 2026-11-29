# SPDX-License-Identifier: MPL-2.0
"""One module per bridge. Each exposes:

    command(settings, decision, state_dir) -> list[str]   argv to exec
    environment(settings, decision, state_dir) -> dict    optional extra env
    watch(line) -> dict | None                            optional: event from a child output line
"""

import importlib

from ..policy import ADMISSION


def load(name: str):
    if name not in ADMISSION:
        raise KeyError(name)
    return importlib.import_module(f"{__name__}.{name}")
