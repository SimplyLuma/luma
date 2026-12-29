# SPDX-License-Identifier: Apache-2.0

"""Photos, end-to-end encrypted: the files, their deletion, the way there, and what a person is told.

luma-connect-syncd seals and opens the files (org.projectluma.ConnectSync1.Files); no key is in this process, and
nothing readable of a photo reaches the Hub. connect_photo_library.py carries albums, captions, edits, favourites and
deletions the same way. ``sync`` is the Photos step of a pass and picks one of three ways:

- before: the Hub doesn't offer it to this account yet, or another device still needs its update. connect_photos.py
  sends readable files as ever, and the service moves them once it may begin.
- locked: from then on, for ever (``photos-closed`` in the sync state, kept through a sign-out). Files go through the
  service only, whatever the Hub answers. Without the service, or before this device has joined Sync, nothing goes.
- not yet asked: keys come with Connect Sync's setup, where the recovery key is saved. Who syncs photos without it goes
  on as before and is asked once; an account that never sent one readable sends none until it has keys.

Nothing on this device is deleted here. A photo the account no longer has stays; only the records in photos-library,
written by a device of the account, move one to Recently Deleted. A photo leaves the account only by such a record
(``emptied``), after the service's guard; so many at once wait for the person (``answer``).

One round is about two minutes, half of it for each direction; a file larger than that goes on in the next one.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import time
import uuid

from .connect_photo_library import (AccountChanged, PhotoLibrarySyncError, RecordsClient, Zone, ZoneUnavailable, shard,
                                    sync_photo_library, take_back)

ZONE = "photos-files"
FILES = "org.projectluma.ConnectSync1.Files"
LARGEST = 4 * 1024 ** 3
ROUND_SECONDS = 110
LONG = 50 * 1024 ** 2
KEEP_FREE = 1024 ** 3           # never fill the disk with other devices' photos
KEEP_FREE_EARLIER = 5 * KEEP_FREE       # nor come near it with what only Luma's server had (``kept`` in a file's record)
EARLIER_ALBUM = str(uuid.uuid5(uuid.NAMESPACE_URL, "https://simplyluma.com/photos/from-your-account"))
EARLIER_NAME = "From your Luma account"
SAID_DAYS = 3
SAY_FROM, SAY_EVERY = 20, 5             # photos; seconds
OTHERS_WAIT_MS = 3_600_000      # the device that deleted deletes in the account; another only when it doesn't


class FileError(PhotoLibrarySyncError):
    """The service refused one call: ``code`` as org.projectluma.ConnectSync1.Files names it."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


class FilesClient(RecordsClient):
    INTERFACE = FILES

    @staticmethod
    def refused(code: str, text: str) -> Exception:
        return FileError(code or "Failed", text)

    def status(self, zone: str) -> dict:
        return self.call("FilesState", "(s)", zone)

    def list(self, zone: str, known: int) -> dict:
        return self.call("FilesList", "(sx)", zone, int(known))

    def store(self, zone: str, file: dict) -> dict:
        return self.call("FilesStore", "(ss)", zone, json.dumps(file))

    def load(self, zone: str, sha: str, path: str) -> dict:
        return self.call("FilesLoad", "(sss)", zone, sha, path)

    def drop(self, zone: str, shas: list[str], asked: bool) -> dict:
        return self.call("FilesDrop", "(sasb)", zone, shas, asked)

    def move(self, zone: str, what: dict) -> dict:
        return self.call("FilesMove", "(ss)", zone, json.dumps(what))

    def look_after(self, zone: str) -> dict:
        return self.call("FilesLookAfter", "(s)", zone)


def key(scope: str, name: str) -> str:
    return f"{scope}|photos-{name}"


# ── The step ───────────────────────────────────────────────────────────────

def sync(*, environment: dict[str, str] | None, **how) -> str:
    """``_sync``, and once more after a damaged catalog was mended: without that, no pass would ever get past it."""
    import sqlite3
    try:
        return _sync(environment=environment, **how)
    except sqlite3.DatabaseError as error:
        from .connect_photo_library import damaged, mend
        if not damaged(error) or not (mended := mend(environment)):
            raise
        return f"{mended}\n{_sync(environment=environment, **how)}"


