# SPDX-License-Identifier: GPL-3.0-only
"""Viola's translations: the `viola` gettext domain, in the Flatpak's locale folder."""
import gettext
import os

DOMAIN = 'viola'
LOCALEDIR = os.environ.get('VIOLA_LOCALEDIR', '/app/share/locale')

_translation = gettext.translation(DOMAIN, LOCALEDIR, fallback=True)
_ = _translation.gettext
ngettext = _translation.ngettext


def N_(message):
    """Mark a string for extraction; translate it with _() where it is shown."""
    return message
