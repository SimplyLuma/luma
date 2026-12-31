# SPDX-License-Identifier: Apache-2.0
"""Built-in Mods: journaled remove and reinstall of a sysext + data-ref Mod.

A built-in Mod ships in the signed OS commit (manifest in
/usr/share/luma/mods/builtin/<name>.json, written by the image build; its
code as an unmerged system extension under /usr/lib/luma/mods/available; its
large data as an OSTree ref, see data_refs.py). It is enabled by one link,
/etc/extensions/<name>, which belongs to the deployment's /etc.

A desktop Mod (kind "desktop": KDE Plasma, COSMIC, Hyprland) is the same
transaction under other words (on and off). It is not in the OS commit: the OS
offers it (mod_refs.py), and turning it on downloads the signed build made for
the running OS commit; its image and its root-owned record come together to
/var/lib/luma/mods/available (DELIVERED), and the record may point only at
that image (checked against its sha256). Turning it off removes the download.
After an OS update its layer is held (never merged) until the build for the
new commit is fetched. It is never turned off while someone is signed in to
it, and turning it off forgets it as anyone's saved session, so the next
sign-in is Prairie.

Every change is one transaction with a journal in /var/lib/luma/mods/builtin:

  remove     drill gate -> snapshot -> stop units -> park launchers -> unlink
             + sysext refresh + manager reloads -> removal health
             == commit == drop data ref (and, if asked, the person's data)
  reinstall  layer guard -> drill gate -> snapshot -> link -> data ready
             (local, deployment or signed pull) -> sysext refresh + reloads
             -> start units -> restore launchers -> install health
             == commit ==

Before the commit point any failure (or an interrupted run, found by
`recover` at the next start or boot) restores the snapshot: link, merge,
units, launchers and data ref. After it, `recover` finishes forward. The
person's data is deleted only after the commit, and only when asked.

The layer guard (layer_guard.py) reads the layer against the booted commit
before anything changes and refuses one that would change a base directory's
owner, group or mode, bring an undeclared setuid, setgid or world-writable
file, or put a generated cache over the base's own.

The gate: no transaction runs on a deployment where the engine's own
forced-failure drill has not passed. The drill runs the same transaction code
on a tiny drill extension shipped with luma-mods, injects a failure after the
merge and checks that the rollback restored the exact previous state.
"""

from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import layer_guard, mod_refs, system_caches

BUILTIN = Path(os.environ.get("LUMA_MODS_BUILTIN", "/usr/share/luma/mods/builtin"))
STATE = Path(os.environ.get("LUMA_MODS_BUILTIN_STATE", "/var/lib/luma/mods/builtin"))
JOURNAL = STATE / "transaction.json"
REQUEST = STATE / "request.json"
DRILL_RECORD = STATE / "drill.json"
LOCK = STATE / "lock"
DRILL_MANIFEST = Path("/usr/lib/luma/mods/drill/luma-mod-drill.json")
INJECT = Path("/run/luma/mods/inject-failure")
GREENBOOT_REQUIRED = Path("/usr/lib/greenboot/check/required.d")
DATA_TOOL = "/usr/bin/luma-mod-data"
SYSTEM_REPO = "/sysroot/ostree/repo"
SCHEMA = "org.luma.builtin-mods/v1"
DESKTOPS_SCHEMA = "org.luma.desktop-mods/v1"
TRANSACTION_SCHEMA = "org.luma.builtin-mod-transaction/v1"
DRILL_SCHEMA = "org.luma.builtin-mod-drill/v1"
# SYSTEMD_LOOP_DIRECT_IO: data/10-luma-loop.conf says why.
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8", "SYSTEMD_LOOP_DIRECT_IO": "0"}
#: Where systemd-sysext looks for images, and the ending of one that a merge leaves out for a moment.
EXTENSION_DIRS = tuple(Path(folder) for folder in ("/etc/extensions", "/run/extensions", "/var/lib/extensions"))
ASIDE = ".does-not-open"
NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")
KEPT = ".local/share/luma/mods/kept"

#: Desktop Mods delivered to this computer (not in the OS commit): DELIVERED/<name>.raw, described by the
#: root-owned DELIVERED/<name>.json that came with it (scripts/mods/desktop/engine-manifest.py).
DELIVERED = Path(os.environ.get("LUMA_MODS_DELIVERED", "/var/lib/luma/mods/available"))
#: Desktop Mods paused after their sessions failed to start twice (session_trial.py): one record each.
PAUSED = Path(os.environ.get("LUMA_MODS_PAUSED", "/var/lib/luma/mods/paused"))
#: The device's presentation profile, written before the display manager by luma-presentation-profile
#: (luma-shell-state): desktop, tablet, mobile or tv.
EXPERIENCE = Path(os.environ.get("LUMA_MODS_EXPERIENCE", "/run/luma/experience"))
SHELL_STATE = Path("/usr/libexec/luma-shell-state")
PRESENTATIONS = ("desktop", "tablet", "mobile")
DEFAULT_PRESENTATIONS = ("desktop", "tablet")
#: A turned-off desktop's image that a loop device still backed, kept until nothing does (free_parked).
PARKED = Path(os.environ.get("LUMA_MODS_PARKED", "/var/lib/luma/mods/freeing"))
FREE_TIMER = "luma-mod-free.timer"
#: Services whose idle worker processes load code from /usr on demand and outlive a merge (restart_worker_pools).
WORKER_POOLS = ("systemd-userdbd.service", "systemd-nsresourced.service")
#: A desktop Mod: a session the person picks at sign-in. Switched on and off, never "uninstalled".
DESKTOP = "desktop"
MANIFEST_LIMIT = 32 << 20
REMOVE_STEPS = ("Checking that Luma can undo this", "Stopping {short}", "Removing {short} from the system",
                "Checking the system", "Freeing space")
REINSTALL_STEPS = ("Checking that Luma can undo this", "Getting {short} ready", "Adding {short} to the system",
                   "Starting {short} services", "Checking the system")
OFF_STEPS = ("Checking that Luma can undo this", "Stopping what {short} left running", "Turning {short} off",
             "Checking the system", "Finishing")
ON_STEPS = ("Checking that Luma can undo this", "Getting {short} ready", "Turning {short} on",
            "Getting the sign-in screen ready", "Checking the system")


class EngineError(RuntimeError):
    """A plain sentence for the person; the journal keeps the detail."""


