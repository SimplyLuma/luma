# SPDX-License-Identifier: Apache-2.0
"""Sign-ins of Flatpak apps (ADR-054 §4.1), carried in the "keychain" zone.

A sandboxed app that stores passwords through libsecret keeps them in its
own file (``data/keyrings/default.keyring``), locked with a secret that the
secret portal keeps for that app alone; the host keyring does not let other
clients read it (gnome-keyring 50 hides portal items). So the file itself
can't be opened on another device, and this service can't read the portal's
secret either.

Instead the items are read and written *as the app*: a short helper runs in
the app's own sandbox (``flatpak run --command=python3 <app>``), where
libsecret opens the app's file with the app's own portal secret. On the
receiving device the same helper stores them, so they are encrypted under
that device's portal secret. ``data/keyrings/`` itself never syncs. The
helper runs only when the app is closed and its keyring file changed, or a
newer record arrived. Apps that talk to the host keyring directly are not
covered in Phase 1 (their items belong to the keychain category).

Each sign-in is compared with what this device and the account last had the
same (``had``). Losing one is worse than one that comes back, so a sign-in
that isn't in the keyring was removed here only if

- the keyring was read in full, and its file didn't change meanwhile,
- it is the keyring compared last and not an older copy of it (``_ring``), and
- the sign-in was read from that keyring before, as the account has it now.

Anything else (a new, restored, damaged or closed keyring, a state without
``had``) only ever adds to the account.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .quiet import HELPERS

log = logging.getLogger("luma-connect-sync")
ZONE = "keychain"
MAX_ITEMS = 64
ROUNDS = 4                      # compare, store and read back, with another device writing meanwhile
OLDER = 3                       # earlier contents kept of each sign-in
UNFINISHED = 300                # seconds a comparison that couldn't end is done again without another reason

EXPORT = r"""
import base64, json, sys, gi
gi.require_version("Secret", "1")
from gi.repository import Secret
items = Secret.password_search_sync(None, {}, Secret.SearchFlags.ALL | Secret.SearchFlags.UNLOCK | Secret.SearchFlags.LOAD_SECRETS, None)
out = []
for item in items:
    value = item.retrieve_secret_sync(None)   # a SecretRetrievable in the file backend
    if value is None:
        sys.exit(1)                           # left out, it would look removed
    out.append({"label": item.get_label(), "attributes": dict(item.get_attributes()), "content_type": value.get_content_type() or "text/plain",
                "secret": base64.b64encode(bytes(value.get())).decode(), "modified": item.get_modified()})
print(json.dumps(sorted(out, key=lambda e: sorted(e["attributes"].items()))))
"""

IMPORT = r"""
import base64, json, sys, gi
gi.require_version("Secret", "1")
from gi.repository import Secret
skipped = 0
for entry in json.load(sys.stdin):
    try:
        text = base64.b64decode(entry["secret"]).decode("utf-8")   # libsecret's Python binding takes text
    except UnicodeDecodeError:
        skipped += 1
        continue
    if not Secret.password_store_sync(None, entry["attributes"], Secret.COLLECTION_DEFAULT, entry["label"], text, None):
        sys.exit(1)
