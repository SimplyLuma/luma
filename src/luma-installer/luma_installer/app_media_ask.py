# SPDX-License-Identifier: Apache-2.0
"""Ask the person before an application first records (ADR-052, Permissions 5).

An application with no devices / microphone row has never been asked. Its
recording is held by WirePlumber (``data/pipewire/application-sound.lua``),
which names it in the ``luma-application-asks`` metadata. This watches that
metadata and shows the portal's own access dialog
(``org.freedesktop.impl.portal.Access``, the backend xdg-desktop-portal uses
for the camera and device portals), then stores the answer in the row, which
the script reads live: Allow links the held recording, Don't Allow refuses it,
and a stored answer is never asked again.

When no dialog can be shown (no portal backend, the call failed) the ask is
withdrawn: the script refuses the recording with "the microphone permission
could not be asked" instead of leaving the application without a device.
"""
from __future__ import annotations

import configparser
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

METADATA = "luma-application-asks"
ACCESS = "org.freedesktop.impl.portal.Access"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
PORTAL_FOLDERS = (Path("/etc/xdg-desktop-portal"), Path("/usr/share/xdg-desktop-portal"))
KINDS = {"microphone": ("use the microphone", "record sound", "audio-input-microphone-symbolic")}


def entries_in(batch, name: str) -> list[tuple[str, dict]]:
    """(application, value) for each application's key of the metadata ``name`` in one ``pw-dump`` batch."""
    from . import app_sound
    found: list[tuple[str, dict]] = []
    for item in batch if isinstance(batch, list) else []:
        if not isinstance(item, dict) or (item.get("props") or {}).get("metadata.name") != name:
            continue
        for entry in item.get("metadata") or []:
            if not isinstance(entry, dict) or entry.get("subject") != 0 or not app_sound.valid(str(entry.get("key"))):
                continue
            value = entry.get("value")
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except ValueError:
                    continue
            if isinstance(value, dict):
                found.append((entry["key"], value))
    return found


def asks_in(batch) -> list[tuple[str, str]]:
    """The asks in one ``pw-dump`` batch: (application, kind) for each key of the asks metadata."""
    return [(app, str(value.get("what") or "")) for app, value in entries_in(batch, METADATA)
            if str(value.get("what") or "") in KINDS]


def backends(folders=PORTAL_FOLDERS, desktops: str | None = None) -> list[str]:
    """Bus names of the Access backends, in the order xdg-desktop-portal would choose them."""
    desktops = os.environ.get("XDG_CURRENT_DESKTOP", "") if desktops is None else desktops
    offered: dict[str, str] = {}
    for folder in reversed(folders):
        for portal in sorted((folder / "portals").glob("*.portal")):
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                parser.read(portal, encoding="utf-8")
            except (OSError, configparser.Error):
                continue
            if ACCESS in parser.get("portal", "Interfaces", fallback="").split(";"):
                offered[portal.stem] = parser.get("portal", "DBusName", fallback="")
    preferred: list[str] = []
    configs = [f"{desktop.lower()}-portals.conf" for desktop in desktops.split(":") if desktop] + ["portals.conf"]
    for name in configs:
        for folder in folders:
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            try:
                if not parser.read(folder / name, encoding="utf-8"):
                    continue
            except configparser.Error:
                continue
            chosen = parser.get("preferred", ACCESS, fallback="") or parser.get("preferred", "default", fallback="")
            preferred = [item for item in chosen.split(";") if item and item != "*"]
            break
        if preferred:
            break
    names = [offered[item] for item in preferred if offered.get(item)]
    return list(dict.fromkeys(names + [name for name in offered.values() if name]))


def dialog_text(name: str, kind: str) -> tuple[str, str, str, dict[str, str]]:
    action, purpose, icon = KINDS[kind]
    return (f"Allow {name} to {action}?", f"{name} wants to {purpose}.",
            "You can change this at any time in Settings.",
            {"grant_label": "Allow", "deny_label": "Don't Allow", "icon": icon})


