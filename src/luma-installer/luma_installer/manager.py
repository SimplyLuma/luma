from __future__ import annotations

import argparse
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import capsule_refresh
from .desktop import (applications_root, iter_records, records_root, remove_command, remove_record,
                      safe_id)
from .errors import BackendError, InstallerError, tool_message
from .removal import refuse_protected
from .safety import cleanup_abandoned_user_transactions
from .progress import Cancelled, current


def _run(arguments: list[str], *, timeout: int = 3600) -> subprocess.CompletedProcess[str]:
    try:
        transaction = current.get()
        if transaction is None or not transaction.cancellable:
            result = subprocess.run(arguments, check=False, capture_output=True, text=True, timeout=timeout)
        else:
            process = subprocess.Popen(arguments, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, start_new_session=True)
            def stop() -> None:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            transaction.cancel_callback = stop
            try:
                deadline = time.monotonic() + timeout
                cancel_deadline = None
                while True:
                    try:
                        stdout, stderr = process.communicate(timeout=min(0.2, max(0.01, deadline - time.monotonic())))
                        break
                    except subprocess.TimeoutExpired:
                        if transaction.cancelled.is_set() and process.poll() is None:
                            if cancel_deadline is None:
                                stop()
                                cancel_deadline = time.monotonic() + 3
                            elif time.monotonic() >= cancel_deadline:
                                try:
                                    os.killpg(process.pid, signal.SIGKILL)
                                except ProcessLookupError:
                                    pass
                        if time.monotonic() >= deadline:
                            stop()
                            process.communicate(timeout=5)
                            raise subprocess.TimeoutExpired(arguments, timeout)
                if transaction.cancelled.is_set() and process.returncode != 0:
                    raise Cancelled('Application management was interrupted.')
                result = subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)
            finally:
                transaction.cancel_callback = None
    except (OSError, subprocess.TimeoutExpired) as error:
        raise InstallerError(f"Application management could not complete: {error}") from error
    if result.returncode != 0:
        raise BackendError(tool_message(result.stdout, result.stderr, "Application management failed"))
    return result


def _record(application_id: str) -> dict[str, object]:
    reconcile()
    target = safe_id(application_id)
    for record in iter_records():
        if record.get("application_id") == target:
            return record
    raise InstallerError(f"No Luma-managed application is named {application_id}.")


def _safe_remove_tree(value: object, root: Path) -> None:
    if not isinstance(value, (str, Path)):
        return
    try:
        candidate = Path(value).resolve(strict=False)
        boundary = root.resolve(strict=False)
    except OSError as error:
        raise InstallerError(f"The managed path could not be resolved: {error}") from error
    if candidate == boundary or not candidate.is_relative_to(boundary):
        raise InstallerError("The application record points outside Luma-managed storage.")
    if not candidate.exists():
        return
    try:
        shutil.rmtree(candidate)
    except OSError as error:
        raise InstallerError(f"The application's managed files could not be removed: {error}") from error


def _remove_exports(application_id: str, exported_command: object = None) -> None:
    desktop = applications_root() / f"org.projectluma.Installed.{safe_id(application_id)}.desktop"
    desktop.unlink(missing_ok=True)
    icon_home = Path.home() / ".local/share/icons/hicolor"
    for path in icon_home.glob(f"*/apps/{safe_id(application_id)}.*"):
        path.unlink(missing_ok=True)
    remove_command(exported_command)


def _forget_socket_folder() -> None:
    """The launchers' socket folder in the runtime directory, once none of them has a socket there.

    Every running launcher keeps its bus socket in it, so an empty folder means none is running.
    """
    runtime = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
    try:
        (runtime / "luma-installer-bus").rmdir()
    except OSError:
        pass  # not there, or in use


