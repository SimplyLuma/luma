# SPDX-License-Identifier: Apache-2.0
"""The one step after signing in: what should follow the person, on one sheet, and the account's recovery key; on a
second device the same sheet asks the others and compares the code.

Shown by itself once per account on this device (after first-time setup, after a later sign-in, on a second device),
and again by every "Turn On". "Not Now" sends nothing and is for good; the places where something is off say so.
What needs no question is said under the rows and comes with Turn On: all of it is end-to-end encrypted.

The rows and words are pure functions; ``Welcome`` draws them (Design Center: the setup sheet; the cw- classes keep its
measures) and does the work. ``Alone`` shows it with no other window, on the desktop.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .i18n import N_, _

SYNC_BUS, SYNC_PATH = "org.projectluma.ConnectSync1", "/org/projectluma/ConnectSync1"
HOP_BUS, HOP_PATH = "org.projectluma.HopAuth1", "/org/projectluma/HopAuth1"
READABLE = N_("Your settings, passwords, Wi-Fi, apps and clipboard follow you too. Only your devices can read those. "
              "Notes, contacts, calendar, tasks and other lists aren’t locked that way yet, so Luma could read them.")
READABLE_TV = N_("Your settings, Wi-Fi and apps follow you too. Only your devices can read those. "
                 "Notes, contacts, calendar, tasks and other lists aren’t locked that way yet, so Luma could read them.")
#: The third switch's words, by what LumaUI's device_noun() calls this device.
HOP_TITLES = {"tablet": N_("Use this tablet from your other devices"), "computer": N_("Use this computer from your other devices")}


#: What the service refused, by its error's name, in the person's language (the service itself speaks English).
REFUSED = {
    "Offline": N_("You’re offline. Try again when you’re connected."),
    "SignedOut": N_("Sign in to Luma Connect first."),
    "CheckFailed": N_("Those words don’t match your recovery key."),
    "WrongKey": N_("Those words don’t match your recovery key."),
    "BadKey": N_("Those words don’t match your recovery key."),
    "ShownAgain": N_("A newer key was made since, so these words don’t work any more. Close this and show the key again."),
    "ApprovalRequired": N_("This device was removed before. One of your other devices has to approve it."),
}


def refusal(name: str, message: str, translated: bool) -> str:
    """A problem's words. ``name``: the D-Bus error's; one that isn't known keeps the service's own sentence in English."""
    known = REFUSED.get(name.rpartition(".")[2])
    if known:
        return _(known)
    return message.strip() if message.strip() and not translated else _("That didn’t finish. Try again.")


def answers_file() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "luma" / "connect-welcome.json"


def _answers() -> dict:
    try:
        value = json.loads(answers_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def remember(account: str) -> None:
    path, value = answers_file(), {**_answers(), account: True}
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    partial = path.with_suffix(".new")
    partial.write_text(json.dumps(value), encoding="utf-8")
    os.replace(partial, path)


def account_key(cloud: dict | None, state: dict | None) -> str:
    """This sign-in: another account, or the same one signed in again on a device made new, is asked again."""
    return str((state or {}).get("this_device") or ((cloud or {}).get("account") or {}).get("id") or "")


#: This device's own request to join, still going on (account.waiting_join).
OPEN_JOINS = ("waiting", "code", "compare", "confirmed")


def older(state: dict | None) -> bool:
    """A system from before TurnOn (this app comes from Depot, and can be newer): Sync is turned on in Settings there."""
    return isinstance(state, dict) and "owed" not in (state.get("recovery") or {})


def due(cloud: dict | None, state: dict | None, *, absent: bool = False) -> bool:
    """Whether the sheet opens by itself. Only once both engines have answered; never while a device waits to be approved."""
    if absent and (cloud or {}).get("signed_in"):       # a system without Connect Sync: a new account's services still ask
        return isinstance(cloud.get("start_question"), dict)        # type: ignore[union-attr]
    if not (cloud or {}).get("signed_in") or not isinstance(state, dict) or not account_key(cloud, state):
        return False
    if cloud.get("start_pending"):          # type: ignore[union-attr]
        return False                        # signed in a moment ago: what there is to ask comes with the next look
    if older(state):
        return isinstance(cloud.get("start_question"), dict)        # type: ignore[union-attr]
    if state.get("join") in OPEN_JOINS or state.get("state") == "joining" or (state.get("attention") or {}).get("reason") == "revoked":
        return False
    asked = isinstance(cloud.get("start_question"), dict)
    return asked or (not state.get("member") and account_key(cloud, state) not in _answers())


def photos_elsewhere(cloud: dict | None) -> bool:
    """Whether another of the person's devices keeps its photos in step already."""
    here = ((cloud or {}).get("device") or {}).get("id")
    return any(row.get("id") == "photos" and row.get("enabled") and (row.get("last_success_at") or row.get("item_count"))
               for device in (cloud or {}).get("devices") or [] if isinstance(device, dict) and not device.get("revoked") and device.get("id") != here
               for row in device.get("services") or [] if isinstance(row, dict))


