# SPDX-License-Identifier: Apache-2.0
"""What Valet's sheet says for a .deb or .rpm without a launcher (placement.py).

Four states of the install sheet (design: app-model steps 4-5, section S4): it can't be
installed, how should it be installed (the kind ask), the Full control label, and done for
a command-only console app. This module holds the words and the choices; valet_kind_view
draws them. Nothing here imports GTK.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import classify as c
from .placement import NOTHING, NOT_YET, REFUSED, Placement

#: The console tile (the reference's terminal tile): a package that will run.
CONSOLE_TILE = ("oklch(0.74 0.14 210)", "oklch(0.52 0.16 230)")
HEADLINE_ICONS = {NOT_YET: "clock", NOTHING: "info", REFUSED: "ban"}
FAMILIES = {"deb": "Debian package", "rpm": "Fedora package"}
UNCHANGED = "Nothing on Luma was changed."

ASK_TITLE, ASK_EM = "How should it be installed?", "Luma hasn’t reviewed this package, so you choose"
ONLY_TITLE, ONLY_EM = "How it installs", "Only with full control: it needs root to work"
INSTALL, INSTALL_FULL = "Install", "Install with full control…"
CONSEQUENCE_AFTER = ("It stays through updates and can be rolled back. If it can’t apply to the running system, "
                     "it waits for a restart. Choose this only for software you trust.")
CONSEQUENCE_AFTER_PHONE = "It stays through updates and can be rolled back."
DONE_TITLE = "Installed as a console app"
DONE_AFTER = ("Type it in Terminal. It has no window of its own, so it isn’t in Applications. "
              "Its folders and permissions are in Settings › Apps.")
DONE_AFTER_PHONE = "Type it in Terminal. It has no window, so it isn’t in Applications."

#: The phone's shorter reason, by Placement.why ("" = the desktop's sentence).
PHONE_REASONS = {
    "ubuntu-system": "System changes come only from Fedora packages for now.",
    "module-build": "Luma builds this module itself. That isn’t ready yet.",
    "library": "Libraries need a workspace. Those aren’t ready yet.",
    "workspace": "Workspaces aren’t ready yet.",
    "part": "Luma can’t add parts to an app yet.",
    "source": "Sources from a file aren’t supported yet.",
    "store-off": "Luma’s app store is off on this device.",
    "device-rules": "It only carries device rules. The app that uses the device asks for it.",
}


def _curly(text: str) -> str:
    return text.replace("'", "’")


@dataclass(frozen=True)
class Choice:
    """One #537 option card (a radio row on a phone)."""
    kind: str
    icon: str
    title: str
    detail: str
    detail_phone: str
    full_control: bool


@dataclass(frozen=True)
class Sheet:
    state: str                    # "no", "ask" or "done"
    name: str                     # the header's h1: the package name
    words: str                    # the kind words ("Command-line tool with a service")
    family: str                   # "Debian package" or "Fedora package"
    file: str                     # the file name, under the kind line (desktop)
    plain: bool                   # the plain tile (won't be installed), else the console tile
    primary: str                  # the action bar's primary
    secondary: str = ""           # Cancel or Done; "" for Close alone
    primary_icon: str = ""        # Open Terminal's square-terminal
    primary_on: bool = True       # False: dimmed until a full-control card is tapped
    # no
    icon: str = ""
    headline: str = ""
    reason: str = ""
    reason_phone: str = ""
    alternative: str = ""
    alternative_phone: str = ""
    # ask
    title: str = ""
    em: str = ""
    choices: tuple[Choice, ...] = ()
    chosen: str = ""              # the selected card's kind; "" when none is
    notice: str = ""              # the info line, with the console app chosen
    never: bool = False           # #537's never-line
    consequences: tuple[str, ...] = field(default_factory=tuple)  # with full control chosen: the box
    after: str = ""
    after_phone: str = ""
    # done
    command: str = ""
    more: int = 0

    @property
    def full_control(self) -> bool:
        """A full-control route is chosen: the header's tag and the consequence box show."""
        return any(choice.full_control and choice.kind == self.chosen for choice in self.choices)

    def kind_line(self, phone: bool = False) -> str:
        """The words after the tag: the kind, then (desktop) the package family."""
        if phone:
            return self.words or self.family
        return " · ".join(part for part in (self.words, self.family) if part)


