# SPDX-License-Identifier: Apache-2.0
"""Mods delivered as signed OSTree refs on the OS remote (desktop Mods).

The OS commit lists the desktop Mods Luma builds for it: one offer per Mod in
/usr/share/luma/mods/desktops/<name>.json (image/luma-desktop/scripts/
build-mod-layers.py), covered by the OS commit's signature. The nightly
pipeline builds each Mod against the OS commit it publishes and commits the
layer and its record (<name>.raw, <name>.json) on
luma/mods/<major>/<arch>/<name>/<channel>, signed with the OS release key
(scripts/os/export-desktop-mods.sh). Each commit names the OS commit it was
built for (org.projectluma.mod.os-commit); a ref's parents are the builds for
the OS commits before it.

On a device the engine pulls the commit built for the booted OS commit into
its own repository (/var/lib/luma/mods/repo), with the OS remote's URL and
keys, so the network delivers only what the OS release key signed. It checks
the commit out with hard links to /var/lib/luma/mods/available, where the
engine finds the pair (builtin_engine.DELIVERED). Removal deletes the pair,
the ref and every object only it held. A layer built for another OS commit
is never merged: its extension-release carries the OS's SYSEXT_LEVEL, and the
engine shows it as held until the matching build is fetched.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

OFFERS = Path(os.environ.get("LUMA_MODS_OFFERS", "/usr/share/luma/mods/desktops"))
REPO = Path(os.environ.get("LUMA_MODS_REF_REPO", "/var/lib/luma/mods/repo"))
REMOTES = Path(os.environ.get("LUMA_MODS_REMOTES", "/etc/ostree/remotes.d"))
OS_RELEASE = Path(os.environ.get("LUMA_MODS_OS_RELEASE", "/usr/lib/os-release"))
OFFER_SCHEMA = "org.luma.desktop-mod-offer/v1"
LOCAL_REF = "luma-mod/{name}"
META = "org.projectluma.mod."
#: How many of a ref's newest builds are searched for the running OS commit (nightly retention keeps 7).
DEPTH = 8
#: Room left on /var after a download, besides the download itself.
RESERVE = 512 << 20
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"}
NAME_CHARS = set("abcdefghijklmnopqrstuvwxyz0123456789-")


class RefError(RuntimeError):
    """A download that did not work, in words a person can read."""


def run(*args: str, check: bool = True, timeout: int = 3600) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, env=ENV)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RefError(f"{args[0]}: {error}") from None
    if check and result.returncode != 0:
        raise RefError(f"{' '.join(args[:3])}: {(result.stderr or result.stdout).strip()[-400:]}")
    return result


def ostree(*args: str, check: bool = True, timeout: int = 3600) -> subprocess.CompletedProcess:
    return run("ostree", f"--repo={REPO}", *args, check=check, timeout=timeout)


# ── Offers (in the OS commit) ─────────────────────────────────────────────

def offer(name: str) -> dict | None:
    """The OS's offer of desktop Mod NAME, or None when this OS has none."""
    if not name or set(name) - NAME_CHARS or name.startswith("-"):
        return None
    path = OFFERS / f"{name}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ref = data.get("ref") if isinstance(data, dict) else None
    if data.get("schema") != OFFER_SCHEMA or data.get("name") != name or data.get("kind") != "desktop" \
            or not isinstance(ref, str) or not ref.startswith("luma/mods/") or "{channel}" not in ref:
        return None
    return data


def offers() -> list[str]:
    if not OFFERS.is_dir():
        return []
    return sorted(path.stem for path in OFFERS.glob("*.json") if offer(path.stem))


def offer_manifest(name: str) -> dict:
    """What the engine shows of an offered Mod that is not on this computer yet."""
    data = offer(name) or {}
    shown = data.get("presentations")
    return {"name": name, "id": data.get("id", ""), "title": data.get("title", name),
            "summary": data.get("summary", ""), "kind": "desktop", "offered": True,
            "presentations": [item for item in shown if isinstance(item, str)] if isinstance(shown, list) else [],
            "layers": {}, "desktop": {"sessions": [], "desktop_names": []}}


