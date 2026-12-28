# SPDX-License-Identifier: Apache-2.0

"""The first sync of a Luma account that has synced nothing yet.

What Luma's own apps sync reaches the Hub without end-to-end encryption (all but what luma-connect-syncd carries).
So nothing of a new account goes there unasked:

- Photos stay on where the Hub takes them encrypted (connect_photo_files.py: nothing goes before this device has keys,
  and the question about those is its own). Elsewhere they start off, and come on by themselves once it does, unless
  somebody has touched the switch; a person can turn them on.
- Notes, contacts, calendar and the shared lists are asked about once, all together, in Luma Connect. Until then,
  and after "Not now", they stay on this device. The answer is this device's; the switches in Luma Connect change it.

An account any device of which has synced one of these keeps the defaults, and so does a sign-in from before this
module: turning off what works would look like loss. If the Hub can't say, nothing is decided and nothing is sent.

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


def settle(state: dict, scope: str, data_directory, *, account, report, save, environment=None, tell=None, locked=lambda: False) -> None:
    """The first time for a sign-in: what its services start as.

    ``account()`` is the Hub's answer about the account (it raises when there is none), ``report(service, on)`` tells
    the Hub a switch, ``save()`` writes the state, ``tell(title, text)`` shows a notification, ``locked()``: whether the
    Hub takes this account's photos encrypted.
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
                enabled, off = enabled_services(data_directory, environment), ASKED
                if not locked():
                    off, state[waits] = (PHOTOS, *ASKED), time.time()
                enabled.update({service: False for service in off})
                save_enabled(data_directory, enabled, environment)      # off before it is noted: cut here, it is done again
                state[key] = "ask"
                save()
                for service in off:
                    report(service, False)
                if tell is not None:
                    tell(TITLE, TEXT)
        save()


def question(state: dict, scope: str) -> dict | None:
    """What Luma Connect asks, while there is no answer."""
    return {"services": list(ASKED), "photos_locked": f"{scope}|start-photos" not in state} if state.get(f"{scope}|start") == "ask" else None


def answered(state: dict, scope: str) -> None:
    if state.get(f"{scope}|start") == "ask":
        state[f"{scope}|start"] = "answered"