class Injected(EngineError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def run(*args: str, check: bool = True, timeout: int = 600) -> subprocess.CompletedProcess:
    # systemctl/busctl --machine=USER@.host reach the user manager through a
    # transient systemd-stdio-bridge (systemd-run -M.host -P) that PID 1 is
    # handed the caller's stderr for. A pipe there resets the connection
    # ("Failed to start transient service unit: Connection reset by peer",
    # systemd 259). An inherited stderr PID 1 may not write (a log file under
    # /var/tmp: init_t -> user_tmp_t, denied) makes the kernel drop the
    # passed fds, and sd-bus in PID 1 drops the whole API bus connection: every
    # later bridge times out ("Transport endpoint is not connected") and the
    # change stalls. Those calls get /dev/null, which PID 1 always accepts.
    to_user = any(arg.startswith("--machine=") and arg.endswith("@.host") for arg in args)
    result = subprocess.run(list(args), stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL if to_user else subprocess.PIPE,
                            text=True, env=ENV, timeout=timeout, check=False)
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[-400:]
        raise EngineError(f"{' '.join(args[:3])} failed: {detail}")
    return result


def valid_name(name: str) -> bool:
    return bool(name) and len(name) <= 64 and set(name) <= NAME_CHARS and not name.startswith("-") \
        and name != system_caches.NAME


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(value, stream, indent=1, sort_keys=True)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, 0o644)
    os.rename(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _read_json(path: Path, limit: int = 1 << 20) -> dict | None:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > limit:
            raise EngineError(f"{path} is not a root-owned record")
        data = bytearray()
        while len(data) <= info.st_size:
            chunk = os.read(descriptor, info.st_size + 1 - len(data))
            if not chunk:
                break
            data += chunk
        return json.loads(bytes(data))
    finally:
        os.close(descriptor)


# ── Manifests and status ─────────────────────────────────────────────────

def manifest_path(name: str) -> Path:
    if name == "luma-mod-drill":
        return DRILL_MANIFEST
    if not valid_name(name):
        raise EngineError("That is not a built-in Mod")
    shipped = BUILTIN / f"{name}.json"
    return shipped if shipped.is_file() else DELIVERED / f"{name}.json"


def delivered_layer(name: str) -> dict:
    """Where a delivered desktop Mod's layer must be: nothing in its manifest may point elsewhere."""
    return {"path": str(DELIVERED / f"{name}.raw"), "enable": f"/etc/extensions/{name}.raw"}


def load(name: str) -> dict:
    path = manifest_path(name)
    if not path.is_file():
        raise EngineError("That Mod is not part of this version of Luma")
    if path.parent == DELIVERED:
        # Not in the signed OS commit: a root-owned record beside its image, for a desktop Mod only, whose
        # layer is that image (checked against the sha256 here before every change) and nothing else.
        manifest = _read_json(path, MANIFEST_LIMIT) or {}
        sysext = manifest.get("layers", {}).get("sysext", {}) if isinstance(manifest.get("layers"), dict) else {}
        expected = delivered_layer(name)
        if manifest.get("kind") != DESKTOP or set(manifest.get("layers", {})) != {"sysext"} \
                or any(sysext.get(key) != value for key, value in expected.items()) \
                or not isinstance(sysext.get("sha256"), str) or len(sysext["sha256"]) != 64 \
                or manifest.get("data") or manifest.get("default_enabled"):
            raise EngineError("This Mod's manifest is not one Luma can use")
    else:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest.get("name") != name or "sysext" not in manifest.get("layers", {}):
        raise EngineError("This Mod's manifest is not one Luma can use")
    return manifest


def delivered(name: str) -> bool:
    return (DELIVERED / f"{name}.json").is_file() and (DELIVERED / f"{name}.raw").is_file()


def names() -> list[str]:
    shipped = {path.stem for path in BUILTIN.glob("*.json") if valid_name(path.stem)}
    found = {path.stem for path in DELIVERED.glob("*.json")
             if valid_name(path.stem) and path.with_suffix(".raw").is_file()} if DELIVERED.is_dir() else set()
    offered = {name for name in mod_refs.offers() if valid_name(name)}
    return sorted(shipped | found | offered)


def load_or_offer(name: str) -> dict:
    """The Mod's manifest, or for a desktop Mod the OS offers but this computer has not downloaded, the
    offer (no layers: describe and the transaction's words only)."""
    if not (BUILTIN / f"{name}.json").is_file() and not delivered(name) and mod_refs.offer(name):
        return mod_refs.offer_manifest(name)
    return load(name)


def offered_only(manifest: dict) -> bool:
    return bool(manifest.get("offered"))


def device_presentation() -> str:
    """desktop, tablet or mobile: /run/luma/experience (TV is a posture over desktop), or, when the boot
    did not write it, luma-shell-state's own reading of the same hints."""
    try:
        value = EXPERIENCE.read_text(encoding="utf-8").strip().casefold()
    except (OSError, UnicodeError):
        value = ""
    if not value and (SHELL_STATE / "luma_shell_state.py").is_file():
        sys.path.insert(0, str(SHELL_STATE))
        try:
            from luma_shell_state import read_presentation_profile  # type: ignore[import-not-found]
            value = read_presentation_profile()
        except (ImportError, OSError):
            value = ""
        finally:
            sys.path.remove(str(SHELL_STATE))
    value = {"handheld": "mobile", "tv": "desktop"}.get(value, value)
    return value if value in PRESENTATIONS else "desktop"


def presentations(manifest: dict) -> tuple[str, ...]:
    """The presentations a desktop Mod is made for (desktop-mod.conf PRESENTATIONS): a desktop for
    desktop and tablet, a mobile shell for mobile and tablet."""
    value = manifest.get("presentations")
    if not isinstance(value, list) or not value:
        return DEFAULT_PRESENTATIONS
    return tuple(item for item in value if item in PRESENTATIONS) or DEFAULT_PRESENTATIONS


def paused(name: str) -> dict | None:
    try:
        return _read_json(PAUSED / f"{name}.json") if valid_name(name) else None
    except (EngineError, ValueError):
        return None


def held(manifest: dict) -> bool:
    """A delivered desktop layer built for another OS commit (the OS was updated or rolled back): never
    merged (its extension-release names the OS's SYSEXT_LEVEL) until the build for this one is fetched."""
    return is_desktop(manifest) and not offered_only(manifest) and not mod_refs.built_for_host(manifest)


def is_desktop(manifest: dict) -> bool:
    return manifest.get("kind") == DESKTOP


def short_title(manifest: dict) -> str:
    """The name steps and messages use: "Android" for "Android on Luma", "KDE Plasma" for "KDE Plasma"."""
    title = str(manifest.get("title") or manifest.get("name") or "The Mod")
    return str(manifest.get("short_title") or title.removesuffix(" on Luma"))


def steps(manifest: dict, action: str) -> list[str]:
    if is_desktop(manifest):
        template = OFF_STEPS if action == "remove" else ON_STEPS
    else:
        template = REMOVE_STEPS if action == "remove" else REINSTALL_STEPS
    return [step.format(short=short_title(manifest)) for step in template]


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def layer(manifest: dict) -> dict:
    return manifest["layers"]["sysext"]


def merged_extensions() -> set[str]:
    """Merged extensions, without the cache layer (system_caches.py), which
    follows the Mods rather than being one."""
    result = run("systemd-sysext", "status", "--json=short", check=False)
    found: set[str] = set()
    try:
        for hierarchy in json.loads(result.stdout or "[]"):
            extensions = hierarchy.get("extensions")
            if isinstance(extensions, list):
                found.update(str(item) for item in extensions)
    except (json.JSONDecodeError, AttributeError):
        pass
    return found - {system_caches.NAME}


def undeclared_files(manifest: dict) -> list[str]:
    """Rule 2: the layer holds exactly what its manifest declares. An image
    layer is the one the build listed when its manifest records the sha256."""
    top = Path(layer(manifest)["path"])
    if top.is_file():
        expected = layer(manifest).get("sha256")
        if expected and _sha256(top) != expected:
            return [f"{top} is not the image its manifest lists"]
        return []
    declared = {entry["path"] for entry in layer(manifest).get("files", [])}
    actual = {"/" + str(path.relative_to(top)) for path in top.rglob("*")}
    return sorted(actual - declared)


def base_problems(manifest: dict, booted: str) -> list[str]:
    """The layer guard (layer_guard.py), against the booted commit itself:
    /usr may already be merged with other layers, so it is not the base."""
    try:
        base = layer_guard.OstreeBase(SYSTEM_REPO, booted)
        return layer_guard.check_layer(layer(manifest)["path"], base, manifest)
    except layer_guard.LayerError as error:
        return [f"its layer can't be read ({error})"]
    except subprocess.CalledProcessError as error:
        raise EngineError("Luma could not read its own system files to check the Mod against") from error


def enabled(manifest: dict) -> bool:
    return os.path.lexists(layer(manifest)["enable"])


def code_bytes(manifest: dict) -> int:
    return sum(int(entry.get("size", 0)) for entry in layer(manifest).get("files", [])) \
        or int(layer(manifest).get("size", 0))


def data_bytes(manifest: dict) -> int:
    return sum(int(item.get("size", 0)) for data in manifest.get("data", []) for item in data.get("files", []))


def homes() -> list[pwd.struct_passwd]:
    people = [entry for entry in pwd.getpwall()
              if entry.pw_uid >= 1000 and entry.pw_uid < 60000 and entry.pw_dir.startswith("/home/")
              and os.path.isdir(entry.pw_dir)]
    # A root login (SSH, machinectl) starts root's user manager, which applies
    # the Mod's user tmpfiles too. /root is a link to /var/roothome.
    try:
        root = pwd.getpwuid(0)
    except KeyError:
        return people
    home = os.path.realpath(root.pw_dir)
    if os.path.isdir(home):
        people.append(pwd.struct_passwd((root.pw_name, root.pw_passwd, 0, root.pw_gid,
                                         root.pw_gecos, home, root.pw_shell)))
    return people


def kept_data(manifest: dict) -> bool:
    if any(os.path.isdir(path) for path in manifest.get("state_directories", [])
           if not path.startswith("/var/lib/luma/mods/")):
        return True
    for user in homes():
        for relative in manifest.get("user_data", []):
            if os.path.isdir(os.path.join(user.pw_dir, relative)):
                return True
    return False


def keeps_apps(name: str) -> bool:
    """luma-hold can change to that desktop while apps stay open."""
    from . import sessions
    return bool(sessions.held_name(name))


def describe(name: str) -> dict:
    manifest = load_or_offer(name)
    if offered_only(manifest):
        return {"name": name, "id": manifest["id"], "title": manifest["title"], "kind": DESKTOP,
                "summary": manifest["summary"], "state": "removed", "code_bytes": 0, "data_bytes": 0,
                "kept_data": False, "download": True, "sessions": [], "desktop_names": [], "in_use": False, "keeps_apps": keeps_apps(name),
                "presentations": list(presentations(manifest))}
    merged = name in merged_extensions()
    is_enabled = enabled(manifest)
    state = "installed" if is_enabled and merged else "removed" if not is_enabled and not merged else "needs-repair"
    if state == "needs-repair" and is_enabled and not merged and held(manifest):
        state = "held"
    if state == "removed" and is_desktop(manifest) and paused(name):
        # Off after its sessions failed to start twice: still downloaded, not offered at sign-in.
        state = "paused"
    if state == "installed" and manifest.get("data"):
        for data in manifest["data"]:
            current = Path(data["checkout"]) / "current"
            if not current.is_dir():
                state = "needs-repair"
    described = {
        "name": name, "id": manifest.get("id", ""), "title": manifest.get("title", name),
        "kind": manifest.get("kind", ""), "summary": manifest.get("summary", ""),
        "state": state, "code_bytes": code_bytes(manifest), "data_bytes": data_bytes(manifest),
        "kept_data": state == "removed" and kept_data(manifest),
    }
    if is_desktop(manifest):
        desktop = manifest.get("desktop", {})
        described.update(keeps_apps=keeps_apps(name), sessions=[Path(path).stem for path in desktop.get("sessions", [])],
                         desktop_names=distinct_desktop_names(manifest),
                         in_use=state not in {"removed", "held", "paused"} and bool(desktop_sessions(manifest)),
                         download=bool(mod_refs.offer(name)), presentations=list(presentations(manifest)))
    return described


def offered_here(manifest: dict, presentation: str) -> bool:
    """Whether a desktop Mod is offered on this device: made for its presentation (a phone lists mobile
    shells only, a tablet both kinds)."""
    return presentation in presentations(manifest)


def listing(desktops: bool = False) -> dict:
    """The built-in Mods (Depot's Mods place), or with `desktops` the desktop Mods (the Mods app) made for
    this device's presentation, and any other one that is still on it, so it can be turned off."""
    mods = []
    presentation = device_presentation() if desktops else ""
    for name in names():
        try:
            manifest = load_or_offer(name)
            if is_desktop(manifest) != desktops:
                continue
            described = describe(name)
            if desktops and not offered_here(manifest, presentation) and described["state"] in {"removed", "paused"}:
                continue
            mods.append(described)
        except (EngineError, OSError, ValueError, KeyError) as error:
            print(f"luma-mod-builtin: {name}: {error}", file=sys.stderr)
    value = {"schema": DESKTOPS_SCHEMA if desktops else SCHEMA, "mods": mods, "transaction": public(current())}
    if desktops:
        value["presentation"] = presentation
        value["use"] = True  # this service has UseDesktop: the Mods app offers Use now
    return value


# ── Journal ──────────────────────────────────────────────────────────────

def read_journal() -> dict | None:
    try:
        return _read_json(JOURNAL)
    except (EngineError, ValueError):
        return None


def current() -> dict | None:
    """The running or last transaction; a queued request reads as starting."""
    try:
        request = _read_json(REQUEST)
    except (EngineError, ValueError):
        request = None
    return request or read_journal()


def public(journal: dict | None) -> dict | None:
    if not journal:
        return None
    return {key: journal.get(key) for key in
            ("id", "mod", "action", "step", "progress", "result", "message", "delete_data", "finished")}


class Journal:
    def __init__(self, record: dict) -> None:
        self.record = record

    def save(self) -> None:
        if not self.record.get("drill"):
            _write_json(JOURNAL, self.record)

    def phase(self, phase: str, step_index: int | None = None) -> None:
        self.record["phase"] = phase
        if step_index is not None:
            named = self.record.get("steps") or [step.format(short="Android") for step in (
                REMOVE_STEPS if self.record["action"] == "remove" else REINSTALL_STEPS)]
            self.record["step"] = named[step_index]
            self.record["progress"] = round(step_index / len(named), 2)
        self.record.setdefault("phases", []).append([phase, _now()])
        self.save()
        injected = os.environ.get("LUMA_MOD_INJECT") or (INJECT.read_text().strip() if INJECT.is_file() else "")
        if injected and injected in {phase, f"{self.record['mod']}:{phase}"}:
            raise Injected(f"forced failure at {phase}")


# ── Effects ──────────────────────────────────────────────────────────────

def user_managers() -> list[str]:
    # UID USER LINGER STATE; a closing user has no manager left to ask.
    result = run("loginctl", "list-users", "--no-legend", check=False)
    return [fields[1] for fields in map(str.split, result.stdout.splitlines())
            if len(fields) > 1 and (len(fields) < 4 or fields[3] != "closing")]


#: Where the display manager finds sign-in sessions. The OS's own session files there (Prairie's gnome.desktop)
#: declare DesktopNames too: a name one of them declares (GNOME) names no Mod.
SESSION_DIRS = (Path("/usr/share/wayland-sessions"), Path("/usr/share/xsessions"),
                Path("/usr/share/gdm/greeter/wayland-sessions"))


def declared_desktop_names(path: Path) -> set[str]:
    """A session file's DesktopNames, lower case (separated by ; as the spec says, or : as GNOME's are)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return set()
    for line in text.splitlines():
        key, sep, value = line.partition("=")
        if sep and key.strip() == "DesktopNames":
            return {part.strip().casefold() for part in value.replace(";", ":").split(":") if part.strip()}
    return set()


def base_desktop_names() -> set[str]:
    """The DesktopNames of the session files that no desktop Mod ships: the OS's own desktop."""
    shipped: set[str] = set()
    for name in names():
        try:
            manifest = load_or_offer(name)
        except (EngineError, OSError, ValueError):
            continue
        if is_desktop(manifest):
            shipped |= {str(path) for path in manifest.get("desktop", {}).get("sessions", [])}
    found: set[str] = set()
    for directory in SESSION_DIRS:
        try:
            files = sorted(directory.glob("*.desktop"))
        except OSError:
            continue
        for path in files:
            if str(path) not in shipped:
                found |= declared_desktop_names(path)
    return found


def desktop_keys(manifest: dict, base: set[str] | None = None) -> tuple[set[str], set[str]]:
    """What a desktop Mod's sessions are called, lower case: its session files' names (XDG_SESSION_DESKTOP,
    logind's Desktop=) and those of its DesktopNames that no session file of the OS declares. Two Mods may
    share a DesktopName (Plasma Mobile and KDE Plasma are both KDE), and the GNOME Mod shares GNOME with
    Prairie: only the session file's name tells them apart."""
    desktop = manifest.get("desktop", {}) if is_desktop(manifest) else {}
    stems = {str(Path(path).stem).casefold() for path in desktop.get("sessions", []) if Path(path).stem}
    declared = {str(name).casefold() for name in desktop.get("desktop_names", []) if name}
    if declared:
        declared -= base_desktop_names() if base is None else base
    return stems, declared


def is_mod_session(session: set[str], current: set[str], stems: set[str], declared: set[str]) -> bool:
    """A session is the Mod's when its XDG_SESSION_DESKTOP (any of its processes', or logind's Desktop=) is
    one of the Mod's session files; only a session without one is judged by XDG_CURRENT_DESKTOP, and then
    only by the Mod's own DesktopNames."""
    if session:
        return bool(session & stems)
    return bool(current & declared)


def distinct_desktop_names(manifest: dict, base: set[str] | None = None) -> list[str]:
    """The Mod's DesktopNames as written, without the ones an OS session file declares too."""
    _stems, declared = desktop_keys(manifest, base)
    return [name for name in manifest.get("desktop", {}).get("desktop_names", []) if str(name).casefold() in declared]


CGROUP = Path("/sys/fs/cgroup")


def session_desktops(scope_procs: Path) -> tuple[set[str], set[str]]:
    """XDG_SESSION_DESKTOP and XDG_CURRENT_DESKTOP of a session, lower case, read from its own processes'
    environment: logind leaves Desktop= empty for the sessions GDM starts."""
    session: set[str] = set()
    current: set[str] = set()
    try:
        pids = scope_procs.read_text().split()
    except OSError:
        return session, current
    for pid in pids:
        try:
            environment = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for entry in environment:
            key, _sep, value = entry.partition(b"=")
            if key == b"LUMA_DESK" and value:  # luma-hold runs it, under a name of its own
                session.add("luma-hold/" + value.decode("utf-8", "replace").casefold())
            elif key == b"XDG_SESSION_DESKTOP" and value:
                session.add(value.decode("utf-8", "replace").casefold())
            elif key == b"XDG_CURRENT_DESKTOP" and value:
                current |= {part.casefold() for part in value.decode("utf-8", "replace").split(":") if part}
    return session, current


def desktop_sessions(manifest: dict) -> list[str]:
    """Sign-in sessions (not closing) running one of the desktop Mod's sessions."""
    stems, declared = desktop_keys(manifest)
    if not stems and not declared:
        return []
    from . import sessions
    stems = stems | {"luma-hold/" + sessions.HELD.get(str(manifest.get("name", "")), "-")}
    listed = run("loginctl", "list-sessions", "--no-legend", check=False).stdout
    ids = [line.split()[0] for line in listed.splitlines() if line.split()]
    if not ids:
        return []
    shown = run("loginctl", "show-session", *ids, "-p", "Id", "-p", "User", "-p", "Scope", "-p", "Class",
                "-p", "Type", "-p", "State", "-p", "Desktop", check=False).stdout
    running = []
    for block in shown.split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        scope, user = values.get("Scope", ""), values.get("User", "")
        if values.get("Class") != "user" or values.get("Type") not in {"wayland", "x11"} \
                or values.get("State") not in {"active", "online"} or not user.isdecimal() \
                or not scope.startswith("session-") or "/" in scope:
            continue
        procs = CGROUP / "user.slice" / f"user-{user}.slice" / scope / "cgroup.procs"
        session, current = session_desktops(procs)
        if values.get("Desktop"):
            session.add(values["Desktop"].casefold())
        if is_mod_session(session, current, stems, declared):
            running.append(values.get("Id", ""))
    return running


def mod_units(manifest: dict) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {"system": [], "user": []}
    for path in manifest.get("units", []):
        for scope in ("system", "user"):
            prefix = f"/usr/lib/systemd/{scope}/"
            if path.startswith(prefix) and "/" not in path[len(prefix):] and not path.endswith(".d"):
                found[scope].append(path[len(prefix):])
    return found


def is_template(unit: str) -> bool:
    """name@.service: a pattern for instances, not a unit that can be loaded or run."""
    return unit.rpartition(".")[0].endswith("@")


def asked_units(units: list[str], scope: tuple[str, ...] = ()) -> list[str]:
    """The units to ask a service manager about: each template's loaded instances in place of the template.
    systemctl show and is-active refuse a bare template (GNOME's luma-mod-gnome-shell@.service): they stop
    there with an error and say nothing about the units after it. If the manager does not answer, the list
    stays as it was, and the caller's own question fails."""
    templates = [unit for unit in units if is_template(unit)]
    if not templates:
        return units
    listed = run("systemctl", *scope, "list-units", "--all", "--no-legend", "--plain",
                 *(unit.replace("@.", "@*.") for unit in templates), check=False)
    if listed.returncode != 0:
        return units
    plain = [unit for unit in units if not is_template(unit)]
    instances = [line.split()[0] for line in listed.stdout.splitlines() if line.split()]
    return plain + [unit for unit in dict.fromkeys(instances) if unit not in plain]


def wanted_units(manifest: dict) -> dict[str, list[tuple[str, str]]]:
    """(target, unit) for each unit the layer enables through its own vendor
    .wants directories."""
    found: dict[str, list[tuple[str, str]]] = {"system": [], "user": []}
    for path in manifest.get("units", []):
        for scope in ("system", "user"):
            prefix = f"/usr/lib/systemd/{scope}/"
            parts = path[len(prefix):].split("/") if path.startswith(prefix) else []
            if len(parts) == 2 and parts[0].endswith(".wants") and parts[1]:
                found[scope].append((parts[0].removesuffix(".wants"), parts[1]))
    return found


def _user(user: str) -> tuple[str, str]:
    return ("--user", f"--machine={user}@.host")


def active_units(manifest: dict) -> dict:
    units = mod_units(manifest)
    active: dict = {"system": [], "user": {}}
    system = asked_units(units["system"])
    if system:
        result = run("systemctl", "is-active", *system, check=False)
        active["system"] = [unit for unit, state in zip(system, result.stdout.split()) if state == "active"]
    for user in user_managers():
        asked = asked_units(units["user"], _user(user))
        if asked:
            result = run("systemctl", *_user(user), "is-active", *asked, check=False)
            active["user"][user] = [unit for unit, state in zip(asked, result.stdout.split()) if state == "active"]
    return active


def activated_units(manifest: dict, scope: tuple[str, ...] = ()) -> list[str]:
    """Units the message bus made for the Mod's D-Bus services that have no unit of their own (KDE's
    KAuth helpers on the system bus: dbus-:1.5-org.kde.kded.smart@0.service, in system-dbus…slice)."""
    patterns = []
    for name in manifest.get("dbus_names", []):
        if set(name) <= set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-"):
            patterns += [f"dbus-*-{name}@*.service", f"dbus-*-{name}.service"]
    if not patterns:
        return []
    listed = run("systemctl", *scope, "list-units", "--all", "--no-legend", "--plain", *patterns, check=False)
    return [line.split()[0] for line in listed.stdout.splitlines() if line.split()]


def running_units(units: list[str], scope: tuple[str, ...] = ()) -> list[str]:
    """The units that are up or have a job queued: the only ones to give a stop job. A stop job on an
    inactive unit still propagates: Hyprland's hyprland-session.target has
    PropagatesStopTo=graphical-session.target, so stopping it while Hyprland was not running ended the
    Plasma session Hyprland was turned off from."""
    if not units:
        return []
    states = run("systemctl", *scope, "is-active", *units, check=False).stdout.split()
    jobs = run("systemctl", *scope, "list-jobs", "--no-legend", "--plain", check=False).stdout
    queued = {line.split()[1] for line in jobs.splitlines() if len(line.split()) > 1}
    return [unit for unit, state in zip(units, states) if state not in {"inactive", "failed"} or unit in queued]


def stop_units(manifest: dict) -> None:
    units = mod_units(manifest)
    for user in user_managers():
        activated = activated_units(manifest, _user(user))
        if activated:
            run("systemctl", *_user(user), "stop", *activated, check=False, timeout=180)
    activated = activated_units(manifest)
    if activated:
        run("systemctl", "stop", *activated, check=False, timeout=180)
    still = []
    for user in user_managers():
        asked = asked_units(units["user"], _user(user))
        if asked:
            running = running_units(asked, _user(user))
            if running:
                run("systemctl", *_user(user), "stop", *running, check=False, timeout=180)
            states = run("systemctl", *_user(user), "is-active", *asked, check=False).stdout.split()
            still += [unit for unit, state in zip(asked, states) if state in {"active", "activating",
                                                                                      "deactivating", "reloading"}]
    # Mounts go last, in their own call: systemctl enqueues one stop job per
    # unit, and a mount whose job runs before its users' jobs are queued is
    # unmounted while they still hold it (dev-binderfs.mount: "target is
    # busy" while waydroid-container still had its binder devices open).
    late = (".mount", ".automount", ".swap")
    system = asked_units(units["system"])
    running = running_units(system)
    for batch in ([unit for unit in running if not unit.endswith(late)],
                  [unit for unit in running if unit.endswith(late)]):
        if batch:
            run("systemctl", "stop", *batch, check=False, timeout=300)
    still += [unit for unit in system
              if run("systemctl", "is-active", "--quiet", unit, check=False).returncode == 0]
    if still:
        raise EngineError(f"{short_title(manifest)} services did not stop: " + ", ".join(dict.fromkeys(still)))


def layer_processes(manifest: dict) -> list[str]:
    """Programs still running from the layer's executables."""
    executables = {entry["path"] for entry in layer(manifest).get("files", [])
                   if entry.get("type") == "file" and int(entry.get("mode", "0"), 8) & 0o111}
    running = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            exe = os.readlink(proc / "exe").removesuffix(" (deleted)")
        except OSError:
            continue
        if exe in executables:
            running.append(f"{proc.name}:{exe}")
    return running


def reload_managers() -> None:
    """Every running service manager and message bus rereads its unit and
    D-Bus service files, through their own reload calls: the system manager
    and bus, and each person's user manager and session bus (the login
    screen's included), so a merged Mod's units and services start without a
    new login and a removed Mod's are gone."""
    run("systemctl", "daemon-reload", timeout=180)
    run("busctl", "call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
        "ReloadConfig", check=False)
    for user in user_managers():
        run("systemctl", *_user(user), "daemon-reload", check=False, timeout=120)
        run("busctl", *_user(user), "call", "org.freedesktop.DBus",
            "/org/freedesktop/DBus", "org.freedesktop.DBus", "ReloadConfig", check=False)


def _put_back() -> None:
    """Images set aside by a merge go back to their names, also after one that was cut off."""
    for folder in EXTENSION_DIRS:
        for image in folder.glob(f"*.raw{ASIDE}"):
            os.rename(image, image.with_name(image.name.removesuffix(ASIDE)))


def _merge() -> None:
    """Merge what is enabled. systemd-sysext merges nothing at all when one
    image does not open; then the images that do not are left out of this
    merge, and said, and the rest merges. They stay enabled."""
    _put_back()
    merge = ("systemd-sysext", "merge", "--no-reload")
    try:
        run(*merge, timeout=300)
        return
    except EngineError:
        pass   # which image it is, systemd-sysext says only in words
    left_out = []
    try:
        for image in (image for folder in EXTENSION_DIRS for image in sorted(folder.glob("*.raw"))):
            if run("systemd-dissect", "--json=short", "--no-pager", str(image), check=False, timeout=120).returncode != 0:
                os.rename(image, image.with_name(image.name + ASIDE))
                left_out.append(image.name.removesuffix(".raw"))
        run(*merge, timeout=300)
    finally:
        _put_back()
    print(f"luma-mod-builtin: merged without {', '.join(left_out)}: the image does not open", file=sys.stderr)


def nothing_merged() -> bool:
    """At boot: systemd-sysext.service had something to merge and merged nothing."""
    return any(os.path.lexists(folder) and any(folder.iterdir()) for folder in EXTENSION_DIRS) and not merged_extensions()


def _unmerge() -> None:
    run("systemd-sysext", "unmerge", "--no-reload", timeout=300)


def refresh(remerge: bool = True) -> dict:
    """Unmerge, then merge what is enabled, then rebuild the system caches
    the merged Mods' inputs feed (system_caches.py; one more merge when any
    differ from the base's). Not `systemd-sysext refresh`: systemd 259 lays
    the new overlay over the old one, and the old overlay (with the removed
    image and its loop device) stays referenced; an unmerge first releases it
    wherever nothing still uses it. The managers are reloaded by the caller."""
    record = system_caches.regenerate(merge=_merge, unmerge=_unmerge, remerge=remerge or nothing_merged(),
                                       shipped=shipped_set, stale=unmerged_default_icon_themes)
    if remerge:
        restart_worker_pools()
        restart_polkit()
    return record


def restart_worker_pools() -> None:
    """systemd-userdbd and systemd-nsresourced keep idle worker processes (systemd-userwork,
    systemd-nsresourcework) that load NSS modules and run their own binaries from /usr. A worker that
    started, or loaded a module, while a Mod was merged runs from that merge's /usr overlay, which an
    unmerge only detaches: the overlay, the Mod image's file system and the loop device under it stay
    until the worker exits, and an idle pool keeps its workers. Both services are socket-activated and
    hold no state, so a restart after every merge change moves their workers onto the /usr merged now."""
    run("systemctl", "try-restart", *WORKER_POOLS, check=False, timeout=120)


def polkit_files(root: Path) -> set[tuple[str, str]]:
    found = set()
    for folder in ("actions", "rules.d"):
        try:
            found.update((folder, entry.name) for entry in (root / "usr/share/polkit-1" / folder).iterdir())
        except OSError:
            pass
    return found


def restart_polkit(root: Path = Path("/"), proc: Path = Path("/proc")) -> bool:
    """polkitd has a mount namespace of its own (ProtectSystem=strict), where the /usr of its start stays on top
    of every later merge: the actions a Mod brings don't exist for it, and KDE's power helpers then never answer.
    A reload reads the same old /usr. Restarted only when its files differ from the merged ones; the sessions'
    agents register again by themselves."""
    pid = (run("systemctl", "show", "polkit.service", "-p", "MainPID", "--value", check=False).stdout or "").strip()
    if not pid.isdigit() or pid == "0" or polkit_files(proc / pid / "root") == polkit_files(root):
        return False
    run("systemctl", "try-restart", "polkit.service", check=False, timeout=60)
    return True


def image_loops(path: Path) -> list[str]:
    """Loop devices whose backing file is PATH (matched by device and inode, as losetup -j does: the
    kernel names the backing file by the path the opener saw, which differs in systemd-sysext's namespace)."""
    try:
        result = run("losetup", "--noheadings", "--output", "NAME", "--associated", str(path), check=False)
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.strip() for line in (result.stdout or "").splitlines() if line.strip()]


