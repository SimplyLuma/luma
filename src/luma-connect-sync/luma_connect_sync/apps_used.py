# SPDX-License-Identifier: Apache-2.0
"""Apps you use that Sync never installs on its own: packages layered on the image (rpm-ostree), Android apps and
AppImages. Each becomes a record in the apps zone, ``used:<source>:<app id>``, and the other devices offer the same
app in one tap.

An app is one id whatever its format (ADR-052): its AppStream id where the package ships metainfo, else its desktop
id; an Android app's package name. ``identity`` folds case (Fedora's VLC is ``org.videolan.vlc``, Flathub's
``org.videolan.VLC``), so a device that has an app in one format never gets it again in another.

A record names the app and where it came from, never a file: no local paths, no download addresses, no repository
files. The receiving device resolves it to a build of its own (``resolve``), first match wins:

1. the same package from this device's own distribution (an ADR-052 store app rebuilt from Fedora's repositories);
2. the app's Depot listing (the signed catalogue), when it has a build for this CPU;
3. the Android version, through this device's Android runtime;
4. otherwise it says why, quietly, and is looked at again later (``NotYet`` when only this CPU's build is missing).
"""
from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ElementTree
from pathlib import Path

from . import apps

PREFIX = "used:"
SOURCES = ("rpm", "android", "appimage")
# What an Android runtime ships itself (and microG): every device has its own, so these never travel.
ANDROID_SYSTEM = ("com.android.", "org.lineageos.", "com.google.android.gms", "com.google.android.gsf",
                  "com.google.android.ext.", "com.google.android.packageinstaller", "com.google.android.webview",
                  "org.microg.", "com.qualcomm.", "com.waydroid.", "id.waydro.")
# Android stores that open a package's page from a market:// link.
ANDROID_STORES = ("com.android.vending", "com.aurora.store", "org.fdroid.fdroid")
# The Android ABIs a CPU runs natively. 32-bit ARM is left out: Snapdragon X cores have no AArch32.
ABIS = {"aarch64": {"arm64-v8a"}, "x86_64": {"x86_64", "x86"}}
PACKAGE = re.compile(r"[A-Za-z0-9][A-Za-z0-9+_.-]{0,127}\Z")
ANDROID_PACKAGE = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)+\Z")
METAINFO = (Path("/usr/share/metainfo"), Path("/usr/share/appdata"))
SYSTEM_APPLICATIONS = Path("/usr/share/applications")
OSTREE_BOOTED = Path("/run/ostree-booted")
OSTREE_DEPLOYMENT = Path("/ostree/booted")


def identity(value: dict) -> str:
    """The id that says two records are the same app, whatever their format."""
    text = str(value.get("id") or "").strip()
    if text.endswith(".desktop"):
        text = text[:-len(".desktop")]
    return text.casefold()


def applications_folder() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "applications"


# ---------------------------------------------------------------- what this device has

def _run(arguments: list[str], timeout: int = 60) -> str:
    try:
        return apps._run(arguments, timeout=timeout, check=False).stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def layered_packages() -> list[str]:
    """The packages the person layered on this image (rpm-ostree's requested packages of the booted deployment)."""
    if not OSTREE_BOOTED.exists() or not shutil.which("rpm-ostree"):
        return []
    return list(apps._remembered("layered", [OSTREE_DEPLOYMENT], _layered))


def _layered() -> list[str]:
    try:
        status = json.loads(_run(["rpm-ostree", "status", "--json"], timeout=60) or "{}")
    except ValueError:
        return []
    booted = next((d for d in status.get("deployments") or [] if d.get("booted")), {})
    names = list(booted.get("requested-packages") or [])
    # A local package file is named by its NEVRA; only its name says which app it is.
    names += [re.sub(r"-[^-]+-[^-]+$", "", str(nevra)) for nevra in booted.get("requested-local-packages") or []]
    return sorted({name for name in names if PACKAGE.fullmatch(str(name))})