def rows(cloud: dict | None, state: dict | None, *, hop: bool | None, noun: str, locked: bool = False) -> list[dict]:
    """At most four switches, each at its sensible answer. ``hop``: is it on here; None where nobody can be let in
    (a phone, a TV, or no Hop). ``locked``: it can't let anybody in as it is now (locked_here), so it isn't offered but
    said. Files on this device get theirs when that exists."""
    services = {row.get("id"): row for row in (cloud or {}).get("services") or [] if isinstance(row, dict)}
    out = [{"id": "sync", "icon": "refresh-cw", "title": _("Sync"), "on": True,
            "line": _("Notes, contacts, calendar and tasks on all your devices.")}]
    if "photos" in services:
        on, elsewhere = bool(services["photos"].get("enabled")), photos_elsewhere(cloud)
        asks = (cloud or {}).get("start_question")
        # connect_sync.status (now) and connect_start (when it was decided): nothing of a photo goes up readable
        locked_first = services["photos"].get("locks", services["photos"].get("locked"))
        if locked_first is None:
            locked_first = isinstance(asks, dict) and asks.get("photos_locked")
        out.append({"id": "photos", "icon": "image", "title": _("Photos"), "on": bool(on or elsewhere or locked_first),
                    "line": _("Encrypted before they leave, so only you can open them.") if locked_first
                    else _("Already on. They aren’t encrypted yet, so Luma could see them.") if on
                    else _("On elsewhere. They aren’t encrypted yet, so Luma could see them.") if elsewhere
                    else _("Not yet. They stay here until they’re encrypted.")})
    if hop is not None:
        out.append({"id": "hop", "icon": "monitor", "title": _(HOP_TITLES.get(noun, HOP_TITLES["computer"])), "on": not locked,
                    "can": not locked, "line": _("Not while it signs in without your password.") if locked
                    else _("See and control its screen. You enter its password each time.")})
    return out


#: Services with a switch of their own: photos here, a phone's messages and calls in Luma Connect.
NOT_IN_SYNC = ("photos", "messages", "calls")


def left_off(cloud: dict | None, state: dict | None) -> bool:
    """Whether a pressed Turn On has something to turn on: Sync, or a service, also one switched off by hand."""
    return not (state or {}).get("member") or any(
        not row.get("enabled") for row in (cloud or {}).get("services") or [] if isinstance(row, dict) and row.get("id") not in ("messages", "calls"))


def work(cloud: dict | None, chosen: dict, *, hop: bool | None, sync: bool = True) -> list[tuple]:
    """What Turn On does, in this order. Connect Sync first: it says whether there is a key to show or a device to ask."""
    services = {row.get("id"): bool(row.get("enabled")) for row in (cloud or {}).get("services") or [] if isinstance(row, dict)}
    steps: list[tuple] = [("turn_on",)] if sync else []
    asked = isinstance((cloud or {}).get("start_question"), dict)
    # No question any more, but off: Not Now was the answer then, and now it is Turn On.
    if asked or chosen.get("sync") and any(not on for name, on in services.items() if name not in NOT_IN_SYNC):
        steps.append(("start", bool(chosen.get("sync"))))
    if "photos" in chosen and "photos" in services and chosen["photos"] != services["photos"]:
        steps.append(("photos", chosen["photos"]))
    if chosen.get("hop") and hop is False:
        steps.append(("hop",))
    return steps


def declined(cloud: dict | None, answered: bool) -> list[tuple]:
    """What Not Now does. ``answered``: Turn On got past the question here and only a later step failed ("Everything else
    is on"): Not Now is about that one then and takes nothing back."""
    return [("start", False)] if isinstance((cloud or {}).get("start_question"), dict) and not answered else []


def hop_here() -> bool | None:
    """Whether this computer lets the person's other devices in; None where it can't."""
    from gi.repository import Gio, GLib
    try:
        answer = Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_sync(
            HOP_BUS, HOP_PATH, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (HOP_BUS, "Enabled")), None,
            Gio.DBusCallFlags.NONE, 3000, None)
        return bool(answer.unpack()[0])
    except GLib.Error:
        return None


def locked_here() -> bool:
    """The saved passwords of this session are locked: it signed in without a password (automatic sign-in). Hop into this
    computer waits for them and lets nobody in."""
    from gi.repository import Gio, GLib
    try:
        answer = Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.projectluma.Connect1", "/org/projectluma/Connect", "org.projectluma.Connect1", "GetState", None, GLib.VariantType("(s)"),
            Gio.DBusCallFlags.NONE, 5000, None)
        return json.loads(answer.unpack()[0]).get("credential_status") == "locked"
    except (GLib.Error, ValueError, AttributeError):
        return False


def key_owed(state: dict | None) -> bool:
    """Sync works and nobody has said that they have the recovery key ("Later"), on any device of the account."""
    return bool((state or {}).get("member")) and bool(((state or {}).get("recovery") or {}).get("owed"))


def key_text(words: list[str], account: str = "") -> str:
    lines = [f"{number:2}. {word}" for number, word in enumerate(words, 1)]
    return "\n".join([_("Luma recovery key for {account}").format(account=account) if account else _("Luma recovery key"), "",
                      _("If you lose all your devices, these words bring everything back."),
                      _("Whoever has them can read what you sync. Keep them somewhere safe."), "", *lines, ""])


def names(devices: list[dict]) -> str:
    """"Maya’s phone and Maya’s Dell"."""
    known = [str(d.get("name") or "") for d in devices if d.get("name")]
    if len(known) < 2:
        return known[0] if known else ""
    return _("{devices} and {last}").format(devices=", ".join(known[:-1]), last=known[-1])