def _sync(*, address: str, token: str, device_id: str, http, state: dict, scope: str, environment: dict[str, str] | None,
          remote_changed: bool, accept_drop: bool = False, files=None, zone=None, signed_in=None, save=None) -> str:
    """``save``: writes the sync state; called before the first thing that can't be taken back. ``files`` and ``zone``:
    the service, for tests."""
    from .connect_adopt import adopting
    shown = {"at": int(time.time())}
    mine = None
    before = dict(address=address, token=token, device_id=device_id, http=http, state=state, scope=scope, environment=environment,
                  remote_changed=remote_changed, accept_drop=accept_drop)
    try:
        if files is None:
            files = mine = FilesClient()
        try:
            status, why = files.status(ZONE), ""
            if status.get("state") != "available" or "move" not in status:
                why = {"off": "off", "not-member": "not-member"}.get(str(status.get("state")), "no-service")
        except ImportError:                     # no D-Bus here
            status, why = {}, "no-service"
        except ZoneUnavailable as error:
            if "be reached" in str(error):          # offline: what was said stays true
                before_this = state.get(key(scope, "shown"), {})
                shown.update({name: value for name, value in before_this.items() if name not in ("at", "more", "sent", "got", "deleted")})
                return "photos: not synced (offline)"
            status, why = {}, "off" if "turned off" in str(error) else "no-service"
        except FileError as error:
            if error.code not in ("NotMember", "Failed", "SignedOut"):
                raise
            status, why = {}, "not-member" if error.code == "NotMember" else "no-service"
        if why:
            return _without(why, shown, before)
        if status.get("device") != device_id or signed_in is not None and not signed_in():
            return "photos: not synced (another sign-in on this device; its own pass follows)"
        move = status["move"]
        if move["closed"]:
            state[key(scope, "closed")] = True
        if move["state"] == "sealed":
            state[key(scope, "sealed")] = True
        closed = bool(state.get(key(scope, "closed")))
        answer = str(state.get(key(scope, "answer"), ""))
        merging = adopting(state, scope, "photos")
        round_ = _Round(files, state, scope, environment, shown, move, bool(status.get("clock")), answer, merging)
        round_.save = save
        lines = []
        if closed:
            round_.look()
        if not merging:
            opened = zone or Zone(environment)
            try:
                if move.get("brought"):         # no device had these: the album first, then they arrive in it
                    move = files.move(ZONE, {"in_album": sorted(into_album(opened, set(move["brought"])))})
                about: dict = {}
                lines.append(sync_photo_library(
                    environment=environment, state=state, scope=scope, zone=opened, signed_in=signed_in,
                    answer="delete" if accept_drop else answer, stored=round_.listed if closed else None,
                    now=int(time.time() * 1000) if status.get("clock") else 0, result=about))
                shown.update({name: about[name] for name in ("trash",) if about.get(name)})
                if closed:
                    if answer == "keep" and round_.doomed():
                        take_back(opened, state, scope, set(round_.doomed()))
                    round_.delete(accept_drop or answer == "delete", about)
                state.pop(key(scope, "answer"), None)       # done; a pass that was cut off keeps it
            except ZoneUnavailable as error:
                lines.append(f"photo library: not synced ({error})")
            finally:
                if zone is None:
                    opened.close()
        if save is not None:
            save()
        if closed:
            lines.append(round_.files_both_ways())
            round_.looked()
        else:
            lines.append(_before(before, shown))
            closed = bool(state.get(key(scope, "closed")))      # the Hub may have refused it just now
        if move.get("offered") and move["state"] != "sealed":
            round_.move(bool(state.get(key(scope, "now"))))
        return "\n".join(line for line in lines if line)
    except AccountChanged:
        return "photos: not synced (the Luma account on this device is changing; next pass)"
    except FileError as error:
        if error.code != "SignatureRequired":
            raise
        shown["clock_off"] = True               # a signature is good for minutes; this device's time is another
        return "photos: not synced (this device's clock is wrong)"
    finally:
        if mine is not None:
            mine.close()
        state[key(scope, "shown")] = shown


def into_album(zone, shas: set[str]) -> set[str]:
    """Photos no device had go to an album of their own, the same one from whichever device. Which of them are through."""
    zone.fetch()
    if zone.value(f"a:{EARLIER_ALBUM}") is None:
        zone.save(f"a:{EARLIER_ALBUM}", {"n": EARLIER_NAME, "c": time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())})
    dirty: dict[str, dict] = {}
    for sha in shas:
        value = dirty.setdefault(shard(sha), {name: st for name, st in (zone.value(shard(sha)) or {}).items() if isinstance(st, dict)})
        if not {"t", "x"} & set(value.setdefault(sha, {})):
            value[sha].setdefault("al", {})[EARLIER_ALBUM] = int(time.time() * 1000)
    saved = zone.save_many(dirty)
    return {sha for sha in shas if saved[shard(sha)][0]}


