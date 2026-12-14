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

from . import store_mark
from .keystore import put_in_place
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
                "secret": base64.b64encode(bytes(value.get())).decode(), "modified": item.get_modified()})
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


UNREAD = (RuntimeError, ValueError, OSError, subprocess.SubprocessError)        # nobody can tell what the app has


def read(app: str) -> list[dict[str, object]]:
    return json.loads(_helper(app, EXPORT))


def _read(app: str) -> tuple[list[dict[str, object]], dict[str, int]]:
    """Its sign-ins, and when each was written."""
    entries = read(app)
    times = {_who([entry]).pop(): entry.get("modified") for entry in entries}
    return [{key: value for key, value in entry.items() if key != "modified"} for entry in entries], times


def write(app: str, entries: list[dict[str, object]]) -> None:
    if _helper(app, IMPORT, json.dumps(entries)) != "ok":
        raise RuntimeError(f"the sign-ins of {app} could not be stored")


def fingerprint(entries: list[dict[str, object]]) -> str:
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()


def _name(target) -> str:
    """The app in this device's own rows. They keep the name they had before app data moved to another zone: what is kept
    apart there belongs to another account."""
    return target.old_zone


def _stamp(app: str) -> list[int]:
    try:
        info = keyring_file(app).stat()
        return [info.st_size, info.st_mtime_ns]
    except OSError:
        return []


def mark(engine, local, target) -> store_mark.Mark:
    """Beside the app's keyring file, in the folder that never syncs: it goes with the app's data into a backup and back."""
    path = keyring_file(target.app).with_name(".luma-sync")

    def read() -> dict | None:
        try:
            return json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            return None

    def write(said: dict) -> None:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = path.with_name(".luma-sync.new")
        temporary.unlink(missing_ok=True)
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        with os.fdopen(handle, "w") as file:
            json.dump(said, file)
        put_in_place(temporary, path)

    return store_mark.Mark(engine, local, engine.hub.device, f"sign_ins:{_name(target)}", read, write,
                           store_mark.Had(engine, local, "sign_ins"))


def unmark() -> None:
    """Apps' sign-ins don't sync here any more."""
    for path in (Path.home() / ".var/app").glob("*/data/keyrings/.luma-sync"):
        path.unlink(missing_ok=True)


def _keep(engine, local, target, items, entries, said=None, stamp=None, before=(), times=None) -> None:
    """These are in the app now, and ``before`` were. ``said``: the mark as compared before its file was read, with ``stamp``. ``had``: the secrets it has, to tell later which were renewed here."""
    had = store_mark.Had(engine, local, "sign_ins")
    values = {_who([entry]).pop(): fingerprint([entry]) for entry in entries}
    for entry in before:
        had.saw(f"{_name(target)}:{_who([entry]).pop()}", fingerprint([entry]), (times or {}).get(_who([entry]).pop()))
    for who, value in values.items():
        had.saw(f"{_name(target)}:{who}", value)
    local.put(f"portal:{_name(target)}", {"stamp": stamp or _stamp(target.app), "applied": fingerprint(items), "list": had.list,
                                        "had": {who: had.value(who, value) for who, value in values.items()}})
    (said or mark(engine, local, target)).renew(True)


def _put_back(engine, local, target) -> str:
    """Whether this is the keyring file synced last. One from another account's time is kept apart."""
    seen, stamp = local.get(f"portal:{_name(target)}") or {}, _stamp(target.app)
    if not stamp or local.get(f"foreign:sign_ins:{_name(target)}"):
        return store_mark.SAME
    said = mark(engine, local, target)
    try:
        found = said.compare()
        if stamp == seen.get("stamp"):
            if found != store_mark.SAME:
                said.renew(True)            # the very file synced last, with a mark from before
            return store_mark.SAME
    except OSError:
        found = store_mark.OTHER            # nobody can tell whose it is
    if found == store_mark.OTHER:
        local.put(f"foreign:sign_ins:{_name(target)}", {"stamp": None})
    elif seen.get("stamp") and stamp[1] < seen["stamp"][1]:
        return store_mark.OLDER             # written before the one synced last
    return found


