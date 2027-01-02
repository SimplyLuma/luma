# SPDX-License-Identifier: Apache-2.0
"""The luma-terminal gettext domain. The language is the session's."""
import gettext

_translation = gettext.translation("luma-terminal", fallback=True)
_ = _translation.gettext
ngettext = _translation.ngettext


def N_(message: str) -> str:
    """Mark a string for extraction; translate it with _() where it is shown."""
    return message