def _remove_from_store(record: dict[str, object]) -> None:
    """Take an application's trees out of the store, and what a move from a capsule still kept beside them."""
    from . import closure_launcher, store_install
    from .app_store import Store
    application_id = str(dict(record["store"])["id"])  # type: ignore[arg-type]
    store = Store()
    try:
        store.remove(application_id)
    except InstallerError:
        pass  # already gone from the store; the record and exports still have to go
    closure_launcher.remove_runtime(application_id)
    migration = record.get("migration")
    capsule = dict(migration.get("capsule") or {}) if isinstance(migration, dict) else {}
    leaving = dict(migration.get("leaving") or {}) if isinstance(migration, dict) else {}
    for image in [*capsule_refresh.images(capsule), *[str(image) for image in leaving.get("images") or []]]:
        subprocess.run(["podman", "image", "rm", "--force", image], check=False, capture_output=True)
    if not store.root.exists():
        # The last application from the store: its download cache has nothing left to serve.
        store_install.forget_scratch()


def reconcile() -> None:
    """Forget RPM removals once the rebooted deployment proves them absent."""
    cleanup_abandoned_user_transactions()
    for record in iter_records():
        if record.get("format") != "rpm" or record.get("state") != "removal-pending-restart":
            continue
        application_id = str(record.get("application_id", ""))
        name = record.get("package_name", record.get("name"))
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9+._-]{0,127}", name):
            continue
        result = subprocess.run(
            ["rpm", "-q", "--", name], check=False,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if result.returncode != 1:
            continue
        _remove_exports(application_id, record.get("exported_command"))
        sha256 = record.get("sha256")
        if isinstance(sha256, str) and len(sha256) == 64:
            _safe_remove_tree(
                Path.home() / ".local/share/luma/installer/staging" / sha256,
                Path.home() / ".local/share/luma/installer/staging",
            )
        remove_record(application_id)


def remove(application_id: str, delete_data: bool = False) -> str:
    record = _record(application_id)
    refuse_protected(record)
    kind = str(record.get("format", ""))
    if kind == "flatpak":
        location = record.get("installation", "user")
        if location not in {"user", "system"}:
            raise InstallerError("The Flatpak installation identity is invalid.")
        command = ["flatpak", "uninstall", "--"+location, "--assumeyes"]  # polkit may ask for an administrator
        if delete_data:
            command.append("--delete-data")
        # Two branches of one app can be installed; its id alone names both, and flatpak refuses.
        command.append(str(record.get("flatpak_ref") or record["flatpak_id"]))
        _run(command)
    elif kind == "flatpakrepo":
        _run(["flatpak", "remote-delete", "--user", str(record["remote"])])
    elif kind == 'rpm' and record.get('external_layered'):
        _run(['pkexec', '/usr/libexec/luma-installer-system', 'remove-layered',
              str(record['desktop_id']), str(record['package_name'])])
        present = subprocess.run(['rpm', '-q', '--', str(record['package_name'])],
                                 check=False, capture_output=True, text=True, timeout=30)
        if present.returncode != 1:
            record['state'] = 'removal-pending-restart'
            (records_root() / f'{safe_id(application_id)}.json').write_text(
                json.dumps(record, indent=2, sort_keys=True) + '\n', encoding='utf-8')
            return 'Removal is staged. Restart to finish. Personal settings and files are retained.'
        remove_record(application_id)
        return 'Removed. Personal settings and files are retained.'
    elif kind in {"snap", "rpm"} and "system_receipt" in record:
        _run(["pkexec", "/usr/libexec/luma-installer-system", "remove", str(record["system_receipt"])])
        if kind == "rpm":
            record["state"] = "removal-pending-restart"
            record_path = records_root() / f"{safe_id(application_id)}.json"
            record_path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            return "Removal is staged. Restart to enter the deployment without this system component."
    elif capsule_refresh.in_store(record):
        _remove_from_store(record)
    elif kind in {"deb", "rpm"}:
        _run(["podman", "image", "rm", "--force", str(record["image"])])
        capsule_refresh.forget(record)
    elif kind == "appimage":
        root = record.get("root")
        if isinstance(root, (str, Path)) and Path(root).name == "AppDir":
            root = Path(root).parent
        _safe_remove_tree(root, Path.home() / ".local/share/luma/appimages")
    elif kind == "portable":
        root = record.get("root")
        if isinstance(root, (str, Path)) and Path(root).name == "app":
            root = Path(root).parent
        _safe_remove_tree(root, Path.home() / ".local/share/luma/portable")
        if record.get("image"):
            _run(["podman", "image", "rm", "--force", str(record["image"])])
            capsule_refresh.forget(record)
    else:
        raise InstallerError(f"Removal is not implemented for {kind or 'this record'}.")

    _remove_exports(application_id, record.get("exported_command"))
    sha256 = record.get("sha256")
    if isinstance(sha256, str) and len(sha256) == 64:
        _safe_remove_tree(
            Path.home() / ".local/share/luma/installer/staging" / sha256,
            Path.home() / ".local/share/luma/installer/staging",
        )
        try:
            from .facts import forget_artwork
            forget_artwork(sha256)
        except Exception:  # noqa: BLE001 - a cache; never a reason to keep the application
            pass
        if delete_data:
            _safe_remove_tree(
                Path.home() / ".local/share/luma/installer/data" / sha256,
                Path.home() / ".local/share/luma/installer/data",
            )
            if record.get("data_home"):
                _safe_remove_tree(record["data_home"], Path.home() / ".local/share/luma/apps-data")
                try:
                    (Path.home() / ".local/share/luma/apps-data").rmdir()
                except OSError:
                    pass
            if kind in {"deb", "rpm", "appimage", "portable"}:
                # Its saved passwords are part of its data.
                try:
                    from . import capsule_identity, capsule_secrets
                    capsule_secrets.forget(capsule_identity.keyring_tag(record))
                except Exception:  # noqa: BLE001 - never a reason to keep the application
                    pass
    if kind in {"deb", "rpm", "appimage", "portable"}:
        # The log of its build for the store, whether that build was used or not (a move that failed).
        try:
            from . import store_install
            store_install.forget_log(application_id)
        except Exception:  # noqa: BLE001 - never a reason to keep the application
            pass
    remove_record(application_id)
    # Its permissions, native-messaging hosts and Flatpak override state go with it.
    try:
        from . import package_access
        package_access.forget(package_access.key_for_record(str(record.get("application_id") or application_id), record))
    except Exception:  # noqa: BLE001 - never a reason to keep the application
        pass
    # The lock its updates were taken under is the application's too.
    (records_root() / f".refresh-{safe_id(application_id)}.lock").unlink(missing_ok=True)
    if kind in {"deb", "rpm", "appimage", "portable"}:
        _forget_socket_folder()
    if kind == "snap":
        return "Removed. snapd manages the retained snapshot according to system policy."
    return "Removed. Private application data was deleted." if delete_data else "Removed. Private application data was retained."


def update(application_id: str) -> str:
    record = _record(application_id)
    kind = str(record.get("format", ""))
    if kind == "flatpak":
        _run(["flatpak", "update", "--user", "--noninteractive", "--assumeyes", str(record["flatpak_id"])])
        from .flatpak_guard import refresh as guard_flatpaks
        guard_flatpaks()
        return "Flatpak checked its signed origin and applied the newest compatible update."
    if capsule_refresh.managed(record):
        status = capsule_refresh.refresh(str(record["application_id"]), force=True)
        return {
            "updated": "The capsule's packages were updated from their signed repositories. "
                       "The previous capsule is kept in case this one fails.",
            "update waiting": "An updated capsule is ready and will be used the next time the application starts.",
            "update failed": "The updated capsule did not start, so the application stays as it was.",
            "held": "Updates are held for this application.",
        }.get(status, "The capsule's packages are already up to date.")
    if kind in {"appimage", "portable", "deb", "rpm", "snap"}:
        raise InstallerError("This local package has no trusted update origin. Open a newer package to review and replace it.")
    raise InstallerError(f"Updates are not implemented for {kind or 'this record'}.")


def update_states(application_id: str | None = None) -> dict[str, dict[str, object]]:
    """Per application: updated, held, rolled back, and what it would take to go back.

    What the list of applications in Settings and Valet reads; see
    capsule_refresh.summary for the fields.
    """
    wanted = safe_id(application_id) if application_id else None
    return {str(record.get("application_id")): capsule_refresh.summary(record) for record in iter_records()
            if capsule_refresh.managed(record) and wanted in (None, record.get("application_id"))}


def _energy(values) -> int:
    """Publish what Luma does to applications it did not write.

    Luma starts some Chromium and Electron applications with switches their
    publisher did not choose, because the override is plainly better for the
    person. That licence is only defensible if the person can see it, so this
    is where it is said in words rather than in flags.
    """
    from . import capsule_runtime as runtime_policy

    if values.undo or values.redo:
        if not values.application_id:
            print("error: name the application to change.", file=sys.stderr)
            return 1
        group = values.undo or values.redo
        if group != "all" and group not in runtime_policy.FLAG_GROUPS:
            known = ", ".join(sorted(runtime_policy.FLAG_GROUPS))
            print(f"error: unknown setting {group!r}; try {known} or all.", file=sys.stderr)
            return 1
        if values.undo:
            runtime_policy.record_flag_backoff(values.application_id, group)
            print(f"Luma will no longer change {group} for {values.application_id}. "
                  f"It takes effect the next time the application starts.")
        else:
            _forget_backoff(values.application_id, group)
            print(f"Luma will change {group} for {values.application_id} again.")
        return 0

    records = iter_records()
    if values.application_id:
        records = [r for r in records if r.get("application_id") == values.application_id]
        if not records:
            print(f"error: no application {values.application_id!r} is installed.", file=sys.stderr)
            return 1

    shown = 0
    for record in records:
        if not record.get("chromium"):
            continue
        shown += 1
        identity = str(record.get("application_id") or "")
        print(f"{record.get('name') or identity}  ({identity})")
        for row in runtime_policy.flag_overrides(identity):
            mark = "on " if row["active"] else "off"
            print(f"   [{mark}] {row['title']}")
            print(f"         {row['explanation']}")
            if not row["active"] and row["withdrawn_because"]:
                print(f"         {row['withdrawn_because']}")
        print()
    if not shown:
        print("Luma is not changing how any installed application starts.")
        return 0
    print("Change any of these with:  luma-appctl energy <application> --undo <setting>")
    print("Skip them once without recording anything:  LUMA_ENERGY_FLAGS=off <command>")
    return 0


def _forget_backoff(application_id: str, group: str) -> None:
    """Remove the person's own entry, so the setting comes back."""
    from . import capsule_runtime as runtime_policy
    path = runtime_policy._person_flag_exceptions()
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return
    kept = []
    for line in lines:
        fields = line.split("#", 1)[0].split()
        if fields and fields[0] == application_id:
            if group == "all" or group in fields[1:] or len(fields) == 1:
                continue
        kept.append(line)
    try:
        path.write_text("\n".join(kept) + ("\n" if kept else ""))
    except OSError:
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-appctl", description="Manage applications installed through Luma")
    subparsers = parser.add_subparsers(dest="action", required=True)
    listing = subparsers.add_parser("list")
    listing.add_argument("--json", action="store_true")
    installing = subparsers.add_parser("install", help="install a package file without waiting on the sheet; "
                                       "its suggested permissions apply and a review is offered afterwards")
    installing.add_argument("package")
    installing.add_argument("--as", dest="as_kind", metavar="KIND",
                            help="for a package without a launcher: install it as this kind "
                                 "(console-application, system-module, system-tool), the answer Luma would ask for")
    updating = subparsers.add_parser("update")
    updating.add_argument("application_id")
    removing = subparsers.add_parser("remove")
    removing.add_argument("application_id")
    removing.add_argument("--delete-data", action="store_true")
    energy = subparsers.add_parser(
        "energy", help="what Luma changes about how applications start, and how to stop it")
    energy.add_argument("application_id", nargs="?")
    energy.add_argument("--undo", metavar="GROUP", nargs="?", const="all",
                        help="stop doing this to the application: video-decode, wayland, or all")
    energy.add_argument("--redo", metavar="GROUP", nargs="?", const="all",
                        help="start doing it again")
    for name, text in (("hold", "do not update this application's capsule until it is released"),
                       ("release", "let this application's capsule be updated again"),
                       ("rollback", "go back to the capsule this application had before its last update")):
        subparsers.add_parser(name, help=text).add_argument("application_id")
    access = subparsers.add_parser("access", help="which folders and drives an application may use")
    access.add_argument("application_id")
    giving = subparsers.add_parser("give", help="let an application use a folder or a drive")
    giving.add_argument("application_id")
    giving.add_argument("folder")
    giving.add_argument("--read-only", action="store_true", help="it can open what is there and change nothing")
    taking = subparsers.add_parser("take", help="stop an application using a folder or a drive you gave it")
    taking.add_argument("application_id")
    taking.add_argument("folder")
    status = subparsers.add_parser("updates", help="what has been updated, held or rolled back")
    status.add_argument("application_id", nargs="?")
    values = parser.parse_args(argv)
    try:
        if values.action in {"hold", "release"}:
            capsule_refresh.hold(str(_record(values.application_id)["application_id"]), values.action == "hold")
            print("Updates are held." if values.action == "hold" else "Updates are released.")
            return 0
        if values.action in {"access", "give", "take"}:
            return _access(values)
        if values.action == "rollback":
            capsule_refresh.rollback(str(_record(values.application_id)["application_id"]), "Rolled back on request.")
            print("Rolled back to the previous version.")
            return 0
        if values.action == "updates":
            print(json.dumps(update_states(values.application_id), indent=2, sort_keys=True))
            return 0
        if values.action == "list":
            reconcile()
            records = iter_records()
            if values.json:
                print(json.dumps(records, indent=2, sort_keys=True))
            else:
                for record in records:
                    line = f"{record.get('application_id')}\t{record.get('format')}\t{record.get('name')}"
                    if record.get("exported_command"):
                        line += f"\tcommand: {record['exported_command']}"
                    elif record.get("command_not_exported"):
                        line += f"\tno command: {record['command_not_exported']}"
                    print(line)
            return 0
        if values.action == "update":
            print(update(values.application_id))
            return 0
        if values.action == "install":
            from . import backends
            from .inspectors import inspect_package
            report = inspect_package(Path(values.package))
            if report.placement:
                report = _answer_placement(report, values.as_kind)
                if report is None:
                    return 1
            elif values.as_kind:
                print("error: --as is only for a .deb or .rpm without a launcher; this one installs as an app",
                      file=sys.stderr)
                return 1
            print(backends.install(report, from_command_line=True))
            return 0
        if values.action == "remove":
            print(remove(values.application_id, values.delete_data))
            return 0
        if values.action == "energy":
            return _energy(values)
    except (InstallerError, KeyError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 2


def _access(values) -> int:
    """luma-appctl access, give, take: the folders and drives of one application, any format."""
    from . import flatpak_guard, flatpak_permissions
    from .package_access import key_for_record
    app = values.application_id
    if app not in flatpak_guard.installed():
        record = _record(app)
        if record.get("format") != "flatpak":
            return _sandbox_access(values, key_for_record(str(record["application_id"]), record))
        app = str(record.get("flatpak_id"))
    if values.action == "give":
        folder = flatpak_permissions.give(app, values.folder, read_only=values.read_only)
        flatpak_guard.refresh()
        print(f"{app} can use {folder} the next time it starts.")
        return 0
    if values.action == "take":
        gone = flatpak_permissions.take(app, values.folder)
        flatpak_guard.refresh()
        print(f"{app} can’t use {values.folder} the next time it starts." if gone else
              f"{app} still reaches {values.folder}: its own package gives it your whole home folder. "
              "Take one folder at a time.")
        return 0 if gone else 1
    entries, _shared = flatpak_guard.installations_of(app)
    shown = []
    for ref, installation in entries:
        shown += flatpak_guard.merged_filesystems(ref, installation)
    held = flatpak_guard.given_places(app)
    for item in dict.fromkeys(shown):
        if item not in held or not item.startswith("~/."):  # (the guard's anchors are not a choice)
            print(item)
    return 0


def _sandbox_access(values, app: str) -> int:
    """An application Luma runs itself: Luma's permission service decides and applies it at once."""
    from . import app_permissions, flatpak_places
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def call(method, arguments):
        try:
            return bus.call_sync(app_permissions.BUS_NAME, app_permissions.OBJECT_PATH, app_permissions.BUS_NAME, method,
                                 arguments, None, Gio.DBusCallFlags.NONE, 30000, None).unpack()
        except GLib.Error as error:
            raise InstallerError(Gio.DBusError.get_remote_error(error) and error.message.split(": ", 1)[-1]
                                 or error.message) from error
    if values.action == "access":
        detail = call("GetApp", GLib.Variant("(s)", (app,)))[0]
        print({"all": "every folder and drive", "chooser": "only what you open with it"}.get(
            detail.get("level"), "\n".join(detail.get("folders") or [])))
        return 0
    if values.action == "give" and values.read_only:
        raise InstallerError("--read-only is for Flatpaks.")
    folder = os.path.realpath(os.path.expanduser(values.folder))
    inside = os.path.relpath(folder, flatpak_places.home())
    name = inside if flatpak_places.within(folder, flatpak_places.home()) else folder
    call("SetFolder", GLib.Variant("(ssb)", (app, name, values.action == "give")))
    print(f"{app} can{'' if values.action == 'give' else '’t'} use {folder}.")
    return 0


def _answer_placement(report, as_kind, *, interactive=None, read=input):
    """A placed package's answer (placement.py): --as, the person at the terminal, or the
    reviewed default. Without one nothing is installed: one line, and the failure code."""
    from . import placement
    placed = placement.Placement.from_json(report.placement)
    if placed.unavailable:
        print(f"Luma: {report.title} can't be installed yet. {placed.unavailable}", file=sys.stderr)
        return None
    if interactive is None:
        interactive = sys.stdin.isatty() and sys.stdout.isatty()
    kind = as_kind or ("" if placed.ask else placed.default)
    if not kind and interactive:
        for number, option in enumerate(placed.options, 1):
            print(f"  {number}. {option.label}" + (" (suggested)" if option.kind == placed.default else ""))
        if placed.notice:
            print(f"Luma: {placed.notice}", file=sys.stderr)
        answer = read(f"How should {report.title} be installed? [1-{len(placed.options)}, Enter cancels] ").strip()
        if answer.isdigit() and 1 <= int(answer) <= len(placed.options):
            kind = placed.options[int(answer) - 1].kind
        else:
            print("Luma: nothing was installed.", file=sys.stderr)
            return None
    if not kind:
        offered = ", ".join(option.kind for option in placed.options)
        print(f"Luma: {report.title} needs your answer before it is installed ({offered}). Open it in Files, "
              f"or run luma-appctl install --as {placed.default or placed.options[0].kind} {report.path}",
              file=sys.stderr)
        return None
    try:
        placed = placement.choose(placed, kind)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return None
    if placed.notice and not interactive:
        print(f"Luma: {placed.notice}", file=sys.stderr)
    return placement.report_for(report, placed)


if __name__ == "__main__":
    raise SystemExit(main())
