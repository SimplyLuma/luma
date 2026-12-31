# SPDX-License-Identifier: Apache-2.0
"""Parts of Luma this computer has its own copy of, and what each copy holds back.

``rpm-ostree override replace`` puts another build in the place of one the image
ships. rpm-ostree carries it to every later image, also when Luma's own build is
newer by then: nothing fails, and what is new in that part never arrives. A
deployment lists each replacement beside the image's package it stands in for,
so the two versions say which way it goes.

Nothing here changes the system. The kernel, drivers, firmware and a device
repository's packages are what the hardware needs; they are left out."""

from __future__ import annotations

from fnmatch import fnmatchcase
import re
from typing import Iterable

from .rpmver import compare_nevra, split_nevra

__all__ = ("replacements_of", "own_packages")

#: A release Luma's builds carry (1.luma.46.fc44, 3.fc44.luma.7). Luma signs no
#: RPMs, so this is what a build says of itself, not proof of where it came from.
_LUMA_RELEASE = re.compile(r"(^|\.)luma(\.|\d|$)")

HARDWARE = ("kernel", "kernel-*", "kmod-*", "akmod-*", "*-kmod", "*-kmod-*", "dkms-*", "linux-firmware*",
            "*-firmware", "*-firmware-*", "*nvidia*", "microcode_ctl", "luma-*-platform")


def _nevra(package) -> str:
    """The NEVRA of rpm-ostree's package tuple [nevra, name, epoch, version, release, arch]."""
    if isinstance(package, (list, tuple)):
        package = package[0] if package else ""
    return package if isinstance(package, str) else ""


def replacements_of(values: dict) -> tuple[tuple[str, str], ...]:
    """(this computer's NEVRA, the image's NEVRA) of each replacement in effect.

    A request that is not in effect (the image already has that very build) is
    only in ``requested-base-local-replacements`` and holds nothing back."""
    found: list[tuple[str, str]] = []

    def pairs(value) -> None:
        if isinstance(value, dict):  # base-remote-replacements: pairs by repository
            for item in value.values():
                pairs(item)
        elif isinstance(value, (list, tuple)):
            if len(value) == 2 and all(isinstance(side, (list, tuple)) and _nevra(side) for side in value):
                pair = _nevra(value[0]), _nevra(value[1])
                if all(split_nevra(nevra) for nevra in pair) and pair not in found:
                    found.append(pair)
                    return
            for item in value:
                pairs(item)

    pairs(values.get("base-local-replacements"))
    pairs(values.get("base-remote-replacements"))
    return tuple(found)


def own_packages(replacements: Iterable[tuple[str, str]], device_packages: Iterable[str] = ()) -> list[dict]:
    """One record per replaced package, sorted by name; every value is a string.

    ``order``: ``older`` (Luma's newer build is held back), ``newer``, ``same``
    or ``unknown``. ``built_by``: ``luma`` when both the release and the image's
    package read as Luma's builds, else ``other``."""
    skip = HARDWARE + tuple(device_packages)
    found = []
    for yours, ours in replacements:
        mine, base = split_nevra(yours), split_nevra(ours)
        if mine is None or base is None or any(fnmatchcase(base[0], pattern) for pattern in skip):
            continue
        order = {-1: "older", 0: "same", 1: "newer"}.get(
            compare_nevra(yours, ours) if mine[0] == base[0] else None, "unknown")
        luma = all(_LUMA_RELEASE.search(package[3]) for package in (mine, base))
        found.append({"name": base[0], "yours": yours, "ours": ours, "order": order,
                      "built_by": "luma" if luma else "other"})
    return sorted(found, key=lambda item: (item["name"], item["yours"]))
