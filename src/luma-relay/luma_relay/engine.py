from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import platform
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, TextIO

from .config import RelayConfig, shared_cache_root
from .errors import RelayError
from . import base, fex, icons, identify, inside, known
from .look import set_up
from .package import INSTALLER_WORDS, WindowsPackage, host_supports, inspect_windows_package
from .registry import (
    applications_directory,
    capsule_root,
    forget,
    label,
    list_manifests,
    lock as lock_program,
    read_manifest,
    state_root,
    windows_apps_root,
    write_manifest,
)
from .sandbox import sandbox_command
from .prefix import link_drives
from .shortcuts import people, place as windows_place, start_menu_programs
from .wine_integration import (
    WINE_RUNTIME_ROOTS,
    native_notification_files_available,
    sync_relay_bridge,
)


COMPONENTS = {
    "dotnet48": "Microsoft .NET Framework 4.8",
    "vcrun2022": "Microsoft Visual C++ 2015–2022 runtime",
    "corefonts": "Microsoft Core Fonts",
    "d3dcompiler_47": "Microsoft Direct3D compiler 47",
    "msxml6": "Microsoft XML Core Services 6",
}
IGNORED_PROGRAMS = {
    "unins000.exe", "uninstall.exe", "uninstaller.exe", "update.exe",
    "updater.exe", "setup.exe", "installer.exe", "crashhandler.exe",
}
#: What an installer ends with when it worked; 3010 and 1641 ("restart to finish") keep their last eight bits.
INSTALLED = {0, 3010 & 0xFF, 1641 & 0xFF}
REGISTRY_SECONDS = 35
WINE_FOLDERS = {"internet explorer", "windows media player", "windows nt", "common files"}


def _display_name(filename: str) -> str:
    words = re.sub(r"[-_]+", " ", Path(filename).stem).strip()
    words = re.sub(r"(?i)\b(setup|installer|install|portable)\b", "", words)
    words = re.sub(r"\s+", " ", words).strip()
    return words or "Windows Application"


def _slug(value: str) -> str:
    value = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return (value[:48] or "windows-app").strip("-")


def _app_id(package: WindowsPackage) -> str:
    return f"{_slug(Path(package.filename).stem)}-{package.sha256[:12]}"


def same_program(package: WindowsPackage) -> str:
    """The environment of an earlier version of this program, or "".

    A new version goes where the one before is, as it would in Windows: one
    program in Applications, with its settings, and still in the Dock.
    """
    portable = package.suggested_action == "open"
    name = known.called(package.name, package.publisher or package.maker or "unnamed")
    if not name:
        return ""
    try:
        read_manifest(_app_id(package))
        return ""  # this very file
    except RelayError:
        pass
    for manifest in sorted(list_manifests(), key=lambda item: not item.get("kept", True)):
        if (manifest.get("called") == name and manifest.get("processor") == package.processor
                and bool(manifest.get("portable")) == portable):
            return str(manifest["app_id"])
    return ""


def program_place(manifest: dict[str, Any]) -> str:
    """Where the program is: in Windows (C:\\...), in its environment (/relay/...), or the person's own file."""
    executable = str(manifest["executable"])
    if executable.startswith("/shared/"):  # 20261230 gave folders numbers
        return str(manifest.get("source_path") or executable)
    return executable


def _launcher_path(app_id: str, entry: str = "") -> Path:
    return applications_directory() / f"org.projectluma.Relay.Windows.{app_id}{'.' + entry if entry else ''}.desktop"


def in_use(app_id: str) -> bool:
    """Whether a program of this environment is open."""
    lock = lock_program(app_id)
    if lock is None:
        return True
    lock.close()
    return False


def _end(app_id: str) -> TextIO:
    """Close what is open in an environment, helpers without a window too, and own it."""
    root = os.fsencode(capsule_root(app_id).absolute())
    for _attempt in range(100):
        lock = lock_program(app_id)
        if lock is not None:
            return lock
        for process in Path("/proc").glob("[0-9]*"):
            try:
                words = (process / "cmdline").read_bytes().split(b"\0")
                if words[0].endswith(b"bwrap") and root in words:
                    os.kill(int(process.name), signal.SIGKILL)
            except OSError:
                continue  # another's, or gone
        time.sleep(0.1)
    raise RelayError("Close the program first, then try again.")


