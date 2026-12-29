# SPDX-License-Identifier: Apache-2.0
"""LumaUI's OffHere (the line of an app whose things stay on this device, with Turn On), where the Luma Platform has it:
an app can be newer than its runtime, and then it goes without the line."""
from __future__ import annotations


def in_sidebar(sidebar, service: str):
    try:
        from luma_appkit import OffHere
    except ImportError:
        return None
    return OffHere.in_sidebar(sidebar, service)


def row(service: str):
    try:
        from luma_appkit import OffHere
    except ImportError:
        return None
    return OffHere(service, placement="row")


def over(overlay, service: str):
    try:
        from luma_appkit import OffHere
    except ImportError:
        return None
    return OffHere.over(overlay, service)
