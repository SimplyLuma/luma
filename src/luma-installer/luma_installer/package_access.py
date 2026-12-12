# SPDX-License-Identifier: Apache-2.0
"""What an install sets up for an application's permissions.

``plan_for_report`` is the permission part of the install transaction, the
same for every route (a file, Depot, Flathub, the command line): the file
level suggested from what the application is, the folders by name, what the
package asks to use, and its udev rules as one device request. It is read
from the package itself before anything is installed, so the sheet can show
it. ``record_install`` stores the chosen (or, without a sheet, the suggested)
values under the application's ID once it is installed, applies a Flatpak's
translation, and registers its native-messaging hosts.
"""
from __future__ import annotations

import configparser
import io
import json
import posixpath
import subprocess
import tarfile
from pathlib import Path

from . import app_identity, app_permissions, app_sound, device_requests

LIMIT = 400 * 1024 * 1024


def _desktop_categories(text: str) -> tuple[list[str], str]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return [], ""
    entry = "Desktop Entry"
    if not parser.has_section(entry) or parser.get(entry, "NoDisplay", fallback="false").lower() == "true":
        return [], ""
    return [item for item in parser.get(entry, "Categories", fallback="").split(";") if item], parser.get(entry, "Name", fallback="")


def _wanted(name: str) -> str:
    """'desktop' or 'rules' for a member of a package, '' otherwise."""
    name = name.lstrip("./")
    if name.startswith("usr/share/applications/") and name.endswith(".desktop"):
        return "desktop"
    if name.endswith(".rules") and any(name.startswith(folder + "/") for folder in device_requests.RULE_FOLDERS):
        return "rules"
    return ""


def link_target(path: str, target: str) -> str:
    """Where a link inside a package points, as a path from the package's root without a leading slash."""
    return posixpath.normpath(posixpath.join("/", posixpath.dirname(path.lstrip("./")), target)).lstrip("/")


class LinkedLaunchers:
    """Launchers a package ships as links to a file of its own elsewhere.

    Discord's .deb keeps its entry in /usr/share/discord and links to it from
    /usr/share/applications. A package is read as a stream and either end can
    come first, so both are kept until it ends.
    """

    def __init__(self) -> None:
        self._links: dict[str, str] = {}
        self._texts: dict[str, str] = {}

    @staticmethod
    def may_be_one(name: str) -> bool:
        return name.endswith(".desktop")

    def link(self, name: str, target: str) -> None:
        self._links[name] = link_target(name, target)

    def text(self, name: str, text: str) -> None:
        self._texts[name.lstrip("./")] = text

    def found(self) -> dict[str, str]:
        """{link: what it points to}. A link to anything outside the package gives nothing."""
        return {name: self._texts[target] for name, target in sorted(self._links.items()) if target in self._texts}


def _from_deb(path: Path) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {"desktop": {}, "rules": {}}
    with open(path, "rb") as stream:
        if stream.read(8) != b"!<arch>\n":
            return found
        while True:
            header = stream.read(60)
            if len(header) < 60:
                return found
            name, size = header[:16].decode().strip().rstrip("/"), int(header[48:58].decode().strip() or 0)
            if name.startswith("data.tar"):
                data = stream.read(size)
                break
            stream.seek(size + (size % 2), 1)
    if name.endswith(".zst"):
        try:
            from compression import zstd  # Python 3.14
            data = zstd.decompress(data)
        except ImportError:
            return found
    linked = LinkedLaunchers()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        for member in archive:
            kind = _wanted(member.name)
            if kind == "desktop" and member.issym():
                linked.link(member.name.lstrip("./"), member.linkname)
            elif (kind or linked.may_be_one(member.name)) and member.isfile() and member.size < 512 * 1024:
                handle = archive.extractfile(member)
                if handle is not None:
                    text = handle.read().decode("utf-8", "replace")
                    linked.text(member.name, text)
                    if kind:
                        found[kind][member.name.lstrip("./")] = text
    found["desktop"].update(linked.found())
    return found


