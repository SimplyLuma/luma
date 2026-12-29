"""A double click on a .bat or .cmd file.

It is text that tells Windows what to do, line by line, so it is asked about
first: people get such files with the words "just run this". Reading it is the
answer that is ready; running it needs a decision.
"""
from __future__ import annotations

import gettext
import hashlib
import platform
import sys
from pathlib import Path

from .config import load_config
from .errors import RelayError
from .package import WindowsPackage

_ = gettext.translation("luma-relay", fallback=True).gettext
SUFFIXES = (".bat", ".cmd")
LARGEST = 4 * 1024 * 1024


def read_commands(path: Path) -> WindowsPackage:
    """The file as something the engine opens: Windows' own cmd.exe runs it, in a window that waits."""
    path = path.resolve(strict=True)
    if path.suffix.lower() not in SUFFIXES or not path.is_file():
        raise RelayError(_("This isn't a list of Windows commands."))
    size = path.stat().st_size
    if size > LARGEST:
        raise RelayError(_("This file is too large to be a list of Windows commands."))
    return WindowsPackage(
        path=str(path), filename=path.name, byte_size=size, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
        package_format="commands", processor="arm64" if platform.machine() == "aarch64" else "x86_64",
        suggested_action="open", authenticode_present=False, dotnet_metadata_present=False,
        console=True, name=path.name)


def main(values: list[str]) -> int:
    if len(values) != 1:
        return 2
    path = Path(values[0]).expanduser().absolute()
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gio, GLib, Gtk

    application = Adw.Application(application_id="org.projectluma.Relay.Commands",
                                  flags=Gio.ApplicationFlags.NON_UNIQUE)
    chosen: list[str] = []

    def ask(_application: Adw.Application) -> None:
        dialog = Adw.AlertDialog(
            heading=_("Run the commands in “{name}”?").format(name=path.name),
            body=_("Windows would follow this file line by line. Only run it if you know who wrote it and what it does."))
        dialog.add_response("cancel", _("Cancel"))
        dialog.add_response("run", _("Run"))
        dialog.add_response("read", _("Read It"))
        dialog.set_response_appearance("read", Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response("read")
        dialog.set_close_response("cancel")
        dialog.connect("response", answered)
        application.hold()
        dialog.present(None)

    def answered(_dialog: Adw.AlertDialog, response: str) -> None:
        chosen.append(response)
        if response == "read":
            text = Gio.AppInfo.get_default_for_type("text/plain", False)
            if text is not None:
                try:
                    text.launch([Gio.File.new_for_path(str(path))], Gtk.Window().get_display().get_app_launch_context())
                except GLib.Error as error:
                    print(f"luma-relay: {error.message}", file=sys.stderr)
        # The editor is asked over the session bus; let that leave before we do.
        GLib.timeout_add(300, lambda: application.quit())

    application.connect("activate", ask)
    application.run([])
    if chosen != ["run"]:
        return 0
    from .engine import WineEngine
    from .open import stay, say_it_takes_longer
    try:
        engine = WineEngine(load_config())
        package = read_commands(path)
        waiting = say_it_takes_longer(package.name) if engine.takes_longer(package) else 0
        manifest, process = engine.open_program(package)
        engine.note_offered(manifest["app_id"])  # it is a file, not an app: nothing to keep
    except (RelayError, OSError) as error:
        print(f"luma-relay: {error}", file=sys.stderr)
        return 1
    stay(engine, {**manifest, "offered": True}, process, waiting)
    return 0