def no_time_for_more(supplies: Path = Path("/sys/class/power_supply")) -> str:
    """Why this device doesn't fetch now what nobody waits for: "power" (on its battery), "metered", or nothing."""
    def told(supply: Path, name: str) -> str:
        try:
            return (supply / name).read_text().strip()
        except OSError:
            return ""
    here = sorted(supplies.glob("*")) if supplies.is_dir() else []
    battery = any(told(each, "type") == "Battery" and told(each, "scope") != "Device" for each in here)
    if battery and not any(told(each, "online") not in ("", "0") for each in here):
        return "power"
    try:
        from gi.repository import Gio, GLib
        answer = Gio.bus_get_sync(Gio.BusType.SYSTEM, None).call_sync(
            "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager", "org.freedesktop.DBus.Properties", "Get",
            GLib.Variant("(ss)", ("org.freedesktop.NetworkManager", "Metered")), GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 5000, None)
        return "metered" if answer.unpack()[0] in (1, 3) else ""        # yes, and guessed so
    except Exception:  # noqa: BLE001 - no NetworkManager here
        return ""


def goes_on(state: dict, scope: str) -> bool:
    """Whether the next round follows at once. Not when what is left waits for room, for a person or for another device."""
    if state.get(key(scope, "closed")) or "more" in state.get(key(scope, "shown"), {}):
        return bool(state.get(key(scope, "shown"), {}).get("more"))
    return bool(state.get(key(scope, "more")))          # connect_adopt.merge_photos, the readable way


def all_locked(state: dict, scope: str) -> bool:
    """Whether nothing readable of the account's photos is left on the server: the Hub said so to a member. ``closed`` only
    means that nothing more goes there readable."""
    return bool(state.get(key(scope, "closed")) and state.get(key(scope, "sealed")))


def _view(http, address: str, token: str) -> dict:
    """What the Hub says about this account's photos, also to a device without keys: {state, offered, readable}. {}: an older Hub."""
    from .connect_sync import ConnectError
    try:
        return http.get_json(f"{address}/api/sync/v1/photos/state", token=token)
    except ConnectError as error:
        if getattr(error, "status", 0) not in (403, 404, 409):
            raise
        return {}


def locks_first(http, address: str, token: str) -> bool:
    """Whether every photo turned on here goes up encrypted and nothing readable of the account is left on the server: also
    not while its photos are being moved, which can be paused for days."""
    view = _view(http, address, token)
    return bool(view.get("offered")) and not (view.get("readable") or {}).get("count")


def _before(how: dict, shown: dict) -> str:
    """The readable way, as ever."""
    from .connect_photos import PhotoSyncError, sync_photos
    from .connect_sync import HubResponseError
    try:
        return sync_photos(**how)
    except PhotoSyncError as error:
        left = how["state"].get(f"{how['scope']}|photos", {}).get("left", 0)
        if not left:
            raise
        shown["full"] = left        # full: what was sent before is moved all the same, and that makes room
        return str(error)
    except HubResponseError as error:
        if error.status != 409 or getattr(error, "code", "") != "photos_sealed":
            raise
        how["state"][key(how["scope"], "closed")] = True
        return "photos: locked meanwhile by another device; the next pass goes on encrypted"


def _without(why: str, shown: dict, how: dict) -> str:
    """Sync can't carry photos on this device now."""
    state, scope, http = how["state"], how["scope"], how["http"]
    if not state.get(key(scope, "closed")):
        view = _view(http, how["address"], how["token"])
        if not view.get("offered"):
            return _before(how, shown)
        if view.get("state") == "open":
            if why != "no-service":
                shown["question"] = "lock"
            if view["readable"]["count"] or state.get(f"{scope}|photos", {}).get("manifest"):
                return _before(how, shown)
            shown["waits"] = "keys"
            return "photos: stay on this device until Connect Sync is set up"
        state[key(scope, "closed")] = True
    shown["waits"] = why
    return "photos: locked; not synced until this device is in Connect Sync"


