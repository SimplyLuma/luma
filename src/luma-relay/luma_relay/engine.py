from __future__ import annotations

import errno
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import RelayConfig, shared_cache_root
from .errors import RelayError
from . import fex, known, needs, prefix as environments
from .package import INSTALLER_WORDS, WindowsPackage, host_supports, inspect_windows_package
from .registry import (
    applications_directory,
    capsule_root,
    read_manifest,
    windows_apps_root,
    write_manifest,
)
from .display import display_scale
from .sandbox import sandbox_command
from .shortcuts import start_menu_programs
from .wine_integration import (
    WINE_RUNTIME_ROOTS,
    native_notification_files_available,
    sync_relay_bridge,
    wine_runtime_root,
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


def _desktop_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", " ").replace(";", "\\;")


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
        for name in ("prefix", "payload", "cache", "run", "logs"):
            (root / name).mkdir(mode=0o700, parents=True, exist_ok=True)
        return root

    def _run(
        self,
        root: Path,
        command: list[str],
        *,
        source: Path | None = None,
        network: bool = True,
        grants: list[dict[str, Any]] | None = None,
        wait: bool,
    ) -> subprocess.CompletedProcess[str] | subprocess.Popen[str]:
        if not self.available:
            raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
        argv, environment = sandbox_command(
            root, command, source=source, network=network, grants=grants,
            folders=environments.person_folders().values(),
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

    def _wineboot(self, root: Path, *arguments: str) -> None:
        # appwiz.cpl would ask about .NET and web parts before any program needs them.
        result = self._run(
            root,
            ["/usr/bin/env", "WINEDLLOVERRIDES=winemenubuilder.exe=d;appwiz.cpl=d",
             "/usr/bin/wineboot", *arguments],
            network=False, wait=True,
        )
        assert isinstance(result, subprocess.CompletedProcess)
        if result.returncode == 0:
            self._run(root, ["/usr/bin/wineserver", "-w"], network=False, wait=True)
            return
        (root / "logs/last-prepare.log").write_text(
            (result.stdout or "") + (result.stderr or ""), encoding="utf-8")
        raise RelayError(
            "The program's private Windows environment could not be made.", "prepare-failed")

    def prepare(self, root: Path) -> None:
        """Make the environment of one program, or bring it up to date with this Wine."""
        home = root / "prefix"
        version = environments.runtime_version(wine_runtime_root())
        try:
            environments.create(home, version, lambda _path: self._wineboot(root, "--init"))
            if environments.outdated(home, version):
                self._wineboot(root, "--update")
                environments.finish(home, version)
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise RelayError("There is not enough free space for this program.", "no-space") from error
            raise RelayError(
                "The program's private Windows environment could not be made.", "prepare-failed") from error
        sync_relay_bridge(root)

    def _stage(self, package: WindowsPackage, root: Path) -> Path:
        source = Path(package.path)
        destination = root / "payload" / package.filename
        digest = hashlib.sha256()
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
        try:
            input_fd = os.open(source, flags)
        except OSError as error:
            raise RelayError("This file changed while it was being opened.", "file-changed") from error
        try:
            temporary_fd, temporary_name = tempfile.mkstemp(
                prefix=f".{destination.name}.", suffix=".partial", dir=destination.parent
            )
            temporary = Path(temporary_name)
            os.fchmod(temporary_fd, 0o600)
            with os.fdopen(temporary_fd, "wb") as output:
                while True:
                    block = os.read(input_fd, 1024 * 1024)
                    if not block:
                        break
                    digest.update(block)
                    output.write(block)
                output.flush()
                os.fsync(output.fileno())
        except Exception:
            if "temporary" in locals():
                temporary.unlink(missing_ok=True)
            raise
        finally:
            os.close(input_fd)
        if digest.hexdigest() != package.sha256:
            temporary.unlink(missing_ok=True)
            raise RelayError("This file changed while it was being opened.", "file-changed")
        os.replace(temporary, destination)
        return destination

    @staticmethod
    def _windows_path(root: Path, executable: Path) -> str:
        relative = executable.relative_to(root / "prefix" / "drive_c")
        return "C:\\" + "\\".join(relative.parts)

    def _find_program(self, root: Path, package: WindowsPackage) -> dict[str, Any]:
        """What the installer put in: from the Start menu it filled, else from its program folder."""
        wanted = set(_slug(Path(package.filename).stem).split("-")) - set(INSTALLER_WORDS)
        menu = start_menu_programs(root / "prefix")
        if menu:
            def rank(item: dict[str, Any]) -> tuple[int, int]:
                words = set(_slug(item["name"]).split("-")) | set(
                    _slug(item["executable"].rsplit("\\", 1)[-1].rsplit(".", 1)[0]).split("-"))
                return len(words & wanted), -menu.index(item)
            return max(menu, key=rank)
        candidates: list[tuple[int, Path]] = []
        drive = root / "prefix" / "drive_c"
        roots = [drive / name for name in ("Program Files", "Program Files (x86)")]
        roots += sorted(drive.glob("users/*/AppData/Local/Programs"))
        for base in roots:
            if not base.is_dir():
                continue
            for executable in base.rglob("*.exe"):
                relative = executable.relative_to(base)
                lower = executable.name.lower()
                # Wine's own programs, in every environment.
                if relative.parts[0].lower() in {"internet explorer", "windows media player", "windows nt", "common files"}:
                    continue
                if lower in IGNORED_PROGRAMS or any(
                    word in lower for word in ("unins", "uninstall", "updater", "crash")
                ):
                    continue
                words = set(_slug(executable.stem).split("-"))
                score = 20 * len(words & wanted) - len(relative.parts)
                if lower.endswith("launcher.exe"):
                    score += 3
                candidates.append((score, executable))
        if not candidates:
            raise RelayError(
                "The installer finished, but it left no program to open.", "installer-nothing")
        executable = max(candidates, key=lambda item: (item[0], -len(str(item[1]))))[1]
        return {"name": _display_name(executable.name), "executable": self._windows_path(root, executable)}

    def _write_launcher(self, manifest: dict[str, Any]) -> Path:
        app_id = manifest["app_id"]
        desktop_id = f"org.projectluma.Relay.Windows.{app_id}.desktop"
        path = applications_directory() / desktop_id
        content = "\n".join(
            (
                "[Desktop Entry]",
                "Type=Application",
                "Version=1.5",
                f"Name={_desktop_escape(manifest['name'])}",
                "Comment=Windows program",
                f"Exec=/usr/bin/luma-relay launch {app_id}",
                f"Icon={manifest.get('icon', 'application-x-executable')}",
                "Terminal=false",
                "StartupNotify=true",
                "Categories=Utility;",
                f"X-Luma-Relay-AppID={app_id}",
                "X-Luma-Compatibility=Windows",
                "",
            )
        )
        temporary = path.with_name(f".{path.name}.partial")
        temporary.write_text(content, encoding="utf-8")
        temporary.chmod(0o644)
        os.replace(temporary, path)
        return path

    def _supported(self, package: WindowsPackage) -> None:
        if package.package_format == "msi":
            return
        host = platform.machine().lower()
        native = {"x86_64": {"x86", "x86_64"}, "aarch64": {"arm64"}, "arm64": {"arm64"}}.get(host, set())
        if package.processor in native or package.processor in fex.translated_processors():
            return
        supported, explanation = host_supports(package, host, fex_available=fex.available())
        if not supported:
            raise RelayError(
                explanation,
                "translator-missing" if host != "x86_64" and package.processor in fex.LIBRARIES
                else "wrong-processor",
            )

    def _record(self, app_id: str, package: WindowsPackage, program: dict[str, Any], **extra: Any) -> dict[str, Any]:
        manifest = {
            "app_id": app_id,
            "platform": "windows",
            "engine": "wine",
            "engine_version": self.version(),
            "processor": package.processor,
            "source_name": package.filename,
            "source_sha256": package.sha256,
            "source_authenticode_present": package.authenticode_present,
            "installed_at": datetime.now(timezone.utc).isoformat(),
            "network": self.config.network_default,
            "notifications": self.config.notifications_default,
            "grants": [],
            "components": [],
            "dotnet": package.dotnet_metadata_present,
            "icon": "application-x-executable",
            **program,
            **extra,
        }
        write_manifest(app_id, manifest)
        return manifest

    def open_program(self, package: WindowsPackage) -> tuple[dict[str, Any], subprocess.Popen[str]]:
        """Open a program that needs no installation, where it lies, without keeping it.

        It runs from its own folder, beside its own files, and is not in
        Applications until ``keep`` puts it there. The same file again finds its
        settings again.
        """
        if not self.available:
            raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
        self._supported(package)
        app_id = _app_id(package)
        root = self._prepare_capsule(app_id)
        self.prepare(root)
        path = Path(package.path)
        try:
            manifest = read_manifest(app_id)
        except RelayError:
            manifest = {}
        if manifest.get("executable") != str(path):
            manifest = self._record(
                app_id, package, {"name": _display_name(package.filename), "executable": str(path)},
                portable=True, kept=bool(manifest.get("kept")),
            )
        return manifest, self.launch(app_id)

    def keep(self, app_id: str) -> dict[str, Any]:
        """Put an opened program into Applications, with a copy that outlives the download."""
        manifest = read_manifest(app_id)
        source = Path(str(manifest["executable"]))
        if manifest.get("portable") and source.is_absolute() and source.is_file():
            payload = capsule_root(app_id) / "payload"
            shutil.copy2(source, payload / source.name)
            manifest["executable"] = f"/relay/payload/{source.name}"
        manifest["kept"] = True
        write_manifest(app_id, manifest)
        self._write_launcher(manifest)
        return manifest

    def install(self, package: WindowsPackage, *, launch_portable: bool = True) -> dict[str, Any]:
        """Run an installer to its end, or put a portable program into Applications."""
        if not self.available:
            raise RelayError("Windows programs cannot run on this device.", "runtime-missing")
        self._supported(package)
        app_id = _app_id(package)
        root = self._prepare_capsule(app_id)
        staged = self._stage(package, root)
        self.prepare(root)
        if package.suggested_action == "open":
            manifest = self._record(
                app_id, package,
                {"name": _display_name(package.filename), "executable": f"/relay/payload/{package.filename}"},
                portable=True, kept=True,
            )
            self._write_launcher(manifest)
            if launch_portable:
                self.launch(app_id)
            return manifest
        self._start_settings(root)
        path = f"Z:\\source\\{package.filename}"
        command = (
            ["/usr/bin/wine", "msiexec", "/i", path] if package.package_format == "msi"
            else ["/usr/bin/wine", "start", "/wait", "/unix", f"/source/{package.filename}"]
        )
        quiet = known.quiet_arguments(needs.read(staged).installer, known.lookup(package.sha256))
        program = self._run_installer(root, package, staged, [*command, *quiet], fatal=not quiet)
        if program is None:
            # It did not work without its window: the person sees what the installer says.
            program = self._run_installer(root, package, staged, command, fatal=True)
        assert program is not None
        staged.unlink(missing_ok=True)
        manifest = self._record(app_id, package, program, portable=False, kept=True)
        self._write_launcher(manifest)
        return manifest

    def _run_installer(
        self, root: Path, package: WindowsPackage, staged: Path, command: list[str], *, fatal: bool,
    ) -> dict[str, Any] | None:
        """Run an installer to its end and find what it left; None when that failed and is not ``fatal``."""
        result = self._run(root, command, source=staged, network=self.config.network_default, wait=True)
        assert isinstance(result, subprocess.CompletedProcess)
        try:
            # 3010 (its last eight bits arrive here): done, Windows would like to be started again.
            if result.returncode not in (0, 3010 & 0xFF):
                raise RelayError("The installer stopped before it was finished.", "installer-stopped")
            return self._find_program(root, package)
        except RelayError:
            (root / "logs" / "last-install.log").write_text(
                (result.stdout or "") + (result.stderr or ""), encoding="utf-8")
            if fatal:
                raise
            return None

    def _start_settings(self, root: Path) -> None:
        environments.prepare_start(
            root / "prefix", scale=display_scale(), folders=environments.person_folders(),
            wayland=bool(os.environ.get("WAYLAND_DISPLAY")),
        )

    def launch(self, app_id: str) -> subprocess.Popen[str]:
        read_manifest(app_id)
        session = shutil.which("luma-relay-session")
        command = (
            [session, app_id]
            if session
            else [sys.executable, "-m", "luma_relay.session", app_id]
        )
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
        dosdevices = capsule_root(app_id) / "prefix" / "dosdevices"
        dosdevices.mkdir(mode=0o700, parents=True, exist_ok=True)
        for letter in "defghijklmnopqrstuvwxy":
            candidate = dosdevices / f"{letter}:"
            if candidate.is_symlink() and str(candidate.readlink()).startswith("/shared/"):
                candidate.unlink()
        for index, grant in enumerate(grants, start=1):
            letter = "defghijklmnopqrstuvwxy"[index - 1]
            grant["drive"] = f"{letter.upper()}:"
            (dosdevices / f"{letter}:").symlink_to(f"/shared/{index}")

    def install_component(self, app_id: str, component: str) -> None:
        if component not in COMPONENTS:
            raise RelayError("That Windows component is not in Relay's reviewed allow-list.")
        winetricks = shutil.which("winetricks")
        if not winetricks:
            raise RelayError("Relay's optional Windows component service is not installed.")
        manifest = read_manifest(app_id)
        root = capsule_root(app_id)
        cache = shared_cache_root()
        command, environment = sandbox_command(
            root,
            ["/usr/bin/winetricks", "-q", component],
            network=True,
            grants=[{"path": str(cache), "mode": "read-write"}],
        )
        environment["WINETRICKS_CACHE"] = "/shared/1"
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
                grants=list(manifest.get("grants", [])),
                wait=True,
            )
            assert isinstance(result, subprocess.CompletedProcess)
        except (RelayError, OSError):
            # Removal must remain possible when Wine itself is damaged or absent.
            pass
        launcher = applications_directory() / f"org.projectluma.Relay.Windows.{app_id}.desktop"
        # The owning runtime stops Wine before preserving the environment.
        # Rename on the same filesystem avoids a live, partial copy and retains
        # unknown Windows settings alongside the application's private files.
        if keep_data:
            root.rename(target)
        else:
            shutil.rmtree(root)
        launcher.unlink(missing_ok=True)
        return str(manifest.get("name", "Windows Application"))