print("ok" if not skipped else "ok")
"""


def keyring_file(app: str) -> Path:
    return Path.home() / ".var/app" / app / "data/keyrings/default.keyring"


def uses_portal(app: str) -> bool:
    """Its own keyring file exists and it can't reach the host keyring directly."""
    if not keyring_file(app).is_file():
        return False
    try:
        permissions = subprocess.run(["flatpak", "info", "--show-permissions", app], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "org.freedesktop.secrets" not in permissions


MAX_OUTPUT = 1024 * 1024        # the helper's answer; more is refused (review L6)


def _helper(app: str, code: str, stdin: str = "") -> str:
    # Flatpak names the helper's instance, so the watcher knows exactly which run is ours (quiet.Helpers).
    read_end, write_end = os.pipe()
    HELPERS.begin(app)
    named: list[str] = []

    def instance_id() -> None:
        try:
            with os.fdopen(read_end, "rb") as pipe:
                named.append(pipe.read(256).decode("ascii", "replace").strip())
        except OSError:
            pass
        HELPERS.identify(app, named[0] if named and named[0] else None)

    reader = threading.Thread(target=instance_id, daemon=True, name="helper-id")
    try:
        with tempfile.TemporaryFile() as out:
            try:
                process = subprocess.Popen(["flatpak", "run", f"--instance-id-fd={write_end}", "--command=python3", "--die-with-parent",
                                            app, "-c", code], stdin=subprocess.PIPE, stdout=out, stderr=subprocess.DEVNULL,
                                           pass_fds=(write_end,), env={**os.environ, "LC_ALL": "C.UTF-8"})
            finally:
                os.close(write_end)
                reader.start()
            try:
                process.communicate(stdin.encode(), timeout=120)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                raise
            if process.returncode:
                raise RuntimeError(f"the sign-in helper for {app} failed")
            out.seek(0)
            text = out.read(MAX_OUTPUT + 1)
    finally:
        reader.join(timeout=5)                  # the id arrives at the start; EOF at the latest when the helper ends
    if len(text) > MAX_OUTPUT:
        raise RuntimeError(f"the sign-in helper for {app} said too much")
    lines = text.decode("utf-8", "replace").strip().splitlines()
    return lines[-1] if lines else ""


def read(app: str) -> list[dict[str, object]] | None:
    """None: its keyring didn't open or the helper said nothing, which says nothing about what is in it."""
    try:
        entries = json.loads(_helper(app, EXPORT))
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return None
    whole = isinstance(entries, list) and all(isinstance(entry, dict) and isinstance(entry.get("attributes"), dict)
                                              and isinstance(entry.get("secret"), str) for entry in entries)
    return entries if whole else None


def write(app: str, entries: list[dict[str, object]]) -> None:
    if _helper(app, IMPORT, json.dumps(entries)) != "ok":
        raise RuntimeError(f"the sign-ins of {app} could not be stored")


def fingerprint(entries: list[dict[str, object]]) -> str:
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def _stamp(app: str) -> list[int]:
    try:
        info = keyring_file(app).stat()
        return [info.st_size, info.st_mtime_ns]
    except OSError:
        return []


def _ring(app: str) -> list | None:
    """Which keyring the file is, and how many sign-ins were ever stored in it: the salt and the usage count in the plain
    header of libsecret's file. An app that starts over gets another salt; a copy from a backup that lacks a sign-in
    stored since has a lower count. None: no keyring, or not one in that format."""
    try:
        with keyring_file(app).open("rb") as file:
            head = file.read(512)
    except OSError:
        return None
    if head[:18] != b"GnomeKeyring\n\r\0\n\1\0":
        return None
    head = head[18:]                            # a GVariant (uayutua(a{say}ay)): salt size, salt, iterations, modified, uses
    size = int.from_bytes(head[:4], "little")
    at = (4 + size + 3 & ~3) + 4 + 7 & ~7
    if not 0 < size <= 256 or len(head) < at + 12:
        return None
    return [head[4:4 + size].hex(), int.from_bytes(head[at + 8:at + 12], "little")]


def changed(engine, local, target) -> bool:
    """Cheap: the app's keyring file moved since we last read it."""
    if engine.refuses(ZONE, target.keychain_name):
        return False
    _look_back(local, target)
    if local.get(f"foreign:sign_ins:{target.zone}"):
        return False
    seen = local.get(f"portal:{target.zone}", {})
    return bool(_stamp(target.app)) and seen.get("stamp") != _stamp(target.app)


def _look_back(local, target) -> None:
    """Once after another account was signed in here, the first time the app is listed (AppData.look_back): are its sign-ins
    as this account last had them?"""
    pending = local.get("pending:sign_ins", [])
    if target.app not in pending:
        return
    stamp, base = _stamp(target.app), local.get(f"base:portal:{target.zone}") or {}
    if stamp and stamp == base.get("stamp"):
        local.put(f"portal:{target.zone}", base)
    elif stamp:
        local.put(f"foreign:sign_ins:{target.zone}", {"stamp": None})
    local.put("pending:sign_ins", [app for app in pending if app != target.app])


def _name(entry: dict[str, object]) -> str:
    return hashlib.sha256(json.dumps(entry["attributes"], sort_keys=True).encode()).hexdigest()


def _who(entries: list[dict[str, object]]) -> set[str]:
    return {_name(entry) for entry in entries}


def _open(app: str) -> tuple[dict[str, dict], dict[str, int]] | None:
    """The sign-ins in the app's keyring by name, and when each was stored. None when that can't be told."""
    entries = read(app)
    if entries is None:
        return None
    when = {_name(entry): int(entry.get("modified") or 0) for entry in entries}
    return {_name(entry): {key: value for key, value in entry.items() if key != "modified"} for entry in entries}, when


def _theirs(items: list[dict], had: dict[str, list[str]]) -> dict[str, dict]:
    """The account's sign-ins by name. A version before this one added a second one under the same attributes, maybe the
    contents it still had from before a change: those this device knows as replaced don't count."""
    found: dict[str, dict] = {}
    for entry in items:
        name = _name(entry)
        if name not in found or fingerprint([entry]) not in had.get(name, [])[1:]:
            found[name] = entry
    return found


def _merge(mine: dict, theirs: dict, had: dict[str, list[str]], wrote: dict[str, str], sure: bool, newer) -> dict:
    """One entry for each sign-in, by its attributes. ``had``: each one's fingerprint when this device and the account
    last had the same, and earlier ones; ``wrote``: what was being stored here when it was interrupted; ``sure``: this is
    the keyring these are about; ``newer``: whether one was stored here since. The side that changed counts, this device
    if both did. One that is gone from the account and unchanged here was removed elsewhere; for the other way round see
    the top of this file."""
    merged = {}
    for name in mine.keys() | theirs.keys():
        here, there = (fingerprint([side[name]]) if name in side else None for side in (mine, theirs))
        known = {*had.get(name, [])[:1], wrote.get(name)}
        if here is None:
            if not (sure and [there] == had.get(name, [])[:1]):
                merged[name] = theirs[name]
        elif there is None:
            if here not in known:
                merged[name] = mine[name]
        else:
            merged[name] = mine[name] if here not in known and (sure or newer(name)) else theirs[name]
    return merged


def kept_apart(engine, local, target) -> bool:
    """After another account was signed in here: this app's sign-ins aren't as this account last had them here, so they
    were made meanwhile. They stay in the app; nothing is sent, and nothing stored over them, until they are the
    account's again, or the ones made meanwhile are all gone from the app. A new secret under the same attributes isn't
    enough: an app renews its tokens by itself."""
    if engine.refuses(ZONE, target.keychain_name):
        return True
    _look_back(local, target)
    mark = f"foreign:sign_ins:{target.zone}"
    stamp = _stamp(target.app)
    held = local.get(mark)
    if not held:
        return False
    if not stamp:
        local.delete(mark)                     # the app's sign-ins were deleted here: the account's come back
        return False
    if held["stamp"] != stamp:
        ring = _ring(target.app)
        entries = list((_open(target.app) or ({}, {}))[0].values())
        if _stamp(target.app) != stamp:
            return True                        # the app runs again: at the next quiet point
        here = {fingerprint([entry]) for entry in entries}
        _version, record = engine.get(ZONE, target.keychain_name)
        theirs = {fingerprint([entry]) for entry in (record or {}).get("items") or []}
        apart = _who([entry for entry in entries if fingerprint([entry]) not in theirs])
        if held.get("who") is not None:
            apart &= set(held["who"])
        if here and not apart:
            local.delete(mark)
            if held["stamp"] is None:
                local.delete(f"portal:{target.zone}")
            return False                        # else compared with the last look: what the account changed since is newer
        if here:                                # nothing read is an app that can't be asked now: looked at again
            local.put(mark, {"stamp": stamp, "who": sorted(apart)})
            # What a version before this one goes by: nothing to send, nothing to store.
            local.put(f"portal:{target.zone}", {"stamp": stamp, "applied": fingerprint((record or {}).get("items") or []), "ring": ring,
                                                "had": {_name(entry): [fingerprint([entry])] for entry in entries
                                                        if fingerprint([entry]) in theirs}})
    return True


def publish(engine, local, target) -> None:
    if kept_apart(engine, local, target):
        return
    if changed(engine, local, target) and uses_portal(target.app):
        _compare(engine, local, target)


def unfinished(local) -> bool:
    """A comparison didn't get to its end a moment ago: the app ran again, or its keyring didn't open (after signing in,
    the host's may still be locked). It is done again soon, without another reason."""
    return any(time.time() - since < UNFINISHED for since in local.get("unfinished:sign_ins", {}).values())


def _note(local, app: str, done: bool) -> None:
    since = local.get("unfinished:sign_ins", {})
    if done == (app in since):
        local.put("unfinished:sign_ins", {name: at for name, at in since.items() if name != app} if done else {**since, app: time.time()})


def _compare(engine, local, target) -> None:
    """Bring the app's keyring and the account together; the app is closed. What is stored here is read back before it
    counts as here. Ended at any point, the next time starts over from what was noted last."""
    key, tried = f"portal:{target.zone}", set()
    _note(local, target.app, False)
    for _ in range(ROUNDS):
        state = local.get(key, {})
        stamp, ring, before = _stamp(target.app), _ring(target.app), state.get("ring")
        found = _open(target.app) if stamp else ({}, {})
        if found is None:
            log.info("%s: its keyring didn't open; its sign-ins are left as they are", target.app)
            return
        if _stamp(target.app) != stamp:
            return                              # the app runs again: at the next quiet point
        mine, when = found
        _version, record = engine.get(ZONE, target.keychain_name)
        ours = record is not None and record.get("owner") == target.owner
        synced = (record.get("items") or []) if ours else []
        # Nothing in the account isn't "all of them removed elsewhere": a store that began anew gets them again.
        had, wrote = (state.get("had") or {}, state.get("wrote") or {}) if ours else ({}, {})
        sure = bool(ring and before) and ring[0] == before[0] and ring[1] >= before[1]
        last = (state.get("stamp") or [])[1:2]
        theirs = _theirs(synced, had)
        merged = _merge(mine, theirs, had, wrote, sure, lambda name: bool(last) and when[name] > last[0] // 10**9)
        names = sorted(merged, key=lambda name: (name not in theirs, sorted(dict(merged[name]["attributes"]).items())))
        if len(names) > MAX_ITEMS:              # those the account has stay in it
            log.warning("%s: %d sign-ins are too many to sync", target.app, len(names) - MAX_ITEMS)
        items = sorted((merged[name] for name in names[:MAX_ITEMS]), key=lambda e: sorted(dict(e["attributes"]).items()))
        if items != synced:
            if not engine.save(ZONE, target.keychain_name, {"items": items, "owner": target.owner})[0]:
                continue                        # another device was faster: compared with what it wrote
            log.info("%s: %d sign-ins published", target.app, len(items))
        agreed = {_name(entry): fingerprint([entry]) for entry in items}
        # Only what was read here counts as had. One that was removed elsewhere stays noted while the app has it.
        noted = {}
        for name, entry in mine.items():
            now = fingerprint([entry])
            if agreed.get(name) == now:
                noted[name] = [now, *(one for one in had.get(name, []) if one != now)][:1 + OLDER]
            elif name in had:
                noted[name] = had[name]
        here = {fingerprint([entry]) for entry in mine.values()}
        missing = [entry for entry in items if fingerprint([entry]) not in here | tried]
        if not missing:
            local.put(key, {"stamp": stamp, "ring": ring, "applied": fingerprint(items), "had": noted})
            _note(local, target.app, True)
            return
        if _stamp(target.app) != stamp:
            return
        # Without "ring" nothing counts as removed here until it was read back.
        local.put(key, {"stamp": stamp, "had": noted, "wrote": {_name(entry): fingerprint([entry]) for entry in missing}})
        write(target.app, missing)
        tried |= {fingerprint([entry]) for entry in missing}
        log.info("%s: %d sign-ins stored", target.app, len(missing))


def restore(engine, local, target) -> None:
    """Store the synced sign-ins in this device's copy of the app's keyring, as the app."""
    if engine.zone(ZONE, create=False) is not None:
        engine.fetch(ZONE)
    if kept_apart(engine, local, target):
        return
    if not changed(engine, local, target):
        _version, record = engine.get(ZONE, target.keychain_name)
        items = (record or {}).get("items") or []
        state = local.get(f"portal:{target.zone}", {})
        # A keyring that is gone (the app's data was deleted) has none of them any more.
        if not items or (state.get("applied") == fingerprint(items) and (_stamp(target.app) or not state.get("stamp"))):
            return
        if (record or {}).get("owner") != target.owner:
            log.info("%s: synced sign-ins belong to another publisher of this app; not stored", target.app)
            return
    if not _stamp(target.app) or uses_portal(target.app):
        _compare(engine, local, target)         # also sends what was made here
