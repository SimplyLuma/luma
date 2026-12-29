# SPDX-License-Identifier: Apache-2.0
"""Room on the Hub: what happens when the account's share or the server is full, and what is freed.

Full (``quota``: the account's own share; ``server_full``: the server, for everybody) stops only what needs room.
Nothing here is lost: what isn't sent stays on this device and goes out later. After a refusal no piece is offered
until ``next`` (15 minutes, doubling to 6 hours), or until the account has more room than it had then.

An app's zone holds the pieces of the states before the newest one too. They are freed once nothing has named them for
some days, sooner when the account fills up (``KEEP``). A device that was away for longer than that finds pieces of its
own old state gone: ``AppData.snapshot`` asks for every piece it uses again and reads the files of those that went.
"""
from __future__ import annotations

import logging
import random
import time
from typing import TYPE_CHECKING

from .hub import HubError

if TYPE_CHECKING:
    from .appdata import AppData, Target

log = logging.getLogger("luma-connect-sync")

FULL = ("quota", "server_full")
FIRST, LONGEST = 15 * 60, 6 * 3600
DAY = 86400
KEEP = ((0.8, DAY), (0.5, 3 * DAY), (0.0, 7 * DAY))     # from this share of the account's room: how long an unnamed piece stays
SIBLING_DAYS = 30
CLOCK = 600                     # a clock further off than this from the Hub's deletes nothing


def is_full(error: Exception) -> bool:
    return isinstance(error, HubError) and error.code in FULL


class NoRoom(HubError):
    """Said by this device, without asking: the Hub would refuse it."""

    def __init__(self, code: str, needs: int = 0) -> None:
        super().__init__(507 if code == "server_full" else 413, "There is no room for this now.", code)
        self.needs = needs


