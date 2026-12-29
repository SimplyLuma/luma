# SPDX-License-Identifier: Apache-2.0
"""Luma Connect's words in the person's language: gettext, domain ``luma-connect`` (po/).

The catalogs lie in the app's own prefix in a Flatpak (/app/share/locale), else in the system's. A module marks its words
with _(); N_() marks one that is translated where it is shown. A screen that isn't marked yet stays in English."""
from __future__ import annotations

import gettext
import os
from pathlib import Path

DOMAIN = "luma-connect"


def folder() -> str | None:
    given = os.environ.get("LUMA_CONNECT_LOCALE_DIR")
    return given or ("/app/share/locale" if Path("/app/share/locale").is_dir() else None)


_catalog = gettext.translation(DOMAIN, folder(), fallback=True)
_ = _catalog.gettext
ngettext = _catalog.ngettext


def N_(text: str) -> str:
    return text
