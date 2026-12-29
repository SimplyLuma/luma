# SPDX-License-Identifier: Apache-2.0
"""What a person decides about settings that arrive from their other devices (REVIEW "Inheritance and decline UX").

* **At join, one choice.** A device that has never synced settings asks once, right after it joins: use the
  account's look and settings (the default), or keep this device's. "Keep" is the engine's ``seed: device``: for
  every key the account already has, this device records the account's clock without applying, so nothing changes
  here and nothing is sent until the person changes something. Keys the account doesn't have yet go out as
  usual. Joining on Luma Connect's or Settings' page, which says that settings follow the person, is that answer
  (Sync.take_account_settings). Else the question waits up to ``CHOICE_SECONDS``; unanswered, the account's look is used.
* **After that, no prompts.** A pass that changes something the person can see (wallpaper, dark mode, accent,
  window buttons, the dock, keyboard layouts) is kept as one *pass*, and the service shows one quiet notification
  for it: "Appearance updated from Dell", with **Undo** and **Keep on this device only**.
  - Undo puts back the values the pass replaced and sends nothing.
  - Keep on this device only does the same and adds those keys to this device's own list: they are no longer
    sent from here or taken here. Other devices are unaffected.
"""
from __future__ import annotations

import secrets
import time

CHOICE_SECONDS = 600
VISIBLE_CATEGORIES = {"appearance", "wallpaper", "keyboard", "dock"}
# Settings-category keys a person sees change at once; the others (privacy ages, workspaces) apply quietly.
VISIBLE_KEYS = ("org.gnome.desktop.wm.preferences/button-layout", "org.gnome.shell/favorite-apps",
                "org.gnome.desktop.interface/clock-format", "org.gnome.desktop.interface/clock-show-seconds",
                "org.gnome.desktop.interface/clock-show-date", "org.gnome.desktop.interface/clock-show-weekday",
                "org.gnome.desktop.interface/show-battery-percentage", "org.project_luma.shell-state/shelf-",
                "org.project_luma.shell-state/dock-", "org.project_luma.shell-state/status-",
                "org.project_luma.shell-state/window-border-", "org.gnome.desktop.a11y.interface/high-contrast",
                "org.project_luma.shell-state/reduce-transparency")
WORDS = {"appearance": "Appearance", "wallpaper": "Wallpaper", "keyboard": "Keyboard", "dock": "Dock", "settings": "Settings"}


def visible(category: str, name: str) -> bool:
    return category in VISIBLE_CATEGORIES or any(name == key or (key.endswith("-") and name.startswith(key)) for key in VISIBLE_KEYS)


class Choices:
    """This device's answers: the join choice, the last visible pass and the keys kept on this device only."""

    def __init__(self, local) -> None:
        self.local = local

    # -- at join
    def join_state(self) -> dict:
        return self.local.get("settings_join", {}) or {}

    def ask_if_new(self, fresh: bool) -> bool:
        """Raise the question once, on a device that has never synced settings. Returns whether it was raised now."""
        if self.join_state() or not fresh:
            if not self.join_state():
                self.local.put("settings_join", {"state": "done", "choice": "account", "at": int(time.time()), "asked": False})
            return False
        self.local.put("settings_join", {"state": "pending", "at": int(time.time())})
        return True

    def waiting(self) -> bool:
        """Settings wait for the answer (at most CHOICE_SECONDS; then the account's look is used)."""
        state = self.join_state()
        if state.get("state") != "pending":
            return False
        if time.time() - float(state.get("at", 0)) < CHOICE_SECONDS:
            return True
        self.answer("account", timed_out=True)
        return False

    def answer(self, choice: str, timed_out: bool = False) -> None:
        if choice not in {"account", "device"}:
            raise ValueError("choice is account or device")
        self.local.put("settings_join", {"state": "done", "choice": choice, "at": int(time.time()), "timed_out": timed_out})
        if choice == "device":
            self.local.put("settings_seed", "device")

    def seed(self) -> str:
        return self.local.get("settings_seed") or "account"

    def seeded(self) -> None:
        """The first pass after a "keep this device's" answer ran: later categories turned on take the account's."""
        self.local.delete("settings_seed")

    # -- keys kept on this device only
    def device_only(self) -> set[str]:
        return set(self.local.get("settings_device_only", []) or [])

    def set_device_only(self, names: set[str], on: bool) -> None:
        kept = self.device_only()
        kept = kept | names if on else kept - names
        self.local.put("settings_device_only", sorted(kept))

    # -- the last visible pass
    def record_pass(self, changes: list[dict]) -> dict | None:
        """Keep the visible changes of one pass (with what they replaced) for Undo. Returns the pass, or None."""
        shown = [change for change in changes if visible(change["category"], change["name"])]
        if not shown:
            return None
        devices = sorted({change["from"] for change in shown if change.get("from")})
        record = {"id": secrets.token_hex(8), "at": int(time.time()), "from": devices[0] if len(devices) == 1 else "",
                  "categories": sorted({change["category"] for change in shown}, key=list(WORDS).index), "changes": shown}
        self.local.put("settings_pass", record)
        return record

    def last_pass(self) -> dict | None:
        return self.local.get("settings_pass")

    def take_pass(self, pass_id: str) -> dict:
        record = self.last_pass()
        if not record or record.get("id") != pass_id:
            raise KeyError(pass_id)
        self.local.delete("settings_pass")
        return record


def headline(record: dict, device_name: str = "") -> str:
    words = [WORDS[c] for c in record.get("categories", []) if c in WORDS]
    what = words[0] if len(words) == 1 else (" and ".join([", ".join(words[:-1]), words[-1]]) if words else "Settings")
    if len(words) > 1:
        what = what[0] + what[1:].lower()
    return f"{what} updated from {device_name}" if device_name else f"{what} updated from your other device"
