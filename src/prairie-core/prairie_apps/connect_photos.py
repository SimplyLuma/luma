# SPDX-License-Identifier: Apache-2.0

"""Photos sync: the Pictures library, content-addressed.

Each file is identified by its SHA-256. The device sends its whole library as
a manifest, uploads only the bytes the source of truth does not have yet, and
downloads photos other devices added into ``Pictures/Luma Hub``. Hashes are
cached by path, size and modification time, so an unchanged library costs a
directory walk, not a re-read.

Safety rules:
- A library folder that is missing or unreadable is never reported as empty.
- A photo this device ever had — taken here or downloaded — is never
  downloaded again after you delete it.
- Nothing here deletes a file on this device.
- A library that lost most of its photos without them going to the Trash
  sends nothing; a new library (made again, another disk) is a new device
  and takes the account's photos back (connect_guard.py).
- A round downloads at most MAX_DOWNLOADS_PER_ROUND photos and
  MAX_DOWNLOAD_BYTES_PER_ROUND bytes; the rest follows.
- A photo keeps the time it was taken: the account's time for one that
  arrived (its file gets that time), else EXIF, else the file's time.
- A photo another device deleted (``skip``, connect_photo_library.py) is not
  downloaded.
- Once an account's photos are locked nothing goes this way any more: the Hub
  refuses it, and connect_photo_files.py never asks for it again.
- A photo kept back (``photos-withheld`` in the sync state, connect_adopt.py) is
  never sent, as long as the account doesn't have it.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from .connect_guard import file_identity, mass_drop, recreated, refusal, same_store, trashed_paths

LIBRARY_FOLDER = "Luma Hub"
MAX_PHOTO_BYTES = 512 * 1024 * 1024
MAX_MANIFEST_ITEMS = 20000
# One round downloads at most this much; the rest follows in the next rounds.
MAX_DOWNLOADS_PER_ROUND = 250
MAX_DOWNLOAD_BYTES_PER_ROUND = 1024 * 1024 * 1024
_CHUNK = 1024 * 1024
_EXIF_HEAD = 128 * 1024

MEDIA_SUFFIXES = frozenset((
    ".avif", ".gif", ".heic", ".heif", ".jpeg", ".jpg", ".png", ".webp",
    ".m4v", ".mov", ".mp4", ".webm",
))


class PhotoSyncError(RuntimeError):
    pass


class StillReading(PhotoSyncError):
    """The time for this round is up; what was read so far is in the cache."""


def library_directory(environment: dict[str, str] | None = None) -> Path:
    try:
        from .user_directories import photos_directory
        return Path(photos_directory(environment))
    except ImportError:  # an older overlay without the helper
        env = os.environ if environment is None else environment
        return Path(env.get("HOME", str(Path.home()))) / "Pictures"


def sniff(head: bytes) -> str | None:
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"\x1aE\xdf\xa3"):
        return "video/webm"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        brand = head[8:16]
        if any(value in brand for value in (b"avif", b"avis")):
            return "image/avif"
        if any(value in brand for value in (b"heic", b"heix", b"hevc", b"mif1", b"msf1")):
            return "image/heif"
        if b"qt  " in brand:
            return "video/quicktime"
        return "video/mp4"
    return None


def _walk(root: Path, unreadable=None, folders: set | None = None):
    for directory, subdirectories, files in os.walk(root, onerror=unreadable, followlinks=False):
        subdirectories[:] = [name for name in subdirectories if not name.startswith(".")]
        if folders is not None:
            folders.add(Path(directory))
        for name in files:
            if name.startswith(".") or Path(name).suffix.casefold() not in MEDIA_SUFFIXES:
                continue
            yield Path(directory) / name


def photos_here(root: Path, folders: set | None = None) -> list[Path]:
    """Every photo under ``root``, and in ``folders`` every folder. PhotoSyncError when the library or a folder in it isn't there or can't be read:
    what is missing then says nothing about what the person has."""
    def unreadable(error):
        raise PhotoSyncError(f"The Pictures library can’t be read ({error}). Nothing was sent.") from error
    if not root.is_dir():
        raise PhotoSyncError(f"The Pictures library at {root} is not available. Nothing was sent.")
    return list(_walk(root, unreadable, folders))


def _exif_taken(head: bytes) -> str | None:
    """When a JPEG says it was taken (EXIF DateTimeOriginal, with its offset when given), in UTC."""
    from datetime import datetime, timedelta, timezone
    if not head.startswith(b"\xff\xd8"):
        return None
    try:
        index = 2
        tiff = None
        while index + 4 <= len(head):
            if head[index] != 0xFF:
                return None
            marker = head[index + 1]
            if marker == 0xD8 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
                index += 2
                continue
            length = int.from_bytes(head[index + 2:index + 4], "big")
            if marker == 0xE1 and head[index + 4:index + 10] == b"Exif\0\0":
                tiff = head[index + 10:index + 2 + length]
                break
            if marker == 0xDA:
                return None
            index += 2 + length
        if not tiff or tiff[:2] not in (b"II", b"MM"):
            return None
        order = "little" if tiff[:2] == b"II" else "big"

        def number(offset: int, size: int) -> int:
            if offset + size > len(tiff):
                raise IndexError(offset)
            return int.from_bytes(tiff[offset:offset + size], order)

        def entries(offset: int):
            for entry in range(min(number(offset, 2), 512)):
                at = offset + 2 + 12 * entry
                yield number(at, 2), number(at + 2, 2), number(at + 4, 4), at + 8

        def text(kind: int, count: int, at: int) -> str:
            if kind != 2:
                return ""
            start = at if count <= 4 else number(at, 4)
            return tiff[start:start + count].split(b"\0", 1)[0].decode("ascii", "replace").strip()

        fields: dict[int, str] = {}
        for tag, kind, count, at in entries(number(4, 4)):
            if tag == 0x8769:
                for inner, inner_kind, inner_count, inner_at in entries(number(at, 4)):
                    if inner in (0x9003, 0x9011):
                        fields[inner] = text(inner_kind, inner_count, inner_at)
            elif tag == 0x0132:
                fields.setdefault(0x0132, text(kind, count, at))
        stamp = fields.get(0x9003) or fields.get(0x0132)
        if not stamp:
            return None
        when = datetime.strptime(stamp[:19], "%Y:%m:%d %H:%M:%S")
        offset = fields.get(0x9011, "")
        if len(offset) == 6 and offset[0] in "+-" and offset[3] == ":":
            minutes = int(offset[1:3]) * 60 + int(offset[4:6])
            when = when.replace(tzinfo=timezone(timedelta(minutes=minutes if offset[0] == "+" else -minutes)))
        else:
            when = when.astimezone()   # no offset recorded: the camera's clock was this device's local time
        return when.astimezone(timezone.utc).isoformat(timespec="seconds")
    except (IndexError, ValueError, OverflowError):
        return None


def _mtime_taken(mtime: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(mtime, timezone.utc).isoformat(timespec="seconds")


def scan(root: Path, cache: dict[str, list], taken: dict[str, str] | None = None, *, whole: bool = False,
         until: float | None = None, largest: int = MAX_PHOTO_BYTES, too_big: list | None = None) -> tuple[list[dict], dict[str, list]]:
    """Manifest items for every photo under ``root``, and the refreshed hash cache.

    A photo's time is the one the account already has for it (a photo that
    arrived from another device), else the time it was taken (EXIF), else
    the file's modification time.

    ``whole``: all of it or PhotoSyncError, and what is read goes into ``cache`` at once. ``until`` (monotonic):
    StillReading once that has passed, after at least one file.
    """
    if not root.is_dir():
        raise PhotoSyncError(f"The Pictures library at {root} is not available.")
    taken = taken or {}
    items, fresh, seen, read = [], {}, set(), 0
    for path in photos_here(root) if whole else _walk(root):
        try:
            stat = path.stat(follow_symlinks=False)
        except OSError as error:
            if whole:
                raise PhotoSyncError(f"The Pictures library can’t be read ({error}). Nothing was sent.") from error
            continue
        if not 0 < stat.st_size <= largest:
            if stat.st_size and too_big is not None:
                too_big.append(str(path))
            continue
        key = str(path)
        cached = cache.get(key)
        if cached and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
            sha, mime = cached[2], cached[3]
            when = cached[4] if len(cached) > 4 else _mtime_taken(stat.st_mtime)
        else:
            if until is not None and read and time.monotonic() > until:
                raise StillReading(f"The photos on this device are still being read, {len(cache)} so far.")
            digest = hashlib.sha256()
            try:
                with path.open("rb") as stream:
                    head = stream.read(_EXIF_HEAD)
                    mime = sniff(head)
                    if mime is None:
                        continue
                    digest.update(head)
                    for chunk in iter(lambda: stream.read(_CHUNK), b""):
                        digest.update(chunk)
            except OSError as error:
                if whole and not (path.is_symlink() and not path.exists()):
                    raise PhotoSyncError(f"The Pictures library can’t be read ({error}). Nothing was sent.") from error
                continue
            sha = digest.hexdigest()
            read += 1
            when = (_exif_taken(head) if mime == "image/jpeg" else None) or _mtime_taken(stat.st_mtime)
        fresh[key] = [stat.st_size, stat.st_mtime_ns, sha, mime, when]
        if whole:
            cache[key] = fresh[key]
        if sha in seen:
            continue
        seen.add(sha)
        items.append({
            "sha256": sha, "name": path.name[:255], "size": stat.st_size, "mime": mime,
            "taken_at": taken.get(sha) or when,
        })
    if len(items) > MAX_MANIFEST_ITEMS:
        raise PhotoSyncError(f"The library has {len(items)} photos; sync handles {MAX_MANIFEST_ITEMS} for now.")
    return items, fresh


def _unique(folder: Path, name: str) -> Path:
    safe = Path(name).name.lstrip(".") or "photo"
    candidate = folder / safe
    stem, suffix = Path(safe).stem, Path(safe).suffix
    number = 2
    while candidate.exists():
        candidate = folder / f"{stem} ({number}){suffix}"
        number += 1
    return candidate


def _timestamp(value: str) -> float | None:
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def fetch(item: dict, folder: Path, *, address: str, token: str, http) -> Path:
    """One photo of the account, as a file in ``folder``."""
    sha = str(item["sha256"])
    folder.mkdir(mode=0o755, parents=True, exist_ok=True)
    target = _unique(folder, str(item.get("name", "photo")))
    handle, temporary = tempfile.mkstemp(prefix=".luma-hub-", dir=folder)
    os.close(handle)
    try:
        http.download(f"{address}/api/hub/sync/photos/blob/{sha}", Path(temporary), token=token)
        digest = hashlib.sha256()
        with open(temporary, "rb") as stream:
            for chunk in iter(lambda: stream.read(_CHUNK), b""):
                digest.update(chunk)
        if digest.hexdigest() != sha:
            raise PhotoSyncError("A downloaded photo did not match its fingerprint; it was discarded.")
        os.chmod(temporary, 0o644)
        # The photo keeps the time it was taken, not the time it arrived.
        when = _timestamp(item.get("taken_at"))
        if when is not None:
            os.utime(temporary, (when, when))
        os.replace(temporary, target)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return target


def full_line(left: int) -> str:
    what = "1 photo stays" if left == 1 else f"{left:,} photos stay"
    return f"Your Luma Connect photo storage is full. {what} on this device only, and photos from your other devices still arrive."


def manifest_mark(shas) -> str:
    return hashlib.sha256(json.dumps(sorted(shas)).encode()).hexdigest()


def sync_photos(*, address: str, token: str, device_id: str, http, state: dict, scope: str,
                environment: dict[str, str] | None, remote_changed: bool, accept_drop: bool = False) -> str:
    from .connect_adopt import adopting, merge_photos, withhold
    if adopting(state, scope, "photos"):
        return merge_photos(address=address, token=token, device_id=device_id, http=http, state=state, scope=scope,
                            environment=environment)
    from .connect_library import _load, look
    root = library_directory(environment)
    key = f"{scope}|photos"
    record = state.get(key, {})
    if not root.is_dir():
        if int(record.get("count", 0) or 0) > 0:
            raise PhotoSyncError(f"Refusing to sync photos: the Pictures library at {root} is missing. Nothing was sent.")
        return "photos: no Pictures library, skipped"
    previous = record.get("cache", {})
    taken = dict(record.get("taken", {}))
    items, cache = scan(root, previous, taken)
    withheld, unknown = withhold(state, scope, environment, cache)
    if unknown:
        raise PhotoSyncError("Photos arrived that Luma hasn’t checked yet. Nothing was sent; the next pass looks again.")
    items = [item for item in items if item["sha256"] not in withheld]
    local = {item["sha256"] for item in items}
    held = {entry[2] for entry in previous.values()} - withheld
    library = file_identity(root)
    note = ""
    carry = set(record.get("carry", []))
    downloaded_before = set(record.get("downloaded", []))
    if held and (not same_store({"file": record.get("library")}, {"file": library}) or recreated(held, local)):
        # A new Pictures folder (made again, another disk, none of the photos
        # held before): a new device. It keeps holding what it held, so the
        # account does not hide those photos, and takes them back.
        carry |= held - local
        downloaded_before = set()
        note = ", a new Pictures library: taking the account's photos"
    elif held - local:
        gone = held - local
        trashed = trashed_paths(environment)
        explained = {entry[2] for path, entry in previous.items() if entry[2] in gone and path in trashed}
        # In Photos' own Recently Deleted (its Flatpak's Trash), as connect_photo_library.py read it.
        explained |= gone & set(record.get("skip", []))
        unexplained = len(gone - explained)
        if mass_drop(len(held), len(held) - unexplained) and not accept_drop:
            raise PhotoSyncError(refusal("photos", unexplained, len(held), "without going to the Trash"))
    carry -= local
    uploaded = downloaded = 0
    listing = None
    if carry or remote_changed or "downloaded" not in record or record.get("more"):
        listing = http.get_json(f"{address}/api/hub/sync/photos", token=token).get("items", [])
    by_listing = {str(item.get("sha256", "")): item for item in listing or [] if isinstance(item, dict)}
    if listing is not None:
        # Only what the account still has can be taken back.
        carry &= set(by_listing)
        if "downloaded" not in record and len(local | by_listing.keys()) <= MAX_MANIFEST_ITEMS:
            carry |= by_listing.keys() - local - withheld      # a new sign-in: what is gone from here since the last one isn't deleted
    if withheld & by_listing.keys():    # another device sent it: it is the account's, and this device's from the next round on
        withhold(state, scope, environment, cache, by_listing)
    carried = [{field: by_listing[sha][field] for field in ("sha256", "name", "size", "mime", "taken_at")}
               for sha in sorted(carry)]
    manifest_print = manifest_mark(local | carry)
    waits = record.get("full_until", 0) > time.time()       # there was no room a moment ago: not asked for every photo again
    left = refused = 0
    if manifest_print != record.get("manifest") or record.get("pending") and not waits:
        reply = http.post_json(f"{address}/api/hub/sync/photos/manifest",
                               {"device_id": device_id, "items": items + carried}, token=token)
        by_sha = {item["sha256"]: item for item in items}
        paths = {entry[2]: path for path, entry in cache.items()}
        pending = [sha for sha in reply.get("missing", []) if sha in by_sha]
        for number, sha in enumerate(pending):
            if waits:
                left = len(pending)
                break
            path = Path(paths[sha])
            try:
                http.put_file(f"{address}/api/hub/sync/photos/blob/{sha}", path, by_sha[sha]["size"], token=token)
            except Exception as error:  # noqa: BLE001 - the HTTP layer's own class; anything it doesn't answer for goes on
                status = getattr(error, "status", 0)
                if status in (413, 415, 422):       # this one can't sync; the others can
                    refused += 1
                    continue
                if status != 507:
                    raise
                left = len(pending) - number
                record["full_tries"] = min(record.get("full_tries", 0) + 1, 4)
                record["full_until"] = time.time() + 3600 * record["full_tries"]
                break
            uploaded += 1
        record["pending"] = bool(left)
        if left:
            record["left"] = left
        else:
            for name in ("full_until", "full_tries", "left"):
                record.pop(name, None)
    deleted = set(record.get("skip", []))
    # Everything this device has ever held, not only what it downloaded.
    downloaded_before |= local
    more = False
    if listing is not None:
        folder = root / LIBRARY_FOLDER
        budget = MAX_DOWNLOAD_BYTES_PER_ROUND
        for item in listing:
            sha = str(item.get("sha256", ""))
            if sha in local or sha in downloaded_before or sha in deleted or sha in withheld or len(sha) != 64:
                continue
            size = int(item.get("size", 0) or 0)
            if downloaded >= MAX_DOWNLOADS_PER_ROUND or (downloaded and size > budget):
                more = True   # the rest comes in the next rounds
                break
            fetch(item, folder, address=address, token=token, http=http)
            if _timestamp(item.get("taken_at")) is not None:
                taken[sha] = str(item["taken_at"])
            downloaded_before.add(sha)
            budget -= size
            downloaded += 1
        if len(listing) < MAX_MANIFEST_ITEMS:
            # What the account no longer lists need not be remembered.
            downloaded_before &= set(by_listing) | local
            taken = {sha: value for sha, value in taken.items() if sha in downloaded_before}
    record.update({"manifest": manifest_print, "count": len(items), "cache": cache, "library": library,
                   "downloaded": sorted(downloaded_before), "taken": taken, "carry": sorted(carry), "more": more})
    if downloaded:
        # The new files belong in this device's manifest; the next round sends it.
        record["manifest"] = ""
        if signed := _load(environment):
            look(signed, environment)       # this account's, also when their drive goes before the next pass
    state[key] = record
    if left := record.get("left", 0):
        raise PhotoSyncError(full_line(left))       # after what came in was noted: only sending waits
    if refused:
        note += f", {refused} can’t sync"
    return f"photos: {len(items)} in library, uploaded {uploaded}, downloaded {downloaded}" + (
        ", more next round" if more else "") + note