def _from_rpm(path: Path) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {"desktop": {}, "rules": {}}
    try:
        payload = subprocess.run(["rpm2cpio", str(path)], capture_output=True, timeout=120).stdout
    except (OSError, subprocess.TimeoutExpired):
        return found
    linked = LinkedLaunchers()
    offset = 0
    while offset + 110 <= len(payload) and payload[offset:offset + 6] in (b"070701", b"070702"):
        fields = [int(payload[offset + 6 + index * 8:offset + 14 + index * 8], 16) for index in range(13)]
        size, name_size = fields[6], fields[11]
        name_start = offset + 110
        name = payload[name_start:name_start + name_size - 1].decode("utf-8", "replace")
        data_start = (name_start + name_size + 3) & ~3
        if name == "TRAILER!!!":
            break
        kind = _wanted(name)
        if (kind or linked.may_be_one(name)) and size < 512 * 1024:
            text = payload[data_start:data_start + size].decode("utf-8", "replace")
            if fields[1] & 0o170000 == 0o120000:
                if kind == "desktop":
                    linked.link(name.lstrip("./"), text)
            else:
                linked.text(name, text)
                if kind:
                    found[kind][name.lstrip("./")] = text
        offset = (data_start + size + 3) & ~3
    found["desktop"].update(linked.found())
    return found


def _from_tree(root: Path) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {"desktop": {}, "rules": {}}
    applications = root / "usr/share/applications"
    for path in sorted(applications.glob("*.desktop")) if applications.is_dir() else []:
        try:
            found["desktop"][str(path.relative_to(root))] = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    return found


def plan_from_files(found: dict[str, dict[str, str]], *, name: str = "", declared: dict[str, object] | None = None,
                    uses: list[str] | None = None, devices: device_requests.Summary | None = None,
                    desktop_app: bool = True) -> dict[str, object]:
    categories: list[str] = []
    for text in found.get("desktop", {}).values():
        found_categories, found_name = _desktop_categories(text)
        if found_categories:
            categories, name = found_categories, name or found_name
            break
    summary = devices if devices is not None else device_requests.read_rules(found.get("rules", {}))
    return app_permissions.plan(categories=categories, declared=declared, name=name,
                                devices=summary.as_dict(), uses=uses or [], desktop_app=desktop_app)


def flatpak_uses(details: dict[str, str]) -> list[str]:
    shared = {item.strip() for item in details.get("Context · shared", "").split(";")}
    devices = {item.strip() for item in details.get("Context · devices", "").split(";")}
    talk = details.get("Session Bus Policy · org.freedesktop.Notifications", "")
    uses = ["network"] if "network" in shared else []
    sockets = [item.strip() for item in details.get("Context · sockets", "").split(";")]
    filesystems = [item.strip() for item in details.get("Context · filesystems", "").split(";")]
    if "all" in devices:
        uses.extend(("camera", "microphone"))
    elif app_sound.flatpak_asks(sockets, filesystems):
        # PulseAudio (or PipeWire's own socket) is how a Flatpak records.
        uses.append("microphone")
    if talk:
        uses.append("notifications")
    return uses


def plan_for_report(report) -> dict[str, object]:
    """The install transaction's permission part for a reviewed package."""
    kind, path = report.kind, Path(report.path)
    try:
        if kind == "flatpak":
            filesystems = [item for item in report.details.get("Context · filesystems", "").split(";") if item]
            return app_permissions.plan(declared={"filesystems": filesystems}, name=report.title,
                                        uses=flatpak_uses(report.details))
        if kind == "flatpakref":
            # A reference names an app on a remote: its metadata says what it asks for, when the
            # remote is one this computer already has (Flathub, Depot). Otherwise the sheet suggests
            # from nothing, and Flatpak still never gives it less than it declares.
            details = remote_metadata(path)
            if details is not None:
                filesystems = [item for item in details.get("Context · filesystems", "").split(";") if item]
                return app_permissions.plan(declared={"filesystems": filesystems}, name=report.title,
                                            uses=flatpak_uses(details))
        if path.stat().st_size > LIMIT:
            return app_permissions.plan(name=report.title, desktop_app=True)
        if kind == "deb":
            return plan_from_files(_from_deb(path), name=report.title)
        if kind == "rpm":
            return plan_from_files(_from_rpm(path), name=report.title)
    except (OSError, tarfile.TarError, ValueError, EOFError):
        pass
    # A package Luma runs itself (deb, rpm, AppImage, archive) gets the usual folders.
    return app_permissions.plan(name=report.title, desktop_app=kind not in {"flatpak", "flatpakref"})


