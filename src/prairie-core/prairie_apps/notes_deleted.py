# SPDX-License-Identifier: Apache-2.0
"""What Notes' Recently Deleted shows: the deleted pages, newest first, and which one is open.

Reads only. Deleting, restoring and clearing stay NotesStore's (soft_delete_note, restore_note,
clear_deleted), so a page restored from here syncs as any restored page does.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .notes_clearing import days_left, days_left_line

#: Enough of a page's text for its line in a list, read without its formatting or the rest of it.
PREVIEW_CHARS = 400


@dataclass(frozen=True)
class DeletedPage:
    id: str
    title: str
    text: str            # the start of its text on one line; "" when it has none
    deleted_at: str
    modified_at: str

    @property
    def display_title(self) -> str:
        return self.title.strip() or "Untitled page"


def count_deleted(store) -> int:
    return int(store.connection.execute("SELECT COUNT(*) FROM notes WHERE deleted_at IS NOT NULL").fetchone()[0])


def deleted_pages(store) -> tuple[DeletedPage, ...]:
    """Every deleted page, the newest deletion first."""
    rows = store.connection.execute(
        "SELECT id,title,substr(body,1,?) AS text,deleted_at,modified_at FROM notes "
        "WHERE deleted_at IS NOT NULL ORDER BY deleted_at DESC, modified_at DESC, id", (PREVIEW_CHARS,))
    return tuple(DeletedPage(row["id"], row["title"], " ".join(row["text"].replace("￼", "").split()),
                             row["deleted_at"], row["modified_at"]) for row in rows)


def _local(at: str) -> datetime | None:
    try:
        return datetime.fromisoformat(at).astimezone()
    except (TypeError, ValueError):
        return None


def deleted_day(at: str, now: datetime | None = None) -> str:
    """The day a page was deleted, as a list says it: Today, Yesterday, Dec 3, Dec 3, 2025."""
    when, now = _local(at), (now or datetime.now()).astimezone()
    if when is None:
        return ""
    days = (now.date() - when.date()).days
    if days == 0:
        return "Today"
    if days == 1:
        return "Yesterday"
    return when.strftime("%b %-d" if when.year == now.year else "%b %-d, %Y")


def deleted_line(at: str, now: datetime | None = None, days: int | None = None) -> str:
    """The page's own line: Deleted today \u00b7 30 days left, Deleted Dec 3 \u00b7 21 days left. Without days (no
    page is cleared): Deleted today at 2:05 PM, Deleted Dec 3."""
    day = deleted_day(at, now)
    if days is None and day == "Today":
        return "Deleted today at " + _local(at).strftime("%-I:%M %p")
    said = "Deleted " + (day.lower() if day in ("Today", "Yesterday") else day) if day else "Deleted"
    return said if days is None else f"{said} \u00b7 {days_left_line(days)}"


class DeletedView:
    """The open view: its pages and the one shown. `refresh` follows what sync did meanwhile."""

    def __init__(self, store) -> None:
        self.store = store
        self.pages: tuple[DeletedPage, ...] = deleted_pages(store)
        self.days: dict[str, int] = days_left(store)
        self.open_id: str | None = None

    def page(self, note_id: str | None) -> DeletedPage | None:
        return next((page for page in self.pages if page.id == note_id), None)

    def refresh(self) -> bool:
        """Read the pages again. True when the page shown is another one or changed: a page that left
        (restored, or gone) gives its place to the one after it, the last one to the one before it."""
        before, shown = self.pages, self.page(self.open_id)
        self.pages, self.days = deleted_pages(self.store), days_left(self.store)
        if self.open_id is None:
            return False
        now = self.page(self.open_id)
        if now is not None:
            return now != shown
        at = next((index for index, page in enumerate(before) if page.id == self.open_id), 0)
        here = {page.id for page in self.pages}
        order = [page.id for page in (*before[at + 1:], *reversed(before[:at]))]
        self.open_id = next((note_id for note_id in order if note_id in here),
                            self.pages[0].id if self.pages else None)
        return True
