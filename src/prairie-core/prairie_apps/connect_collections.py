# SPDX-License-Identifier: Apache-2.0

"""Account-wide lists shared by every device: Weather cities, world clocks and Leaf's reading.

Unlike notes and contacts, which a device owns and snapshots, these lists
belong to the account. Each sync compares the local file with the list as it
was after the previous sync (the *base*) to work out what this device added,
edited, removed or reordered, sends only that, and writes back whatever the
source of truth answers. The source of truth does the merging, so the same
exchange works whether it is the Luma Hub or, later, a machine of the user's.

The app files are only ever replaced atomically, and never when the app wrote
to them after they were read: that round is abandoned and the next one (the
settle loop repeats while files keep changing) starts again from the file.

Each list is read from the install of its app that is in use, the system
package's or the Flatpak's (app_installs). When that changes, the list the
previous install held is not this device's history any more, so the next
exchange starts over as a first sync — offering everything and deleting
nothing — instead of reading every difference as a removal.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Callable

from .app_installs import CLOCK, LEAF, WEATHER, app_environment
from .connect_device import DEVICE_CLASSES, device_class
from .connect_guard import file_identity, mass_drop, recreated, same_file


def _data_home(environment: dict[str, str] | None) -> Path:
    env = os.environ if environment is None else environment
    return Path(env.get("XDG_DATA_HOME") or Path(env.get("HOME", str(Path.home()))) / ".local" / "share")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8")), path.read_bytes()
    except FileNotFoundError:
        return default, b""
    except (OSError, ValueError):
        return None, None


def _replace(path: Path, content: object, expected: bytes) -> bool:
    """Atomically write ``content`` unless the file changed since it was read."""
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        current = b""
    if current != expected:
        return False
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.stem}-sync-", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(content, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return True


@dataclass(frozen=True)
class Collection:
    name: str
    label: str
    path: Callable[[dict[str, str] | None], Path]
    read: Callable[[Path], tuple[list[tuple[str, dict]], bytes] | None]
    write: Callable[[Path, list[tuple[str, dict]], bytes], bool]
    # Where the list was before sync knew about Flatpak installs: what a base
    # recorded without a path was read from.
    legacy_path: Callable[[dict[str, str] | None], Path] | None = None
    # Fields this device offers with a new item but never takes from the
    # account (a book's title comes from the book here): once the account has
    # the item, its value is kept, so two devices never trade theirs forever.
    # A tuple, or (path) -> tuple when it depends on the app's schema.
    sticky: tuple[str, ...] | Callable[[Path], tuple[str, ...]] = ()
    # Removing an item here never removes it from the account (a book that
    # left this device keeps its reading record for the others).
    keeps_removed: bool = False
    # (base, local, path) -> local, with what this device cannot hold filled
    # in from the account's list, so it is not read as a removal or an edit.
    local_view: Callable | None = None
    # A database changed in place (not replaced on every save, as the JSON
    # files are): a different file under the same path is a new store, and
    # this device starts over (connect_guard.py).
    stable_file: bool = False
    # Whether the app keeps the list in an order of its own. A list the app
    # sorts itself (books by id, servers by name) never sends an order, or the
    # account's order and the app's would be traded every round.
    ordered: bool = True


# ── Weather: prairie/weather/places.json is a list of Place records ────────

PLACE_FIELDS = ("name", "region", "country", "latitude", "longitude", "timezone")


def _places_read(path: Path):
    payload, raw = _read_json(path, [])
    if raw is None:
        return None
    records = payload if isinstance(payload, list) else payload.get("places", []) if isinstance(payload, dict) else []
    items = []
    for record in records:
        try:
            items.append((str(record["uid"]), {
                "name": str(record["name"]), "region": str(record.get("region", "")),
                "country": str(record.get("country", "")), "latitude": float(record.get("latitude", 0.0)),
                "longitude": float(record.get("longitude", 0.0)), "timezone": str(record.get("timezone", "")),
            }))
        except (KeyError, TypeError, ValueError):
            continue
    return items, raw


def _places_write(path: Path, items, expected: bytes) -> bool:
    return _replace(path, [{"uid": uid, **{field: data[field] for field in PLACE_FIELDS}} for uid, data in items], expected)


# ── Clock: prairie/clock/state.json holds world clocks beside alarms ───────
# World clocks are account-wide; only "world" is replaced. Alarms are a list
# per device class (below); timers always stay on the device.

def _clocks_read(path: Path):
    payload, raw = _read_json(path, {})
    if raw is None or not isinstance(payload, dict):
        return None
    items = []
    for record in payload.get("world", []) or []:
        try:
            items.append((str(record["uid"]), {"label": str(record["label"]), "zone": str(record["zone"])}))
        except (KeyError, TypeError):
            continue
    return items, raw


def _clocks_write(path: Path, items, expected: bytes) -> bool:
    payload, raw = _read_json(path, {})
    if raw is None or raw != expected or not isinstance(payload, dict):
        return False
    payload = {"alarms": [], "timers": [], **payload}
    payload["world"] = [{"uid": uid, "label": data["label"], "zone": data["zone"]} for uid, data in items]
    return _replace(path, payload, expected)


# Alarms follow the person between devices of one class: the alarm that wakes
# you moves to your new phone. A computer's or TV's alarms stay on it by
# default, so a laptop and a desktop do not both ring for the same alarm; the
# Hub keeps a list for every class (clock-alarms-<class>) all the same, so
# that default can change without a Hub change. Class as Connect Sync decides
# it (ADR-054 §3, luma_connect_sync.sync.device_class).
ALARMS_FOLLOW = frozenset({"handheld"})
ALARM_FIELDS = ("label", "hour", "minute", "days", "enabled", "sound", "snooze_minutes", "ring_seconds")


def _alarm(record) -> dict:
    days = sorted({int(day) for day in record.get("days", ())})
    if any(day < 0 or day > 6 for day in days):
        raise ValueError(days)
    alarm = {"label": str(record.get("label", "")), "hour": int(record["hour"]), "minute": int(record["minute"]),
             "days": days, "enabled": bool(record.get("enabled", True)), "sound": str(record.get("sound", "Chime")),
             "snooze_minutes": int(record.get("snooze_minutes", 9)), "ring_seconds": int(record.get("ring_seconds", 60))}
    if not (0 <= alarm["hour"] <= 23 and 0 <= alarm["minute"] <= 59):
        raise ValueError(alarm)
    return alarm


def _alarms_read(path: Path):
    payload, raw = _read_json(path, {})
    if raw is None or not isinstance(payload, dict):
        return None
    items = []
    for record in payload.get("alarms", []) or []:
        try:
            items.append((str(record["uid"]), _alarm(record)))
        except (KeyError, TypeError, ValueError):
            continue
    return items, raw


def _alarms_write(path: Path, items, expected: bytes) -> bool:
    payload, raw = _read_json(path, {})
    if raw is None or raw != expected or not isinstance(payload, dict):
        return False
    before = {str(record.get("uid")): record for record in payload.get("alarms", []) or [] if isinstance(record, dict)}
    payload = {"world": [], "timers": [], **payload}
    # Fields this device's Clock knows and the list does not are kept.
    payload["alarms"] = [{**before.get(uid, {}), "uid": uid, **{field: data[field] for field in ALARM_FIELDS}}
                         for uid, data in items]
    if not _replace(path, payload, expected):
        return False
    if any(data["enabled"] for _uid, data in items):
        _wake_clock()
    return True


def _wake_clock() -> None:
    """Ask luma-background for Clock's agent, which follows the store and rings
    what arrived; with no agent, Clock arms them the next time it runs."""
    try:
        from .background_agent import ensure_agent
        from .clock_alarms import APP_ID, BACKGROUND_REASON
        ensure_agent(APP_ID, f"{APP_ID}.Agent", reason=BACKGROUND_REASON, timeout=2.0)
    except Exception:
        pass


def _clock_path(env):
    return _data_home(app_environment(CLOCK, env)) / "prairie" / "clock" / "state.json"


def _clock_legacy_path(env):
    return _data_home(env) / "prairie" / "clock" / "state.json"


def _leaf_path(environment):
    from .connect_leaf import database
    return database(_data_home(app_environment(LEAF, environment)))


def _leaf_legacy_path(environment):
    from .connect_leaf import database
    return database(_data_home(environment))


def _leaf_read(path: Path):
    from .connect_leaf import read
    return read(path)


def _leaf_sticky(path: Path) -> tuple[str, ...]:
    from .connect_leaf import sticky
    return sticky(path)


def _leaf_write(path: Path, items, expected: bytes) -> bool:
    from .connect_leaf import write
    return write(path, items, expected)


COLLECTIONS = (
    Collection("weather-places", "weather places",
               lambda env: _data_home(app_environment(WEATHER, env)) / "prairie" / "weather" / "places.json",
               _places_read, _places_write,
               lambda env: _data_home(env) / "prairie" / "weather" / "places.json"),
    Collection("world-clocks", "world clocks", _clock_path, _clocks_read, _clocks_write, _clock_legacy_path),
    # Leaf: where each book is up to, and what was marked in it (connect_leaf.py).
    Collection("leaf-books", "books", _leaf_path, _leaf_read, _leaf_write, _leaf_legacy_path,
               sticky=_leaf_sticky, keeps_removed=True, ordered=False),
)


ALARM_COLLECTIONS = {klass: Collection(f"clock-alarms-{klass}", "alarms", _clock_path, _alarms_read, _alarms_write,
                                      _clock_legacy_path) for klass in DEVICE_CLASSES}


def active_collections(environment: dict[str, str] | None = None) -> tuple[Collection, ...]:
    """The lists this device takes part in: every shared list, and its class's alarms where alarms follow."""
    klass = device_class(environment)
    return COLLECTIONS + ((ALARM_COLLECTIONS[klass],) if klass in ALARMS_FOLLOW else ())