class Room:
    def __init__(self, local, account) -> None:
        self.local, self.account = local, account
        self._sent: tuple[object, int] = (None, 0)       # bytes sent since the Hub last said how much is used

    def took(self, size: int) -> None:
        state = self.account.known_state()
        self._sent = (state, (self._sent[1] if self._sent[0] is state else 0) + size)

    # ------------------------------------------------------------ how much there is
    def usage(self) -> tuple[int, int]:
        """(used, the account's share) as the Hub last said; (0, 0) when it didn't."""
        usage = (self.account.known_state() or {}).get("usage") or {}
        used, quota = usage.get("bytes"), usage.get("quota_bytes")
        if isinstance(used, int) and self._sent[0] is self.account.known_state():
            used += self._sent[1]
        return (used, quota) if isinstance(used, int) and isinstance(quota, int) and quota > 0 else (0, 0)

    def free(self) -> int | None:
        used, quota = self.usage()
        return max(0, quota - used) if quota else None

    # ------------------------------------------------------------ full
    def note(self) -> dict:
        return self.local.get("full", {})

    def refused(self, error: HubError) -> None:
        """The Hub had no room. ``allowance`` other than the account's is one app's own limit: not the account's trouble."""
        if isinstance(error, NoRoom) or getattr(error, "noted", False) or error.body.get("allowance", "account") != "account":
            return
        error.noted = True          # type: ignore[attr-defined]    # one refusal counts once, however far it travels
        before, now = self.note(), time.time()
        tries = before.get("tries", 0) + 1 if before.get("code") == error.code else 1
        pause = min(LONGEST, FIRST * 2 ** (tries - 1)) * random.uniform(0.9, 1.1)
        used, quota = self.usage()
        self.local.put("full", {"code": error.code, "tries": tries, "since": before.get("since", int(now)), "at": int(now),
                                "next": int(now + pause), "used": used, "quota": quota})
        if not before:
            log.info("The Hub has no room (%s): what is new stays on this device; tried again in %.0f min", error.code, pause / 60)

    def closed(self) -> str:
        """The reason nothing is offered to the Hub now, or ""."""
        note = self.note()
        if not note or self.due(note):
            return ""
        return str(note["code"])

    def due(self, note: dict | None = None) -> bool:
        note = self.note() if note is None else note
        if not note:
            return False
        now = time.time()
        if now >= note.get("next", 0) or now < note.get("at", 0) - CLOCK:
            return True
        used, quota = self.usage()
        return note.get("code") == "quota" and quota > 0 and quota - used > max(0, note.get("quota", 0) - note.get("used", 0)) + 1024 ** 2

    def check(self, size: int) -> None:
        """Raises before anything is sent when ``size`` more bytes can't go."""
        code = self.closed()
        if code:
            raise NoRoom(code, size)
        free = self.free()
        if free is not None and size > free:
            raise NoRoom("quota", size)

    def settled(self) -> None:
        """Everything that wanted to go out went."""
        if self.note():
            log.info("There is room on the Hub again")
            self.local.delete("full")

    # ------------------------------------------------------------ freeing
    def keep_seconds(self) -> float:
        used, quota = self.usage()
        share = 1.0 if self.note() else used / quota if quota else 0.0
        return next(keep for least, keep in KEEP if share >= least)

    def clock(self, hub) -> float | None:
        """Now, or None while this device's clock and the Hub's differ: then nothing is deleted by its age."""
        there, now = hub.clock(), time.time()
        return now if there is not None and abs(there / 1000 - now) < CLOCK else None

    def tidy(self, data: "AppData", target: "Target") -> int:
        """Free what no state of the app names any more. Returns how many pieces went.

        Two devices at once: the head is saved again first. Who is about to publish over an older head can't any more and
        looks again (AppData.sync_app); what is named is read after that."""
        engine, now = data.engine, self.clock(data.engine.hub)
        info = engine.zone(target.zone, create=False)
        if info is None or now is None:
            return 0
        engine.fetch(target.zone)
        if not engine.get(target.zone, "head")[1]:
            return 0
        self._old_siblings(engine, target, now)
        zone, key = info["zone"], f"loose:{target.app}"
        held = {row["id"] for row in engine.list_blobs(zone)}
        named = data.named(target)
        if named - held:
            log.warning("%s: %d pieces of its newest state aren't on the Hub", target.app, len(named - held))
            data.send_again(target, named - held)
        seen = self.local.get(key, {})
        loose = {blob: min(now, seen.get(blob, now)) for blob in held - named}
        keep = self.keep_seconds()
        old = sorted(blob for blob, since in loose.items() if now - since >= keep)
        gone = 0
        if old and engine.save(target.zone, "head", engine.get(target.zone, "head")[1])[0]:
            engine.fetch(target.zone)
            old = sorted(set(old) - data.named(target))
            engine.delete_blobs(zone, old)
            gone = len(old)
            log.info("%s: %d pieces of earlier states are gone from the Hub", target.app, gone)
            for blob in old:
                loose.pop(blob, None)
        self.local.put(key, loose)
        return gone

    def _old_siblings(self, engine, target: "Target", now: float) -> None:
        zone = engine.zone_id(target.zone)
        for name, updated in engine.local.updated(zone, "sibling:"):
            if updated and now - updated / 1000 > SIBLING_DAYS * DAY:
                engine.save(target.zone, name, None)


def pieces(manifest: dict | None) -> set[str]:
    """Every piece the files of a state name."""
    rows = [manifest.get("files") or {}, *(manifest.get("arch_files") or {}).values()] if manifest else []
    return {part[0] for files in rows for entry in files.values() for part in (*(entry.get("p") or ()), *(entry.get("pad") or ()))}


def amount(size: int) -> str:
    """"1.5 GB", "520 MB": binary units, as Settings shows storage."""
    return f"{size / 1024 ** 3:.1f} GB".replace(".0 GB", " GB") if size >= 1024 ** 3 else f"{max(1, round(size / 1024 ** 2))} MB"