class _Round:
    """One round with the service."""

    def __init__(self, files, state, scope, environment, shown, move, clock, answer, merging) -> None:
        from .connect_photos import library_directory
        self.files, self.state, self.scope, self.environment, self.shown = files, state, scope, environment, shown
        self.moving, self.clock, self.answer, self.merging = move, clock, answer, merging
        self.root = library_directory(environment)
        self.items: dict[str, dict] = {}
        self.listed: set[str] = set()
        self.broken: set[str] = set()
        self.token = -1
        self.no_room_for_earlier = 0
        self.save, self.said_at = None, 0.0

    @property
    def record(self) -> dict:
        """What this device knows of its files; while a library is taken into the account, kept apart until it is done."""
        if self.merging:
            kept = self.state.setdefault(key(self.scope, "more"), {})
            return kept.setdefault("record", {"cache": self.state.pop(f"{self.scope}|photo-hashes", {})})
        return self.state.setdefault(f"{self.scope}|photos", {})

    def look(self) -> None:
        answer = self.files.list(ZONE, -1)
        self.token = answer["token"]
        self.items = {item["sha256"]: item for item in answer.get("items", [])}
        self.listed, self.broken = set(self.items), set(answer.get("broken", []))
        complete = answer.get("complete", {})
        if not complete.get("ok", True):
            self.shown["incomplete"] = complete.get("why", "waiting")

    def going(self, name: str, left: int) -> None:
        """Said while it goes on, not only after the pass: a new computer's first one takes minutes, and what the last pass
        said ("add this computer to Sync") isn't true any more. A few photos are through before anybody has read it."""
        from .connect_device import device_word
        from .connect_photo_library import catalog_path
        first = not self.said_at
        if first and left < SAY_FROM and not self.state.get(key(self.scope, "shown"), {}).get("waits") or time.monotonic() - self.said_at < SAY_EVERY and not first:
            return
        self.said_at = time.monotonic()
        shown = {name: left}
        if first and self.save is not None:
            self.state[key(self.scope, "shown")] = {"at": int(time.time()), **shown}        # for Luma Connect
            self.save()
        write_words(catalog_path(self.environment).parent / "sync.json", notice(shown, device_word(self.environment)))

    def looked(self) -> None:
        """How far this pass has seen both zones, for ``wakes``."""
        self.state[key(self.scope, "token")] = self.files.list(ZONE, self.token)["token"] if self.shown.get("sent") or self.shown.get("deleted") else self.token

    # ── deleted for good ──
    def doomed(self) -> list[str]:
        return sorted(set(self.record.get("emptied", {})) & self.listed)

    def delete(self, asked: bool, about: dict) -> None:
        mine = set(self.record.get("mine", [])) | set(about.get("emptied_here", []))
        old = int(time.time() * 1000) - OTHERS_WAIT_MS
        gone = [sha for sha in self.doomed() if sha in mine or self.record["emptied"][sha] < old]
        self.record["mine"] = sorted(mine & self.listed)
        if not gone:
            return
        # Emptying Recently Deleted in Photos asks first, and says how many: that was the answer.
        confirmed = about.get("confirmed", 0) >= len(gone) and set(gone) <= mine
        try:
            self.files.drop(ZONE, gone, asked or confirmed)
        except FileError as error:
            if error.code not in ("Many", "Clock", "Incomplete"):
                raise
            self.shown[{"Many": "delete", "Clock": "clock", "Incomplete": "incomplete"}[error.code]] = len(gone)
            return
        self.shown["deleted"] = len(gone)
        self.listed -= set(gone)
        for sha in gone:
            self.items.pop(sha, None)

    # ── the files ──
    def files_both_ways(self) -> str:
        from . import connect_photos as photos
        from .connect_adopt import withhold
        from .connect_guard import file_identity, recreated, same_store
        from .connect_library import _load, look
        record, root = self.record, self.root
        if not root.is_dir():
            if int(record.get("count", 0) or 0) > 0:
                raise photos.PhotoSyncError(f"The Pictures library at {root} is missing. Nothing was sent or brought here.")
            return "photos: no Pictures library, skipped"
        previous, taken = record.get("cache", {}), dict(record.get("taken", {}))
        too_big: list[str] = []
        begun = time.monotonic()
        items, cache = photos.scan(root, previous, taken, largest=LARGEST, too_big=too_big)
        withheld, unknown = withhold(self.state, self.scope, self.environment, cache, self.listed)
        if unknown and not self.merging:
            raise photos.PhotoSyncError("Photos arrived that Luma hasn’t checked yet. Nothing was sent; the next pass looks again.")
        withheld |= unknown
        local = {item["sha256"] for item in items}
        held = {entry[2] for entry in previous.values()}
        library = file_identity(root)
        had = set(record.get("downloaded", []))
        if held and (not same_store({"file": record.get("library")}, {"file": library}) or recreated(held, local)):
            had = set()                 # a new Pictures folder takes the account's photos back
        had |= local
        paths = {entry[2]: path for path, entry in cache.items()}
        emptied, skip = set(record.get("emptied", {})), set(record.get("skip", []))
        send = [item for item in items if item["sha256"] not in withheld | emptied and
                (item["sha256"] not in self.listed or item["sha256"] in self.broken)]
        fetch = [item for sha, item in self.items.items() if len(sha) == 64 and sha not in had | skip | withheld]
        earlier = [item for item in fetch if item.get("kept")]
        if earlier and (not_now := no_time_for_more()):
            self.shown["earlier"] = [len(earlier), not_now]
            fetch = [item for item in fetch if not item.get("kept")]
        # The newest first, long videos after everything else: they take a slow line for hours.
        for some in (send, fetch):
            some.sort(key=lambda item: str(item["taken_at"]), reverse=True)
            some.sort(key=lambda item: (bool(item.get("kept")), int(item["size"]) > LONG))
        sent = got = 0
        try:
            sent = self._send(send, paths, begun + ROUND_SECONDS / (2 if fetch else 1))
            got = self._fetch(fetch, root / photos.LIBRARY_FOLDER, cache, taken, had, begun + ROUND_SECONDS)
        finally:
            if len(had) < 100_000:
                had &= self.listed | local | {item["sha256"] for item in fetch}
            record.update(count=len(items), cache=cache, library=library, downloaded=sorted(had),
                          taken={sha: when for sha, when in taken.items() if sha in had})
            if got and (signed := _load(self.environment)):
                look(signed, self.environment)      # this account's, also when their drive goes before the next pass
            if too_big:
                self.shown["too_big"] = len(too_big)
        left, more = len(send) - sent, len(fetch) - got - self.no_room_for_earlier
        self._say_earlier({item["sha256"] for item in earlier} & had)
        self.shown.update({name: count for name, count in (("to_send", left), ("to_get", more), ("sent", sent), ("got", got)) if count})
        if self.merging and not self.shown.get("more"):         # what found no room goes, or comes, like anything new
            self.state[f"{self.scope}|photos"] = {**record, "manifest": "", "more": False, "carry": []}
            self.state.pop(key(self.scope, "more"), None)
        elif not left and not more and not self.shown.get("incomplete"):
            self.files.look_after(ZONE)
        return f"photos: {len(items)} in library, sent {sent}, received {got}" + (", more next round" if self.shown.get("more") else "")

    def _say_earlier(self, arrived: set[str]) -> None:
        """Said once, when they're all here, for a few days: how many of the account's photos only Luma's server had."""
        name = key(self.scope, "earlier")
        said = self.state.get(name, {})
        if arrived:
            said = self.state[name] = {"count": said.get("count", 0) + len(arrived), "at": int(time.time())}
        if said and "earlier" not in self.shown and 0 <= time.time() - said["at"] < SAID_DAYS * 86400:
            self.shown["earlier_here"] = said["count"]
        elif said and "earlier" not in self.shown:
            self.state.pop(name)

    def _send(self, items: list[dict], paths: dict[str, str], until: float) -> int:
        sent, room = 0, int(self.moving.get("quota", 0)) - int(self.moving.get("bytes", 0)) if self.moving.get("quota") else LARGEST * 1000
        for number, item in enumerate(items):
            self.going("to_send", len(items) - number)
            sha = item["sha256"]
            if item["size"] > room:
                self.shown["full"] = self.shown.get("full", 0) + 1
                continue
            file = {"sha256": sha, "path": os.path.abspath(paths[sha]), "name": item["name"], "mime": item["mime"],
                    "taken_at": str(item["taken_at"] or ""), "again": sha in self.broken}
            try:
                while not self.files.store(ZONE, file)["stored"]:
                    if time.monotonic() > until:
                        self.shown["more"] = True
                        return sent
            except FileError as error:
                if error.code == "Quota":
                    room = min(room, item["size"] - 1)
                    self.shown["full"] = self.shown.get("full", 0) + 1
                elif error.code == "ServerFull":
                    self.shown["server_full"] = True
                    return sent
                elif error.code not in ("Changed", "NotKept", "Invalid"):
                    raise                   # offline, or asked to wait: what was sent stays sent
                continue
            room -= item["size"]
            sent += 1
            self.listed.add(sha)
            if time.monotonic() > until and sent < len(items):
                self.shown["more"] = True
                break
        return sent

    def _fetch(self, items: list[dict], folder: Path, cache: dict, taken: dict, had: set, until: float) -> int:
        from .connect_photos import _timestamp, _unique
        got = 0
        if items:
            folder.mkdir(mode=0o755, parents=True, exist_ok=True)
        for number, item in enumerate(items):
            self.going("to_get", len(items) - number)
            sha = item["sha256"]
            if shutil.disk_usage(folder).free - int(item["size"]) < (KEEP_FREE_EARLIER if item.get("kept") else KEEP_FREE):
                if item.get("kept"):
                    self.no_room_for_earlier += 1
                    self.shown["earlier"] = [self.no_room_for_earlier, "room"]
                    continue
                self.shown["no_room"] = self.shown.get("no_room", 0) + 1
                continue
            part = folder / f".luma-hub-{sha[:32]}.part"        # the same name each round: a large one goes on
            try:
                while not self.files.load(ZONE, sha, str(part.resolve()))["loaded"]:
                    if time.monotonic() > until:
                        self.shown["more"] = True
                        return got
            except FileError as error:
                if error.code == "Invalid" and part.exists():      # the power went before the service had noted it: anew, next round
                    part.unlink(missing_ok=True)
                    self.shown["more"] = True
                    continue
                if error.code not in ("Broken", "Invalid", "Unknown"):
                    raise
                self.shown["not_whole"] = self.shown.get("not_whole", 0) + 1
                continue
            os.chmod(part, 0o644)
            when = _timestamp(item.get("taken_at"))
            if when is not None:
                os.utime(part, (when, when))
                taken[sha] = str(item["taken_at"])
            target = _unique(folder, str(item.get("name") or "photo"))
            os.rename(part, target)
            about = target.stat()
            cache[str(target)] = [about.st_size, about.st_mtime_ns, sha, item.get("mime", ""), str(item.get("taken_at", ""))]
            had.add(sha)
            got += 1
            if time.monotonic() > until and got < len(items):
                self.shown["more"] = True
                break
        return got

    # ── the way there ──
    def move(self, now: bool) -> None:
        paths = {entry[2]: os.path.abspath(path) for path, entry in self.record.get("cache", {}).items()}
        try:
            after = self.files.move(ZONE, {"paths": paths, "deleted": sorted(self.record.get("emptied", {})),
                                              "trashed": self.record.get("skip", []), "now": now})
        except FileError as error:
            if error.code == "Quota":
                self.shown["full"] = self.shown.get("full", 0) + 1
                return
            raise
        if after["closed"]:
            self.state[key(self.scope, "closed")] = True
        if after["state"] == "sealed":
            self.state[key(self.scope, "sealed")] = True
            self.state.pop(key(self.scope, "now"), None)
        elif after.get("damaged"):
            self.shown["damaged"] = after["damaged"]
        elif after["state"] == "moving":
            self.shown["moving"] = [int(after.get("moved", 0)), int(after.get("moved", 0)) + int(after.get("left", 0))]
            self.shown["more"] = self.shown.get("more") or not after.get("elsewhere")
        elif after.get("key") == "later":
            self.shown["question"] = "key"
        elif after.get("waiting"):
            self.shown["others"] = list(after["waiting"])[:20]


