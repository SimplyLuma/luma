#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Make the faces of Figtree that Windows programs can use.

    windows-faces.py FIGTREE.ttf FIGTREE-ITALIC.ttf FOLDER

Windows programs, and Wine, know a family as four files: regular, bold, italic
and bold italic. A variable font is only its lightest face to them. The
family has a name of its own, so the variable Figtree of the desktop, which is
installed beside it, is never taken for it.

The same four are there under the name "Segoe UI" too: programs built on
Chromium look for the name inside the font's file and take no substitute.
"""
from __future__ import annotations

import sys
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

FAMILIES = {"Figtree UI": "FigtreeUI", "Segoe UI": "LumaSegoeUI"}
FACES = (("Regular", 0, 400), ("Bold", 0, 700), ("Italic", 1, 400), ("Bold Italic", 1, 700))


def face(source: str, family: str, style: str, weight: int) -> TTFont:
    font = instancer.instantiateVariableFont(TTFont(source), {"wght": weight})
    names = font["name"]
    file_name = f"{FAMILIES[family]}-{style.replace(' ', '')}"
    version = names.getDebugName(5) or ""
    keep = [record for record in names.names if record.nameID in {0, 7, 8, 9, 11, 12, 13, 14}]
    names.names = keep
    for number, text in ((1, family), (2, style), (3, f"{version};{file_name}"),
                         (4, family if style == "Regular" else f"{family} {style}"), (5, version), (6, file_name)):
        names.setName(text, number, 3, 1, 0x409)
    bold, italic = "Bold" in style, "Italic" in style
    os2 = font["OS/2"]
    os2.usWeightClass = weight
    os2.fsSelection = os2.fsSelection & ~0b1100001 | italic | bold << 5 | (not bold and not italic) << 6
    font["head"].macStyle = bold | italic << 1
    font["post"].isFixedPitch = 0
    if "STAT" in font:
        del font["STAT"]
    return font


def main() -> int:
    upright, slanted, folder = sys.argv[1:4]
    Path(folder).mkdir(parents=True, exist_ok=True)
    for family, file_name in FAMILIES.items():
        for style, italic, weight in FACES:
            path = Path(folder) / f"{file_name}-{style.replace(' ', '')}.ttf"
            face(slanted if italic else upright, family, style, weight).save(path)
            check = TTFont(path)
            assert "fvar" not in check and check["name"].getDebugName(1) == family, path
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