def release_image(path: Path, wait: float = 15.0) -> list[str]:
    """Wait (at most WAIT seconds) until no loop device backs PATH; the loops still attached then."""
    deadline = time.monotonic() + wait
    while True:
        loops = image_loops(path)
        if not loops or time.monotonic() >= deadline:
            return loops
        time.sleep(0.5)


def detached_processes(limit: int = 20) -> list[str]:
    """Processes whose program is on a /usr no longer mounted (an unmerged overlay): what can keep an
    unmerged image's loop device attached."""
    found = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            exe = os.readlink(proc / "exe")
            if exe.startswith("/usr/") and not exe.endswith(" (deleted)"):
                continue
            comm = (proc / "comm").read_text().strip()
        except OSError:
            continue
        found.append(f"{proc.name}:{comm}:{exe}")
        if len(found) >= limit:
            break
    return found


def park_image(path: Path, name: str) -> Path | None:
    """Move an image a loop device still backs out of the delivered set, so the Mod reads as off and its
    space stays visible; free_parked deletes it once nothing backs it (at the next transaction or boot)."""
    if not path.is_file():
        return None
    PARKED.mkdir(mode=0o700, parents=True, exist_ok=True)
    target = PARKED / f"{name}.raw"
    serial = 1
    while os.path.lexists(target):
        serial += 1
        target = PARKED / f"{name}.{serial}.raw"
    os.rename(path, target)
    return target