class Asker:
    """One dialog per application at a time; the answer goes in the permission row."""

    def __init__(self, model, connection=None, *, backends_=None, withdraw=None, name=None) -> None:
        self.model = model
        self.connection = connection
        self.backends = backends if backends_ is None else backends_
        self.withdraw = withdraw or withdraw_ask
        self.name = name or app_name
        self.asking: set[str] = set()
        self.serial = 0

    def answered(self, app: str, kind: str) -> bool:
        from . import app_permissions
        table, entry = app_permissions.PORTAL_DEVICES[kind]
        return bool(self.model.store.lookup(table, entry).get(app))

    def request(self, app: str, kind: str) -> None:
        if kind not in KINDS or app in self.asking:
            return
        if self.answered(app, kind):
            return  # the script sees the row; the ask is cleared there
        from .first_party import is_first_party
        if is_first_party(app):
            # Luma's own apps are never asked (one installed mid-session, before the guard granted it).
            self.model.set_device(app, kind, True)
            self.withdraw(app)
            return
        names = self.backends()
        if not names or self.connection is None:
            print(f"luma-app-permissions: {app}: no portal to ask for the {kind}", file=sys.stderr)
            self.withdraw(app)
            return
        self.asking.add(app)
        self._show(app, kind, names)

    def _show(self, app: str, kind: str, names: list[str]) -> None:
        from gi.repository import Gio, GLib
        self.serial += 1
        handle = f"/org/projectluma/AppPermissions1/ask/{self.serial}"
        title, subtitle, body, options = dialog_text(self.name(app), kind)
        parameters = GLib.Variant("(osssssa{sv})", (handle, app, "", title, subtitle, body,
                                                    {key: GLib.Variant("s", value) for key, value in options.items()}))

        def done(connection, result) -> None:
            try:
                response = connection.call_finish(result).unpack()[0]
            except GLib.Error as error:
                if len(names) > 1:
                    self._show(app, kind, names[1:])
                    return
                print(f"luma-app-permissions: {app}: the {kind} ask failed: {error.message}", file=sys.stderr)
                self.finish(app, kind, None)
                return
            self.finish(app, kind, response)

        self.connection.call(names[0], PORTAL_PATH, ACCESS, "AccessDialog", parameters, GLib.VariantType("(ua{sv})"),
                             Gio.DBusCallFlags.NONE, GLib.MAXINT, None, done)

    def finish(self, app: str, kind: str, response: int | None) -> None:
        """0 is Allow, 1 is Don't Allow (or closed), anything else is no answer."""
        self.asking.discard(app)
        if response in (0, 1) and not self.answered(app, kind):
            self.model.set_device(app, kind, response == 0)
            print(f"luma-app-permissions: {app}: {kind} {'allowed' if response == 0 else 'not allowed'}",
                  file=sys.stderr)
        elif response not in (0, 1):
            self.withdraw(app)


def app_name(app: str) -> str:
    from . import app_sound
    return app_sound.desktop_entry(app).get("Name") or app


def withdraw_ask(app: str, runner=subprocess.run) -> None:
    try:
        runner(["pw-metadata", "-n", METADATA, "-d", "0", app], capture_output=True, text=True, timeout=10,
               check=False)
    except (OSError, subprocess.TimeoutExpired):
        pass


def watch(asker: Asker | None, *, command=("pw-dump", "-m", "-N", METADATA), idle=None,
          read=asks_in) -> threading.Thread:
    """Follow the metadata for the session's lifetime; ``read`` finds what is new in a batch.

    ``pw-dump -m`` follows the metadata object by name, so it finds the new one
    when WirePlumber restarts (``pw-metadata -m`` stays bound to the removed
    one); it ends when PipeWire restarts, and is started again.
    """
    if idle is None:
        from gi.repository import GLib

        def idle(app, kind):
            GLib.idle_add(lambda: asker.request(app, kind) and False)

    def run() -> None:
        pause = 2
        while True:
            started = time.monotonic()
            try:
                process = subprocess.Popen(list(command), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                           text=True)
            except OSError as error:
                print(f"luma-app-permissions: recordings are not asked about: {error}", file=sys.stderr)
                return
            lines: list[str] = []
            for line in process.stdout:  # type: ignore[union-attr]
                lines.append(line)
                if line.rstrip() != "]":
                    continue
                try:
                    batch = json.loads("".join(lines))
                except ValueError:
                    batch = None
                lines = []
                for found in read(batch):
                    idle(*found)
            process.wait()
            pause = 2 if time.monotonic() - started > 60 else min(pause * 2, 60)
            time.sleep(pause)

    thread = threading.Thread(target=run, name="media-asks", daemon=True)
    thread.start()
    return thread


def start(model, connection) -> Asker:
    asker = Asker(model, connection)
    watch(asker)
    return asker
