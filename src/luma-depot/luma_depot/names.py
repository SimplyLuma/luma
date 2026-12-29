# SPDX-License-Identifier: Apache-2.0
"""Developers' names, as Depot shows them. A name is something a developer types: it never earns a
mark (`model.world.seal_of`), it is cleaned like the names in packages (`package_signature.safe_name`),
and one that reads as Luma's own costs a listing its "Verified" unless the listing is Luma's."""
from __future__ import annotations

import unicodedata

from luma_installer.package_signature import safe_name

__all__ = ["reads_as_luma", "safe_name"]

#: Letters of other scripts, and digits, that look like the ones in Luma's names.
_LOOKALIKES = str.maketrans({
    "а": "a", "ɑ": "a", "α": "a", "м": "m", "ϻ": "m", "с": "c", "ϲ": "c", "ԁ": "d", "е": "e", "ε": "e",
    "і": "l", "ι": "l", "ı": "l", "ј": "j", "о": "o", "ο": "o", "օ": "o", "р": "p", "ρ": "p", "ѕ": "s",
    "т": "t", "τ": "t", "у": "y", "υ": "u", "ս": "u", "ц": "u", "ʟ": "l", "ᴜ": "u", "ᴍ": "m", "ᴀ": "a",
    "ӏ": "l", "ǀ": "l", "ł": "l", "|": "l", "1": "l", "i": "l", "!": "l", "0": "o", "4": "a", "@": "a", "v": "u"})
#: What may stand around "luma" in a name that still says it is the project itself.
_ABOUT_LUMA = ("luma", "simply", "project", "the", "by", "from", "team", "official", "verified", "os", "depot", "apps",
               "app", "developers", "developer", "support", "staff", "inc", "llc", "ltd")


def _skeleton(name: str) -> str:
    text = "".join(c for c in name if c not in "™®©")   # NFKD would spell ™ out
    text = unicodedata.normalize("NFKD", text).casefold().translate(_LOOKALIKES)
    return "".join(c for c in text if c.isalpha()).replace("rn", "m")


_LUMA, _WORDS = _skeleton("luma"), sorted(map(_skeleton, _ABOUT_LUMA), key=len, reverse=True)


def reads_as_luma(name: str) -> bool:
    """Whether a name says Luma itself: "Luma", "Simply Luma", "LUMA team", "L u m a ✓", or one of them in
    look-alike letters. "Luma Labs" and "Lumapps" are other names."""
    text = _skeleton(name)
    if _LUMA not in text:
        return False
    before, _, after = text.partition(_LUMA)
    return _spent(before) and _spent(after)


def _spent(text: str) -> bool:
    """Only words about Luma, one after another."""
    return not text or any(text.startswith(word) and _spent(text[len(word):]) for word in _WORDS)