def changed(engine, local, target) -> bool:
    """Cheap: the app's keyring file moved since we last read it."""
    if engine.refuses(ZONE, target.keychain_name):
        return False
    _look_back(engine, local, target)
    _put_back(engine, local, target)
    if local.get(f"foreign:sign_ins:{_name(target)}"):
        return False
    seen = local.get(f"portal:{_name(target)}", {})
    return bool(_stamp(target.app)) and seen.get("stamp") != _stamp(target.app)


def _look_back(engine, local, target) -> None:
    """Once after another account was signed in here, the first time the app is listed (AppData.look_back): are its sign-ins
    as this account last had them?"""
    pending = local.get("pending:sign_ins", [])
    if target.app not in pending:
        return
    stamp, base = _stamp(target.app), local.get(f"base:portal:{_name(target)}") or {}
    if stamp and stamp == base.get("stamp"):
        local.put(f"portal:{_name(target)}", base)
        mark(engine, local, target).renew(True)
    elif stamp:
        local.put(f"foreign:sign_ins:{_name(target)}", {"stamp": None})
    local.put("pending:sign_ins", [app for app in pending if app != target.app])


def _sound(record) -> bool:
    items = record.get("items") if isinstance(record, dict) else None
    return isinstance(items, list) and all(
        isinstance(entry, dict) and isinstance(entry.get("attributes"), dict) and all(isinstance(value, str) for value in entry["attributes"].values())
        and all(isinstance(entry.get(key), str) for key in ("label", "secret")) for entry in items)


def _record(engine, target) -> dict | None:
    """The account's sign-ins of this app; None when there are none, or a record that makes no sense."""
    record = engine.get(ZONE, target.keychain_name)[1]
    if record is not None and not _sound(record):
        log.warning("%s: the account's sign-ins can't be read", target.app)
        return None
    return record


def _who(entries: list[dict[str, object]]) -> set[str]:
    return {hashlib.sha256(json.dumps(entry["attributes"], sort_keys=True).encode()).hexdigest() for entry in entries}


def kept_apart(engine, local, target) -> bool:
    """After another account was signed in here: this app's sign-ins aren't as this account last had them here, so they
    were made meanwhile. They stay in the app; nothing is sent, and nothing stored over them, until they are the
    account's again, or the ones made meanwhile are all gone from the app. A new secret under the same attributes isn't
    enough: an app renews its tokens by itself."""
    if engine.refuses(ZONE, target.keychain_name):
        return True
    _look_back(engine, local, target)
    _put_back(engine, local, target)
    row = f"foreign:sign_ins:{_name(target)}"
    stamp = _stamp(target.app)
    held = local.get(row)
    if not held:
        return False
    if not stamp:
        local.delete(row)                      # the app's sign-ins were deleted here: the account's come back
        return False
    if held["stamp"] != stamp:
        try:
            entries, _times = _read(target.app)
        except UNREAD:
            return True
        here = {fingerprint([entry]) for entry in entries}
        record = _record(engine, target)
        theirs = {fingerprint([entry]) for entry in (record or {}).get("items") or []}
        apart = _who([entry for entry in entries if fingerprint([entry]) not in theirs])
        if held.get("who") is not None:
            apart &= set(held["who"])
        if here and not apart:
            local.delete(row)
            mark(engine, local, target).renew(True)
            local.delete(f"portal:{_name(target)}")
            return False
        if here:                                # nothing read is an app that can't be asked now: looked at again
            local.put(row, {**held, "stamp": stamp, "who": sorted(apart)})
            # What a version before this one goes by: nothing to send, nothing to store.
            local.put(f"portal:{_name(target)}", {"stamp": stamp, "applied": fingerprint((record or {}).get("items") or [])})
    return True


