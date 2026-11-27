# SPDX-License-Identifier: Apache-2.0

"""What kind of device this is, as Luma Connect Sync decides it (ADR-054 §3).

The order is the one in luma_connect_sync.sync.device_class(), so prairie and
the settings engine never disagree: LUMA_DEVICE_CLASS, then machine-info's
CHASSIS, then the DMI chassis type, then the device tree's chassis-type. The
device tree is read only when there is no DMI (phones), so a Surface whose
device tree says "tablet" but whose firmware says laptop stays a computer.
"""

from __future__ import annotations

import os
from pathlib import Path

DEVICE_CLASSES = ("computer", "handheld", "tv")


def device_class(environment: dict[str, str] | None = None, *, root: Path = Path("/")) -> str:
    env = os.environ if environment is None else environment
    configured = env.get("LUMA_DEVICE_CLASS", "")
    if configured in DEVICE_CLASSES:
        return configured
    chassis = ""
    try:
        for line in (root / "etc/machine-info").read_text().splitlines():
            if line.startswith("CHASSIS="):
                chassis = line.partition("=")[2].strip().strip("\"'").lower()
    except OSError:
        pass
    if not chassis:
        try:
            dmi = (root / "sys/class/dmi/id/chassis_type").read_text().strip()
        except OSError:
            dmi = None
        if dmi is not None:
            # 30 is a tablet; convertibles (31) and detachables (32) are computers.
            return "handheld" if dmi == "30" else "computer"
        try:
            raw = (root / "sys/firmware/devicetree/base/chassis-type").read_bytes()
            chassis = raw.split(b"\0", 1)[0].decode("ascii", "replace").strip().lower()
        except OSError:
            chassis = ""
    if chassis in {"handset", "tablet", "watch"}:
        return "handheld"
    if chassis == "tv":
        return "tv"
    return "computer"


def is_tv(environment: dict[str, str] | None = None) -> bool:
    """A TV is shared by whoever is in the room: no secrets reach it (ADR-054)."""
    return device_class(environment) == "tv"
