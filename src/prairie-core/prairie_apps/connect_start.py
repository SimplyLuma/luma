# SPDX-License-Identifier: Apache-2.0

"""The first sync of a Luma account that has synced nothing yet.

What Luma's own apps sync reaches the Hub without end-to-end encryption (all but what luma-connect-syncd carries).
So nothing of a new account goes there unasked:

- Photos start off. The Hub says whether this account's can go up locked (``locked``, connect_photo_files.locks_first): then
  they are part of what is asked, on by default. Else they come on by themselves once they can, unless somebody has
  touched the switch or said Not Now; a person can turn them on.
- Notes, contacts, calendar and the shared lists are asked about once, all together, in Luma Connect: its page comes by
  itself after a new sign-in (luma_continuity.new_sign_in; a notification where it can't). Until then, and after "Not now", they stay on this device. The answer is this device's; the switches in Luma Connect change it.

An account any device of which has synced one of these keeps the defaults, and so does a sign-in from before this
module: turning off what works would look like loss. The first sign-in ever on a computer is asked in any case (``first``):
nothing works there yet, its page is on the screen, and Not Now has to mean that nothing leaves this computer. If the Hub can't say, nothing is decided and nothing is sent.

``<scope>|start`` in the sync state: "earlier", "ask" or "answered".
"""

from __future__ import annotations

import time

from .connect_services import SERVICES, enabled_services, save_enabled

PHOTOS = "photos"
ASKED = tuple(service.id for service in SERVICES if service.default and service.id != PHOTOS)
TITLE = "Bring your things along?"
TEXT = "Choose in Luma Connect whether your notes, contacts and calendar go to your other devices."


def _synced_before(devices) -> bool:
    known = {PHOTOS, *ASKED}
    return any(row.get("id") in known and (row.get("last_success_at") or row.get("item_count"))
               for device in devices or [] if isinstance(device, dict)
               for row in device.get("services") or [] if isinstance(row, dict))


def settle(state: dict, scope: str, data_directory, *, account, report, save, environment=None, locked=lambda: False) -> None:
    """The first time for a sign-in: what its services start as.

    ``account()`` is the Hub's answer about the account (it raises when there is none), ``report(service, on)`` tells
    the Hub a switch, ``save()`` writes the state, ``locked()``: whether nothing of this account's photos can go up readable.
    """
    key = f"{scope}|start"
    waits = f"{scope}|start-photos"             # when it was last asked whether photos can come on
    if waits in state and not 0 <= time.time() - state[waits] < 86400:
        state[waits] = time.time()
        if locked():
            state.pop(waits)
            save_enabled(data_directory, {**enabled_services(data_directory, environment), PHOTOS: True}, environment)
            report(PHOTOS, True)
        save()
    if key not in state:
        if any(name.startswith(f"{scope}|") for name in state):
            state[key] = "earlier"
        else:
            devices = (account().get("overview") or {}).get("devices")
            if not isinstance(devices, list):
                raise ValueError("the hub said nothing about this account’s devices")
            if _synced_before(devices):
                state[key] = "earlier"
            else:
                first(state, scope, data_directory, report=report, save=save, environment=environment, locked=locked)
        save()


def first(state: dict, scope: str, data_directory, *, report, save, environment=None, locked=lambda: False) -> None:
    """Everything off until there is an answer."""
    waits = not locked()
    enabled = enabled_services(data_directory, environment)
    enabled.update({service: False for service in (PHOTOS, *ASKED)})
    save_enabled(data_directory, enabled, environment)      # off before it is noted: cut here, it is done again
    state[f"{scope}|start"] = "ask"
    if waits:
        state[f"{scope}|start-photos"] = time.time()
    save()
    for service in (PHOTOS, *ASKED):
        report(service, False)


def decided(state: dict, scope: str) -> bool:
    """Whether it is known what this sign-in starts as. Until then nobody can be asked."""
    return any(name.startswith(f"{scope}|") for name in state)


def question(state: dict, scope: str) -> dict | None:
    """What Luma Connect asks, while there is no answer."""
    return {"services": list(ASKED), "photos_locked": f"{scope}|start-photos" not in state} if state.get(f"{scope}|start") == "ask" else None


def answered(state: dict, scope: str, on: bool = True) -> None:
    if not on:
        state.pop(f"{scope}|start-photos", None)        # Not Now is one for photos too, also later
    if state.get(f"{scope}|start") == "ask":
        state[f"{scope}|start"] = "answered"