# ── The running OS ────────────────────────────────────────────────────────

def os_release(path: Path | None = None) -> dict:
    values, path = {}, path or OS_RELEASE
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and not key.startswith("#"):
                values[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    return values


def built_for_host(manifest: dict) -> bool:
    """Whether a delivered layer was built for the running OS. A record without "built_for" (a layer put
    there by hand) is taken as it is; systemd-sysext still checks its extension-release."""
    built = manifest.get("built_for")
    if not isinstance(built, dict) or not built.get("image_version"):
        return True
    return built["image_version"] == os_release().get("IMAGE_VERSION")


def published_ref(template: str, os_ref: str) -> str:
    parts = os_ref.split("/")
    if len(parts) < 4 or parts[0] != "luma":
        raise RefError("Luma could not tell which update channel it follows")
    return template.format(major=parts[1], arch=parts[2], channel="/".join(parts[3:]))


# ── The Mods repository ──────────────────────────────────────────────────

def remote_options(remote: str) -> dict:
    """The OS remote's own settings (URL or mirror list, keys, collection), from /etc/ostree/remotes.d."""
    section = f'remote "{remote}"'
    for path in sorted(REMOTES.glob("*.conf")) if REMOTES.is_dir() else ():
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        try:
            parser.read(path, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        if parser.has_section(section):
            options = dict(parser.items(section))
            if options.get("gpg-verify", "true").lower() != "true":
                raise RefError("Luma's update source is not checked with its key, so nothing is downloaded")
            return options
    raise RefError(f"Luma's update source ({remote}) is not set up")


def prepare_repo(remote: str) -> None:
    """A bare repository on /var beside the delivered layers (hard links need one file system), pulling
    from the OS remote with exactly its settings."""
    options = remote_options(remote)
    if not (REPO / "config").is_file():
        REPO.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
        run("ostree", "init", f"--repo={REPO}", "--mode=bare")
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.optionxform = str
    config.read(REPO / "config", encoding="utf-8")
    for section in [name for name in config.sections() if name.startswith("remote ")]:
        config.remove_section(section)
    section = f'remote "{remote}"'
    config.add_section(section)
    for key, value in options.items():
        config.set(section, key, value)
    temporary = REPO / ".config.new"
    with open(temporary, "w", encoding="utf-8") as stream:
        config.write(stream)
    os.replace(temporary, REPO / "config")


def metadata(commit: str, key: str) -> str:
    result = ostree("show", f"--print-metadata-key={key}", commit, check=False)
    return result.stdout.strip().strip("'") if result.returncode == 0 else ""


def find_commit(remote: str, ref: str, name: str, booted: str) -> str:
    """The build of NAME on REF for OS commit BOOTED: the newest builds' commit objects only are fetched
    (each signature checked), then the first whose os-commit is BOOTED."""
    ostree("pull", "--commit-metadata-only", f"--depth={DEPTH - 1}", remote, ref)
    commit = ostree("rev-parse", f"{remote}:{ref}").stdout.strip()
    for _ in range(DEPTH):
        if metadata(commit, META + "name") != name or metadata(commit, META + "kind") != "desktop":
            raise RefError(f"the download on {ref} is not this Mod")
        if metadata(commit, META + "os-commit") == booted:
            return commit
        parent = ostree("rev-parse", f"{commit}^", check=False).stdout.strip()
        if len(parent) != 64:
            break
        commit = parent
    return ""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def check_pair(directory: Path, name: str, delivered: Path) -> dict:
    """The checked-out commit holds exactly NAME.raw and NAME.json, and the record is this Mod's and
    binds the image by its sha256 at its delivered path."""
    found = sorted(entry.name for entry in directory.iterdir())
    if found != [f"{name}.json", f"{name}.raw"]:
        raise RefError(f"the download holds {found}, not {name}'s layer")
    record = json.loads((directory / f"{name}.json").read_text(encoding="utf-8"))
    sysext = record.get("layers", {}).get("sysext", {}) if isinstance(record.get("layers"), dict) else {}
    if record.get("name") != name or record.get("kind") != "desktop" \
            or sysext.get("path") != str(delivered / f"{name}.raw") \
            or sysext.get("sha256") != _sha256(directory / f"{name}.raw"):
        raise RefError("the download does not match its own record")
    return record


def fetch(name: str, remote: str, os_ref: str, booted: str, delivered: Path) -> dict:
    """Download desktop Mod NAME's layer built for OS commit BOOTED and put it at DELIVERED/NAME.{raw,json}.
    Nothing is left behind when it fails."""
    data = offer(name)
    if not data:
        raise RefError("this version of Luma does not offer it")
    ref = published_ref(data["ref"], os_ref)
    prepare_repo(remote)
    staging = delivered / f".fetch-{name}"
    try:
        commit = find_commit(remote, ref, name, booted)
        if not commit:
            raise RefError("there is no download of it for this version of Luma yet. Update Luma and try again")
        size = int(metadata(commit, META + "layer-size") or 0)
        free = shutil.disk_usage(REPO).free
        if size and free < size + RESERVE:
            raise RefError(f"there is not enough free space ({(size + RESERVE) // 1_000_000} MB needed)")
        ostree("pull", remote, commit)
        ostree("refs", "--create", LOCAL_REF.format(name=name), "--force", commit)
        delivered.mkdir(mode=0o755, parents=True, exist_ok=True)
        shutil.rmtree(staging, ignore_errors=True)
        ostree("checkout", "-H", "--require-hardlinks", commit, str(staging))
        record = check_pair(staging, name, delivered)
        # The record goes last: the engine only sees a Mod whose image and record are both there.
        (delivered / f"{name}.json").unlink(missing_ok=True)
        os.replace(staging / f"{name}.raw", delivered / f"{name}.raw")
        os.replace(staging / f"{name}.json", delivered / f"{name}.json")
        staging.rmdir()
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        if not (delivered / f"{name}.json").exists():
            # The remote-tracking ref goes first, or the repository is not empty and stays.
            forget_remote_ref(remote, ref)
            drop(name, delivered)
        raise
    finally:
        forget_remote_ref(remote, ref)
    return {"ref": ref, "commit": commit, "size": size, "built_for": record.get("built_for", {})}


def forget_remote_ref(remote: str, ref: str) -> None:
    """The remote-tracking ref (and the history fetched for the search) would keep objects."""
    if (REPO / "config").is_file():
        ostree("refs", "--delete", f"{remote}:{ref}", check=False)
        ostree("prune", "--refs-only", check=False)


def drop(name: str, delivered: Path) -> None:
    """Remove desktop Mod NAME's download: its pair, its ref and every object only it held. The repository
    goes too once it holds nothing."""
    for suffix in (".json", ".raw"):
        (delivered / f"{name}{suffix}").unlink(missing_ok=True)
    shutil.rmtree(delivered / f".fetch-{name}", ignore_errors=True)
    if not (REPO / "config").is_file():
        return
    ostree("refs", "--delete", LOCAL_REF.format(name=name), check=False)
    ostree("prune", "--refs-only", check=False)
    if not ostree("refs", check=False).stdout.strip():
        shutil.rmtree(REPO, ignore_errors=True)
    try:
        delivered.rmdir()
    except OSError:
        pass


def fetched(name: str) -> bool:
    """Whether NAME's layer came from the Mods repository (as against one put there by hand)."""
    if not (REPO / "config").is_file():
        return False
    return ostree("rev-parse", LOCAL_REF.format(name=name), check=False).returncode == 0