def _desktop(path: Path) -> dict | None:
    """A launcher a person sees: its name, or None for one that is hidden or not an application."""
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        parser.read_string(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    entry = parser["Desktop Entry"] if parser.has_section("Desktop Entry") else None
    if entry is None or entry.get("Type", "Application") != "Application" or \
            entry.get("NoDisplay", "false").lower() == "true" or entry.get("Hidden", "false").lower() == "true":
        return None
    return {"name": entry.get("Name", path.stem).strip() or path.stem}


def _metainfo(path: Path) -> dict | None:
    try:
        root = ElementTree.parse(path).getroot()
    except (OSError, ElementTree.ParseError):
        return None
    if root.tag != "component" or root.get("type") not in {None, "desktop", "desktop-application"}:
        return None
    component = (root.findtext("id") or "").strip()
    name = next((node.text.strip() for node in root.findall("name") if node.text and not node.attrib), "")
    launchable = (root.findtext("launchable[@type='desktop-id']") or "").strip()
    return {"id": component, "name": name, "launchable": launchable} if component else None


def package_app(package: str) -> dict | None:
    """The app a layered package is: its AppStream id and name, from its own files or, for a package that only pulls
    the app in (Fedora's ``transmission`` requires ``transmission-gtk``), from the packages it requires directly."""
    for name in [package] + _required(package):
        files = _run(["rpm", "-ql", name]).splitlines()
        desktops = {Path(f).name: Path(f) for f in files if Path(f).parent == SYSTEM_APPLICATIONS and f.endswith(".desktop")}
        shown = {file: info for file, path in desktops.items() if (info := _desktop(path))}
        metainfo = [info for f in files if Path(f).parent in METAINFO and f.endswith(".xml") and (info := _metainfo(Path(f)))]
        for info in metainfo:
            launcher = info["launchable"] or (info["id"] if info["id"].endswith(".desktop") else info["id"] + ".desktop")
            if not shown or launcher in shown:
                return {"id": info["id"].removesuffix(".desktop"), "name": info["name"] or (shown.get(launcher) or {}).get("name") or name}
        if shown:
            file = sorted(shown, key=lambda f: (f.removesuffix(".desktop") != name, len(f)))[0]
            return {"id": file.removesuffix(".desktop"), "name": shown[file]["name"]}
    return None


def _required(package: str) -> list[str]:
    out = []
    for line in _run(["rpm", "-q", "--qf", "[%{REQUIRENAME}\n]", package]).splitlines():
        name = re.sub(r"\(.*\)$", "", line.strip())
        if name and not name.startswith(("rpmlib", "/", "config(")) and PACKAGE.fullmatch(name) and name not in out:
            out.append(name)
    return out[:20]


def _vendor(package: str) -> str:
    return _run(["rpm", "-q", "--qf", "%{VENDOR}", package]).strip()


def rpm_apps() -> list[dict]:
    if not shutil.which("rpm"):
        return []
    stamp = [OSTREE_DEPLOYMENT, SYSTEM_APPLICATIONS]
    return [dict(row) for row in apps._remembered("rpm-apps", stamp, _rpm_apps)]


def _rpm_apps() -> list[dict]:
    out = []
    for package in layered_packages():
        app = package_app(package)
        if app is None:
            continue                     # a library, a driver, a command: not an app a person opens
        vendor = _vendor(package)
        vendor = "" if vendor == "(none)" else vendor
        out.append({"source": "rpm", "id": app["id"], "name": app["name"], "package": package,
                    "fedora": vendor == "Fedora Project", "vendor": "" if vendor == "Fedora Project" else vendor[:80]})
    return out


def _valet_records() -> list[dict]:
    try:
        from luma_installer.desktop import iter_records
    except ImportError:
        return []
    try:
        return list(iter_records())
    except Exception:  # noqa: BLE001 - an unreadable record list lists nothing
        return []


def _abis(record: dict) -> list[str]:
    details = record.get("reviewed_details") or {}
    text = str(details.get("Native processors") or "") if isinstance(details, dict) else ""
    return sorted({abi.strip() for abi in text.split(",") if abi.strip()})


def android_apps() -> list[dict]:
    folder = applications_folder()
    return [dict(row) for row in apps._remembered("android-apps", [folder], _android_apps)]


def _android_apps() -> list[dict]:
    found: dict[str, dict] = {}
    for record in _valet_records():
        package = str(record.get("package") or "")
        if record.get("format") == "android" and ANDROID_PACKAGE.fullmatch(package):
            found[package] = {"source": "android", "id": package, "name": str(record.get("name") or package),
                              "package": package, "abis": _abis(record)}
    folder = applications_folder()
    for launcher in sorted(folder.glob("waydroid.*.desktop")) if folder.is_dir() else []:
        package = launcher.name[len("waydroid."):-len(".desktop")]
        if package in found or not ANDROID_PACKAGE.fullmatch(package) or launcher.is_symlink():
            continue
        info = _desktop(launcher)
        if info:
            found[package] = {"source": "android", "id": package, "name": info["name"], "package": package, "abis": []}
    return [row for package, row in sorted(found.items()) if not package.startswith(ANDROID_SYSTEM)]


def appimages() -> list[dict]:
    return [dict(row) for row in apps._remembered("appimages", [applications_folder()], _appimages)]


def _appimages() -> list[dict]:
    out = []
    for record in _valet_records():
        if record.get("format") != "appimage" or not record.get("name"):
            continue
        name = str(record["name"])[:120]
        slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
        if slug:
            out.append({"source": "appimage", "id": slug, "name": name})
    return out


def install_times() -> dict[str, int]:
    """When Valet installed each Android app and AppImage here, from its own records (apps.valet_installed). Layered
    packages and Android apps only Waydroid lists carry no install time that outlives an update: left out."""
    out: dict[str, int] = {}
    for record in _valet_records():
        at, name = apps.valet_installed(record), ""
        if record.get("format") == "android" and ANDROID_PACKAGE.fullmatch(str(record.get("package") or "")):
            name = f"{PREFIX}android:{record['package']}"
        elif record.get("format") == "appimage" and record.get("name"):
            slug = re.sub(r"[^a-z0-9]+", "-", str(record["name"])[:120].casefold()).strip("-")
            name = f"{PREFIX}appimage:{slug}" if slug else ""
        if at and name:
            out[name] = min(at, out.get(name, at))      # the first of them
    return out


def local_records(device: str, device_class: str) -> dict[str, dict]:
    """This device's apps you use, name -> record value. Apps the image ships never travel."""
    shipped = {app.casefold() for app in apps.image_apps()}
    out: dict[str, dict] = {}
    for row in rpm_apps() + android_apps() + appimages():
        if identity(row) in shipped:
            continue
        out[f"{PREFIX}{row['source']}:{row['id']}"] = {"kind": "used", **row, "class": device_class, "from": device}
    return out


def present() -> set[str]:
    """Every app on this device in any format, to never offer or install a second copy: app ids, and the package names
    of distribution packages (a layered ``chatgpt`` and Valet's store app built from ``chatgpt`` are one app)."""
    ids = {app.casefold() for app in apps.installed_flatpaks()}
    rows = rpm_apps()
    ids.update(identity(row) for row in rows + android_apps() + appimages())
    ids.update(f"package:{row['package']}" for row in rows)
    ids.update(f"package:{record['package']}" for record in apps.store_records() if record.get("package"))
    return ids


def is_here(value: dict, here: set[str]) -> bool:
    """Whether the app a record names is on this device in any format (``here`` from ``present``)."""
    if identity(value) in here:
        return True
    package = str(value.get("package") or "")
    return bool(package) and value.get("kind") in {"store", "used"} and value.get("source", "rpm") == "rpm" and \
        f"package:{package}" in here


# ---------------------------------------------------------------- on the receiving device

def _catalogue():
    try:
        from luma_installer import depot_catalog
    except ImportError:
        return None
    try:
        return depot_catalog.local_catalog()
    except Exception:  # noqa: BLE001 - no catalogue: no listing to offer
        return None


def listing(value: dict, catalogue=None):
    """The app's Depot listing, found by its id, its package or its name."""
    catalogue = catalogue if catalogue is not None else _catalogue()
    if catalogue is None:
        return None
    wanted = {identity(value), str(value.get("package") or "").casefold()} - {""}
    # A file has no id of its own: its name is all there is (an AppImage).
    name = str(value.get("name") or "").casefold() if value.get("source") == "appimage" else ""
    for entry in catalogue.applications:
        if wanted & ({entry.id.casefold(), entry.app_id.casefold(), entry.source_id.casefold()} - {""}) or \
                (name and entry.name.casefold() == name):
            return entry
    return None


def host_userland() -> str:
    release = _run(["rpm", "-E", "%fedora"]).strip()
    return f"fedora-{release}" if release.isdigit() else ""


def android_runtime() -> dict | None:
    """This device's Android runtime and the store in it, if any; None when Android isn't set up here."""
    if not shutil.which("waydroid"):
        return None
    folder = applications_folder()
    stores = [store for store in ANDROID_STORES if (folder / f"waydroid.{store}.desktop").exists()]
    return {"store": stores[0] if stores else ""}


def resolve(value: dict, *, arch: str | None = None, catalogue=None, runtime=...) -> dict:
    """How this device gets the app a ``used`` record names: {"via": "store"|"depot"|"android", ...}.

    Raises apps.NotYet when only this CPU's build is missing and apps.Unavailable with the reason otherwise.
    Changes nothing on the device.
    """
    arch = arch or apps.native_arch()
    source = value.get("source")
    if source == "android":
        return resolve_android(value, arch=arch, runtime=runtime)
    if source == "rpm" and value.get("fedora") and PACKAGE.fullmatch(str(value.get("package") or "")):
        userland = host_userland()
        if userland:
            return {"via": "store", "package": str(value["package"]), "userland": userland,
                    "label": "From Fedora"}
    entry = listing(value, catalogue)
    if entry is not None and entry.backend in {"flatpak", "rpm", "deb"}:
        if entry.architectures and arch not in entry.architectures:
            raise apps.NotYet(apps.not_yet_reason(arch))
        return {"via": "depot", "listing": entry.id, "label": "In Depot"}
    if source == "rpm":
        maker = str(value.get("vendor") or "") or "its maker"
        raise apps.Unavailable(f"Installed from {maker}'s repository on another device. Get it from {maker} here.")
    raise apps.Unavailable("Installed from a file on another device. Get it from its maker's site.")


def resolve_android(value: dict, *, arch: str, runtime=...) -> dict:
    runtime = android_runtime() if runtime is ... else runtime
    if runtime is None:
        raise apps.Unavailable("Android apps aren't set up on this device.")
    abis = value.get("abis") or []
    if abis and not ABIS.get(arch, set()) & set(abis):
        raise apps.NotYet(apps.not_yet_reason(arch))
    return {"via": "android", "package": str(value["package"]), "store": runtime.get("store") or "",
            "label": "Android app"}


def install(value: dict, offer: dict) -> str:
    """Install (or, for Android, open in the runtime's store) what ``resolve`` found. Returns what happened:
    "installed", "store" (the store shows the app; the person installs it there) or "page" (its web page opened)."""
    via = offer.get("via")
    if via == "store":
        apps.install_store({"id": f"rpm-{offer['package']}", "format": "rpm", "package": offer["package"],
                            "userland": offer["userland"], "name": value.get("name") or offer["package"],
                            "from": value.get("from") or ""})
        return "installed"
    if via == "android":
        package = str(offer["package"])
        if not ANDROID_PACKAGE.fullmatch(package):
            raise apps.Unavailable("The record is not one this device can use.")
        if offer.get("store"):
            apps._run(["waydroid", "app", "intent", "android.intent.action.VIEW", f"market://details?id={package}"], timeout=60)
            return "store"
        apps._run(["gio", "open", f"https://play.google.com/store/apps/details?id={package}"], timeout=30)
        return "page"
    if via == "flatpak":
        apps.install_flatpak({"id": offer["id"], "branch": offer.get("branch") or "stable", "url": offer["url"],
                              "remote": offer["remote"], "hold": False})
        return "installed"
    raise apps.Unavailable("Depot installs this one.")