def forget_pause(name: str) -> None:
    (PAUSED / f"{name}.json").unlink(missing_ok=True)
    try:
        PAUSED.rmdir()
    except OSError:
        pass  # missing, or another Mod is paused


def watch_parked() -> None:
    """Free a parked image once its last holder is gone (luma-mod-free.timer looks every few minutes and
    ends with the last image), not only at the next change or boot."""
    run("systemctl", "start", "--no-block", FREE_TIMER, check=False)


def free_parked() -> list[str]:
    """Delete the parked images no loop device backs any more; the ones still backed stay."""
    freed = []
    try:
        entries = sorted(PARKED.iterdir())
    except OSError:
        return freed
    for entry in entries:
        if entry.is_file() and not entry.is_symlink() and not image_loops(entry):
            entry.unlink(missing_ok=True)
            freed.append(entry.name)
    try:
        PARKED.rmdir()
    except OSError:
        pass
    return freed


def unmerged_default_icon_themes() -> set[str]:
    """Icon themes whose base cache lists a default-enabled Mod's icons while
    that Mod is not merged (system_caches.icons rebuilds them)."""
    merged, themes = merged_extensions(), set()
    for name in names():
        try:
            manifest = load(name)
        except (EngineError, OSError, ValueError):
            continue
        if not manifest.get("default_enabled") or name in merged:
            continue
        for entry in layer(manifest).get("files", []):
            parts = str(entry.get("path", "")).split("/") if isinstance(entry, dict) else []
            if parts[:4] == ["", "usr", "share", "icons"] and len(parts) > 5 and entry.get("type") != "directory":
                themes.add(parts[4])
    return themes


