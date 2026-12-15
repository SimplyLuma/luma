# SPDX-License-Identifier: Apache-2.0

"""What kind of device this is, as Luma Connect Sync decides it (ADR-054 §3).

The order is the one in luma_connect_sync.sync.device_class(), so prairie and
the settings engine never disagree: LUMA_DEVICE_CLASS, then what the image or
the boot declares (/etc/luma-device-class, /run/luma/experience: a Raspberry Pi
set up as a TV has nothing else that says so), then machine-info's CHASSIS,
then the DMI chassis type, then the device tree's chassis-type. The device tree
is read only when there is no DMI (phones), so a Surface whose device tree says
"tablet" but whose firmware says laptop stays a computer.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DEVICE_CLASSES = ("computer", "handheld", "tv")
DECLARED = ("etc/luma-device-class", "run/luma/experience")
DECLARED_CLASSES = {"tv": "tv", "television": "tv", "phone": "handheld", "handset": "handheld", "handheld": "handheld",
                    "tablet": "handheld", "mobile": "handheld", "computer": "computer", "desktop": "computer",
                    "laptop": "computer"}


def device_class(environment: dict[str, str] | None = None, *, root: Path = Path("/")) -> str:
    env = os.environ if environment is None else environment
    configured = env.get("LUMA_DEVICE_CLASS", "")
    if configured in DEVICE_CLASSES:
        return configured
    for name in DECLARED:
        try:
            declared = (root / name).read_text().split()[:1]
        except OSError:
            continue
        if declared and declared[0].strip().lower() in DECLARED_CLASSES:
            return DECLARED_CLASSES[declared[0].strip().lower()]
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


def device_word(environment: dict[str, str] | None = None, *, root: Path = Path("/")) -> str:
    """What a person calls it: computer, phone, tablet or TV."""
    klass = device_class(environment, root=root)
    if klass != "handheld":
        return "TV" if klass == "tv" else "computer"
    said = ""
    for name in (*DECLARED, "etc/machine-info", "sys/firmware/devicetree/base/chassis-type", "sys/class/dmi/id/chassis_type"):
        try:
            said += " " + (root / name).read_bytes().replace(b"\0", b" ").decode("ascii", "replace").lower()
        except OSError:
            pass
    words = re.split(r"[\s=\"']+", said)
    return "tablet" if "tablet" in words or words[-2:-1] == ["30"] else "phone"


def is_tv(environment: dict[str, str] | None = None) -> bool:
    """A TV is shared by whoever is in the room: no secrets reach it (ADR-054)."""
    return device_class(environment) == "tv"