def join_page(view: dict, me: str = "") -> dict:
    """What the page says while this device asks to be let in: GetJoin's answer (waiting | code | confirmed | approved |
    denied | expired | tampered | none), as title, line, code, and the buttons (quiet, key)."""
    state, code, others = view.get("state"), str(view.get("code") or ""), view.get("approvers") or []
    who, shown = names(others), f"{code[:3]} {code[3:]}" if len(code) == 6 else code
    if state in ("denied", "expired", "tampered", "none"):
        return {"title": _("Sync isn’t on yet"), "code": "", "wait": "", "quiet": ("words", _("Use Recovery Key")), "key": ("again", _("Ask Again")),
                "line": {"denied": _("One of your devices said no."), "tampered": _("The codes weren’t the same, so nothing was shared.")}.get(
                    state, _("None of your devices answered. Turn one of them on, then ask again."))}
    if state == "code" and view.get("approved"):
        return {"title": _("Was it this code?"), "code": shown, "wait": "", "quiet": ("different", _("It Was Different")),
                "key": ("same", _("Same Code")), "careful": True, "line": _("Your other device approved. If it showed this code, everything starts now.")}
    if state in ("confirmed", "approved"):
        return {"title": _("Almost there"), "code": "", "wait": _("Your things are on their way."), "quiet": None, "key": None, "line": ""}
    # Setup names every computer after its person, so the other one is often called the same.
    line = _("Your other {device} is asking now.").format(device=who) if len(others) == 1 and who and who == me else (_("{devices} is asking now.") if len(others) == 1 else _("{devices} are asking now.")).format(devices=who) if who else \
        _("Your other devices are asking now.")
    return {"title": _("Say yes on another device"), "code": shown, "quiet": ("words", _("Use Recovery Key")), "key": ("hide", _("Hide")),
            "line": line + " " + (_("The code appears here when one of them is on.") if not shown else _("Choose Approve on one of them if it shows this code.") if len(others) > 1
                            else _("Choose Approve there if it shows this code.")),
            "wait": _("Waiting for your answer. You can go on working.")}


def light_ink(appearance: dict) -> bool:
    return bool(appearance.get("light_ink")) or appearance.get("name") in ("dark", "glass", "high-contrast")


def style(appearance: dict) -> str:
    """The setup sheet's measures and colours (src/luma-setup/luma_setup/setup.css), as cw- classes. --px is the text's own
    pixel, larger with the text setting; a TV multiplies every length (--u)."""
    dark = light_ink(appearance)
    ink = ("--ink:#f2f3f5; --ink-2:#c2c4c7; --ink-3:#8d8f93; --fill-1:rgba(255,255,255,.06); --fill-2:rgba(255,255,255,.1); --fill-3:rgba(255,255,255,.16);"
           "--hair:rgba(255,255,255,.075); --hi:rgba(255,255,255,.07); --pop:#303235; --key-a:#e7e8ea; --key-b:#cecfd2; --key-ink:#151619; --bad:#fb794a;"
           "--key-hi:rgba(255,255,255,.75); --key-ring:rgba(0,0,0,.45);" if dark else
           "--ink:#14161a; --ink-2:#404247; --ink-3:#6c6f73; --fill-1:rgba(20,22,27,.05); --fill-2:rgba(20,22,27,.085); --fill-3:rgba(20,22,27,.13);"
           "--hair:rgba(20,22,27,.09); --hi:rgba(255,255,255,.8); --pop:#ffffff; --key-a:#33353a; --key-b:#191b1e; --key-ink:#ffffff; --bad:#c83122;"
           "--key-hi:rgba(255,255,255,.16); --key-ring:rgba(0,0,0,.7);")
    return """
.cw { """ + ink + """ --px:.75pt; --u:1px; font-family:Figtree, sans-serif; letter-spacing:calc(-0.078 * var(--px)); color:var(--ink); background:var(--pop); }
.cw.cw-tv { --px:1.2pt; --u:1.6px; }
dialog.cw-dialog floating-sheet > sheet { border-radius:26px; background:""" + ("#303235" if dark else "#ffffff") + """;
  box-shadow:0 0 0 .5px rgba(255,255,255,.1), 0 12px 32px -8px rgba(0,0,0,.6), 0 2px 6px rgba(0,0,0,.25), inset 0 1px 0 """ + ("rgba(255,255,255,.07)" if dark else "rgba(255,255,255,.8)") + """; }
dialog.cw-dialog bottom-sheet > sheet { border-radius:28px 28px 0 0; background:""" + ("#303235" if dark else "#ffffff") + """; }
.cw-head { min-height:calc(59 * var(--u)); padding:0 calc(28 * var(--u)); border-bottom:1px solid var(--hair); font-size:calc(12.5 * var(--px)); font-weight:600; color:var(--ink-3); }
.cw-wordmark { font-size:calc(17 * var(--u)); font-weight:700; letter-spacing:-0.5px; color:var(--ink); }
.cw-sep { min-width:1px; min-height:calc(12 * var(--u)); background:var(--hair); box-shadow:0 0 0 .5px var(--hair); }
.cw-body { padding:calc(32 * var(--u)) calc(40 * var(--u)) calc(38 * var(--u)); }
.cw-app { margin-bottom:calc(16 * var(--u)); }
.cw-icon { margin:calc(-2 * var(--u)) 0 calc(14 * var(--u)) calc(-2 * var(--u)); }
.cw-row > image { margin:0 calc(1.5 * var(--u)); }
.cw-tile { min-width:calc(60 * var(--u)); min-height:calc(60 * var(--u)); border-radius:calc(18 * var(--u)); background:var(--fill-1); color:var(--ink); }
.cw-title { font-size:calc(28 * var(--px)); line-height:calc(32 * var(--px)); font-weight:700; letter-spacing:calc(-0.78 * var(--px)); }
.cw-lede { margin-top:calc(8 * var(--u)); margin-bottom:calc(18 * var(--u)); font-size:calc(15 * var(--px)); line-height:calc(22 * var(--px)); color:var(--ink-2); }
.cw-row { padding:calc(13 * var(--u)) calc(16 * var(--u)); border-radius:calc(14 * var(--u)); background:var(--fill-1); }
.cw-row > image { color:var(--ink-2); }
.cw-row .cw-name { font-size:calc(14 * var(--px)); line-height:calc(20 * var(--px)); font-weight:600; }
.cw-row .cw-line { margin-top:calc(2 * var(--u)); font-size:calc(12.5 * var(--px)); line-height:calc(17.5 * var(--px)); color:var(--ink-3); }
.cw-row:focus-within { box-shadow:0 0 0 2px rgba(103,170,237,.6); }
.cw:not(.cw-tv) .cw-row:focus-within { box-shadow:none; }
.cw-also { margin:calc(14 * var(--u)) calc(4 * var(--u)) 0; font-size:calc(13 * var(--px)); line-height:calc(19 * var(--px)); color:var(--ink-2); }
.cw-problem { margin:calc(14 * var(--u)) calc(4 * var(--u)) 0; font-size:calc(13 * var(--px)); line-height:calc(19 * var(--px)); color:var(--bad); }
.cw-word { padding:calc(7 * var(--u)) calc(10 * var(--u)); border-radius:calc(9 * var(--u)); background:var(--fill-1); font-size:calc(13 * var(--px)); line-height:calc(19 * var(--px)); font-weight:550; }
.cw-word .cw-no { min-width:calc(15 * var(--u)); font-size:calc(11 * var(--px)); font-weight:500; color:var(--ink-3); }
.cw-code { font-size:calc(44 * var(--px)); line-height:calc(54 * var(--px)); font-weight:700; letter-spacing:.06em; font-feature-settings:"tnum"; margin:calc(10 * var(--u)) 0 calc(4 * var(--u)); }
.cw-wait { font-size:calc(13 * var(--px)); line-height:calc(19 * var(--px)); color:var(--ink-3); }
.cw textview, .cw textview > text { background:none; color:var(--ink); font-size:calc(14 * var(--px)); }
.cw-field { padding:calc(12 * var(--u)) calc(14 * var(--u)); border-radius:calc(14 * var(--u)); background:var(--fill-1); }
.cw-foot { padding:calc(16 * var(--u)) calc(20 * var(--u)) calc(16 * var(--u)) calc(28 * var(--u)); border-top:1px solid var(--hair); }
button.cw-bt { min-height:calc(38 * var(--u)); padding:0 calc(16 * var(--u)); border-radius:calc(12 * var(--u)); font-family:Figtree, sans-serif; font-size:calc(13.5 * var(--px)); font-weight:500; letter-spacing:0; color:var(--ink); background:none; box-shadow:none; border:none; outline-offset:2px; }
button.cw-bt.cw-fill { background:var(--fill-1); }
button.cw-bt.cw-fill:hover { background:var(--fill-2); }
button.cw-bt.cw-quiet { padding:0 calc(12 * var(--u)); color:var(--ink-2); }
button.cw-bt.cw-quiet:hover { background:var(--fill-1); color:var(--ink); }
button.cw-bt.cw-key { padding:0 calc(16 * var(--u)) 0 calc(18 * var(--u)); font-weight:600; letter-spacing:calc(-0.135 * var(--px)); color:var(--key-ink);
  background-image:linear-gradient(180deg, var(--key-a), var(--key-b)); box-shadow:inset 0 1px 0 var(--key-hi), 0 0 0 1px var(--key-ring), 0 1px 3px rgba(0,0,0,.4); }
button.cw-bt.cw-key:disabled { opacity:.38; box-shadow:none; }
button.cw-bt:focus-visible { outline:2px solid rgba(103,170,237,.6); }
.cw-tv button.cw-bt:focus { outline:3px solid rgba(103,170,237,.85); outline-offset:3px; }
/* a phone's drawer */
.cw.cw-ph .cw-head { min-height:47px; padding:10px 22px 0; }
.cw.cw-ph .cw-body { padding:26px 20px 22px; }
.cw-grab { min-width:36px; min-height:5px; border-radius:3px; background:var(--fill-3); margin:8px 0 -13px; }
.cw.cw-ph .cw-title { font-size:calc(26 * var(--px)); line-height:calc(30 * var(--px)); }
.cw.cw-ph .cw-foot { padding:12px 20px 28px; }
.cw.cw-ph .cw-foot button.cw-bt { min-height:50px; border-radius:16px; font-size:calc(15 * var(--px)); }
.cw.cw-ph .cw-foot button.cw-bt:not(.cw-key) { min-height:40px; background:none; color:var(--ink-2); }
window.cw-alone, window.cw-alone dimming { background:none; box-shadow:none; border:none; outline:none; }
window.cw-alone.cw-whole { background:#0b0d14; }
"""