# ── Another device changed something ───────────────────────────────────────

def news(files, zone_client, state: dict, scope: str, environment) -> bool:
    """Whether the account's photos or what is kept about them moved since the last pass here; false for its own changes."""
    from .connect_photo_library import Mirror, ZONE as LIBRARY, mirror_path
    status = files.status(ZONE)
    if status.get("state") != "available":
        return False
    if status["move"]["closed"] and not files.list(ZONE, int(state.get(key(scope, "token"), -1)))["same"]:
        return True
    mirror = Mirror(mirror_path(environment, zone_client.status(LIBRARY)["account"]))
    try:
        return any(row["version"] > mirror.record(row["name"])[0] for row in zone_client.fetch_changes(LIBRARY, mirror.token())["records"])
    finally:
        mirror.close()


def wakes(environment, scope: str, push, stop) -> None:
    """A thread of the watch: a pass as soon as luma-connect-syncd says that another device changed the photos. The Hub's own
    events don't name them: they are Connect Sync's records. Anything wrong here costs only time; the timer syncs too."""
    import sys
    from gi.repository import Gio, GLib
    from .connect_photo_library import BUS_NAME, OBJECT_PATH
    from .connect_sync import _load_state
    delay = 60
    while not stop.is_set():
        files, records, heard = FilesClient(), RecordsClient(), []
        try:
            connection = files._connect()
            files.context.push_thread_default()
            try:
                connection.signal_subscribe(BUS_NAME, FILES, "FilesChanged", OBJECT_PATH, None, Gio.DBusSignalFlags.NONE, lambda *_: heard.append(1))
            finally:
                files.context.pop_thread_default()
            timer = GLib.timeout_source_new_seconds(600)        # what was missed while the service was away
            timer.set_callback(lambda *_: heard.append(1) or True)
            timer.attach(files.context)
            while not stop.is_set():
                files.context.iteration(True)
                if not heard:
                    continue
                time.sleep(3)                                   # changes come in bursts
                while files.context.pending():
                    files.context.iteration(False)
                heard.clear()
                if news(files, records, _load_state(environment), scope, environment):
                    push()
                delay = 60
        except Exception as error:  # noqa: BLE001
            print(f"luma-connect-sync: photos: {error}; looking again in {delay} s", file=sys.stderr)
            stop.wait(delay)
            delay = min(delay * 2, 1800)
        finally:
            for client in (files, records):
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass


