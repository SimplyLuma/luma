"""The luma-calculator gettext domain. The language is the session's."""
import gettext

_ = gettext.translation("luma-calculator", fallback=True).gettext


def N_(message: str) -> str:
    """Mark a string for extraction; translate it with _() where it is shown."""
    return message