class Welcome:
    """The sheet over a window. ``host``: ``cloud`` and ``cloud_sync``, ``sync_state()``, ``welcome_changed()`` once something
    was turned on. ``begin``: "ask", "key" (its password, then new words: "Later" was the last answer) or "join"."""

    def __init__(self, host, *, noun: str, hop: bool | None, phone: bool = False, tv: bool = False, begin: str = "ask") -> None:
        from gi.repository import Adw, Gtk
        self.host, self.hop, self.Gtk, self.phone, self.tv = host, hop, Gtk, phone, tv
        self.noun = noun.removeprefix("this ").strip() or "computer"
        self.words: list[str] = []
        self.no_password = False
        self.again_shown = False        # words were made before these ("Later"): those end once these are kept
        self.left_out: list[str] = []
        self.key_was = None
        self.next, self.view, self.poll, self.closed = "", None, 0, False
        self.answered = False               # the account's question, on this page
        self.account = account_key(host.cloud, host.sync_state())
        self.dialog = Adw.Dialog(content_width=896 if tv else 560, title="Luma Connect")
        self.dialog.add_css_class("cw-dialog")
        self.sheet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        for name in ("cw", *(("cw-ph",) if phone else ()), *(("cw-tv",) if tv else ())):
            self.sheet.add_css_class(name)
        if phone:
            grab = Gtk.Box(halign=Gtk.Align.CENTER)
            grab.add_css_class("cw-grab")
            self.sheet.append(grab)
        self.head = self._head()
        self.sheet.append(self.head)
        self.body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.body.add_css_class("cw-body")
        self.room = Gtk.ScrolledWindow(child=self.body, hscrollbar_policy=Gtk.PolicyType.NEVER, propagate_natural_height=True, vexpand=True)
        self.sheet.append(self.room)
        self.foot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if phone else Gtk.Orientation.HORIZONTAL, spacing=6 if phone else 8)
        self.foot.add_css_class("cw-foot")
        self.sheet.append(self.foot)
        self.dialog.set_child(self.sheet)
        self.dialog.connect("closed", self._closed)
        {"ask": self._ask, "key": self._new_key, "join": self._join}[begin]()
        if begin != "key":
            self._present()

    #: A page's height with the 24 words. In a lower window they would be under its edge, unseen.
    ROOM = 660

    def _present(self) -> None:
        small = not self.phone and not self.tv and 0 < self.host.get_height() < self.ROOM
        self.dialog.set_follows_content_size(small)
        if small:
            self.sheet.set_size_request(560, -1)
        self.dialog.present(None if small else self.host)
        window = self.dialog.get_root()
        if small and window is not None and window is not self.host:
            window.set_transient_for(self.host)         # over its window, also after the print and save questions
            window.set_modal(True)

    # ── parts ──────────────────────────────────────────────────────────────
    def _u(self, value: float) -> int:
        return round(value * (1.6 if self.tv else 1))

    def _head(self):
        Gtk = self.Gtk
        from gi.repository import Gdk
        head = Gtk.Box(spacing=self._u(11))
        head.add_css_class("cw-head")
        name = "luma-logo-text-dark" if self._dark() else "luma-logo-text"
        if Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).has_icon(name):
            logo = Gtk.Image(icon_name=name, pixel_size=self._u(38))
            logo.set_size_request(self._u(38), self._u(12))
        else:
            logo = Gtk.Label(use_markup=True, label='luma<span foreground="#e8673a">.</span>')
            logo.add_css_class("cw-wordmark")
        logo.update_property([Gtk.AccessibleProperty.LABEL], ["Luma"])
        line = Gtk.Box(valign=Gtk.Align.CENTER)
        line.add_css_class("cw-sep")
        for part in (logo, line, Gtk.Label(label="Luma Connect")):
            head.append(part)
        return head

    @staticmethod
    def _dark() -> bool:
        from luma_appkit import widgets
        return light_ink(widgets.appearance)

    def _clear(self, title: str, line: str, icon: str | None = None) -> None:
        Gtk = self.Gtk
        for box in (self.body, self.foot):
            while (child := box.get_first_child()) is not None:
                box.remove(child)
        if icon is None:            # the icon's own edge is inside its square: 60 px of icon (52 on a phone), at the text's edge
            app = Gtk.Image(icon_name="org.projectluma.Connect", pixel_size=55 if self.phone else self._u(64), halign=Gtk.Align.START)
            app.add_css_class("cw-icon")
        else:
            app = Gtk.CenterBox(halign=Gtk.Align.START)
            app.add_css_class("cw-tile")
            app.set_center_widget(self._icon(icon, 20))
        app.add_css_class("cw-app")
        self.body.append(app)
        # As it is made: Gtk.Widget.set_accessible_role in Python is the class's, and makes every label a heading.
        heading = self.heading = self._label(title, "cw-title", accessible_role=Gtk.AccessibleRole.HEADING)
        self.body.append(heading)
        self.body.append(self._label(line, "cw-lede", chars=43))
        self.problem = self._label("", "cw-problem")
        self.problem.set_visible(False)

    def _icon(self, name: str, size: int):
        return self.Gtk.Image(icon_name=name if name.startswith("luma-") else f"lumaui-{name}-symbolic", pixel_size=self._u(size))

    def _label(self, words: str, *classes: str, chars: int = 0, **more):
        label = self.Gtk.Label(label=words, xalign=0, wrap=True, natural_wrap_mode=self.Gtk.NaturalWrapMode.NONE, **more)
        if chars:
            label.set_max_width_chars(chars)
            label.set_halign(self.Gtk.Align.START)
        for name in classes:
            label.add_css_class(name)
        return label

    def _button(self, words: str, kind: str, on_click, icon: str = ""):
        button = self.Gtk.Button()
        if icon:
            inner = self.Gtk.Box(spacing=self._u(8), halign=self.Gtk.Align.CENTER)
            inner.append(self._icon(icon, 15))
            inner.append(self.Gtk.Label(label=words))
            button.set_child(inner)
        else:
            button.set_label(words)
        button.add_css_class("cw-bt")
        button.add_css_class(f"cw-{kind}")
        button.connect("clicked", lambda *_a: on_click())
        return button

    def _buttons(self, quiet: tuple | None, key: tuple | None, kind: str = "key", careful=None) -> None:
        """The way out on the left and the key on the right; on a phone the key first, over the whole width. ``careful``: this
        page came by itself, under a click or a Return that was meant for the one before, and its answer can't be taken back.
        Then no button is the default or has the focus (``careful`` has it), and none answers in the first second."""
        self.body.append(self.problem)
        parts = []
        self.quiet = self._button(quiet[0], "quiet", quiet[1]) if quiet else None
        self.key = self._button(key[0], kind, key[1]) if key else None
        if self.phone:
            parts = [p for p in (self.key, self.quiet) if p]
        else:
            parts = [p for p in (self.quiet, self.Gtk.Box(hexpand=True), self.key) if p]
        for part in parts:
            self.foot.append(part)
        self.foot.set_visible(bool(quiet or key))
        self.dialog.set_default_widget(None if careful else self.key)
        if careful:
            self._busy(True)
            careful.set_focusable(True)
            self.dialog.set_focus(careful)
            self._after(1000, lambda buttons=(self.key, self.quiet): [b.set_sensitive(True) for b in buttons if b])
        elif self.key:
            self.dialog.set_focus(self.key)
        self._fit()

    def _after(self, milliseconds: int, do) -> None:
        from gi.repository import GLib
        GLib.timeout_add(milliseconds, lambda: (self.closed or do(), False)[1])

    def _fit(self) -> None:
        """The sheet is as high as its page, up to the window's height: a scroller asks for a height before it knows its width."""
        from gi.repository import GLib

        def measured() -> bool:
            width = self.room.get_width()
            if self.closed or width < 1:
                return not self.closed
            used = sum(part.measure(self.Gtk.Orientation.VERTICAL, width)[1] for part in (self.head, self.foot) if part.get_visible())
            free = (self.host.get_height() if self.host.get_height() >= self.ROOM or self.phone or self.tv else 2 * self.ROOM) - used - (24 if self.phone else 32)
            self.room.set_min_content_height(max(0, min(free, self.body.measure(self.Gtk.Orientation.VERTICAL, width)[1])))
            return False
        self.room.set_min_content_height(-1)
        GLib.timeout_add(16, measured)

    def _say(self, words: str) -> None:
        self._fit()
        self.problem.set_label(words)
        self.problem.set_visible(bool(words))

    def _busy(self, busy: bool, words: str = "") -> None:
        """``words``: what the key says meanwhile (some seconds, longer on a slow connection)."""
        for button in (self.key, self.quiet):
            if button:
                button.set_sensitive(not busy)
        if busy and words and self.key:
            self.key_was = (self.key, self.key.get_label())
            self.key.set_label(words)
        elif not busy and self.key_was:
            button, before = self.key_was
            self.key_was = None
            button.set_label(before)

    def _closed(self, *_args) -> None:
        from gi.repository import GLib
        self.closed, self.words = True, []
        if self.poll:
            GLib.source_remove(self.poll)
            self.poll = 0
        self.host.welcome_changed()

    # ── the question ───────────────────────────────────────────────────────
    def _ask(self) -> None:
        from luma_appkit import Switch
        Gtk = self.Gtk
        self._clear(_("What should follow you?"), _("You can change this at any time."))
        self.switches = {}
        room = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=self._u(8))
        for row in rows(self.host.cloud, self.host.sync_state(), hop=self.hop, noun=self.noun, locked=self.hop is not None and locked_here()):
            line = Gtk.Box(spacing=self._u(14))
            line.add_css_class("cw-row")
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
            words.append(self._label(row["title"], "cw-name"))
            words.append(self._label(row["line"], "cw-line"))
            switch = self.switches[row["id"]] = Switch(active=row["on"], label=row["title"], big=self.tv)
            switch.set_sensitive(row.get("can", True))
            switch.update_property([Gtk.AccessibleProperty.DESCRIPTION], [row["line"]])
            press = Gtk.GestureClick()
            press.connect("released", lambda *_a, s=switch: s.get_sensitive() and s.set_active(not s.get_active()))
            words.add_controller(press)
            for part in (self._icon(row["icon"], 16), words, switch):
                line.append(part)
            room.append(line)
        self.body.append(room)
        self.body.append(self._label(_(READABLE_TV if self.tv else READABLE), "cw-also"))
        self._buttons((_("Not Now"), self._not_now), (_("Turn On"), self._turn_on))

    def _not_now(self) -> None:
        remember(self.account)
        self._busy(True)
        self._run(declined(self.host.cloud, self.answered))

    def _turn_on(self) -> None:
        self._say("")
        self._busy(True, _("Turning On…"))
        self._run(work(self.host.cloud, {name: s.get_active() for name, s in self.switches.items()}, hop=self.hop,
                       sync=self.host.sync_state() is not None and not older(self.host.sync_state())))

    # ── doing it ───────────────────────────────────────────────────────────
    def _run(self, steps: list[tuple]) -> None:
        """One after the other. Connect Sync refusing stops here, with its words, and nothing else has been sent; so does a
        later step that fails, with its own switch off: Turn On again goes on without it, and cancelling the password for Hop
        loses nothing else. The key comes last, so no password question lies over it."""
        if self.closed:
            return
        if not steps:
            self._finish()
            return
        (name, *value), rest = steps[0], steps[1:]

        def done(problem) -> None:
            if self.closed:
                return
            if problem and name in self.switches:
                self.switches[name].set_active(not value[0] if value else False)
            if problem:
                self._say(problem)
                self._busy(False)
                return
            self.answered |= name == "start"
            self._run(rest)

        if name == "start":
            self.host.cloud_sync.answer_start(value[0], done)
        elif name == "photos":
            self.host.cloud_sync.set_service("photos", value[0], done)
        elif name == "hop":
            self._call("system", HOP_BUS, HOP_PATH, "SetEnabled", "(b)", (True,), lambda _answer, problem: done(
                None if not problem else _("Without the password, your other devices can’t use this one. Everything else is on.") if self.no_password
                else _("Your other devices can’t use this one yet. Everything else is on.")))
        else:
            def answered(answer, problem) -> None:
                if self.closed:
                    return
                if problem:
                    self._say(problem)
                    self._busy(False)
                    return
                remember(self.account)
                result = json.loads(answer[0])
                # Asked again after a step that failed: "done" doesn't take the words away that are still to be shown.
                if result["next"] != "done" or not self.next:
                    self.next, self.words = result["next"], result.get("words") or []
                self._run(rest)
            self._call("session", SYNC_BUS, SYNC_PATH, "TurnOn", None, None, answered)

    def _finish(self) -> None:
        self.host.welcome_changed()
        if self.next == "key":
            self._show_key()
        elif self.next == "join":
            self._join()
        else:
            self.dialog.close()

    def _call(self, bus: str, name: str, path: str, method: str, signature, values, done) -> None:
        from gi.repository import Gio, GLib

        def finished(connection, result) -> None:
            try:
                answer, problem = connection.call_finish(result).unpack(), None
            except GLib.Error as error:
                name = Gio.DBusError.get_remote_error(error) or ""
                Gio.DBusError.strip_remote_error(error)
                answer, problem = None, refusal(name, error.message, _("Turn On") != "Turn On")
                self.no_password = name.endswith((".NotAuthorized", ".AuthorizationDismissed", *((".AccessDenied",) if path == HOP_PATH else ())))
            done(answer, problem)
        try:
            connection = Gio.bus_get_sync(Gio.BusType.SYSTEM if bus == "system" else Gio.BusType.SESSION, None)
        except GLib.Error as error:
            done(None, error.message)
            return
        connection.call(name, path, name, method, GLib.Variant(signature, values) if signature else None, None,
                        Gio.DBusCallFlags.ALLOW_INTERACTIVE_AUTHORIZATION, 180_000, None, finished)

    # ── the recovery key ───────────────────────────────────────────────────
    def _new_key(self) -> None:
        """"Later" was the answer before: after the password, new words, which count once the person has them. Whoever saw the
        first ones meanwhile has nothing."""
        def answered(answer, problem) -> None:
            if problem:
                self.host.welcome_changed(None if self.no_password else problem)     # they closed the question: nothing to say
                return
            self.words, about = list(answer[0]), json.loads(answer[1] or "{}")
            self.again_shown = True
            self.left_out = [d["name"] for d in self.host.sync_devices() if d.get("device") in (about.get("left_out") or [])]
            self._show_key()
            self._present()
        self._call("session", SYNC_BUS, SYNC_PATH, "ReplaceRecoveryKey", None, None, answered)

    def _show_key(self) -> None:
        Gtk = self.Gtk
        self._clear(_("Keep your recovery key"), _("If you lose all your devices, these 24 words bring everything back. "
                                                   "Luma never sees them."), "key-round")
        across = 3 if self.phone else 4
        grid = Gtk.Grid(column_homogeneous=True, row_spacing=self._u(6), column_spacing=self._u(6))
        for number, word in enumerate(self.words):
            cell = Gtk.Box(spacing=self._u(8))
            cell.add_css_class("cw-word")
            count = Gtk.Label(label=str(number + 1), xalign=1)
            count.add_css_class("cw-no")
            cell.append(count)
            cell.append(Gtk.Label(label=word, xalign=0, hexpand=True))
            grid.attach(cell, number % across, number // across, 1, 1)
        self.body.append(grid)
        if self.again_shown:
            self.body.append(self._label(_("If you wrote down earlier words, throw them away."), "cw-also"))
        if self.left_out:
            self.body.append(self._label(_("With this new key, you’ll have to approve {devices} again.").format(devices=names([{"name": n} for n in self.left_out])), "cw-also"))
        ways = Gtk.Box(spacing=self._u(8), homogeneous=True, margin_top=self._u(12))
        if not self.tv:             # a TV has no printer and no files to keep it in: the words are on the screen
            ways.append(self._button(_("Print"), "fill", self._print, "printer"))
            ways.append(self._button(_("Save to a file"), "fill", self._save, "download"))
            self.body.append(ways)
        self._buttons((_("Later"), self.dialog.close), (_("I Have It"), self._have_it), careful=self.heading)     # comes where "Turn On" was

    def _name(self) -> str:
        return ((self.host.cloud or {}).get("account") or {}).get("name") or ""

    def _save(self) -> None:
        from gi.repository import Gio, GLib

        def chosen(dialog, result) -> None:
            try:
                dialog.save_finish(result).replace_contents(key_text(self.words, self._name()).encode(), None, False,
                                                            Gio.FileCreateFlags.PRIVATE | Gio.FileCreateFlags.REPLACE_DESTINATION, None)
            except GLib.Error as error:
                if not error.matches(self.Gtk.DialogError.quark(), self.Gtk.DialogError.DISMISSED):
                    self._say(_("The key wasn’t saved. Try another folder."))
        self.Gtk.FileDialog(title=_("Save your recovery key"), initial_name=_("Luma recovery key") + ".txt").save(self.host, None, chosen)

    def _print(self) -> None:
        from gi.repository import GLib, Pango, PangoCairo
        text = key_text(self.words, self._name())
        operation = self.Gtk.PrintOperation(n_pages=1, job_name=_("Luma recovery key"), embed_page_setup=True)

        def draw(_operation, context, _page) -> None:
            layout = context.create_pango_layout()
            layout.set_font_description(Pango.FontDescription("Figtree 13"))
            layout.set_width(int(context.get_width() * Pango.SCALE))
            layout.set_spacing(4 * Pango.SCALE)
            layout.set_text(text, -1)
            PangoCairo.show_layout(context.get_cairo_context(), layout)
        operation.connect("draw-page", draw)
        try:
            operation.run(self.Gtk.PrintOperationAction.PRINT_DIALOG, self.host)
        except GLib.Error:
            self._say(_("The key wasn’t printed. Save it to a file, or write the words down."))

    def _have_it(self) -> None:
        def answered(_answer, problem) -> None:
            if self.closed:
                return
            if problem:
                self._say(problem)
                self._busy(False)
                return
            self.dialog.close()
        self._busy(True)
        self._call("session", SYNC_BUS, SYNC_PATH, "RecoveryKeySaved", "(as)", (self.words,), answered)

    # ── a second device ────────────────────────────────────────────────────
    def _join(self) -> None:
        self._joined({"state": "waiting", "approvers": []})
        self._look()

    def _look(self) -> bool:
        from gi.repository import GLib

        def answered(answer, problem) -> None:
            if self.closed:
                return
            if answer:
                self._joined(json.loads(answer[0]))
            self.poll = GLib.timeout_add_seconds(3, again)

        def again() -> bool:
            self.poll = 0
            self._look()
            return False
        self._call("session", SYNC_BUS, SYNC_PATH, "GetJoin", None, None, answered)
        return False

    def _joined(self, view: dict) -> None:
        if view.get("state") == "approved" or view.get("member"):
            self.host.welcome_changed()
            self.dialog.close()
            return
        page = join_page(view, str((self.host.sync_state() or {}).get("device_name") or ""))
        if page == self.view:
            return
        self.view = page
        self._clear(page["title"], page["line"], "luma-connect-laptop-symbolic")
        code = None
        if page["code"]:
            code = self._label(page["code"], "cw-code")
            code.set_selectable(False)
            self.body.append(code)
        if page["wait"]:
            self.body.append(self._label(page["wait"], "cw-wait"))
        do = {"words": self._enter, "hide": self.dialog.close, "again": self._again,
              "same": lambda: self._matched(True), "different": lambda: self._matched(False)}
        quiet, key = page["quiet"], page["key"]
        self._buttons(quiet and (quiet[1], do[quiet[0]]), key and (key[1], do[key[0]]), "fill" if key and key[0] == "hide" else "key",
                      careful=code if page.get("careful") else None)

    def _step(self, method: str, signature=None, values=None) -> None:
        """One of the join calls, its answer drawn; a problem stays on the page."""
        def answered(answer, problem) -> None:
            if self.closed:
                return
            if problem:
                self._say(problem)
                self._busy(False)
            elif answer:
                self._joined(json.loads(answer[0]))
            else:
                self._joined({"state": "approved"})
        self._busy(True)
        self._call("session", SYNC_BUS, SYNC_PATH, method, signature, values, answered)

    def _again(self) -> None:
        self._step("RequestJoin")

    def _matched(self, same: bool) -> None:
        self._step("ConfirmJoin", "(b)", (same,))

    def _enter(self) -> None:
        """The other way in: the account's 24 words, typed or pasted."""
        from gi.repository import GLib
        if self.poll:
            GLib.source_remove(self.poll)
            self.poll = 0
        self.view = None
        self._clear(_("Type your recovery key"), _("The 24 words you kept when you first turned this on."), "key-round")
        self.typed = self.Gtk.TextView(wrap_mode=self.Gtk.WrapMode.WORD, accepts_tab=False, height_request=self._u(96),
                                       input_hints=self.Gtk.InputHints.NO_SPELLCHECK | self.Gtk.InputHints.LOWERCASE | self.Gtk.InputHints.PRIVATE)
        self.typed.update_property([self.Gtk.AccessibleProperty.LABEL], [_("Recovery key")])
        field = self.Gtk.Box()
        field.add_css_class("cw-field")
        self.typed.set_hexpand(True)
        field.append(self.typed)
        self.body.append(field)
        self._buttons((_("Back"), self._join), (_("Continue"), self._use_words))
        words = self.typed.get_buffer()
        words.connect("changed", lambda b: self.key.set_sensitive(len(b.props.text.split()) == 24))
        self.key.set_sensitive(False)
        self.dialog.set_focus(self.typed)

    def _use_words(self) -> None:
        self._step("JoinWithRecoveryKey", "(s)", (self.typed.get_buffer().props.text,))


def alone(application, *, begin: str = "ask"):
    """The sheet by itself, on the desktop (the first desktop after setup; Turn On in an app that is somewhere
    else). The window asks both engines, shows the sheet when it is due or asked for, and goes with it."""
    from gi.repository import Adw, Gio, GLib, Gtk

    from .cloud_sync import CloudSync

    class Alone(Adw.ApplicationWindow):
        def __init__(self) -> None:
            super().__init__(application=application, title="Luma Connect", decorated=False)
            self.cloud, self.state, self.cloud_sync, self.sheet, self.tries = None, None, CloudSync(), None, 0
            self.add_css_class("cw-alone")
            self.set_content(Gtk.Box())

        def sync_state(self):
            return self.state

        def sync_devices(self) -> list:
            return []

        def welcome_changed(self, _problem=None) -> None:
            if self.sheet is not None and self.sheet.closed:
                self.close()

        def look(self) -> bool:
            """Both engines' answers. At the first desktop they may still be starting, or the network is: up to a minute."""
            self.tries += 1

            def synced(connection, result) -> None:
                try:
                    self.state = json.loads(connection.call_finish(result).unpack()[0])
                except (GLib.Error, ValueError):
                    self.state = None
                self.cloud_sync.status(reported)

            def reported(report, _problem) -> None:
                self.cloud = report if isinstance(report, dict) else None
                state = self.state or {}
                ready = bool((self.cloud or {}).get("signed_in")) and bool(self.state) and not self.cloud.get("start_pending")
                if ready and (begin == "ask" and due(self.cloud, self.state) or begin != "ask" and left_off(self.cloud, state)):
                    self.show()
                elif ready or self.tries >= 20:
                    self.close()            # nothing to ask, or nobody to ask now: Luma Connect asks when it is opened
                else:
                    GLib.timeout_add_seconds(3, self.look)
            Gio.bus_get_sync(Gio.BusType.SESSION, None).call(SYNC_BUS, SYNC_PATH, SYNC_BUS, "GetState", None, GLib.VariantType("(s)"),
                                                             Gio.DBusCallFlags.NONE, 20000, None, synced)
            return False

        def show(self) -> None:
            from luma_appkit import device_noun
            from luma_appkit.context import AppContext
            context = AppContext.from_environment()
            tv, phone = bool(context.tv), context.device_class == "handheld"
            # On a computer the sheet stands on the desktop as it is, with the dock in reach. A full screen window has black
            # behind it whatever it draws (Mutter), and an app can't see the wallpaper: a phone and a TV have a plain ground.
            if tv or phone:
                self.add_css_class("cw-whole")
                self.fullscreen()
            else:
                self.maximize()
            self.present()
            self.sheet = Welcome(self, noun=device_noun(), hop=None if tv or phone else hop_here(), phone=phone, tv=tv,
                                 begin="join" if self.state.get("join") in OPEN_JOINS else "ask")
    window = Alone()
    window.look()
    return window