def changes_since(base: list[tuple[str, dict]] | None, local: list[tuple[str, dict]]):
    """What this device did to the list since the last sync."""
    if base is None:
        # First sync: offer everything; the source of truth drops duplicates.
        return [{"op": "upsert", "uid": uid, "data": data, "index": index}
                for index, (uid, data) in enumerate(local)], None
    before = dict(base)
    now = dict(local)
    changes = []
    for index, (uid, data) in enumerate(local):
        if uid not in before:
            changes.append({"op": "upsert", "uid": uid, "data": data, "index": index})
        elif data != before[uid]:
            changes.append({"op": "upsert", "uid": uid, "data": data})
    changes.extend({"op": "delete", "uid": uid} for uid, _data in base if uid not in now)
    kept_before = [uid for uid, _data in base if uid in now]
    kept_now = [uid for uid, _data in local if uid in before]
    order = [uid for uid, _data in local] if kept_before != kept_now else None
    return changes, order


def started_over(base: list[tuple[str, dict]], local: list[tuple[str, dict]]) -> bool:
    """A list that was emptied, replaced or mostly lost in one go is a reset app, not the person's edit.

    The person removes things one or a few at a time, and each change syncs
    within seconds. An app that lost its file or wrote a fresh default list
    shows up as all of it at once: that device starts over and takes the
    account's list, as a new device would (connect_guard.py).
    """
    before, now = {uid for uid, _data in base}, {uid for uid, _data in local}
    return ((not now and len(before) >= 3) or recreated(before, now)
            or mass_drop(len(before), len(before & now)))