# ── What a person is told, and asked ───────────────────────────────────────

ANSWERS = ("lock", "not-now", "delete", "keep")
RECOVERY = ("If you lose all your devices and your recovery key, nobody can open the photos on Luma’s server, not even us. "
            "Photos on your devices aren’t affected.")


def _count(number: int, one: str, many: str) -> str:
    return f"1 {one}" if number == 1 else f"{number:,} {many}"


def notice(shown: dict, device: str, asked: str = "") -> dict:
    """What Photos and Luma Connect say about syncing photos: {text, ask?: {id, title, body, yes, no}, act?: {id, label}}. {}: nothing.
    ``device``: "computer", "phone". ``asked``: "not-now" once the person has said that."""
    if number := shown.get("trash"):
        return {"text": f"{_count(number, 'photo was', 'photos were')} deleted at once.", "ask": {
            "id": "delete", "title": f"Delete {_count(number, 'photo', 'photos')} on all your devices?",
            "body": "They were deleted at once. They stay in Recently Deleted for 30 days.", "yes": "Delete", "no": "Keep Them"}}
    if number := shown.get("delete"):
        return {"text": f"{_count(number, 'photo is', 'photos are')} about to be deleted for good.", "ask": {
            "id": "delete", "title": f"Delete {_count(number, 'photo', 'photos')} for good?",
            "body": "They leave Luma Connect and all your devices. It can’t be undone.", "yes": "Delete", "no": "Keep Them"}}
    if shown.get("waits") == "no-service":
        return {"text": f"Photos aren’t syncing right now. They stay on this {device}."}
    if shown.get("waits") in ("off", "not-member"):
        off = shown["waits"] == "off"
        return {"text": f"Your photos are locked. {'Turn on Sync on' if off else 'Add'} this {device}{'' if off else ' to Sync'} to see them here.",
                "act": {"id": "sync", "label": "Turn On Sync" if off else f"Add This {device if device == 'TV' else device.capitalize()}"}}
    if shown.get("question") == "lock":
        ask = {"id": "lock", "title": "Lock your photos so only you can open them?", "body": f"You can keep using them meanwhile. {RECOVERY}",
               "yes": "Lock Photos", "no": "Not Now"}
        text = ("Photos stay on this " + device + " until they’re locked." if shown.get("waits") else
                "Your photos on Luma’s server aren’t locked. Luma could open them.")
        return {"text": text, "act": {"id": "lock", "label": "Lock Photos"}, **({} if asked == "not-now" else {"ask": ask})}
    if shown.get("question") == "key":
        return {"text": "Luma could still open your photos on its server. They’re locked as soon as you’ve kept your recovery key.",
                "act": {"id": "key", "label": "Recovery Key"}}
    if moving := shown.get("moving"):
        return {"text": f"Locking your photos: {moving[0]:,} of {moving[1]:,}. You can keep using them."}
    if number := shown.get("full"):
        return {"text": f"Your photo storage is full. {_count(number, 'photo or video is', 'photos and videos are')} only on this {device}."}
    if shown.get("server_full"):
        return {"text": f"Luma’s server has no room for photos right now. New ones stay on this {device} for now."}
    if number := shown.get("no_room"):
        return {"text": f"This {device} is almost full. {_count(number, 'photo isn’t', 'photos aren’t')} here yet."}
    if shown.get("clock_off"):
        return {"text": f"This {device}’s clock is wrong. Photos sync again when it’s right."}
    if shown.get("clock"):
        return {"text": f"This {device}’s clock is wrong. Deleted photos stay until it’s right."}
    if shown.get("incomplete") == "older":
        return {"text": f"Luma’s server hasn’t shown this {device} everything. Nothing is deleted until it has."}
    if number := shown.get("to_send"):
        return {"text": f"Sending {_count(number, 'photo', 'photos')}."}
    if number := shown.get("to_get"):
        return {"text": f"Getting {_count(number, 'photo', 'photos')} from your other devices."}
    if earlier := shown.get("earlier"):
        when = {"room": f"when this {device} has more room", "power": f"when this {device} is plugged in",
                "metered": f"when this {device} is on a connection without a data limit"}[earlier[1]]
        return {"text": f"{_count(earlier[0], 'older photo', 'older photos')} from your Luma account will come here {when}."}
    if others := shown.get("others"):
        names = others[0] if len(others) == 1 else f"{others[0]} and {_count(len(others) - 1, 'other device', 'other devices')}"
        return {"text": f"Your photos lock once {names} {'has' if len(others) == 1 else 'have'} updated Luma.", "act": {"id": "now", "label": "Lock Now"}}
    if number := shown.get("earlier_here"):
        return {"text": f"{_count(number, 'photo that was', 'photos that were')} only on Luma {'is' if number == 1 else 'are'} in your library now."}
    if number := shown.get("damaged"):
        return {"text": f"{_count(number, 'older photo', 'older photos')} on Luma’s server {'is' if number == 1 else 'are'} damaged and can’t be locked."}
    if number := shown.get("too_big"):
        return {"text": f"{_count(number, 'video is', 'videos are')} larger than 4 GB and only on this {device}."}
    return {}


