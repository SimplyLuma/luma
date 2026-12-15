# SPDX-License-Identifier: Apache-2.0
"""Setup's translations: the luma-setup gettext domain.

The catalogs are installed under /usr/share/locale (LUMA_SETUP_LOCALEDIR
overrides it for tests and builds). The language follows the session's
locale; after the person picks a language on the first page, use() switches
the pages built from then on to it.
"""
from __future__ import annotations

import gettext
import os

DOMAIN = "luma-setup"
LOCALEDIR = os.environ.get("LUMA_SETUP_LOCALEDIR", "/usr/share/locale")

_translation: gettext.NullTranslations = gettext.translation(DOMAIN, LOCALEDIR, fallback=True)


def use(locale: str | None) -> None:
    """Translate from now on into locale (pt_BR.UTF-8), or the session's language for None."""
    global _translation
    languages = None
    if locale:
        base = locale.split(".", 1)[0].split("@", 1)[0]
        languages = [base, base.split("_", 1)[0]]
    _translation = gettext.translation(DOMAIN, LOCALEDIR, languages=languages, fallback=True)


def _(message: str) -> str:
    return _translation.gettext(message)


def ngettext(singular: str, plural: str, n: int) -> str:
    return _translation.ngettext(singular, plural, n)


def N_(message: str) -> str:
    """Mark a string for extraction; translate it with _() where it is shown."""
    return message
