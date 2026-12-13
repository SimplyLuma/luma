# SPDX-License-Identifier: Apache-2.0

"""One notification when something stops syncing because of whose it is, from the pass that stops it.

It names the things the row under Needs a look in Luma Connect names (luma_continuity/connect_view.py, held_rows),
shorter, and clicking it opens Luma Connect at that row. Each signed-in account is told once per reason:
``told`` in libraries.json, {account: [reason]}, is kept through restarts and sign-outs, and is only
written when the notification was taken by whoever shows notifications here.
"""

from __future__ import annotations

from .connect_library import OTHER, OWNER_UNKNOWN, held_row

CONNECT = "org.projectluma.Connect"
NOTIFICATIONS = "org.freedesktop.Notifications"
SHELL = "org.gtk.Notifications"     # Luma's shell on a desktop: a click there starts the app and its action
KINDS = {
    "notes": ("note", "notes"), "contacts": ("contact", "contacts"), "calendar": ("calendar", "calendars"),
    "photos": ("photo", "photos"), "world-clocks": ("clock", "clocks"),
    "weather-places": ("weather place", "weather places"), "leaf-books": ("book", "books"),
    "tide-sources": ("music server", "music servers"), "messages": ("message", "messages"), "calls": ("call", "calls"),
}
TITLE = 42      # characters: one line of the banner, on a phone as well


def words(rows: list[dict], reason: str, device: str) -> tuple[str, str] | None:
    """(title, text) for the services in ``rows`` held for ``reason``, or None when nothing of theirs is here."""
    held = [row for row in rows if row.get("held_reason") == reason and row.get("id") in KINDS
            and row.get("local_count") != 0]
    if not held:
        return None
    one = len(held) == 1 and held[0].get("local_count") == 1
    names = [KINDS[row["id"]][0 if one else 1] for row in held]
    things = " and ".join([", ".join(names[:-1]), names[-1]]) if len(names) > 1 else names[0]
    title = f"One {things} is paused" if one else f"{things[0].upper()}{things[1:]} are paused"
    if reason == OTHER:
        text = (f"It belongs to another Luma account, so it stays on this {device} and doesn’t sync" if one else
                f"They belong to another Luma account, so they stay on this {device} and don’t sync")
    else:
        text = f"Luma can’t tell which account {'it belongs' if one else 'they belong'} to"
    if len(title) > TITLE:      # why comes first: a banner may not show all of the text
        return "Some things are paused", f"{text}: {things}."
    return title, f"{text}."


def show(title: str, text: str, reason: str) -> bool:
    """Whether the notification was handed over. A click opens Luma Connect where its rows are (its ``paused`` action),
    also when it isn't running; a Connect that D-Bus can't start doesn't have that yet, and only comes to the front."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

        def ask(name, path, interface, method, values, answer=None):
            reply = bus.call_sync(name, path, interface, method, values, GLib.VariantType(answer) if answer else None,
                                  Gio.DBusCallFlags.NONE, 5000, None)
            return reply.unpack()[0] if answer else None

        def names(method):
            return ask("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", method, None, "(as)")
        opens = CONNECT in names("ListActivatableNames")
        if opens and SHELL in names("ListNames"):
            try:
                ask(SHELL, "/org/gtk/Notifications", SHELL, "AddNotification", GLib.Variant("(ssa{sv})", (
                    CONNECT, f"paused-{reason}", {"title": GLib.Variant("s", title), "body": GLib.Variant("s", text),
                                                  "default-action": GLib.Variant("s", "app.paused")})))
                return True
            except GLib.Error:      # it knows no such app
                pass
        number = ask(NOTIFICATIONS, "/org/freedesktop/Notifications", NOTIFICATIONS, "Notify",
                     GLib.Variant("(susssasa{sv}i)", ("Luma Connect", 0, CONNECT, title, text,
                                                      ["default", "Open Luma Connect"] if opens else [],
                                                      {"desktop-entry": GLib.Variant("s", CONNECT)}, -1)), "(u)")
        if number and opens:
            _wait_elsewhere(number)
        return bool(number)
    except Exception:  # noqa: BLE001 - no bus, no session, nobody to show it: the next pass tries again
        return False


def _wait_elsewhere(number: int) -> None:
    """Phosh tells a click only to whoever listens, and the pass that shows this is over before: a unit of its own does."""
    import subprocess
    import sys
    try:
        subprocess.run(["systemd-run", "--user", "--collect", "--quiet", "--property=RuntimeMaxSec=1d", "--",
                        sys.executable, "-m", "prairie_apps.connect_notice", str(number)],
                       check=False, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20)
    except (OSError, subprocess.SubprocessError):
        pass        # it is shown all the same


def wait(number: int) -> None:
    """Until notification ``number`` is clicked, which opens Luma Connect at its rows, or gone."""
    from gi.repository import Gio, GLib
    bus, loop = Gio.bus_get_sync(Gio.BusType.SESSION, None), GLib.MainLoop()

    def clicked(_bus, _sender, _path, _interface, _signal, values):
        if values.unpack() == (number, "default"):
            bus.call(CONNECT, "/" + CONNECT.replace(".", "/"), "org.freedesktop.Application", "ActivateAction",
                     GLib.Variant("(sava{sv})", ("paused", [], {})), None, Gio.DBusCallFlags.NONE, 60000, None,
                     lambda *_: loop.quit())
            gone.clear()

    def closed(_bus, _sender, _path, _interface, _signal, values):
        if values.unpack()[0] == number and gone:
            loop.quit()
    gone = [True]       # a click closes it as well: then the call above ends this
    for signal, heard in (("ActionInvoked", clicked), ("NotificationClosed", closed)):
        bus.signal_subscribe(NOTIFICATIONS, NOTIFICATIONS, signal, "/org/freedesktop/Notifications", None,
                             Gio.DBusSignalFlags.NONE, heard)
    Gio.bus_watch_name_on_connection(bus, NOTIFICATIONS, Gio.BusNameWatcherFlags.NONE, None, lambda *_: gone and loop.quit())
    loop.run()


def tell(libraries, stopped: dict[str, str], environment=None) -> None:
    """After the check, with the services that are on and were ``stopped``: {service: reason}."""
    if not libraries.account:
        return
    told = libraries.data.setdefault("told", {}).setdefault(libraries.account, [])
    for reason in (OWNER_UNKNOWN, OTHER):
        services = [service for service in KINDS if stopped.get(service) == reason]
        if reason in told or not services:
            continue
        from .connect_device import device_word
        rows = [{"id": service, **held_row(service, environment)} for service in services]
        said = words(rows, reason, device_word(environment))
        if said and show(*said, reason):
            told.append(reason)
            libraries._save()


if __name__ == "__main__":
    import sys
    wait(int(sys.argv[1]))