def publish(engine, local, target) -> None:
    if not engine.refuses(ZONE, target.keychain_name) and engine.zone(ZONE, create=False) is not None:
        engine.fetch(ZONE)
    if kept_apart(engine, local, target):
        return
    if not changed(engine, local, target) or not uses_portal(target.app):
        return
    put_back = mark(engine, local, target)
    put_back.compare()
    stamp = _stamp(target.app)
    try:
        entries, times = _read(target.app)
    except UNREAD as error:
        log.info("%s: its sign-ins can't be read now: %s", target.app, type(error).__name__)
        return
    state = local.get(f"portal:{_name(target)}", {})
    record = _record(engine, target)
    synced = ((record or {}).get("items") or []) if (record or {}).get("owner") == target.owner else []
    # One for each sign-in: the account's, unless the app renewed its own since they were last the same here. An older
    # version adds a renewed one behind the one before it, so the last one counts.
    had, found, unsure = store_mark.Had(engine, local, "sign_ins"), _put_back(engine, local, target), []
    last = state.get("had", {}) if state.get("list") == had.list else None
    merged = {_who([e]).pop(): e for e in synced}
    for who, entry in {_who([e]).pop(): e for e in entries}.items():
        here, name = fingerprint([entry]), f"{_name(target)}:{who}"
        if who not in merged:
            merged[who] = entry
        elif here == fingerprint([merged[who]]) or not local.get(f"mark:sign_ins:{_name(target)}"):
            continue                            # the same, or never compared here: the account's
        elif found == store_mark.SAME and last is not None:
            if last.get(who) != had.value(who, here) and not (times.get(who) and had.listed(name, here, times[who])):
                merged[who] = entry             # renewed here; the very one from before is the file without its mark
        elif (whose := had.whose(name, here, [put_back], times.get(who))) == store_mark.NEW:
            merged[who] = entry
        elif whose == store_mark.UNSURE:
            unsure.append(who)
    if unsure:
        local.put(f"foreign:sign_ins:{_name(target)}", {"stamp": _stamp(target.app), "who": unsure, "unsure": target.name or target.app})
        return
    items = sorted(merged.values(), key=lambda e: sorted(dict(e["attributes"]).items()))[:MAX_ITEMS]
    if items and (record or {}).get("items") != items:
        saved, _now = engine.save(ZONE, target.keychain_name, {"items": items, "owner": target.owner})
        if not saved:
            return                              # another device wrote it meanwhile: merged by the next cycle
        log.info("%s: %d sign-ins published", target.app, len(items))
    # "applied" means in this device's keyring: synced items it doesn't have yet are stored now (the app is closed),
    # e.g. when the app made a fresh keyring file before the synced ones arrived.
    here = {fingerprint([e]) for e in entries}
    missing = [e for e in items if fingerprint([e]) not in here]
    if missing:
        write(target.app, missing)
        log.info("%s: %d sign-ins stored", target.app, len(missing))
    _keep(engine, local, target, items, items, put_back, None if missing else stamp, entries, times)


def restore(engine, local, target) -> None:
    """Store the synced sign-ins in this device's copy of the app's keyring, as the app."""
    if engine.zone(ZONE, create=False) is not None:
        engine.fetch(ZONE)
    if kept_apart(engine, local, target):
        return
    if ((local.get(f"portal:{_name(target)}") or {}).get("stamp") or local.get(f"mark:sign_ins:{_name(target)}")) and uses_portal(target.app) and changed(engine, local, target):
        publish(engine, local, target)          # what was changed in the app isn't stored over
        return
    record = _record(engine, target)
    items = (record or {}).get("items") or []
    state = local.get(f"portal:{_name(target)}", {})
    if not items or state.get("applied") == fingerprint(items):
        return
    if (record or {}).get("owner") != target.owner:
        log.info("%s: synced sign-ins belong to another publisher of this app; not stored", target.app)
        return
    latest = list({_who([e]).pop(): e for e in items}.values())
    write(target.app, latest)
    log.info("%s: %d sign-ins stored", target.app, len(latest))
    _keep(engine, local, target, items, latest)