def choices(placement: Placement) -> tuple[Choice, ...]:
    command = placement.command.rsplit("/", 1)[-1]
    found = []
    for option in placement.options:  # placement keeps them sandboxed first, full control last
        if option.kind == c.CONSOLE_APPLICATION:
            found.append(Choice(option.kind, "shield-check", "A console app",
                                f"Its own sandbox. {command} is ready in Terminal.",
                                f"Its own sandbox · {command} in Terminal", False))
        elif option.kind == c.SYSTEM_TOOL:
            found.append(Choice(option.kind, "cpu", "A system tool, with full control",
                                "Added to Luma’s system image. It runs as the system.",
                                "Added to Luma’s system image", True))
        elif option.kind == c.SYSTEM_MODULE:
            found.append(Choice(option.kind, "cpu", "A system module, with full control",
                                "Added to Luma’s system image. Its service starts with the computer.",
                                "Added to Luma’s system image", True))
    return tuple(sorted(found, key=lambda choice: choice.full_control))


def notice_line(notice: str, offered: tuple[Choice, ...]) -> str:
    """The classifier's notice as the sheet's info line: its "You can install it as … instead"
    is dropped when that option is already on the sheet."""
    notice = _curly(notice)
    cut = notice.find(" You can install it as ")
    if cut >= 0 and any(choice.full_control for choice in offered):
        return notice[:cut]
    return notice


def _header(placement: Placement, file: str) -> dict:
    return dict(name=placement.package, words=placement.words, family=FAMILIES.get(placement.family, ""), file=file)


def refusal(placement: Placement, file: str = "") -> Sheet:
    """S4.1: one neutral card, its headline chosen by why, and Close."""
    name = placement.package
    headline = placement.headline or NOT_YET
    reason = _curly(placement.unavailable)
    alternative = alternative_phone = ""
    if placement.why == "ubuntu-system":
        alternative = f"The Fedora package of {name} can be installed, with full control."
        alternative_phone = "Its Fedora package can be installed."
    phone = PHONE_REASONS.get(placement.why, "")
    if placement.why == "has-it":
        phone = f"Luma already has {name}."
    return Sheet("no", plain=True, primary="Close", icon=HEADLINE_ICONS[headline], headline=_curly(headline),
                 reason=reason, reason_phone=phone or reason, alternative=alternative,
                 alternative_phone=alternative_phone, **_header(placement, file))


def ask(placement: Placement, file: str = "", chosen: str | None = None) -> Sheet:
    """S4.2 and S4.3: the routes that work, sandboxed first; full control never preselected.
    CHOSEN is the person's answer; None is the placement's default ('' when only full control)."""
    offered = choices(placement)
    selected = placement.default if chosen is None else chosen
    if not any(choice.kind == selected and (chosen is not None or not choice.full_control) for choice in offered):
        selected = ""  # not offered, or a full-control default: full control is only ever the person's answer
    only_full = all(choice.full_control for choice in offered)
    full = any(choice.full_control and choice.kind == selected for choice in offered)
    consequences: tuple[str, ...] = ()
    if full:
        service = selected == c.SYSTEM_MODULE or "service" in placement.words
        consequences = (f"With full control, {placement.package} can",
                        "change any file on this computer, including Luma’s own",
                        f"run its install scripts{' and its service' if service else ''} as the system, "
                        "with no sandbox")
    sandboxed = bool(selected) and not full
    return Sheet("ask", plain=False, primary=INSTALL_FULL if full or not selected else INSTALL,
                 secondary="Cancel", primary_on=bool(selected),
                 title=ONLY_TITLE if only_full else ASK_TITLE, em=ONLY_EM if only_full else ASK_EM,
                 choices=offered, chosen=selected,
                 notice=notice_line(placement.notice, offered) if sandboxed and placement.notice else "",
                 never=sandboxed, consequences=consequences,
                 after=CONSEQUENCE_AFTER if full else "", after_phone=CONSEQUENCE_AFTER_PHONE if full else "",
                 **_header(placement, file))


def done(placement: Placement, file: str = "", command: str = "") -> Sheet:
    """S4.4: a command-only console app is installed; the command is the thing to show."""
    header = _header(placement, file)
    header["words"] = "Console app"
    return Sheet("done", plain=False, primary="Open Terminal", primary_icon="square-terminal", secondary="Done",
                 command=(command or placement.command).rsplit("/", 1)[-1], more=placement.more, **header)


def for_placement(placement: Placement, file: str = "", chosen: str | None = None) -> Sheet:
    return refusal(placement, file) if placement.unavailable else ask(placement, file, chosen)