PROGRESS = ("moving", "to_send", "to_get")


def tell(state: dict, scope: str, environment, on: bool) -> None:
    """After a pass: the words go where Photos, in its sandbox, can read them (``sync.json`` beside its library), and a new
    question is said once as a notification, which opens Luma Connect."""
    from .connect_device import device_word
    from .connect_photo_library import catalog_path
    shown = state.get(key(scope, "shown"), {}) if on else {}
    said = notice(shown, device_word(environment), str(state.get(key(scope, "asked"), "")))
    write_words(catalog_path(environment).parent / "sync.json", said)
    about, told = said.get("ask"), state.get(key(scope, "told"), "")
    if about and told != about["title"]:
        from .connect_notice import show
        if show(about["title"], about["body"].split(". ")[0].rstrip(".") + ".", f"photos-{about['id']}"):
            state[key(scope, "told")] = about["title"]
    elif not about:
        state.pop(key(scope, "told"), None)


def write_words(path: Path, said: dict) -> None:
    """Only where Photos has a library; nothing about a photo or an account is in it."""
    if not said or not path.parent.is_dir():
        path.unlink(missing_ok=True)
        return
    act = str((said.get("act") or {}).get("id", ""))
    value = json.dumps({"text": said["text"] + (" Open Luma Connect to choose." if said.get("ask") else
                                                " Open Luma Connect to lock them now." if act in ("lock", "now") else " Open Luma Connect." if act else "")})
    try:
        if path.read_text() == value:
            return
    except (OSError, ValueError):
        pass
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    temporary.write_text(value)
    os.replace(temporary, path)