def shipped_set() -> bool:
    """Whether exactly the image's default-enabled built-in Mods are merged,
    each from its own image: the set the image's caches were composed with
    (the Mods' files are moved into their layers after the compose), so the
    base's caches already fit and none are rebuilt. A removed default Mod or
    any other extension needs rebuilt caches. Only the image's own manifests
    say what it was composed with: a desktop the OS merely offers has none
    here (names() lists it, load() refuses it)."""
    defaults = {}
    for name in sorted(path.stem for path in BUILTIN.glob("*.json") if valid_name(path.stem)):
        try:
            manifest = load(name)
        except (EngineError, OSError, ValueError):
            return False
        if manifest.get("default_enabled"):
            defaults[name] = manifest
    if merged_extensions() != set(defaults):
        return False
    for manifest in defaults.values():
        link = Path(layer(manifest)["enable"])
        try:
            if os.path.realpath(link) != os.path.realpath(layer(manifest)["path"]):
                return False
        except OSError:
            return False
    return True


def set_link(manifest: dict, present: bool) -> None:
    link = Path(layer(manifest)["enable"])
    if present and not os.path.lexists(link):
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(layer(manifest)["path"], link)
    elif not present and os.path.lexists(link):
        link.unlink()


def _start_wanted(pairs: list[tuple[str, str]], scope: tuple[str, ...] = ()) -> None:
    """Start each unit whose target is active and which is not running. Never
    start the target itself: an active target started again also starts the
    base units it wants that are inactive on purpose (plymouth-quit.service
    and getty@tty1.service conflict with gdm.service: the session ends)."""
    if not pairs:
        return
    targets = sorted({target for target, _unit in pairs})
    states = dict(zip(targets, run("systemctl", *scope, "is-active", *targets, check=False).stdout.split()))
    units = list(dict.fromkeys(unit for target, unit in pairs if states.get(target) == "active"))
    if not units:
        return
    unit_states = run("systemctl", *scope, "is-active", *units, check=False).stdout.split()
    idle = [unit for unit, state in zip(units, unit_states) if state in {"inactive", "failed"}]
    if idle:
        run("systemctl", *scope, "start", "--no-block", *idle, check=False)


def start_units(manifest: dict, active: dict | None = None) -> None:
    """Start what the merged layer enables (its vendor .wants), then anything
    that was running before."""
    wanted = wanted_units(manifest)
    _start_wanted(wanted["system"])
    for user in user_managers():
        # The layer's user-tmpfiles.d entries (systemd-tmpfiles-setup.service
        # refuses a manual restart), run by that person's own manager.
        run("systemd-run", *_user(user), "--wait", "--quiet", "--collect",
            "systemd-tmpfiles", "--user", "--create", check=False, timeout=120)
        _start_wanted(wanted["user"], _user(user))
    if active:
        if active.get("system"):
            run("systemctl", "start", "--no-block", *active["system"], check=False)
        for user, units in active.get("user", {}).items():
            if units:
                run("systemctl", "--user", f"--machine={user}@.host", "start", "--no-block", *units, check=False)