def outgoing(base: list[tuple[str, dict]] | None, local: list[tuple[str, dict]], sticky=()):
    """What this device says each item is. Fields it does not know (a newer
    device's) and fields it never takes (``sticky``) keep the account's value,
    so an older device never strips or overwrites them."""
    before = dict(base or [])
    return [(uid, {**before[uid], **{key: value for key, value in data.items() if key not in sticky}})
            if uid in before else (uid, data) for uid, data in local]


def holds_all(merged: list[tuple[str, dict]], local: list[tuple[str, dict]], sticky=(), *, ordered=True) -> bool:
    """Whether this device's list already says what the account's says, on
    the fields this device can hold: nothing to write."""
    if ordered and [uid for uid, _data in merged] != [uid for uid, _data in local]:
        return False
    account = dict(merged)
    if account.keys() != dict(local).keys():
        return False
    return all(account[uid].get(key) == value for uid, mine in local
               for key, value in mine.items() if key not in sticky)


def fingerprint(items: list[tuple[str, dict]]) -> str:
    return hashlib.sha256(json.dumps(items, sort_keys=True).encode("utf-8")).hexdigest()


def sync_collection(collection: Collection, *, address: str, token: str, http, state: dict,
                    scope: str, environment: dict[str, str] | None, remote_changed: bool) -> str:
    """One exchange for one list. Returns a short, content-free status line."""
    path = collection.path(environment)
    read = collection.read(path)
    if read is None:
        return f"{collection.label}: unreadable, skipped"
    local, raw = read
    key = f"{scope}|collection|{collection.name}"
    record = state.get(key)
    if record:
        recorded = record.get("path")
        if recorded is None and collection.legacy_path is not None:
            recorded = str(collection.legacy_path(environment))
        if recorded is not None and recorded != str(path):
            # A different install's file: start over rather than delete
            # everything the previous one held from the whole account.
            record = None
    if record and not path.exists():
        # The app's file is gone (reinstalled, reset, moved): this device starts over and takes the account's list.
        # Read as an empty list against the old base, it would delete every item from every device.
        record = None
    identity = file_identity(path) if collection.stable_file else None
    if record and identity and record.get("file") and not same_file(record["file"], identity):
        record = None   # the app made its store again: a new device
    base = [(uid, data) for uid, data in record["items"]] if record else None
    note = ""
    if base and started_over(base, local):
        note = ", started over from the account's list"
        record, base = None, None
    from .connect_adopt import adopting, first_list
    from .connect_library import keep_here, returning
    from .connect_services import SERVICE_OF
    back = (returning(state, scope, SERVICE_OF.get(collection.name, collection.name))
            and collection.name not in state.get(f"{scope}|returned", ()))
    done = [*state.get(f"{scope}|returned", ()), collection.name]
    if back and base and holds_all(base, local, ordered=collection.ordered):
        state[f"{scope}|returned"], back = done, False      # nothing was changed here meanwhile
    if back:
        # Changed here while another account was signed in: never this account's changes. The
        # account's list is taken; what this device had stays here as a file.
        if local:
            keep_here(environment, collection.name, [[uid, data] for uid, data in local])
        reply = http.get_json(f"{address}/api/hub/sync/collections/{collection.name}", token=token)
        merged = [(str(item["uid"]), dict(item["data"])) for item in reply.get("items", [])]
        if not holds_all(merged, local, ordered=collection.ordered) and not collection.write(path, merged, raw):
            raise OSError("changed during sync, will retry")
        held = collection.read(path)
        base = merged if held is None else merged + [entry for entry in held[0] if entry[0] not in dict(merged)]
        state[key] = {"revision": int(reply.get("revision", 0)), "items": [[uid, data] for uid, data in base],
                      "path": str(path)}
        if collection.stable_file:
            state[key]["file"] = file_identity(path)
        state[f"{scope}|returned"] = done
        return f"{collection.label}: {len(merged)} taken from the account"
    if not record and local and adopting(state, scope, SERVICE_OF.get(collection.name, collection.name)):
        reply = http.get_json(f"{address}/api/hub/sync/collections/{collection.name}", token=token)
        base, (local, raw) = first_list(collection, path, local, raw, reply=reply, environment=environment)
        record = {"revision": int(reply.get("revision", 0)), "items": base}
    if base is not None and collection.local_view is not None:
        local = collection.local_view(base, local, path)
    sticky = collection.sticky(path) if callable(collection.sticky) else collection.sticky
    changes, order = changes_since(base, outgoing(base, local, sticky))
    if collection.keeps_removed:
        changes = [change for change in changes if change["op"] != "delete"]
    if not collection.ordered:
        order = None
    url = f"{address}/api/hub/sync/collections/{collection.name}"
    if not changes and order is None and record and key in state and not remote_changed:
        return f"{collection.label}: unchanged"
    if changes or order is not None:
        revision = int(record["revision"]) if record else int(http.get_json(url, token=token)["revision"])
        reply = http.post_json(url, {"base_revision": revision, "changes": changes, "order": order}, token=token)
    else:
        reply = http.get_json(url, token=token)
    merged = [(str(item["uid"]), dict(item["data"])) for item in reply.get("items", [])]
    view = collection.local_view(merged, local, path) if collection.local_view is not None else local
    if not holds_all(merged, view, sticky, ordered=collection.ordered) and not collection.write(path, merged, raw):
        # The app wrote meanwhile. Keep the old base so its edit is still
        # seen as a change on the next round.
        return f"{collection.label}: changed during sync, will retry"
    state[key] = {"revision": int(reply.get("revision", 0)), "items": [[uid, data] for uid, data in merged],
                  "path": str(path)}
    if identity:
        state[key]["file"] = identity
    return (f"{collection.label}: {len(merged)} synced" + (f", sent {len(changes)} change(s)" if changes else "")
            + note)


def source_directories(environment: dict[str, str] | None = None) -> tuple[Path, ...]:
    return tuple(collection.path(environment).parent for collection in COLLECTIONS)
