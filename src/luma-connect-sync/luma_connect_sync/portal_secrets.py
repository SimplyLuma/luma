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
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from .quiet import HELPERS

log = logging.getLogger("luma-connect-sync")
ZONE = "keychain"
MAX_ITEMS = 64

EXPORT = r"""
import base64, json, sys, gi
gi.require_version("Secret", "1")
from gi.repository import Secret
items = Secret.password_search_sync(None, {}, Secret.SearchFlags.ALL | Secret.SearchFlags.UNLOCK | Secret.SearchFlags.LOAD_SECRETS, None)
out = []
if len(items) > %d:
    print("dropped", len(items) - %d, file=sys.stderr)
for item in items[:%d]:
    value = item.retrieve_secret_sync(None)   # a SecretRetrievable in the file backend
    if value is None:
        continue
    out.append({"label": item.get_label(), "attributes": dict(item.get_attributes()), "content_type": value.get_content_type() or "text/plain",
                "secret": base64.b64encode(bytes(value.get())).decode()})
print(json.dumps(sorted(out, key=lambda e: sorted(e["attributes"].items()))))
""" % (MAX_ITEMS, MAX_ITEMS, MAX_ITEMS)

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


def read(app: str) -> list[dict[str, object]]:
    try:
        return json.loads(_helper(app, EXPORT) or "[]")
    except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
        return []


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


def _who(entries: list[dict[str, object]]) -> set[str]:
    return {hashlib.sha256(json.dumps(entry["attributes"], sort_keys=True).encode()).hexdigest() for entry in entries}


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
        entries = read(target.app)
        here = {fingerprint([entry]) for entry in entries}
        _version, record = engine.get(ZONE, target.keychain_name)
        theirs = {fingerprint([entry]) for entry in (record or {}).get("items") or []}
        apart = _who([entry for entry in entries if fingerprint([entry]) not in theirs])
        if held.get("who") is not None:
            apart &= set(held["who"])
        if here and not apart:
            local.delete(mark)
            local.delete(f"portal:{target.zone}")
            return False
        if here:                                # nothing read is an app that can't be asked now: looked at again
            local.put(mark, {"stamp": stamp, "who": sorted(apart)})
            # What a version before this one goes by: nothing to send, nothing to store.
            local.put(f"portal:{target.zone}", {"stamp": stamp, "applied": fingerprint((record or {}).get("items") or [])})
    return True


def _one_each(entries: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """An app's keyring holds one item per set of attributes; storing a list leaves the last."""
    return {next(iter(_who([entry]))): entry for entry in entries}


def _known(state: dict, synced: list[dict[str, object]]) -> dict[str, list[str]]:
    """Which secrets this device had from the account or sent, per item, the last few."""
    if "known" in state:
        return state["known"]
    if state.get("applied") == fingerprint(synced):         # kept by an older version
        return {who: [fingerprint([entry])] for who, entry in _one_each(synced).items()}
    return {}


def _knows(state: dict, synced: list[dict[str, object]], items: list[dict[str, object]]) -> dict[str, list[str]]:
    known = dict(_known(state, synced))
    for who, entry in _one_each(items).items():
        now = fingerprint([entry])
        known[who] = [*(old for old in known.get(who, []) if old != now), now][-8:]
    return known


def publish(engine, local, target) -> None:
    if kept_apart(engine, local, target):
        return
    if not changed(engine, local, target) or not uses_portal(target.app):
        return
    entries = read(target.app)
    state = local.get(f"portal:{target.zone}", {})
    _version, record = engine.get(ZONE, target.keychain_name)
    synced = ((record or {}).get("items") or []) if (record or {}).get("owner") == target.owner else []
    known, theirs = _known(state, synced), _one_each(synced)
    # A secret this device had before is an older one, e.g. from a folder that was away: only one changed here replaces
    # the account's.
    merged = {**theirs, **{who: entry for who, entry in _one_each(entries).items()
                           if who not in theirs or known.get(who) and fingerprint([entry]) not in known[who]}}
    items = sorted(merged.values(), key=lambda e: sorted(dict(e["attributes"]).items()))[:MAX_ITEMS]
    if items and (record or {}).get("items") != items:
        engine.save(ZONE, target.keychain_name, {"items": items, "owner": target.owner})
        log.info("%s: %d sign-ins published", target.app, len(items))
    # "applied" means in this device's keyring: synced items it doesn't have yet are stored now (the app is closed),
    # e.g. when the app made a fresh keyring file before the synced ones arrived.
    here = {fingerprint([e]) for e in entries}
    missing = [e for e in items if fingerprint([e]) not in here]
    if missing:
        write(target.app, missing)
        log.info("%s: %d sign-ins stored", target.app, len(missing))
    local.put(f"portal:{target.zone}", {**state, "stamp": _stamp(target.app), "applied": fingerprint(items),
                                        "known": _knows(state, synced, items)})


def restore(engine, local, target) -> None:
    """Store the synced sign-ins in this device's copy of the app's keyring, as the app."""
    if engine.zone(ZONE, create=False) is not None:
        engine.fetch(ZONE)
    if kept_apart(engine, local, target):
        return
    _version, record = engine.get(ZONE, target.keychain_name)
    items = (record or {}).get("items") or []
    state = local.get(f"portal:{target.zone}", {})
    if not items or state.get("applied") == fingerprint(items):
        if items and "known" not in state:
            local.put(f"portal:{target.zone}", {**state, "known": _knows(state, items, items)})
        return
    if (record or {}).get("owner") != target.owner:
        log.info("%s: synced sign-ins belong to another publisher of this app; not stored", target.app)
        return
    write(target.app, items)
    log.info("%s: %d sign-ins stored", target.app, len(items))
    local.put(f"portal:{target.zone}", {**state, "stamp": _stamp(target.app), "applied": fingerprint(items),
                                        "known": _knows(state, [], items)})
