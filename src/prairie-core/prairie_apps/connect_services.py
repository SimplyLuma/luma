# SPDX-License-Identifier: Apache-2.0

"""What a person controls about Luma Connect on this device.

Every switch says, before it is flipped, exactly what happens — and does only
that. The rule behind all of them: turning something off never deletes
anything from this device or from another device. At most it takes back from
Luma Cloud what this device alone put there.

This module is the one place those words and those effects live, so the Luma
Connect app, the command line and tests all read the same promise.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import subprocess
import tempfile


@dataclass(frozen=True)
class Service:
    id: str
    name: str
    on: str
    off: str
    default: bool = True


SERVICES = (
    Service("calendar", "Calendar",
            "Your Luma calendar and tasks stay in step with your other devices through Luma’s server. They aren’t "
            "end-to-end encrypted yet, so Luma could read them.",
            "Your Luma events and tasks are copied into Personal on this device, then the Luma "
            "calendar and task list are disconnected here. Nothing is deleted from Luma Cloud or your "
            "other devices."),
    Service("notes", "Notes",
            "Notes on this device are kept on Luma’s server and appear on your other devices. They aren’t "
            "end-to-end encrypted yet, so Luma could read them.",
            "This device stops sending and receiving notes. Its notes no longer show in Luma Connect, but "
            "their text stays on Luma’s server for now. They stay on this device, and your other devices "
            "keep theirs."),
    Service("contacts", "Contacts",
            "Your Luma contacts stay in step with your other devices through Luma’s server. They aren’t "
            "end-to-end encrypted yet, so Luma could read them.",
            "Your Luma contacts are copied into Personal on this device, then the Luma address book "
            "is disconnected here. Nothing is deleted from Luma Cloud or your other devices."),
    Service("photos", "Photos",
            "Photos from this device are kept on Luma’s server, and photos from your other devices arrive in "
            "Pictures › Luma Hub. They aren’t end-to-end encrypted yet, so Luma could see them.",
            "This device stops sending and receiving photos. Photos only this device had are hidden "
            "in Luma Connect and stay on Luma’s server. Nothing is deleted here or on your other devices."),
    Service("world-clocks", "Clocks",
            "Cities you add in Clock appear on your other devices. On a phone, alarms follow you to your other phones.",
            "This device stops sharing clocks and alarms. They stay as they are, here and elsewhere."),
    Service("weather-places", "Weather",
            "Places you add in Weather appear on your other devices.",
            "This device stops sharing places. Its places stay as they are, here and elsewhere."),
    # Off until a person turns them on: what people wrote and who they called
    # is sealed at rest on the Hub for now, and end-to-end encryption is a
    # launch requirement (docs/decisions/021-message-sync-privacy.md).
    Service("messages", "Messages",
            "Your text and picture messages from this device are kept in Luma Cloud and appear on your "
            "other devices. This device sends its history once, then new messages as they arrive.",
            "This device stops sending and receiving messages. Nothing is deleted from Luma Cloud or your "
            "other devices, and the messages on this device stay.", default=False),
    Service("calls", "Call history",
            "Calls made and received on this device are listed on your other devices. Call audio is never "
            "sent to Luma Cloud.",
            "This device stops sending and receiving call history. Nothing is deleted from Luma Cloud or "
            "your other devices, and the history on this device stays.", default=False),
    Service("leaf-books", "Books",
            "Where you are in each book, and your highlights, notes and bookmarks, follow you to your other "
            "devices. The books themselves are not copied.",
            "This device stops sharing reading. Its positions and highlights stay here, and your other devices "
            "keep theirs."),
    Service("tide-sources", "Music",
            "Music servers you add in Tide, and your playlists and favourite songs, appear on your other "
            "devices. Server passwords go to your other devices too, except TVs: sign in on a TV itself.",
            "This device stops sharing music servers, playlists and favourites. What is already here stays, "
            "with its passwords."),
)
# Photos, once nothing of the account's goes up readable any more (connect_photo_files.py).
PHOTOS_LOCKED_ON = ("Photos are encrypted before they leave this device, and photos from your other devices arrive in "
                    "Pictures › Luma Hub. Only your devices can open them.")
PHOTOS_LOCKED_OFF = "This device stops sending and receiving photos. Nothing is deleted here or on your other devices."
SERVICE_IDS = tuple(service.id for service in SERVICES)
# Sync steps that ride another service's switch: tasks share the calendar's
# account; alarms are Clock's, like world clocks.
SERVICE_OF = {"tasks": "calendar", "photo-library": "photos", "tide-library": "tide-sources",
              **{f"clock-alarms-{klass}": "world-clocks" for klass in ("computer", "handheld", "tv")}}


def settings_file(data_directory: Path) -> Path:
    return data_directory / "services.json"


# A TV is shared by whoever is in the room (ADR-054 §3): photos from your
# other devices do not arrive on it unless you turn Photos on there.
OFF_ON_TV = frozenset({"photos"})
SETTINGS_VERSION = 2


def default_enabled(service: Service, klass: str) -> bool:
    return False if klass == "tv" and service.id in OFF_ON_TV else service.default


def enabled_services(data_directory: Path, environment: dict[str, str] | None = None) -> dict[str, bool]:
    from .connect_device import device_class
    klass = device_class(environment)
    try:
        stored = json.loads(settings_file(data_directory).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        stored = {}
    stored = stored if isinstance(stored, dict) else {}
    # Before version 2 every default was written down whenever any switch
    # changed, so a stored "on" for a TV-off service was not a choice.
    chosen = stored.get("_version") == SETTINGS_VERSION
    return {service.id: bool(stored.get(service.id, default_enabled(service, klass))
                             if chosen or service.id not in OFF_ON_TV or klass != "tv"
                             else default_enabled(service, klass))
            for service in SERVICES}


def save_enabled(data_directory: Path, enabled: dict[str, bool], environment: dict[str, str] | None = None) -> None:
    from .connect_device import device_class
    klass = device_class(environment)
    data_directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(prefix=".services-", dir=data_directory)
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"_version": SETTINGS_VERSION,
                       **{service.id: bool(enabled.get(service.id, default_enabled(service, klass)))
                          for service in SERVICES}}, stream, sort_keys=True)
        os.chmod(temporary, 0o600)
        os.replace(temporary, settings_file(data_directory))
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def forget_state(state: dict, scope: str, service: str) -> None:
    """Drop what this device remembers about a service, so turning it back on
    starts from a full, safe exchange rather than assuming nothing changed."""
    keys = {
        "notes": [f"{scope}|notes"],
        "contacts": [f"{scope}|contacts", f"{scope}|contacts-dav"],
        "calendar": [f"{scope}|calendar", f"{scope}|tasks"],
        "world-clocks": [f"{scope}|collection|world-clocks",
                         *(f"{scope}|collection|clock-alarms-{klass}" for klass in ("computer", "handheld", "tv"))],
        "weather-places": [f"{scope}|collection|weather-places"],
        "tide-sources": [f"{scope}|collection|tide-sources", f"{scope}|tide-secrets",
                         f"{scope}|collection|tide-library"],
        "leaf-books": [f"{scope}|collection|leaf-books"],
    }.get(service, [])
    for key in keys:
        state.pop(key, None)
    if service == "photos" and f"{scope}|photos" in state:
        record = dict(state[f"{scope}|photos"])
        # Keep what was already downloaded, so turning photos back on does not
        # bring back photos deleted here meanwhile; resend the library.
        for field in ("manifest", "count"):
            record.pop(field, None)
        state[f"{scope}|photos"] = record
    for key in ("revision", "revision-held"):
        state.pop(f"{scope}|{key}", None)


def disconnect_calendar(state: dict, scope: str, environment=None, save=lambda: None) -> str:
    """Copy the Luma calendar and task list into Personal on this device, then remove them here. ``save``
    writes the state: what was copied is on disk before its source goes."""
    from .calendar_backend import CalendarUnavailable, list_sources, remove_calendar
    from .connect_calendar import LOCAL_CALENDAR, copy_home, login, server_event_versions
    from .connect_library import back_home
    from .connect_tasks import disconnect_tasks
    record = state.get(f"{scope}|calendar", {})
    try:
        sources = {source.uid: source for source in list_sources()}
    except CalendarUnavailable:
        return "calendar service unavailable; nothing changed on this device"
    uid = record.get("source_uid")
    if not uid or uid not in sources:
        events = "no Luma calendar on this device"
    else:
        back_home(state, scope, "calendar")
        save()
        copied = copy_home(state, scope, "calendar", uid, LOCAL_CALENDAR, lambda: server_event_versions(
            *login(record, scope, uid)), environment) if LOCAL_CALENDAR in sources else 0
        if copied is None:
            events = "Personal did not accept the events; the Luma calendar was kept"
        else:
            save()
            remove_calendar(uid)
            events = f"copied {copied} event(s) into Personal and disconnected the Luma calendar"
    return f"{events}; {disconnect_tasks(state, scope, environment, save)}"


def disconnect_earlier(state: dict, scope: str, libraries, environment=None, save=lambda: None) -> list[str]:
    """Take away the Luma calendar, task list and address book of an earlier registration that was replaced
    without signing out (enrol --force): the Hub still accepts it, so this device would go on syncing them
    with its account. Done as signing out does; what can't be reached now is taken away on the next pass.
    Only another account's: those of the same person signing in again stay as they are, and aren't copied."""
    from .connect_contacts import disconnect_contacts
    device = scope.rsplit("|", 1)[-1]
    earlier = {key.rsplit("|", 1)[0] for key, record in state.items()
               if key.rsplit("|", 1)[-1] in ("calendar", "tasks", "contacts-dav") and isinstance(record, dict)
               and record.get("source_uid")}
    lines = []
    for other in sorted(other for other in earlier if other.rsplit("|", 1)[-1] != device):
        for keys, disconnect in ((("calendar", "tasks"), disconnect_calendar), (("contacts-dav",), disconnect_contacts)):
            keys = [f"{other}|{key}" for key in keys if state.get(f"{other}|{key}", {}).get("source_uid")]
            if not keys or libraries.own(other.rsplit("|", 1)[-1]) is not False:
                continue
            try:
                said = disconnect(state, other, environment, save)
            except Exception as error:  # noqa: BLE001 - another program's service: the pass goes on without it
                said = f"unavailable ({error})"
            if "unavailable" not in said and "did not accept" not in said:
                # The key stays: it says which registration the library was synced under (connect_library.py).
                state.update({key: {"removed": True} for key in keys})
                lines.append(f"earlier sign-in: {said}")
    return lines


def stop_units() -> None:
    for unit in ("luma-connect-sync-watch.service", "luma-connect-sync.path", "luma-connect-sync.timer"):
        try:
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=15)
        except (OSError, subprocess.SubprocessError):
            pass


def catalogue(environment: dict[str, str] | None = None) -> list[dict]:
    from .connect_device import device_class
    klass = device_class(environment)
    return [{**asdict(service), "default": default_enabled(service, klass)} for service in SERVICES]