def _open_home_dir(user: pwd.struct_passwd, relative: str, create: bool) -> int | None:
    """A directory under a home, opened component by component without
    following symlinks and owned by that person (or created for them)."""
    descriptor = os.open(user.pw_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        if os.fstat(descriptor).st_uid != user.pw_uid:
            return None
        for part in Path(relative).parts:
            try:
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    return None
                os.mkdir(part, 0o700, dir_fd=descriptor)
                os.chown(part, user.pw_uid, user.pw_gid, dir_fd=descriptor, follow_symlinks=False)
                child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
            if os.fstat(descriptor).st_uid != user.pw_uid:
                return None
        result, descriptor = descriptor, -1
        return result
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def move_launchers(manifest: dict, name: str, park: bool) -> list[str]:
    """Park the person's launchers for the Mod's apps (so nothing dangles in
    the app grid) or bring them back."""
    patterns = manifest.get("user_launchers", [])
    moved = []
    if not patterns:
        return moved
    for user in homes():
        applications = _open_home_dir(user, ".local/share/applications", create=False)
        if park and applications is not None and not any(
                fnmatch.fnmatchcase(entry, pattern) for entry in os.listdir(applications) for pattern in patterns):
            # Nothing to park: create no kept directory in this home.
            os.close(applications)
            continue
        if not park and applications is None:
            applications = _open_home_dir(user, ".local/share/applications", create=True)
        kept = _open_home_dir(user, f"{KEPT}/{name}/applications", create=park)
        try:
            if applications is None or kept is None:
                continue
            source, target = (applications, kept) if park else (kept, applications)
            for entry in os.listdir(source):
                if not any(fnmatch.fnmatchcase(entry, pattern) for pattern in patterns):
                    continue
                info = os.stat(entry, dir_fd=source, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != user.pw_uid:
                    continue
                os.rename(entry, entry, src_dir_fd=source, dst_dir_fd=target)
                moved.append(f"{user.pw_name}:{entry}")
        finally:
            for descriptor in (applications, kept):
                if descriptor is not None:
                    os.close(descriptor)
    return moved


def delete_user_data(manifest: dict, name: str) -> None:
    for user in homes():
        for relative in [*manifest.get("user_data", []), f"{KEPT}/{name}"]:
            parent = _open_home_dir(user, str(Path(relative).parent), create=False)
            if parent is None:
                continue
            try:
                leaf = Path(relative).name
                try:
                    info = os.stat(leaf, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    shutil.rmtree(leaf, dir_fd=parent)
                else:
                    os.unlink(leaf, dir_fd=parent)
            finally:
                os.close(parent)
        # The kept tree (.local/share/luma/mods/kept) is the engine's own: drop
        # whatever of it is left empty.
        for relative in (".local/share/luma/mods", ".local/share/luma"):
            parent = _open_home_dir(user, relative, create=False)
            if parent is None:
                break
            try:
                os.rmdir("kept" if relative.endswith("mods") else "mods", dir_fd=parent)
            except OSError:
                break
            finally:
                os.close(parent)


def data_ready(manifest: dict) -> bool:
    for data in manifest.get("data", []):
        current = Path(data["checkout"]) / "current"
        if not current.is_dir():
            return False
        names = {item["name"] for item in data["files"]}
        if not names <= set(os.listdir(current)):
            return False
    return True


def data_ref(manifest: dict, name: str) -> dict:
    refs = {}
    for data in manifest.get("data", []):
        ref = f"luma-mod/{name}/{data['name']}"
        result = run("ostree", "--repo=/sysroot/ostree/repo", "rev-parse", ref, check=False)
        refs[ref] = result.stdout.strip() if result.returncode == 0 else ""
    return refs


# ── Health ───────────────────────────────────────────────────────────────

def base_health() -> list[str]:
    problems = []
    if GREENBOOT_REQUIRED.is_dir():
        for check in sorted(GREENBOOT_REQUIRED.glob("*.sh")):
            # Outside a trial boot Luma's checks report a failure without
            # failing (luma_check_failed); here a reported failure counts.
            result = subprocess.run(["/usr/bin/bash", str(check)], capture_output=True, text=True, check=False,
                                    timeout=150, env={**ENV, "LUMA_HEALTH_SHELL_TIMEOUT": "60"})
            output = (result.stderr + result.stdout).strip()
            if result.returncode != 0 or "luma health check (not a trial boot, not enforced)" in output:
                problems.append(f"{check.name}: {output[-200:]}")
    failed = run("systemctl", "is-system-running", check=False).stdout.strip()
    if failed not in {"running", "degraded", "starting"}:
        problems.append(f"system state {failed}")
    return problems


def activatable(user: str | None) -> set[str]:
    args = ["busctl", "--json=short", "list", "--activatable"]
    if user:
        args[1:1] = ["--user", f"--machine={user}@.host"]
    result = run(*args, check=False)
    try:
        return {item.get("name", "") for item in json.loads(result.stdout or "[]")}
    except json.JSONDecodeError:
        return set()


def shared_with_merged(name: str) -> set[str]:
    """Paths the layers of the other merged Mods ship too (desktop Mods share libraries such as
    libqalculate and ibus-ui-gtk3): they stay on the system, from those layers, once this one is unmerged."""
    merged = merged_extensions() - {name}
    paths: set[str] = set()
    for other in names():
        if other == name or other not in merged:
            continue
        try:
            manifest = load(other)
        except (EngineError, OSError, ValueError):
            continue
        paths.update(entry["path"] for entry in layer(manifest).get("files", []) if entry.get("type") != "directory")
    return paths


#: What two Mods' records must agree on for a path both ship to be one shared file: the same bytes, owner,
#: mode and link target, from the same package build (engine-manifest.py records them).
SAME_FILE = ("type", "mode", "uid", "gid", "sha256", "target", "package")


def _content_recorded(entries) -> bool:
    """Whether a record lists its files' content (records built before the shared-path rule do not)."""
    return any(entry.get("type") == "file" and entry.get("sha256") for entry in entries)


def same_file(first: dict, second: dict) -> bool:
    if first.get("type") == "directory" and second.get("type") == "directory":
        return True
    if not first.get("package") or (first.get("type") == "file" and not first.get("sha256")):
        return False
    return all(first.get(key) == second.get(key) for key in SAME_FILE)


def layer_conflicts(manifest: dict, name: str) -> tuple[list[str], list[str]]:
    """Rule 3 for desktop Mods, before anything changes: a path this layer and an enabled desktop Mod's
    layer both ship conflicts, unless it is the same file in both (same_file: Plasma Mobile and KDE Plasma
    carry the same kwin build). Each layer stays whole, so turning either off is exact. Returns the other
    Mods' short titles and the paths. A record without content (built before this rule) is not compared:
    those layers already share libraries, as they did before."""
    mine = {entry["path"]: entry for entry in layer(manifest).get("files", [])}
    if not _content_recorded(mine.values()):
        return [], []
    titles, clashes = [], []
    for other in names():
        if other == name:
            continue
        try:
            theirs = load(other)
        except (EngineError, OSError, ValueError):
            continue
        if not is_desktop(theirs) or not enabled(theirs) or held(theirs):
            continue
        entries = layer(theirs).get("files", [])
        if not _content_recorded(entries):
            continue
        found = [entry["path"] for entry in entries
                 if entry.get("path") in mine and not same_file(mine[entry["path"]], entry)]
        if found:
            titles.append(short_title(theirs))
            clashes += [f"{path} ({other})" for path in sorted(found)[:20]]
    return titles, clashes


def unit_states(user: str, units: list[str]):
    """What USER's service manager says of UNITS; None when it is gone.

    The login screen's account and its manager go away seconds after a
    sign-in, also between the list of managers and the question to one of
    them ("Unknown user"). Only a manager that is still there owes an answer.
    """
    for wait in (0.5, 1, 2, None):
        states = run("systemctl", *_user(user), "show", "-P", "LoadState", *units, check=False)
        if states.returncode == 0:
            return states
        if user not in user_managers():
            return None
        if wait:
            time.sleep(wait)
    return states


def removal_health(manifest: dict, name: str) -> list[str]:
    problems = []
    if name in merged_extensions():
        problems.append("the extension is still merged")
    shared = set(manifest.get("shared_with_base", [])) | shared_with_merged(name)
    for entry in layer(manifest).get("files", []):
        path = entry["path"]
        if entry.get("type") != "directory" and path.startswith("/usr/") and path not in shared \
                and not path.startswith("/usr/lib/extension-release.d/") and os.path.lexists(path):
            problems.append(f"{path} is still on the system")
            break
    # A unit or D-Bus service file another merged layer ships too stays on the system, loaded and
    # activatable from that layer (Plasma Mobile and KDE Plasma ship the same plasma-*.service).
    units = {scope: [unit for unit in found if f"/usr/lib/systemd/{scope}/{unit}" not in shared]
             for scope, found in mod_units(manifest).items()}
    loaded = []
    system = asked_units(units["system"])
    if system:
        run("systemctl", "reset-failed", *system, check=False)
        states = run("systemctl", "show", "-P", "LoadState", *system, check=False).stdout.split()
        loaded += [unit for unit, state in zip(system, states) if state != "not-found"]
    for user in user_managers():
        # A user manager that still has a unit loaded would start it again
        # (graphical-session.target) and fail to exec it: 203/EXEC, restarting.
        asked = asked_units(units["user"], _user(user))
        if not asked:
            continue
        run("systemctl", *_user(user), "reset-failed", *asked, check=False)
        states = unit_states(user, asked)
        if states is None:
            continue
        if states.returncode != 0:
            loaded.append(f"the service manager of {user} did not answer")
            continue
        # luma-hold puts units of its own into the person's runtime directory, one of them under a name the
        # Hyprland Mod has too (hyprland-session.target): that one stays, and it is not the Mod's.
        loaded += [f"{unit} ({user})" for unit, state in zip(asked, states.stdout.split())
                   if state != "not-found" and not run(
                       "systemctl", *_user(user), "show", "-P", "FragmentPath", unit,
                       check=False).stdout.startswith("/run/user/")]
    if loaded:
        problems.append("units still loaded: " + ", ".join(loaded))
    names = set(manifest.get("dbus_names", [])) - {
        Path(path).stem for path in shared if path.startswith("/usr/share/dbus-1/") and path.endswith(".service")}
    if names:
        left = names & activatable(None)
        for user in user_managers():
            left |= names & activatable(user)
        if left:
            problems.append("D-Bus names still activatable: " + ", ".join(sorted(left)))
    running = [entry for entry in layer_processes(manifest) if entry.split(":", 1)[1] not in shared]
    if running:
        problems.append("still running: " + ", ".join(running[:5]))
    return problems + system_caches.problems() + base_health()


def install_health(manifest: dict, name: str) -> list[str]:
    problems = []
    if name not in merged_extensions():
        problems.append("the extension is not merged")
    for entry in layer(manifest).get("files", []):
        if entry.get("type") == "file" and entry["path"].startswith("/usr/") \
                and not os.path.lexists(entry["path"]):
            problems.append(f"{entry['path']} is missing")
            break
    system = asked_units(mod_units(manifest)["system"])
    if system:
        states = run("systemctl", "show", "-P", "LoadState", *system, check=False).stdout.split()
        broken = [unit for unit, state in zip(system, states) if state != "loaded"]
        if broken:
            problems.append("units not loadable: " + ", ".join(broken))
    if not data_ready(manifest):
        problems.append("the Mod's data is not ready")
    return problems + system_caches.problems() + base_health()


# ── Transactions ─────────────────────────────────────────────────────────

def booted_checksum() -> str:
    status = json.loads(run("rpm-ostree", "status", "--json").stdout)
    booted = [item for item in status.get("deployments", []) if item.get("booted")]
    if len(booted) != 1:
        raise EngineError("Luma could not tell which system is running")
    return booted[0]["checksum"]


def os_commit() -> str:
    """The OS commit the running deployment is built from: a device kernel or other layered package makes the
    deployment's own checksum a local commit, while desktop Mod builds name the published one."""
    status = json.loads(run("rpm-ostree", "status", "--json").stdout)
    booted = [item for item in status.get("deployments", []) if item.get("booted")]
    if len(booted) != 1:
        raise EngineError("Luma could not tell which system is running")
    return booted[0].get("base-checksum") or booted[0]["checksum"]


def snapshot(manifest: dict, name: str) -> dict:
    return {"enabled": enabled(manifest), "merged": sorted(merged_extensions()),
            "units": active_units(manifest), "data_refs": data_ref(manifest, name)}


def drop_download(name: str) -> None:
    try:
        mod_refs.drop(name, DELIVERED)
    except mod_refs.RefError as error:
        raise EngineError(str(error)) from error


def fetch_download(journal: Journal, manifest: dict) -> dict:
    """Turning on a desktop Mod the OS offers: download the build for the running OS commit unless the one
    here is it. A held layer (built for another commit) is not merged, so it is unlinked and replaced."""
    record, name = journal.record, journal.record["mod"]
    if not offered_only(manifest) and not held(manifest):
        return manifest
    journal.phase("downloading", 1)
    if not offered_only(manifest):
        set_link(manifest, False)
        record["unheld"] = True
    remote, os_ref, _ = mod_refs_origin()
    try:
        result = mod_refs.fetch(name, remote, os_ref, os_commit(), DELIVERED)
    except mod_refs.RefError as error:
        raise EngineError(str(error)) from error
    record["fetched"] = {"ref": result["ref"], "commit": result["commit"], "size": result["size"]}
    journal.save()
    return load(name)


def mod_refs_origin() -> tuple[str, str, list[str]]:
    from . import data_refs
    try:
        return data_refs.booted_origin()
    except data_refs.DataError as error:
        raise EngineError("Luma could not tell where its updates come from") from error


def data_tool(*args: str, timeout: int = 3600) -> None:
    run(DATA_TOOL, *args, timeout=timeout)


def _restore(journal: Journal, manifest: dict, name: str) -> None:
    """Back to the snapshot: link, merge, launchers, data ref, units."""
    shot = journal.record["snapshot"]
    action = journal.record["action"]
    if action == "remove":
        set_link(manifest, True)
        if journal.record.get("launchers_moved"):
            move_launchers(manifest, name, park=False)
    else:
        stop_units(manifest) if name in merged_extensions() else None
        set_link(manifest, False)
        if journal.record.get("launchers_moved"):
            move_launchers(manifest, name, park=True)
    refresh()
    reload_managers()
    if action == "remove":
        start_units(manifest, shot.get("units"))
    elif journal.record.get("fetched"):
        drop_download(name)
    elif not journal.record.get("drill"):
        # Drop only what this transaction fetched: refs that did not exist.
        fresh = [ref for ref, commit in shot.get("data_refs", {}).items() if not commit]
        if fresh and manifest.get("data"):
            data_tool("drop-data", name)
    expected = set(shot["merged"])
    if merged_extensions() != expected:
        raise EngineError(f"rollback left extensions {sorted(merged_extensions())}, expected {sorted(expected)}")


def execute(journal: Journal) -> dict:
    record = journal.record
    name, action = record["mod"], record["action"]
    manifest = load(name)
    try:
        undeclared = undeclared_files(manifest)
        if undeclared:
            raise EngineError(f"the Mod's layer holds files it does not declare: {', '.join(undeclared[:3])}")
        if action == "remove":
            journal.phase("stopping", 1)
            stop_units(manifest)
            record["launchers_moved"] = move_launchers(manifest, name, park=True)
            journal.phase("unmerging", 2)
            set_link(manifest, False)
            refresh()
            reload_managers()
            journal.phase("checking", 3)
            problems = removal_health(manifest, name)
        else:
            journal.phase("linking", 1)
            set_link(manifest, True)
            if manifest.get("data"):
                data_tool("ensure", name)
            journal.phase("merging", 2)
            refresh()
            reload_managers()
            journal.phase("starting", 3)
            start_units(manifest)
            record["launchers_moved"] = move_launchers(manifest, name, park=False)
            journal.phase("checking", 4)
            problems = install_health(manifest, name)
        if problems:
            record["problems"] = problems
            raise EngineError("Luma found a problem after the change: " + problems[0])
        journal.phase("committed")
    except Exception as error:  # noqa: BLE001 -- every failure before the commit point rolls back
        record["error"] = str(error)
        journal.phase("rolling-back")
        try:
            _restore(journal, manifest, name)
            record["result"] = "rolled-back"
            record["message"] = _plain(action, error, manifest) + " Nothing was changed."
        except Exception as second:  # noqa: BLE001
            record["result"] = "failed"
            record["rollback_error"] = str(second)
            record["message"] = (_plain(action, error, manifest) + " Luma could not put everything back; "
                                 "restart the computer to finish restoring it.")
        record["finished"] = _now()
        journal.save()
        return record
    finish(journal, manifest)
    return record


def forget_sessions(manifest: dict) -> list[str]:
    """A desktop Mod that is off can't be anyone's saved session: the display manager would sign them in
    to a session that is gone. Each person whose saved session (AccountsService Session or XSession) is
    one of the Mod's goes back to the default, Prairie."""
    keys = {Path(path).stem.casefold() for path in manifest.get("desktop", {}).get("sessions", [])}
    forgotten = []
    accounts = ("org.freedesktop.Accounts", "/org/freedesktop/Accounts", "org.freedesktop.Accounts")
    for user in homes():
        if user.pw_uid == 0:
            continue
        found = run("busctl", "--json=short", "call", *accounts, "FindUserById", "x", str(user.pw_uid), check=False)
        try:
            path = json.loads(found.stdout)["data"][0]
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        for prop, method in (("Session", "SetSession"), ("XSession", "SetXSession")):
            value = run("busctl", "--json=short", "get-property", accounts[0], path,
                        "org.freedesktop.Accounts.User", prop, check=False)
            try:
                saved = json.loads(value.stdout)["data"]
            except (ValueError, KeyError, TypeError):
                continue
            if isinstance(saved, str) and saved.casefold() in keys:
                run("busctl", "call", accounts[0], path, "org.freedesktop.Accounts.User", method, "s", "",
                    check=False)
                forgotten.append(f"{user.pw_name}:{saved}")
    return forgotten


def finish(journal: Journal, manifest: dict) -> None:
    """After the commit point: free the data (and the person's data if asked)."""
    record = journal.record
    name = record["mod"]
    if record["action"] == "remove" and not record.get("drill"):
        journal.phase("freeing", 4)
        if is_desktop(manifest):
            record["sessions_forgotten"] = forget_sessions(manifest)
            if record.get("pause"):
                # Paused (session_trial.py): off and gone from sign-in, its download kept, so turning it on
                # again tries it again without a download.
                _write_json(PAUSED / f"{name}.json", {"mod": name, "since": _now(),
                                                       "reason": str(record.get("reason", ""))})
            elif mod_refs.offer(name) or mod_refs.fetched(name):
                # A downloaded desktop goes completely; turning it on again downloads it again. Its image is
                # deleted only once no loop device backs it: deleting it under an attached loop would hide
                # its space until the loop went (a reboot), so an image still backed is parked instead.
                image = Path(layer(manifest)["path"])
                held = release_image(image)
                if held:
                    record["image_held"] = {"loops": held, "processes": detached_processes()}
                    record["image_parked"] = str(park_image(image, name))
                    watch_parked()
                drop_download(name)
        if manifest.get("data") or record.get("delete_data"):
            data_tool("drop-data", name, *(["--delete-data"] if record.get("delete_data") else []))
        if record.get("delete_data"):
            delete_user_data(manifest, name)
    if record["action"] == "reinstall" and is_desktop(manifest) and not record.get("drill"):
        forget_pause(name)
        from . import session_trial
        session_trial.arm(name)
    elif record["action"] == "remove" and is_desktop(manifest) and not record.get("pause") and not record.get("drill"):
        # Off: nothing of its sign-in trial stays (a pause keeps its count; turning on arms it again).
        from . import session_trial
        session_trial.disarm(name)
    record["result"], record["step"], record["progress"] = "done", "Done", 1.0
    record["finished"] = _now()
    journal.phase("done")


def _plain(action: str, error: Exception, manifest: dict | None = None) -> str:
    manifest = manifest or {"title": "Android on Luma"}
    if is_desktop(manifest):
        verb = "turned off" if action == "remove" else "turned on"
    else:
        verb = "uninstalled" if action == "remove" else "reinstalled"
    title = manifest.get("title") or "The Mod"
    text = str(error).rstrip(".")
    if is_desktop(manifest):
        # The sentence only; the detail (a check's output, a path) stays in the journal.
        text = text.split(": ", 1)[0].rstrip(".")
    if isinstance(error, EngineError) and text and not text.startswith(("systemctl", "systemd", "ostree", "/usr")):
        # Lower case after the colon, but not a name: "Luma found a problem…".
        if not text.startswith(("Luma ", "Android ")):
            text = text[0].lower() + text[1:]
        return f"{title} could not be {verb}: {text}."
    return f"{title} could not be {verb}."


def new_record(name: str, action: str, delete_data: bool, *, drill: bool = False,
               manifest: dict | None = None, pause: str = "") -> dict:
    named = steps(manifest, action) if manifest else []
    record = {"schema": TRANSACTION_SCHEMA, "id": uuid.uuid4().hex, "mod": name, "action": action,
              "delete_data": bool(delete_data and action == "remove"), "drill": drill,
              "result": "running", "message": "", "step": REMOVE_STEPS[0] if action == "remove" else REINSTALL_STEPS[0],
              "progress": 0.0, "started": _now(), "booted": "", "phase": "prepared"}
    if named:
        record["steps"] = named
    if pause and action == "remove":
        record["pause"], record["reason"] = True, pause
    return record


def drill_ready(booted: str) -> bool:
    try:
        record = _read_json(DRILL_RECORD)
    except (EngineError, ValueError):
        return False
    return bool(record) and record.get("schema") == DRILL_SCHEMA and record.get("result") == "pass" \
        and record.get("booted") == booted


def drill(booted: str) -> dict:
    """Forced-failure rollback drill on the drill extension: merge, fail after
    the merge, roll back, prove the previous state is back exactly."""
    manifest = json.loads(DRILL_MANIFEST.read_text())
    name = manifest["name"]
    if enabled(manifest):
        # The computer went off in the middle of the last one, and nobody else ever links it.
        set_link(manifest, False)
        refresh()
    before = {"merged": sorted(merged_extensions()), "enabled": enabled(manifest),
              "etc_extensions": sorted(os.listdir("/etc/extensions")) if os.path.isdir("/etc/extensions") else []}
    marker = next(entry["path"] for entry in layer(manifest)["files"] if entry.get("type") == "file"
                  and not entry["path"].startswith("/usr/lib/extension-release.d/"))
    checks = []
    if before["enabled"] or name in before["merged"]:
        raise EngineError("the drill extension is already enabled")
    journal = Journal(new_record(name, "reinstall", False, drill=True))
    journal.record["snapshot"] = {"enabled": False, "merged": before["merged"], "units": {}, "data_refs": {}}
    os.environ["LUMA_MOD_INJECT"] = f"{name}:checking"
    try:
        original_phase = journal.phase

        def phase(value, index=None):
            if value == "checking":
                checks.append(["merged-during-drill", name in merged_extensions() and os.path.exists(marker)])
            original_phase(value, index)
        journal.phase = phase  # type: ignore[method-assign]
        execute(journal)
    finally:
        os.environ.pop("LUMA_MOD_INJECT", None)
    after = {"merged": sorted(merged_extensions()), "enabled": enabled(manifest),
             "etc_extensions": sorted(os.listdir("/etc/extensions")) if os.path.isdir("/etc/extensions") else []}
    if not checks:
        checks.append(["merged-during-drill", False])
    checks += [["failed-where-injected", journal.record.get("error", "").startswith("forced failure")],
               ["rolled-back", journal.record["result"] == "rolled-back"],
               ["state-identical", after == before], ["marker-gone", not os.path.exists(marker)]]
    record = {"schema": DRILL_SCHEMA, "booted": booted, "at": _now(),
              "result": "pass" if all(ok for _, ok in checks) else "fail",
              "checks": checks, "error": journal.record.get("error", ""), "before": before, "after": after, "phases": journal.record.get("phases", [])}
    _write_json(DRILL_RECORD, record)
    return record


def transact(name: str, action: str, delete_data: bool = False, transaction_id: str = "", pause: str = "") -> dict:
    STATE.mkdir(mode=0o755, parents=True, exist_ok=True)
    with open(LOCK, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        recover()
        manifest = load_or_offer(name) if action == "reinstall" else load(name)
        record = new_record(name, action, delete_data, manifest=manifest, pause=pause)
        if transaction_id:
            record["id"] = transaction_id
        journal = Journal(record)
        journal.save()
        try:
            REQUEST.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            if action == "reinstall" and is_desktop(manifest) and (offered_only(manifest) or held(manifest)):
                record["booted"] = booted_checksum()
                manifest = fetch_download(journal, manifest)
            if action == "remove" and not pause and is_desktop(manifest) and not enabled(manifest) \
                    and paused(name):
                # A paused desktop is off already: turning it off drops its download.
                if mod_refs.offer(name) or mod_refs.fetched(name):
                    drop_download(name)
                forget_pause(name)
                from . import session_trial
                session_trial.disarm(name)
                record.update(result="done", step="Done", progress=1.0, phase="done", finished=_now())
                journal.save()
                return record
            if (action == "remove") != enabled(manifest):
                done = ("off" if action == "remove" else "on") if is_desktop(manifest) else \
                    ("removed" if action == "remove" else "installed")
                raise EngineError(f"{manifest.get('title', name)} is already {done}")
            if action == "remove" and is_desktop(manifest) and desktop_sessions(manifest):
                # Its session would lose the files it runs from: switch to another desktop first.
                raise EngineError(f"someone is using it right now. Sign out of {short_title(manifest)} first")
            if action == "reinstall" and is_desktop(manifest):
                others, clashes = layer_conflicts(manifest, name)
                if clashes:
                    record["problems"] = clashes
                    raise EngineError(f"it shares files with {others[0]} that are not the same. "
                                      f"Turn off {others[0]} first")
            record["booted"] = booted_checksum()
            if action == "reinstall":
                problems = base_problems(manifest, record["booted"])
                if problems:
                    record["problems"] = problems
                    raise EngineError("the Mod would change Luma's own files: " + layer_guard.summary(problems))
            if not drill_ready(record["booted"]):
                result = drill(record["booted"])
                if result["result"] != "pass":
                    raise EngineError("Luma could not prove it can undo this change, so it made none")
            record["snapshot"] = snapshot(manifest, name)
            journal.phase("prepared")
        except Exception as error:  # noqa: BLE001 -- nothing changed yet
            try:
                if record.get("fetched"):
                    drop_download(name)
                elif record.get("unheld"):
                    set_link(manifest, True)
            except (EngineError, OSError):
                pass
            record.update(result="failed", message=_plain(action, error, manifest) + " Nothing was changed.",
                          error=str(error), finished=_now())
            journal.save()
            return record
        return execute(journal)


def recover() -> str:
    """An interrupted transaction: roll back before the commit, finish after."""
    free_parked()
    record = read_journal()
    if not record or record.get("result") != "running":
        return "none"
    journal = Journal(record)
    if "snapshot" not in record and record.get("phase") not in {"committed", "freeing"}:
        if record.get("phase") == "downloading" or record.get("fetched"):
            # Interrupted while downloading: nothing was linked or merged; the partial download goes.
            drop_download(record["mod"])
        record.update(result="failed", message="The change was interrupted before it started. Nothing was changed.",
                      finished=_now())
        journal.save()
        return "cancelled"
    manifest = load(record["mod"])
    if record.get("phase") in {"committed", "freeing"}:
        finish(journal, manifest)
        return "finished"
    if "snapshot" not in record:
        record.update(result="failed", message="The change was interrupted before it started. Nothing was changed.",
                      finished=_now())
        journal.save()
        return "cancelled"
    record["error"] = f"interrupted at {record.get('phase')}"
    _restore(journal, manifest, record["mod"])
    record.update(result="rolled-back", finished=_now(),
                  message="The change was interrupted, so Luma put everything back. Nothing was changed.")
    journal.save()
    return "rolled-back"


def recover_early() -> str:
    """At boot, before systemd-sysext merges: put the link back the way the
    snapshot had it, so the boot merges the known-good set. The rest of the
    rollback (launchers, units) runs in `recover` once the system is up."""
    _put_back()
    if DRILL_MANIFEST.is_file():
        # The drill keeps no journal: what it left when the computer went off in the middle goes here.
        set_link(json.loads(DRILL_MANIFEST.read_text()), False)
    record = read_journal()
    if not record or record.get("result") != "running" or "snapshot" not in record:
        return "none"
    if record.get("phase") in {"committed", "freeing", "done"}:
        return "forward"
    set_link(load(record["mod"]), bool(record["snapshot"]["enabled"]))
    return "link-restored"


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="luma-mod-builtin")
    parser.add_argument("command", choices=("list", "desktops", "run", "remove", "reinstall", "on", "off", "recover",
                                            "recover-early", "free", "drill", "health", "refresh", "caches"))
    parser.add_argument("name", nargs="?")
    parser.add_argument("--delete-data", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command not in {"list", "desktops", "health", "recover-early"}:
            STATE.mkdir(mode=0o755, parents=True, exist_ok=True)
        if args.command in {"list", "desktops"}:
            print(json.dumps(listing(desktops=args.command == "desktops"), indent=1))
        elif args.command == "run":
            request = _read_json(REQUEST)
            if not request:
                raise EngineError("no request")
            try:
                result = transact(request["mod"], request["action"], bool(request.get("delete_data")),
                                  str(request.get("id", "")),
                                  pause=str(request.get("reason") or "") if request.get("pause") else "")
            finally:
                REQUEST.unlink(missing_ok=True)
            print(json.dumps(public(result)))
            return 0 if result["result"] == "done" else 1
        elif args.command in {"remove", "reinstall", "on", "off"}:
            # on/off: a desktop Mod's words for reinstall/remove.
            action = {"on": "reinstall", "off": "remove"}.get(args.command, args.command)
            result = transact(args.name, action, args.delete_data)
            print(json.dumps(public(result)))
            return 0 if result["result"] == "done" else 1
        elif args.command == "recover":
            with open(LOCK, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                print(recover())
        elif args.command == "free":
            with open(LOCK, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                freed = free_parked()
                if not PARKED.is_dir():
                    run("systemctl", "stop", "--no-block", FREE_TIMER, check=False)
            print(json.dumps(freed))
        elif args.command in {"refresh", "caches"}:
            # refresh: merge what /etc/extensions enables now, rebuild the
            # caches and reload every manager and bus (for a layer linked or
            # unlinked outside a transaction). caches: at boot, after
            # systemd-sysext.service merged the enabled set.
            with open(LOCK, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                record = refresh(remerge=args.command == "refresh")
                if args.command == "refresh":
                    reload_managers()
            print(json.dumps(record, indent=1))
            return 0 if not record["problems"] else 1
        elif args.command == "recover-early":
            print(recover_early())
        elif args.command == "drill":
            with open(LOCK, "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                result = drill(booted_checksum())
            print(json.dumps(result, indent=1))
            return 0 if result["result"] == "pass" else 1
        elif args.command == "health":
            manifest = load(args.name)
            problems = (install_health if enabled(manifest) else removal_health)(manifest, args.name)
            print(json.dumps({"enabled": enabled(manifest), "problems": problems}, indent=1))
            return 0 if not problems else 1
    except (EngineError, OSError, KeyError, ValueError) as error:
        print(f"luma-mod-builtin: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