def current(environment=None) -> dict:
    """``notice`` of this device's sign-in, from what the last pass left."""
    from .connect_device import device_word
    from .connect_sync import _load_state, hub_url, load_identity
    identity = load_identity(environment)
    if identity is None:
        return {}
    state, scope = _load_state(environment), f"{hub_url(identity.hub)}|{identity.device_id}"
    shown = state.get(key(scope, "shown"), {})
    said = notice(shown, device_word(environment), str(state.get(key(scope, "asked"), "")))
    return {**said, "look": not any(name in shown for name in PROGRESS) or "ask" in said} if said else {}


def answer(choice: str, environment=None) -> bool:
    """Written down for the next pass. "lock" with Sync set up already: don't wait for the other devices."""
    from .connect_sync import _load_state, _save_state, _sync_lock, hub_url, load_identity
    if choice not in ANSWERS:
        raise ValueError(choice)
    with _sync_lock(environment):
        identity = load_identity(environment)
        if identity is None:
            return False
        state, scope = _load_state(environment), f"{hub_url(identity.hub)}|{identity.device_id}"
        shown = state.get(key(scope, "shown"), {})
        if choice in ("delete", "keep"):
            if not shown.get("trash") and not shown.get("delete"):
                return False                # what was asked about is gone
            state[key(scope, "answer")] = choice
            shown.pop("trash", None), shown.pop("delete", None)
        elif choice == "not-now":
            state[key(scope, "asked")] = "not-now"
        else:
            state[key(scope, "now")] = True
        _save_state(state, environment)
    return True


__all__ = ["sync", "notice", "current", "answer", "FilesClient", "FileError", "ANSWERS"]