def _desktop_escape(value: str) -> str:
    """One value, on one line: a line of its own would be another setting."""
    return "".join(character for character in value if inside.one_line(character)).replace("\\", "\\\\")


class WineEngine:
    def __init__(self, config: RelayConfig) -> None:
        self.config = config

    @property
    def available(self) -> bool:
        return bool(shutil.which("wine") and shutil.which("bwrap"))

    def version(self) -> str:
        wine = shutil.which("wine")
        if not wine:
            return "not installed"
        result = subprocess.run(
            (wine, "--version"), check=False, capture_output=True, text=True, timeout=10
        )
        return (result.stdout or result.stderr).strip() or "unknown"

    def doctor(self) -> dict[str, Any]:
        host = platform.machine().lower()
        dxvk_roots = WINE_RUNTIME_ROOTS
        dxvk_available = Path("/usr/share/dxvk").exists() or bool(
            shutil.which("setup_dxvk.sh")
        )
        if not dxvk_available:
            dxvk_available = any(
                root.is_dir() and next(root.rglob("dxvk-d3d11.dll"), None) is not None
                for root in dxvk_roots
            )
        return {
            "backend": "Wine",
            "wine": self.version(),
            "wine_available": bool(shutil.which("wine")),
            "translated_windows_processors": fex.translated_processors(),
            "sandbox_available": bool(shutil.which("bwrap")),
            "winetricks_available": bool(shutil.which("winetricks")),
            "dxvk_available": dxvk_available,
            "native_notifications_available": native_notification_files_available(),
            "ntsync_device": Path("/dev/ntsync").exists(),
            "host_processor": host,
            "native_windows_processors": (
                ["x86", "x86_64"] if host == "x86_64" else ["arm64"] if host in {"aarch64", "arm64"} else []
            ),
            "idle_service": False,
        }

    def _prepare_capsule(self, app_id: str) -> Path:
        root = capsule_root(app_id)
        kept = windows_apps_root().parent / "retained" / app_id
        if not root.exists() and kept.is_dir() and not kept.is_symlink():
            kept.rename(root)  # removed earlier with "Keep settings and data"
            with inside.enter(root) as folder:
                folder.remove("manifest.json")  # from before the record had a place of its own
        inside.check(root)
        for name in inside.WRITABLE:
            (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        return root

    def _run(
        self,
        root: Path,
        command: list[str],
        *,
        source: Path | None = None,
        network: bool = True,
        wait: bool,
    ) -> subprocess.CompletedProcess[str] | subprocess.Popen[str]:
        if not self.available:
            raise RelayError("Windows programs can't run on this computer yet.", "runtime-missing")
        argv, environment = sandbox_command(
            root, command, source=source, network=network
        )
        if wait:
            return subprocess.run(
                argv,
                env=environment,
                check=False,
                text=True,
                capture_output=True,
            )
        return subprocess.Popen(
            argv,
            env=environment,
            text=True,
            start_new_session=True,
            close_fds=True,
        )

    def _supported(self, package: WindowsPackage) -> None:
        host = platform.machine().lower()
        supported, explanation = host_supports(package, host, fex_available=fex.available())
        if not supported and package.processor not in fex.translated_processors():
            raise RelayError(explanation, "translator-missing" if host != "x86_64" and package.processor in fex.LIBRARIES
                             else "wrong-processor")
        if not self.available:
            raise RelayError("Windows programs can't run on this computer yet.", "runtime-missing")

    def prepare_all(self) -> None:
        """Ahead of time: what the first program needs, and after an update of Wine every environment."""
        programs = list_manifests()
        for manifest in programs:
            self._write_launchers(manifest)  # as this version writes it
        if base.ensure() is None:
            return
        for manifest in programs:
            root = capsule_root(str(manifest["app_id"]))
            if manifest.get("engine") == "wine" and base.outdated(root):
                try:
                    with lock_program(str(manifest["app_id"])) or contextlib.nullcontext() as held:
                        if held:
                            inside.check(root)
                            base.refresh(root)
                            base.update(root)
                except (OSError, RelayError, subprocess.SubprocessError) as error:
                    print(f"luma-relay: {manifest['app_id']}: {error}", file=sys.stderr)

    def takes_longer(self, package: WindowsPackage) -> str:
        """The first program of this account, or the first start after Wine was updated."""
        root = windows_apps_root() / (same_program(package) or _app_id(package))
        return base.takes_longer(root)

    def _run_installer(self, app_id: str, command: list[str], source: Path, network: bool) -> int:
        """Run an installer; its answer once it is done and what it wrote is on disk.

        Some start the program at their end, or leave a helper behind. That
        goes on by itself; it holds the environment like any open program.
        """
        lock = lock_program(app_id, wait=True)
        reader, writer = os.pipe()
        try:
            argv, environment = sandbox_command(
                capsule_root(app_id), [
                    "/bin/sh", "-c", f'"$@" {writer}>&-; echo $? >&{writer}; exec {writer}>&-; exec /usr/bin/wineserver -w',
                    "installer", *command], source=source, network=network)
            argv.remove("--die-with-parent")
            # This shell stays outside and holds the lock for as long as the sandbox is there.
            argv = ["/bin/sh", "-c", f'"$@" {lock.fileno()}>&-; exit $?', "installer", *argv]
            with (state_root(app_id) / "last-install.log").open("w") as log:
                process = subprocess.Popen(argv, env=environment, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                           start_new_session=True, pass_fds=(lock.fileno(), writer))
            os.close(writer)
            writer = -1
            while process.poll() is None and not select.select([reader], [], [], 0.2)[0]:
                pass
            answer = os.read(reader, 16) if select.select([reader], [], [], 0)[0] else b""
        finally:
            lock.close()
            os.close(reader)
            if writer >= 0:
                os.close(writer)
        try:
            process.wait(timeout=REGISTRY_SECONDS)  # Wine writes its registry when it ends, or in that time
        except subprocess.TimeoutExpired:
            pass
        try:
            return int(answer)
        except ValueError:
            return process.returncode or 1

    def prepare(self, app_id: str, *, held: bool = False) -> None:
        """Make the environment of one program, or bring it up to date with this Wine.

        ``held``: the caller has the environment's lock. While a program runs
        in it, this is the next start's work.
        """
        lock = None if held else lock_program(app_id)
        if lock is None and not held:
            return
        try:
            self._fill(capsule_root(app_id))
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise RelayError("There is not enough free space for this program.", "no-space") from error
            raise RelayError("This program's own space could not be prepared.", "prepare-failed") from error
        finally:
            if lock is not None:
                lock.close()

    def _fill(self, root: Path) -> None:
        inside.check(root)
        made = inside.is_file(root, f"prefix/{base.INITIALIZED}")
        if made:
            base.refresh(root)
            base.update(root)
        elif not base.create(root):
            result = self._run(
                root, ["/usr/bin/wineboot", "--init"], network=False, wait=True
            )
            assert isinstance(result, subprocess.CompletedProcess)
            if result.returncode != 0:
                raise RelayError("This program's own space could not be prepared.", "prepare-failed")
            inside.write(root, f"prefix/{base.INITIALIZED}", b"schema=1\n")
        sync_relay_bridge(root)

    def _stage(self, package: WindowsPackage, root: Path, folder: str = "payload") -> Path:
        """The checked copy of a file. An installer's goes to a folder of ours: what is open in the
        environment could put something else in its place before the installer gets it."""
        temporary = f".{hashlib.sha256(package.filename.encode()).hexdigest()[:16]}.partial"
        digest = hashlib.sha256()
        try:
            with inside.plain(Path(package.path)) as source, inside.enter(root, folder, make=True) as payload:
                try:
                    with payload.create(temporary) as output:
                        while block := source.read(1024 * 1024):
                            digest.update(block)
                            output.write(block)
                        output.flush()
                        os.fsync(output.fileno())
                    if digest.hexdigest() != package.sha256:
                        raise RelayError("This file changed while it was being opened.", "file-changed")
                    payload.rename(temporary, package.filename)
                finally:
                    payload.remove(temporary)
        except OSError as error:
            raise RelayError("This file changed while it was being opened.", "file-changed") from error
        return root / folder / package.filename

    def _find_program(self, root: Path, package: WindowsPackage) -> dict[str, str]:
        """What the installer put in: from the Start menu it filled, else from its program folder."""
        if package.suggested_action == "open":
            return {"name": package.name or _display_name(package.filename),
                    "executable": f"/relay/payload/{package.filename}"}
        wanted = set(_slug(f"{Path(package.filename).stem} {package.name}").split("-")) - set(INSTALLER_WORDS)
        menu = start_menu_programs(root / "prefix")
        if menu:
            def rank(item: dict[str, Any]) -> tuple[int, int, int]:
                words = set(_slug(item["name"]).split("-")) | set(
                    _slug(item["executable"].rsplit("\\", 1)[-1].rsplit(".", 1)[0]).split("-"))
                return len(words & wanted), -len(words - wanted), -menu.index(item)
            best = max(menu, key=rank)
            return {**best, "others": [item for item in menu if item is not best]}
        candidates: list[tuple[int, int, str, str]] = []
        prefix = root / "prefix"
        for folder in ("Program Files", "Program Files (x86)",
                       *(f"users/{name}/AppData/Local/Programs" for name in people(prefix))):
            for place in inside.files(prefix, f"drive_c/{folder}", ".exe"):
                relative = place.relative_to(f"drive_c/{folder}")
                lower = place.name.lower()
                # Wine's own programs, in every environment.
                if relative.parts[0].lower() in WINE_FOLDERS:
                    continue
                if lower in IGNORED_PROGRAMS or any(
                    word in lower for word in ("unins", "uninstall", "updater", "crash")
                ):
                    continue
                try:
                    found = identify.look(inside.File(prefix, place))
                except OSError:
                    continue
                words = set(_slug(place.stem).split("-"))
                score = 20 * len(words & wanted) - len(relative.parts)
                if lower.endswith("launcher.exe"):
                    score += 3
                if found.console:
                    score -= 100  # for the command line; the one with a window is meant
                candidates.append((score, -len(str(place)), "C:\\" + "\\".join(place.parts[1:]),
                                   found.name or _display_name(place.name)))
        if not candidates:
            raise RelayError("The installer finished, but it left no program to open.", "installer-nothing")
        _score, _length, executable, name = max(candidates, key=lambda item: item[:2])
        return {"name": name, "executable": executable}

    @staticmethod
    def _entries(app_id: str, root: Path, others: list[dict[str, Any]]) -> list[dict[str, str]]:
        """What else the installer put into the Start menu: the other programs of an office suite."""
        entries: list[dict[str, str]] = []
        for item in others[:20]:
            place = windows_place(root / "prefix", item["executable"])
            if place is None:
                continue
            program = inside.File(root / "prefix", place)
            try:
                if identify.look(program).console:
                    continue  # for the command line, where there is none
            except OSError:
                continue
            number = str(len(entries) + 1)
            entries.append({
                "id": number, "name": label(item["name"]), "executable": item["executable"],
                "arguments": item.get("arguments", ""), "icon": icons.save(
                    f"{app_id}.{number}", *icons.places(root / "prefix", item.get("icon", ""), program))})
        return entries[:12]

    def _write_launchers(self, manifest: dict[str, Any], former: Iterable[dict[str, Any]] = ()) -> None:
        self._write_launcher(manifest)
        entries = manifest.get("entries", [])
        for entry in entries:
            self._write_launcher({**manifest, **{key: entry[key] for key in ("name", "executable", "icon")}}, entry["id"])
        for entry in former:
            if entry["id"] not in {item["id"] for item in entries}:
                _launcher_path(manifest["app_id"], entry["id"]).unlink(missing_ok=True)
                icons.remove(f"{manifest['app_id']}.{entry['id']}")

    def _write_launcher(self, manifest: dict[str, Any], entry: str = "") -> Path:
        app_id = manifest["app_id"]
        path = _launcher_path(app_id, entry)
        content = "\n".join(
            (
                "[Desktop Entry]",
                "Type=Application",
                "Version=1.5",
                f"Name={_desktop_escape(manifest['name'])}",
                "Comment=Windows program",
                f"Exec=/usr/bin/luma-relay launch {app_id}" + (f" --entry {entry}" if entry else ""),
                f"Icon={_desktop_escape(manifest.get('icon', 'application-x-executable'))}",
                "Terminal=false",
                "StartupNotify=true",
                f"StartupWMClass={_desktop_escape(icons.window_class(manifest['executable']))}",
                *(() if manifest.get("kept", True) else ("NoDisplay=true",)),
                "Categories=Utility;",
                f"X-Luma-Relay-AppID={app_id}",
                "X-Luma-Compatibility=Windows",
                "",
            )
        )
        if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == content:
            return path
        temporary = path.with_name(f".{path.name}.partial")
        temporary.write_text(content, encoding="utf-8")
        temporary.chmod(0o644)
        os.replace(temporary, path)
        return path

    def install(
        self, package: WindowsPackage, *, launch_portable: bool = True, choose: bool = False,
    ) -> dict[str, Any]:
        """Install a program without questions where that works, else through its installer's own window.

        ``choose``: the person wants that window.
        """
        self._supported(package)
        app_id = same_program(package) or _app_id(package)
        try:
            former = read_manifest(app_id)
        except RelayError:
            former = {}
        root = self._prepare_capsule(app_id)
        if former and in_use(app_id):
            raise RelayError(f"{former['name']} is open. Close it, then open this file again.", "still-open")
        ours = state_root(app_id, make=True)
        installs = package.suggested_action != "open"
        try:
            staged = self._stage(package, ours, "setup") if installs else self._stage(package, root)
            return self._install(app_id, root, package, staged, launch_portable, choose, former)
        finally:
            if installs:  # it is not needed again
                with inside.enter(ours, "setup", make=True) as setup:
                    setup.remove(package.filename)

    def _install(self, app_id: str, root: Path, package: WindowsPackage, staged: Path,
                 launch_portable: bool, choose: bool, former: dict[str, Any]) -> dict[str, Any]:
        network = bool(former.get("network", self.config.network_default))
        self.prepare(app_id)
        grants = base.person_grants()
        if package.suggested_action == "open":
            program = self._find_program(root, package)
        else:
            set_up(root / "prefix", ())  # its shortcuts are for us to read, not for the person's desktop
            command = (["/usr/bin/wine", "msiexec", "/i", f"Z:\\source\\{package.filename}"]
                       if package.package_format == "msi"
                       else ["/usr/bin/wine", "start", "/wait", "/unix", f"/source/{package.filename}"])
            base.open_for_installer(root)
            quiet = () if choose else known.plan(package).quiet
            try:
                program = None
                if quiet:
                    try:
                        if self._run_installer(app_id, [*command, *quiet], staged, network) in INSTALLED:
                            program = self._find_program(root, package)
                    except RelayError:
                        pass  # its own window says more than we could
                if program is None:
                    if self._run_installer(app_id, command, staged, network) not in INSTALLED:
                        raise RelayError("The installer stopped before it was finished.", "installer-stopped")
                    program = self._find_program(root, package)
            finally:
                base.close_after_installer(root)
        executable = program["executable"]
        self._sync_grant_drives(app_id, grants)
        manifest = {
            "app_id": app_id,
            "name": program["name"],
            "platform": "windows",
            "engine": "wine",
            "engine_version": self.version(),
            "processor": package.processor,
            "source_name": package.filename,
            "source_sha256": package.sha256,
            "source_authenticode_present": package.authenticode_present,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "executable": executable,
            "arguments": program.get("arguments", ""),
            "called": known.called(package.name, package.publisher or package.maker or "unnamed"),
            "entries": self._entries(app_id, root, program.get("others", [])),
            "dotnet": package.dotnet_metadata_present,
            "network": network,
            "notifications": bool(former.get("notifications", self.config.notifications_default)),
            "grants": grants,
            "components": former.get("components", []),
            "icon": icons.save(app_id, *icons.places(
                root / "prefix", program.get("icon", ""), icons.behind(root, executable, staged if package.suggested_action != "open" else inside.File(root, f"payload/{staged.name}")))),
        }
        write_manifest(app_id, manifest)
        self._write_launchers(manifest, former.get("entries", ()))
        if package.suggested_action == "open" and launch_portable:
            self.launch(app_id)
        return manifest

    def open_program(
        self, package: WindowsPackage, start: Callable[[str], subprocess.Popen[str]] | None = None,
    ) -> tuple[dict[str, Any], subprocess.Popen[str]]:
        """Open a program that needs no installation where it lies, beside its own files.

        It is not in Applications until ``keep`` puts it there. The same file
        again finds its settings again.
        """
        self._supported(package)
        app_id = same_program(package) or _app_id(package)
        path = Path(package.path)
        try:
            manifest = read_manifest(app_id)
        except RelayError:
            manifest = {}
        same_file = manifest.get("source_sha256") in (None, package.sha256)
        if manifest.get("kept") and same_file and str(manifest.get("executable", "")).startswith("/relay/"):
            return manifest, (start or self.launch)(app_id)
        root = self._prepare_capsule(app_id)
        self.prepare(app_id)
        shares = base.may_share_program_folder(path.parent)
        sees = str(manifest.get("executable", "")).startswith("/relay/") or not shares or any(
            grant.get("path") == str(path.parent.resolve()) for grant in manifest.get("grants", []))
        if (not same_file or manifest.get("source_path") != str(path)
                or manifest["executable"] != program_place(manifest) or not sees):
            if shares:
                grants, executable = base.person_grants(path.parent), str(path.parent.resolve() / path.name)
                if manifest.get("kept") and base.stands_alone(path):  # a new version of what is in Applications
                    self._stage(package, root)
                    grants, executable = base.person_grants(), f"/relay/payload/{package.filename}"
            else:
                # It lies loose in the home folder, on a stick or among hidden
                # things: it gets a folder of its own with only itself in it.
                self._stage(package, root)
                grants, executable = base.person_grants(), f"/relay/payload/{package.filename}"
            manifest = {
                "app_id": app_id, "name": package.name or _display_name(package.filename),
                "platform": "windows", "engine": "wine", "processor": package.processor,
                "called": known.called(package.name, package.publisher or package.maker or "unnamed"),
                "source_name": package.filename, "source_path": str(path), "source_sha256": package.sha256,
                "source_authenticode_present": package.authenticode_present,
                "installed_at": datetime.now(timezone.utc).isoformat(),
                "executable": executable, "network": self.config.network_default,
                "notifications": self.config.notifications_default, "grants": grants,
                "components": [], "dotnet": package.dotnet_metadata_present,
                "icon": icons.save(app_id, path), "portable": True,
                # The same program from another folder stays where the person put it.
                "kept": bool(manifest.get("kept")), "offered": bool(manifest.get("offered")),
                "console": package.console,
            }
            self._sync_grant_drives(app_id, grants)
            write_manifest(app_id, manifest)
            self._write_launcher(manifest)
        return manifest, (start or self.launch)(app_id)

    def note_offered(self, app_id: str) -> None:
        """The offer to keep it was made; it is made once for each file."""
        manifest = read_manifest(app_id)
        manifest["offered"] = True
        write_manifest(app_id, manifest)

    def keep(self, app_id: str) -> dict[str, Any]:
        """Put an opened program into Applications, with a copy that outlives the download."""
        manifest = read_manifest(app_id)
        source = Path(str(manifest.get("source_path", "")))
        if not str(manifest.get("executable", "")).startswith("/relay/") and not manifest.get("kept"):
            if not source.is_file():
                raise RelayError(f"{source.name} is no longer where it was.")
            # A program that lies among its own files keeps using them there.
            if base.stands_alone(source):
                try:
                    with inside.plain(source) as content, inside.enter(capsule_root(app_id), "payload") as payload:
                        payload.write(source.name, content)
                except OSError as error:
                    raise RelayError(f"{source.name} is no longer where it was.") from error
                manifest["executable"] = f"/relay/payload/{source.name}"
                manifest["grants"] = base.person_grants()
                self._sync_grant_drives(app_id, manifest["grants"])
        manifest["kept"] = True
        write_manifest(app_id, manifest)
        self._write_launcher(manifest)
        return manifest

    def launch(self, app_id: str, entry: str = "") -> subprocess.Popen[str]:
        read_manifest(app_id)
        session = shutil.which("luma-relay-session")
        command = (
            [session, app_id]
            if session
            else [sys.executable, "-m", "luma_relay.session", app_id]
        )
        if entry:
            command += ["--entry", entry]
        return subprocess.Popen(
            command,
            text=True,
            start_new_session=True,
            close_fds=True,
        )

    def set_network(self, app_id: str, enabled: bool) -> dict[str, Any]:
        manifest = read_manifest(app_id)
        manifest["network"] = enabled
        write_manifest(app_id, manifest)
        return manifest

    def set_notifications(self, app_id: str, enabled: bool) -> dict[str, Any]:
        manifest = read_manifest(app_id)
        manifest["notifications"] = enabled
        write_manifest(app_id, manifest)
        return manifest

    def grant(self, app_id: str, path: Path, mode: str) -> dict[str, Any]:
        if mode not in {"read-only", "read-write"}:
            raise RelayError("Folder access must be read-only or read-write.")
        path = path.expanduser().absolute()
        if not path.is_dir() or path.is_symlink():
            raise RelayError("Relay can grant access only to an existing local folder.")
        path = path.resolve(strict=True)
        if not base.may_share(path):
            raise RelayError("Your whole home folder and hidden folders can't be shared with a Windows program.")
        manifest = read_manifest(app_id)
        grants = [item for item in manifest.get("grants", []) if item.get("path") != str(path)]
        grants.append({"path": str(path), "mode": mode})
        if len(grants) > 22:
            raise RelayError("This application has reached Relay's shared-folder limit.")
        self._sync_grant_drives(app_id, grants)
        manifest["grants"] = grants
        write_manifest(app_id, manifest)
        return manifest

    def revoke(self, app_id: str, path: Path) -> dict[str, Any]:
        requested = str(path.expanduser().absolute().resolve(strict=False))
        manifest = read_manifest(app_id)
        grants = [
            item for item in manifest.get("grants", [])
            if item.get("path") != requested
        ]
        self._sync_grant_drives(app_id, grants)
        manifest["grants"] = grants
        write_manifest(app_id, manifest)
        return manifest

    @staticmethod
    def _sync_grant_drives(app_id: str, grants: list[dict[str, Any]]) -> None:
        try:
            link_drives(capsule_root(app_id) / "prefix", grants)
        except OSError as error:
            raise RelayError("This program's own space can't be used. Close the program and try again.") from error

    def install_component(self, app_id: str, component: str) -> None:
        if component not in COMPONENTS:
            raise RelayError("That Windows component is not in Relay's reviewed allow-list.")
        winetricks = shutil.which("winetricks")
        if not winetricks:
            raise RelayError("Relay's optional Windows component service is not installed.")
        manifest = read_manifest(app_id)
        lock = lock_program(app_id)
        if lock is None:
            raise RelayError("Close the program first, then try again.")
        with lock:
            command, environment = sandbox_command(
                capsule_root(app_id), ["/usr/bin/winetricks", "-q", component], network=True)
            # Checked by winetricks each time it is used, so the programs can have it together.
            at = command.index("--chdir")
            command[at:at] = ["--bind", str(shared_cache_root()), "/components"]
            environment["WINETRICKS_CACHE"] = "/components"
            result = subprocess.run(command, env=environment, check=False)
        if result.returncode != 0:
            raise RelayError(f"{COMPONENTS[component]} could not be installed.")
        components = list(manifest.get("components", []))
        if component not in components:
            components.append(component)
        manifest["components"] = components
        write_manifest(app_id, manifest)

    def remove(self, app_id: str, *, keep_data: bool = False) -> str:
        manifest = read_manifest(app_id)
        root = capsule_root(app_id)
        expected_parent = windows_apps_root().resolve()
        if root.is_symlink() or root.parent.resolve() != expected_parent:
            raise RelayError("Relay refused to remove an application outside its registry.")
        retained = expected_parent.parent / "retained"
        target = retained / app_id
        if keep_data:
            if retained.is_symlink() or target.exists() or target.is_symlink():
                raise RelayError("A retained environment already exists or its storage is unsafe; nothing was overwritten.")
            retained.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            result = self._run(
                root,
                ["/usr/bin/wineserver", "-k"],
                network=False,
                wait=True,
            )
            assert isinstance(result, subprocess.CompletedProcess)
        except (RelayError, OSError):
            # Removal must remain possible when Wine itself is damaged or absent.
            pass
        lock = _end(app_id)
        try:
            return self._remove(app_id, root, target if keep_data else None, manifest)
        finally:
            lock.close()

    def _remove(self, app_id: str, root: Path, target: Path | None, manifest: dict[str, Any]) -> str:
        launchers = [("", app_id), *((entry["id"], f"{app_id}.{entry['id']}") for entry in manifest.get("entries", []))]
        # The owning runtime stops Wine before preserving the environment.
        # Rename on the same filesystem avoids a live, partial copy and retains
        # unknown Windows settings alongside the application's private files.
        if target is not None:
            root.rename(target)
        else:
            shutil.rmtree(root)
        for entry, icon in launchers:
            _launcher_path(app_id, entry).unlink(missing_ok=True)
            icons.remove(icon)
        forget(app_id)
        return str(manifest.get("name", "Windows Application"))