def remote_metadata(path: Path, runner=subprocess.run) -> dict[str, str] | None:
    """A .flatpakref's app metadata from a remote this computer has, as facts.flatpak_metadata reads it."""
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(Path(path).read_text(encoding="utf-8"))
        section = parser["Flatpak Ref"]
    except (OSError, UnicodeError, KeyError, configparser.Error):
        return None
    app, url, branch = section.get("Name", ""), section.get("Url", "").rstrip("/"), section.get("Branch", "stable")
    if not app or not url:
        return None
    try:
        listed = runner(["flatpak", "remotes", "--columns=name,url"], capture_output=True, text=True, timeout=20).stdout
        remote = next((line.split("\t")[0] for line in listed.splitlines()
                       if "\t" in line and line.split("\t")[1].strip().rstrip("/") == url), "")
        if not remote:
            return None
        done = runner(["flatpak", "remote-info", "--show-metadata", remote, f"app/{app}//{branch}"],
                      capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if done.returncode != 0:
        return None
    from .facts import flatpak_metadata
    return flatpak_metadata(done.stdout)


def plan_for_tree(root: Path, *, name: str = "") -> dict[str, object]:
    """For a tree in the store (and an AppImage's payload): its launchers and rules as installed."""
    return plan_from_files(_from_tree(root), name=name, devices=device_requests.from_tree(root))


def record_install(app: str, chosen: dict[str, object], *, review: bool = False, tree: Path | None = None,
                   application_id: str = "", flatpak: bool = False, permissions=None) -> None:
    """Store the install's permissions and make them real."""
    permissions = permissions or app_permissions.Permissions(app_permissions.PortalStore())
    permissions.install(app, chosen, review=review)
    if permissions.devices(app):
        try:
            app_permissions.device_access(permissions)
        except OSError:
            pass  # the request stays granted in the store; Settings can apply it again
    if flatpak:
        from . import flatpak_permissions
        flatpak_permissions.apply(app, permissions.level(app), permissions.named_folders(app))
    if tree is not None and application_id:
        from . import native_messaging
        manifests = native_messaging.manifests_in_tree(tree)
        if manifests:
            native_messaging.register_hosts(app, application_id, manifests)
    if review:
        _notify_review(app)


def _notify_review(app: str) -> None:
    """A command-line install: ask the permission service to raise its review."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        bus.call_sync(app_permissions.BUS_NAME, app_permissions.OBJECT_PATH, app_permissions.BUS_NAME, "RequestReview",
                      GLib.Variant("(s)", (app,)), None, Gio.DBusCallFlags.NONE, 5000, None)
    except Exception:  # noqa: BLE001 - the review stays pending in the store and shows next time
        pass


def forget(app: str) -> None:
    try:
        app_permissions.Permissions(app_permissions.PortalStore()).forget(app)
    except Exception:  # noqa: BLE001
        pass
    from . import app_sound, flatpak_permissions, native_messaging
    flatpak_permissions.forget(app)
    native_messaging.forget_app(app)
    app_sound.disable(app)


def key_for_record(application_id: str, record: dict[str, object]) -> str:
    if record.get("format") == "flatpak" and record.get("flatpak_id"):
        return str(record["flatpak_id"])
    return app_identity.desktop_app_id(application_id)


def as_json(plan: dict[str, object]) -> str:
    return json.dumps(plan, sort_keys=True)
