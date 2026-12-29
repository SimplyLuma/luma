# SPDX-License-Identifier: Apache-2.0
"""One device's Sync: the pieces put together, used by the service and the CLI.

A cycle brings the account key up to date, publishes this device's apps,
installs the ones other computers have, and syncs each closed app's data.
Every cycle starts from what is on the device and what the Hub has, so a
cycle cut short (offline, a crash, a full quota) is finished by the next.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from . import apps, apps_used, appdata, camera, clipboard, crypto, device_data, glide, hop, nearby, passwords, portal_secrets, profile, sessions, settings_sync, wifi
from . import quiet as quiet_points
from .account import Account, SyncStateError
from .crypto import CryptoError, b64
from .engine import Engine, LocalState, state_directory
from .hub import OFFLINE, Hub, HubError, Offline, load_registration, refuses
from .keystore import KeystoreError, open_keystore
from .room import amount, is_full
from .settings_choice import Choices

log = logging.getLogger("luma-connect-sync")
CATEGORIES = ("apps", "app_data", "settings", "appearance", "wallpaper", "keyboard", "dock", "wifi", "passwords", "browser", "clipboard")
PHASE_ONE = {"apps", "app_data", *settings_sync.CATEGORIES, "clipboard", "wifi", "passwords"}   # the categories that sync today; the browser follows
# Wi-Fi is on everywhere (every class shares it). Passwords are on for computers and handhelds, where only items apps mark
# syncable go; off on a TV, which never reads that vault (turned on, a TV shares only its own apps' sign-ins with TVs).
DEFAULT_OFF = {"wallpaper"}
# A TV's home is drawn over the shared wallpaper (luma-shell !644): it follows the other devices' unless turned off.
DEFAULT_ON_FOR = {("wallpaper", "tv")}
DEFAULT_OFF_BY_CLASS = {"tv": {"passwords"}}
# An app with no build for this CPU yet is looked for again this often (Sync installs it once one appears).
TIDY, TIDY_FULL = 86400, 4 * 3600     # how often earlier app data on the Hub is freed (room.py)
NOT_YET_RECHECK = 12 * 3600
# An app waiting for an update before newer data applies asks Depot to look at most this often.
UPDATE_ASK_SECONDS = 6 * 3600
# Each device's list of the apps it has, in the apps zone: "presence:<device id>".
PRESENCE = "presence:"
# "Apps follow me", per device: on (Depot apps arrive on their own, the rest are offered), ask (everything is offered)
# or off (the apps category is off: nothing arrives and nothing is sent).
FOLLOW_MODES = ("on", "ask", "off")
# Records in the apps zone that aren't apps: another device's choice for this one from Depot's "Also on" chips.
TARGET = "target:"
NOT_APPS = (TARGET, "presence:")


DMI_CHASSIS = Path("/sys/class/dmi/id/chassis_type")
DEVICE_TREE_CHASSIS = Path("/sys/firmware/devicetree/base/chassis-type")
MACHINE_INFO = Path("/etc/machine-info")
# What the image or the boot says the device is (luma-shell-state reads the same two for its TV posture).
DECLARED = (Path("/etc/luma-device-class"), Path("/run/luma/experience"))
DECLARED_CLASSES = {"tv": "tv", "television": "tv", "phone": "handheld", "handset": "handheld", "handheld": "handheld",
                    "tablet": "handheld", "mobile": "handheld", "computer": "computer", "desktop": "computer",
                    "laptop": "computer"}
# App data (folder snapshots) syncs between computers only (ADR-054 §3: handhelds in Phase 3, never on a TV).
APP_DATA_CLASSES = {"computer"}


def device_class() -> str:
    """Computer, Handheld or TV (ADR-054 §3): LUMA_DEVICE_CLASS, else what the image declares (/etc/luma-device-class,
    /run/luma/experience), else machine-info's CHASSIS, else the machine's.

    A Raspberry Pi set up as a TV has no DMI and no chassis-type: only the declaration says it is a TV. Phones have no
    DMI either; their device tree's chassis-type says "handset".
    """
    configured = os.environ.get("LUMA_DEVICE_CLASS", "")
    if configured in {"computer", "handheld", "tv"}:
        return configured
    for path in DECLARED:
        try:
            declared = path.read_text().split()[:1]
        except OSError:
            continue
        if declared and declared[0].strip().lower() in DECLARED_CLASSES:
            return DECLARED_CLASSES[declared[0].strip().lower()]
    chassis = ""
    try:
        for line in MACHINE_INFO.read_text().splitlines():
            if line.startswith("CHASSIS="):
                chassis = line.partition("=")[2].strip().strip("\"'").lower()
    except OSError:
        pass
    if not chassis:
        try:
            dmi = DMI_CHASSIS.read_text().strip()
        except OSError:
            dmi = None
        if dmi is not None:
            return "handheld" if dmi == "30" else "computer"    # a tablet; convertibles (31) and detachables (32) are computers
        try:
            chassis = DEVICE_TREE_CHASSIS.read_bytes().split(b"\0", 1)[0].decode("ascii", "replace").strip().lower()
        except OSError:
            chassis = ""
    if chassis in {"handset", "tablet", "watch"}:
        return "handheld"
    if chassis == "tv":
        return "tv"
    return "computer"


def recovery_notice(replaced: dict) -> dict:
    """The "new recovery key" notice. why: "asked" (recovery-key --replace, Settings' Replace…) or "removed" (the
    device that kept it went; older notices carry no why)."""
    why = replaced.get("why", "removed")
    detail = "You made a new recovery key. " if why == "asked" else \
        "Your recovery key was replaced when the device that kept it was removed. "
    return {"reason": "new_recovery_key", "at": replaced.get("at"), "why": why,
            "detail": detail + "Write down the new one; the old words no longer work."}


# How old the Hub's device list may be when something asks for it (Sync.devices).
DEVICES_MAX_AGE = 300.0


def _own_apps(method):
    """The apps API serves whoever is signed in now; this Sync's work on it is always for this Sync's own sign-in."""
    @wraps(method)
    def call(self, *args, **kwargs):
        if getattr(self, "apps_binding", None) is None:
            return method(self, *args, **kwargs)
        with self.apps_api.pinned(self.apps_binding):
            return method(self, *args, **kwargs)
    return call


def _held(sync, kind: str) -> bool:
    """What is here of this data type is another account's: its pass doesn't run (device_data.py)."""
    owners = getattr(sync, "owners", None)
    return owners is not None and bool(owners.held(kind))


OFFER_APP = "Sync this app with this account"      # ClaimDeviceData("apps:<app>")


def _whose(owners) -> dict[str, dict]:
    if owners is None:
        return {"other_account": {}, "held": {}, "only_here": {}, "apps_only_here": []}
    apart = owners.apps_apart() if not owners.reason("apps") else {}
    return {"other_account": owners.status(), "held": owners.rows(), "only_here": owners.only_here(),
            "apps_only_here": [{"app": name, **({"offer": OFFER_APP} if who == "ask" else {})} for name, who in sorted(apart.items())]}


def _apps_apart(sync, here: set[str]) -> set[str]:
    """Apps here that aren't the signed-in account's (device_data.Owners.whose_app): installed while another account
    was signed in, or at a time nobody can place across a switch. They stay, and this account isn't told about them
    (device_data.kept_apart refuses any write that names one). Owners come from what was kept when each app was first
    seen, never from what a list reads now."""
    apart = set(sync.owners.apps_apart()) if getattr(sync, "owners", None) is not None else set()
    if sorted(apart) != sync.local.get("foreign:apps", []):
        sync.local.put("foreign:apps", sorted(apart))
    seen = sorted(here - apart)
    if seen != sync.local.get("apps_seen"):
        sync.local.put("apps_seen", seen)
    if device_data.returning(sync.local, "apps") and sync.local.get("foreign:apps:checked"):
        device_data.returned(sync.local, "apps")        # nothing here is compared any more: the owners say it
    return apart


def _recheck_sent_apps(sync, published: dict) -> bool:
    """Once per sign-in: what 1.luma.50 sent from here after another account's sign-in. It ended the marks of
    _apps_apart when a list named nothing, so an app added under the other account may have gone to this one. What the
    account had here before (``had``) is its own; each app record a registration of this account here wrote since that
    isn't its own by the same rule as any app's (Owners.whose_app; not seen now counts as not known) goes from the
    account (the app stays here), and so does its name from this device's lists. Registrations of this version carry
    ``foreign:apps:checked`` and are left alone. Returns whether a record was taken back."""
    owners = getattr(sync, "owners", None)
    if owners is None or sync.local.get("foreign:apps:checked"):
        return False
    after, checked, before, had = device_data.came_back(owners, "apps", "apps_seen")
    owners.apps_had(set(had))
    unchecked, me = after - checked, sync.hub.device
    taken = {name for name, (_version, value, writer) in published.items()
             if writer in unchecked and not name.startswith(NOT_APPS) and isinstance(value, dict) and owners.whose_app(name) != "mine"}
    drop = taken | set(owners.apps_apart())
    for name, (_version, value, writer) in published.items() if taken else ():
        said = value.get("apps") if name.startswith(PRESENCE) and isinstance(value, dict) else None
        if name in taken:
            sync.engine.save(apps.ZONE, name, None)
        elif isinstance(said, list) and drop & set(said) and writer == name[len(PRESENCE):] and writer in after | before:
            if writer == me:
                sync.engine.save(apps.ZONE, name, {**value, "apps": [app for app in said if app not in drop]})
            else:
                sync.engine.save(apps.ZONE, name, None)       # an earlier sign-in here: its list is this device's, too
    if taken:
        log.warning("%d app record(s) sent after another account's sign-in were taken back", len(taken))
    sync.local.put("foreign:apps:checked", True)
    return bool(taken)


class Sync:
    owners: "device_data.Owners | None" = None     # whose the data on this device is
    apps_binding = None                 # this sign-in, as the apps API knows it (apps_api/accounts.py)
    previous: "Sync | None" = None      # the sign-in this one replaced: its last cycle ends before this one's first begins
    heard_seq = 0                       # the newest account sequence the service's long-poll heard of
    _signal_lock = threading.Lock()     # the long-poll and the sync thread both tell Glide, Hop and Nearby

    def _device_class(self, service: bool) -> str:
        """The service says what this device is and leaves it for the other programs of this user (luma-sync join), whose
        environment may lack the class the service was started with."""
        own = device_class()
        if not service:
            known = self.local.get("device_class")
            return known if known in {"computer", "handheld", "tv"} else own
        if self.local.get("device_class") != own:
            self.local.put("device_class", own)
        return own

    recheck = False                         # the next cycle asks the Hub for the account, idle or not (service.poller)

    def __init__(self, apps=None, *, service: bool = False) -> None:
        registration = load_registration()
        if registration is None:
            raise SyncStateError("signed_out", "Sign in to Luma Connect first.")
        self.registration = registration
        self.hub = Hub(registration)
        self.local = LocalState(state_directory(registration.device) / "state.sqlite")
        self.keystore = open_keystore()
        self.device_class = self._device_class(service)
        self.account = Account(self.hub, self.keystore, self.local, self.device_class)
        self.engine = Engine(self.hub, self.account, self.local)
        self.owners = device_data.Owners(self.local, registration.device, self.account.bundle, self.hub, self.account.bundle_to_show)
        self.owners.signed_in()
        self.engine.refuses = self.owners.refuses
        self.engine.kept_apart = lambda label, name, value: device_data.kept_apart(self.owners, label, name, value)
        self.appdata = appdata.AppData(self.engine, self.local, registration.device, registration.name or socket.gethostname())
        # Checked again, live, right before a snapshot is published or an update swapped in (review M3).
        self.appdata.still_quiet = lambda app: app not in quiet_points.running()
        self.sessions = sessions.Sessions(self.engine, self.account, self.local, registration.device,
                                           lambda: self.devices(fresh=False))   # as of the last cycle: no request per publish
        self.clipboard = clipboard.Clipboard(self.engine, self.account, self.local, registration.device, self.devices,
                                             enabled=self.clipboard_on)
        self.cameras = camera.Cameras(self.engine, self.account, self.local, registration.device, self.devices, self.keystore)
        self.glide = glide.Glide(self.engine, self.account, registration.device, self.devices)
        self.hop = hop.Hop(self.engine, self.account, registration.device, self.devices)
        self.nearby = nearby.Nearby(self.engine, self.account, registration.device, self.devices)
        self.system_settings = settings_sync.SystemSettings(self.engine, self.local, registration.device, self.device_class)
        self.wifi = wifi.Wifi(self.engine, self.local, registration.device)
        self.passwords = passwords.Passwords(self.engine, self.local, registration.device, self.device_class)
        self._watcher = None
        self.events: list[tuple[str, tuple]] = []
        self._sizes: dict[str, tuple[float, int]] = {}
        self._settings_lock = threading.Lock()
        self._listing: dict[str, object] | None = None    # each zone's sequence at the last finished cycle
        self._signalled: dict[str, object] | None = None  # each offer zone's sequence when Glide, Hop, Nearby were told
        self.listed_seq: int | None = None                  # the Hub sequence the zones were last listed for (list_zones)
        self.last: dict[str, object] = self.local.get("last", {})
        self.apps_api, self.apps_cycle = apps if apps is not None else make_apps()
        if self.apps_api is not None:
            self.apps_binding = self.apps_api.attach(self)

    def answer_device_data(self, answer: str, kinds: list[str], device: str) -> list[str]:
        """The answer to "Sync what's on this computer?": "adopt" or "keep", for the types that were shown and the sign-in
        they were shown for (GetState's this_device). Nothing changes when one of them isn't asked about any more."""
        asked = {kind for kind, row in self.owners.rows().items() if row.get("answers")}
        if answer not in ("adopt", "keep") or not kinds:
            raise SyncStateError("unknown_answer", "The answer is adopt or keep, for at least one data type.")
        if device != self.hub.device or not set(kinds) <= asked:
            raise SyncStateError("changed", "What isn’t syncing has changed since you were asked. Nothing was changed.")
        if answer == "adopt":
            if 0 < len(set(kinds) & set(device_data.SECRETS)) < len(set(kinds)):
                raise SyncStateError("unknown_answer", "Passwords, Wi-Fi networks and app sign-ins are answered on their own.")
            return [one for kind in kinds for one in self.claim_device_data(kind)]
        done = self.owners.keep(kinds)
        if done:
            self.emit("StateChanged")
        return done

    def claim_device_data(self, kind: str = "") -> list[str]:
        try:
            if kind.startswith("apps:"):           # one app whose install nobody can place: it syncs from now on
                self.owners.give_app(kind[len("apps:"):])
                done = [kind]
            else:
                done = self.owners.claim(kind)
        except ValueError as error:
            raise SyncStateError("unknown_category", str(error)) from None
        if done:
            self.recheck = True                     # the next cycle isn't idle, also when one is running now
            self.local.put("cycle_seq", None)
            self.local.put("claimed", self.local.get("claimed", 0) + 1)
            self.emit("StateChanged")
        return done

    _counted = 0.0

    def _count_held(self, again: bool = False) -> None:
        """How many items of each held type are here, for GetState. Local only, no secrets read; a store that can't be
        asked now has no count."""
        if self.owners is None or (not again and time.monotonic() - self._counted < 60):
            return
        self._counted = time.monotonic()
        root = Path.home() / ".var/app"
        folders = lambda: [path for path in root.iterdir() if path.is_dir() and any(path.iterdir())] if root.is_dir() else []  # noqa: E731
        count = {"apps": lambda: len(apps.installed_names()), "app_data": lambda: len(folders()),
                 "sign_ins": lambda: sum(portal_secrets.keyring_file(path.name).is_file() for path in folders()),
                 "passwords": lambda: self.passwords.count(), "wifi": lambda: self.wifi.count(),
                 "settings": lambda: self.system_settings.count(self._setting_categories())}
        found = {}
        for kind, ask in count.items():
            if self.owners.reason(kind):
                try:
                    found[kind] = ask()
                except Exception as error:  # noqa: BLE001 - a count is extra
                    log.debug("%s can't be counted now: %s", kind, error)
        if found != self.local.get("held_counts", {}):
            self.local.put("held_counts", found)
            self.emit("StateChanged")

    def clipboard_on(self) -> bool:
        settings = self.settings()
        return bool(settings["enabled"] and settings["categories"]["clipboard"] and self.account.activated())

    def device_map(self) -> dict:
        """Devices of the account as the apps API shows them, from the last cycle (no Hub request)."""
        return self.local.get("apps_devices", {})

    @property
    def watcher(self):
        return self._watcher

    @watcher.setter
    def watcher(self, watcher) -> None:
        # The service's watcher also wakes a cycle when a synced setting changes here.
        self._watcher = watcher
        if watcher is not None and hasattr(watcher, "watch_settings"):
            try:
                watcher.watch_settings(self.system_settings.watched())
                self.system_settings.expect = getattr(watcher, "expect", None)
                self.system_settings.by_person = getattr(watcher, "by_person", None)
            except Exception as error:  # noqa: BLE001 - no GSettings here: the 5-minute look still finds changes
                log.warning("Settings changes aren't watched: %s", error)

    def _setting_categories(self) -> set[str]:
        categories = self.settings()["categories"]
        return {name for name in settings_sync.CATEGORIES if categories.get(name)}

    # ------------------------------------------------------------ settings on this device
    def settings(self) -> dict:
        values = self.local.get("settings", {})
        off = DEFAULT_OFF | DEFAULT_OFF_BY_CLASS.get(getattr(self, "device_class", ""), set())
        categories = {name: values.get("categories", {}).get(name, name not in off or (name, self.device_class) in DEFAULT_ON_FOR)
                      for name in CATEGORIES}
        if getattr(self, "device_class", "computer") not in APP_DATA_CLASSES:
            categories["app_data"] = False      # not on this kind of device, whatever was stored
        follow = values.get("apps_follow") if values.get("apps_follow") in {"on", "ask"} else "on"
        return {"enabled": values.get("enabled", True), "categories": categories,
                "apps_follow": follow if categories["apps"] else "off"}

    def set_setting(self, *, enabled: bool | None = None, category: str | None = None, on: bool | None = None,
                    apps_follow: str | None = None) -> None:
        values = self.local.get("settings", {})
        if enabled is not None:
            values["enabled"] = enabled
        if category is not None:
            if category not in CATEGORIES:
                raise SyncStateError("unknown_category", f"There is no {category} category.")
            values.setdefault("categories", {})[category] = bool(on)
        if apps_follow is not None:
            if apps_follow not in FOLLOW_MODES:
                raise SyncStateError("unknown_mode", f"Apps follow me can't be {apps_follow}.")
            # Off is the apps category turned off; on and ask turn it back on.
            values.setdefault("categories", {})["apps"] = apps_follow != "off"
            if apps_follow != "off":
                values["apps_follow"] = apps_follow
        self.local.put("settings", values)
        self.emit("StateChanged")

    def _after_previous(self) -> None:
        """Wait for the last pass of the account that was signed in before. Its Hub refuses by now, so it ends at its next
        request. Only then may this account's data reach the device, where the other account's pass could pick it up."""
        previous = self.previous
        if previous is not None:
            with previous.exclusive():
                pass
            with previous._settings_lock:
                self.previous = None

    @contextmanager
    def exclusive(self):
        """One cycle or key change at a time, between the service and the CLI."""
        self._after_previous()
        path = self.local.path.parent / "sync.lock"
        with open(path, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def emit(self, name: str, *args) -> None:
        self.events.append((name, args))

    # ------------------------------------------------------------ the cycle
    def local_fingerprint(self) -> str:
        """Cheap: what is installed, and the metadata of every closed app's folder. No Hub request."""
        parts = sorted(apps.installed_names()) + sorted(apps_used.present())
        data_on = self.settings()["categories"]["app_data"]
        for app, target in sorted(appdata.targets(self.hub.device).items()):
            if not data_on or not target.syncs or not self.appdata.enabled(app):
                continue                    # a folder that never syncs (Steam, an app turned off) is never read
            if self.watcher is None or self.watcher.quiet(app):
                parts.append(app + json.dumps(appdata.fingerprint(target.folder, self.appdata.patterns_for(target)), sort_keys=True))
                parts.append(json.dumps(portal_secrets._stamp(target.app)))   # sign-ins change without the synced folder changing
        try:
            parts.append(self.system_settings.fingerprint(self._setting_categories()))
        except Exception:  # noqa: BLE001 - no GSettings (a test or a broken session): nothing to compare
            pass
        for name, part in self._parts():
            try:
                parts.append(name + part.fingerprint())
            except Exception:  # noqa: BLE001 - no NetworkManager or keyring here: nothing to compare
                pass
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def idle(self, remote_seq: int | None) -> bool:
        """Nothing new on the Hub since the last full cycle, and nothing new here: skip the cycle entirely."""
        if self.recheck or remote_seq is None or remote_seq != self.local.get("cycle_seq") or self.last.get("code") == "keys_unreadable":
            return False
        if self.apps_cycle is not None and self.apps_cycle.has_work():
            return False
        if self.waiting_and_quiet() or self._room_due():
            return False
        if self.local.get("empty:passwords") or self.local.get("empty:wifi"):
            return False                    # a store that listed nothing after a switch is asked again (device_data.unanswered)
        return self.local_fingerprint() == self.local.get("cycle_local")

    def waiting_and_quiet(self) -> bool:
        """Newer state waited on an app that is quiet now (it may have closed while the last cycle ran), or its folder was
        found empty and has to be so again (AppData._away). A missing one changes local_fingerprint when it is back."""
        for app in appdata.targets(self.hub.device):
            state, empty = (self.appdata.info(app).get(name) for name in ("state", "empty"))
            if (state == "waiting" and empty != 0 or state == "synced" and empty) and (self.watcher.quiet(app) if self.watcher else app not in quiet_points.running()):
                return True
        return False

    def list_zones(self, seq: int) -> None:
        """The Hub answered a wait with ``seq``: list the zones once for it (service.poller). The settings pass and
        a light cycle for that sequence use this listing instead of each asking again."""
        if self.account.activated() and self.last.get("state") == "up_to_date":
            self.engine.refresh_zones()
            self.listed_seq = self.engine.listed_for = seq

    def _listed_for(self, seq: int | None) -> bool:
        return seq is not None and self.engine.listed_for == seq

    @_own_apps
    def cycle(self, *, only_app: str | None = None, remote_seq: int | None = None) -> dict:
        settings = self.settings()
        started = time.time()
        requests_at_start = self.hub.requests
        if only_app is None and self.idle(remote_seq):
            if self.account.activated():
                self._count_held()
            return self.last
        if not self.account.activated() and not (only_app is None and self._come_back()):
            # Off until the person turns it on here: no Hub request, no network at all.
            return self._record("new", "Sync is off on this device.")
        with self.exclusive():
            recheck, self.recheck = self.recheck, False
            claimed = self.local.get("claimed", 0)
            if (only_app is None and not recheck and self._listed_for(remote_seq) and self.last.get("state") == "up_to_date"
                    and settings["enabled"] and self._only_light_zones_changed()):
                # The wait's own listing shows only Continue or settings zones moved: no account or zone request.
                return self._light(listing=self._listed(), seq=remote_seq, started=started, requests_at_start=requests_at_start)
            try:
                standing = self.account.refresh()
                seq_at_start = int(self.account.state(fresh=False).get("seq", 0))
                if standing == "member":
                    # One listing, after the sequence above: a zone whose newest change this device has already read
                    # is not asked again (engine.fetch); a change after it raises the sequence and wakes another cycle.
                    self.engine.refresh_zones()
                    self.listed_seq = self.engine.listed_for = seq_at_start
            except Offline as error:
                return self._offline(error)
            except HubError as error:
                refused = refuses(error)
                if refused == "not_enrolled":
                    return self._record("revoked", "This device was removed from Luma Connect.", code=refused)
                if refused == "not_enabled":     # the Hub lets only some accounts use Sync (owner-only for now)
                    return self._record("attention", "Sync isn't open to this account yet. Everything on this device stays.",
                                        code="not_enabled")
                if error.status == 429:
                    return self._record("syncing", str(error), code="rate_limited")
                raise
            except SyncStateError as error:
                return self._record("attention", str(error), code=error.code)
            except KeystoreError as error:
                return self._record("attention", str(error), code="keys_unreadable")
            if standing == "revoked":
                self.account.forget()
                if self.apps_api is not None:
                    self.apps_api.forget_all()       # §9.5: a removed device drops every app mirror
                return self._record("revoked", "This device no longer syncs. Everything on it stays.")
            if standing != "member":
                return self._record(standing, "")
            if not settings["enabled"]:
                return self._record("paused", "Sync is off on this device.")
            if self.last.get("state") == "new":
                self._record("syncing", "")         # the first cycle after turning Sync on can take a while
            if self.owners is not None:
                before = self.owners.settled()
                self.owners.settle()
                self._count_held(again=not before)
            self.engine.listing_fresh, self._had_no_room = True, False
            listing = self._listed()
            if only_app is None and remote_seq is not None and self._only_light_zones_changed():
                # Another device's Continue session or settings moved the sequence (a Continue snapshot goes out on
                # every window change): bring the sessions in; settings have their own pass. No apps or app data
                # pass, no per-app requests: that pass ran ~27 Hub requests on every other device's window change.
                return self._light(listing=listing, seq=seq_at_start, started=started, requests_at_start=requests_at_start)
            try:
                if only_app is None:
                    self.reseal_offers()            # before the apps pass, which can take minutes on a new device
                self._joins()
                # App data is what fills the account. A part without room there (room.py) doesn't stop the next. The order
                # stays: whose the sign-ins are is settled with the app data, before the passwords pass.
                if settings["categories"]["apps"] and not only_app:
                    self._as_there_is_room(self.sync_apps)
                if settings["categories"]["app_data"]:
                    self._as_there_is_room(self.sync_appdata, only_app)
                if not only_app and self._setting_categories():
                    self._as_there_is_room(self.sync_settings)
                for name, part in self._parts() if not only_app else ():
                    self._as_there_is_room(self._run_part, name, part)
                if only_app is None:
                    self._as_there_is_room(self._cameras)
                    self._as_there_is_room(self._continue)
                    if self.clipboard_on():
                        self.clipboard.tidy()
                    self._as_there_is_room(self._publish_profile)
                if self.apps_cycle is not None and not only_app:
                    self._remember_devices()
                    self._as_there_is_room(self.apps_cycle.run)
            except Offline as error:
                return self._offline(error)
            except HubError as error:
                if error.code == "rekey_pending":
                    return self._record("syncing", "Replacing keys after a device was removed.")
                if error.status == 429:
                    return self._record("syncing", str(error), code="rate_limited")
                raise
            finally:
                self.engine.listing_fresh = False
            if only_app is None:
                self._peers_changed(listing)
                self._listing = listing
                # Our own writes raised the sequence; the next cycle sees them once and is then idle.
                whole = not self._apps_failed() and (
                    self.owners is None or self.owners.settled() and self.local.get("claimed", 0) == claimed)
                self.local.put("cycle_seq", seq_at_start if whole else None)
                self.local.put("cycle_local", self.local_fingerprint())
                if not self._had_no_room:
                    self.engine.room.settled()
            if time.time() - self.local.get("pruned", 0) > 86400:
                self.appdata.prune_versions()
                self.local.put("pruned", int(time.time()))
            if only_app is None:
                self._answer_joins()
                self._tidy()
            requests = self.hub.requests - requests_at_start
            if requests > 40:
                log.info("A full cycle took %d Hub requests in %.1f s", requests, time.time() - started)
            return self._record("up_to_date", "", seconds=round(time.time() - started, 2), requests=requests)

    _had_no_room = False

    def _as_there_is_room(self, part, *args) -> None:
        """One part of the cycle. The Hub without room for it ends this part, not the rest."""
        try:
            part(*args)
        except HubError as error:
            if not is_full(error):
                raise
            self._no_room(error)

    def _no_room(self, error: HubError) -> None:
        self._had_no_room = True
        self.engine.room.refused(error)

    def _continue(self) -> None:
        self.sessions.refresh()
        try:
            self.sessions.publish()
        finally:
            if self.sessions.take_arrived():
                self.emit("ContinueOfferChanged")

    def _room_due(self) -> bool:
        room = getattr(getattr(self, "engine", None), "room", None)
        return room is not None and (room.due() or self.account.activated() and self._tidy_due(room))

    def _tidy_due(self, room) -> bool:
        return time.time() - self.local.get("tidied", 0) >= (TIDY_FULL if room.note() else TIDY)

    def _answer_joins(self) -> None:
        """The device approved here waits for this before it deletes any photo in the account (files.py)."""
        if not self.local.get("approved"):
            return
        from .files import Files
        try:
            (vars(self).get("files") or vars(self).setdefault("files", Files(self))).answer_joins()
        except Offline:
            raise
        except (HubError, SyncStateError, CryptoError) as error:
            log.info("The new device is told another time what is here: %s", error)

    def _tidy(self) -> None:
        """Once a day, and every few hours while there is no room: earlier states nothing names any more go (room.py)."""
        room = self.engine.room
        if not self._tidy_due(room):
            return
        self.local.put("tidied", int(time.time()))
        if not self.settings()["categories"]["app_data"] or _held(self, "app_data"):
            return
        for app, target in sorted(appdata.targets(self.hub.device).items()):
            if not target.syncs or not self.appdata.enabled(app):
                continue
            try:
                room.tidy(self.appdata, target)
            except Offline:
                raise
            except (HubError, appdata.SnapshotAborted, CryptoError, ValueError, KeyError, TypeError) as error:
                if isinstance(error, HubError) and error.status == 429:
                    raise
                log.info("%s: earlier states are freed another time: %s", app, error)

    def _light(self, *, listing: dict, seq: int, started: float, requests_at_start: int) -> dict:
        self._peers_changed(listing)
        self.engine.listing_fresh = True
        try:
            self.sessions.refresh()
            if self.sessions.take_arrived():
                self.emit("ContinueOfferChanged")
        except Offline as error:
            return self._offline(error)
        except HubError as error:
            if error.status == 429:
                return self._record("syncing", str(error), code="rate_limited")
            raise
        finally:
            self.engine.listing_fresh = False
        self.local.put("cycle_seq", seq)
        self._listing = listing
        return self._record("up_to_date", "", seconds=round(time.time() - started, 2),
                            requests=self.hub.requests - requests_at_start)

    def _peers_changed(self, listing: dict | None = None) -> None:
        """Glide, Hop and Nearby read the offers themselves (GlidePeers, HopPeers, NearbyPeers): tell each one whose
        zone moved since it was last told. Called by every finished cycle, light or full, and by the long-poll as soon
        as a listing shows an offer moved: a device that just joined has its first cycle (apps, app data) ahead of it,
        and luma-hop, which asked before the sign-in and heard SignedOut, reads its peers again only on this signal.
        The first listing after the start tells each one whose zone exists."""
        listing = self._listed() if listing is None else listing
        with self._signal_lock:
            told = getattr(self, "_signalled", None)
            told = told if told is not None else (self._listing or {})
            now = dict(told)
            for zone, signal, *said in ((glide.ZONE, "GlidePeersChanged"), (hop.ZONE, "HopPeersChanged"), (nearby.ZONE, "NearbyPeersChanged"),
                                        ("photos-library", "FilesChanged", "photos-files"), ("photos-files", "FilesChanged", "photos-files")):
                zone_id = self.engine.zone_id(zone)
                seq, was = listing.get(zone_id), told.get(zone_id)
                if isinstance(seq, int) and isinstance(was, int) and seq < was:
                    continue                # a cycle's listing from before the long-poll's: nothing new
                if seq != was:
                    self.emit(signal, *said)
                now[zone_id] = seq
            self._signalled = now

    def offers_heard(self) -> None:
        """The long-poll heard another device's change (service.poller, after list_zones). When no listing was made for
        it (a cycle is running: the first after a join can take minutes), the zones are listed here and the offer
        zones' newer sequences handed to the engine, so GlidePeers, HopPeers and NearbyPeers fetch them; a newer
        sequence only ever makes a read fetch. Then Glide, Hop and Nearby are told."""
        if not self.account.activated():
            return
        if self.engine.hub_seq is not None and self._listed_for(self.engine.hub_seq):
            self._peers_changed()
            return
        listed = {zone["zone"]: zone for zone in self.hub.get("zones")["zones"]}
        offers = {self.engine.zone_id(label) for label in (glide.ZONE, hop.ZONE, nearby.ZONE)}
        known = dict(self.engine._zones)
        for zone_id in offers & set(listed):
            seq, was = listed[zone_id].get("seq"), (known.get(zone_id) or {}).get("seq")
            if zone_id not in known or (isinstance(seq, int) and isinstance(was, int) and seq > was):
                known[zone_id] = listed[zone_id]
        self.engine._zones = known          # one rebind: the sync thread sees the old or the new listing, whole
        self._peers_changed({zone_id: listed[zone_id].get("seq") for zone_id in offers if zone_id in listed})

    def reseal_offers(self) -> None:
        """A device joined or left: this device's Glide, Hop and Nearby offers are sealed again for the members now,
        so a device that just joined can reach this one at once, not when luma-glide, luma-hop or luma-nearbyd next
        renews (up to five minutes)."""
        for offers in (self.glide, self.hop, self.nearby):
            try:
                offers.reseal()
            except (Offline, HubError) as error:
                log.info("%s: the offer is sealed again on the next cycle (%s)", offers.ZONE, error)

    def refresh_offers(self) -> dict[str, str]:
        """The network is back (a resume, a new Wi-Fi): this device's Glide, Hop and Nearby offers go out again first,
        so the other devices can list it within seconds instead of after the cycle or the clients' next renewal.
        What became of each ("published", "unchanged", "offline", ...); "offline" or "paused" asks for another try."""
        out = {}
        for offers in (self.glide, self.hop, self.nearby):
            try:
                result = offers.republish()
            except Offline:
                result = "offline"
            except HubError as error:
                result = "paused" if error.status == 429 else "failed"
                if result == "failed":
                    log.warning("%s: the offer didn't go out after the network came back (%s)", offers.ZONE, error)
            if result is not None:
                out[offers.ZONE] = result
        return out

    def _only_light_zones_changed(self) -> bool:
        """Every zone with something new since this device last read it is the Continue, Glide, Hop or Nearby zone or a settings zone,
        nothing changed here, and the sequence moved because of one (not a join, a device or a key change)."""
        if self.idle_local_changed():
            return False
        if self.local.get("cycle_seq") is None:
            return False                    # a claim, or a sign-in whose account isn't known yet: every type is looked at
        if self._listing is None:
            return False                    # the first cycle of this process looks at everything
        light = {self.engine.zone_id(sessions.ZONE), self.engine.zone_id(glide.ZONE), self.engine.zone_id(hop.ZONE), self.engine.zone_id(nearby.ZONE)} | {self.engine.zone_id(f"settings-{c}-{k}") for c in settings_sync.CATEGORIES
                                                       for k in ("shared", *settings_sync.CLASSES, *settings_sync.DOCK_GROUPS)}
        changed = {zone for zone, seq in self._listed().items() if self._listing.get(zone) != seq}
        changed |= set(self._listing) - set(self._listed())
        return bool(changed) and changed <= light

    def _listed(self) -> dict[str, object]:
        return {zone: info.get("seq") for zone, info in self.engine._zones.items()}

    def idle_local_changed(self) -> bool:
        if self.apps_cycle is not None and self.apps_cycle.has_work():
            return True
        if self.waiting_and_quiet():
            return True
        return self.local_fingerprint() != self.local.get("cycle_local")

    def _cameras(self) -> None:
        """Continuity Camera (camera.py): this device's offer and the asks for it; never fails the cycle."""
        try:
            if self.cameras.cycle():
                self.emit("CamerasChanged")
        except (Offline, HubError):
            raise
        except Exception:  # noqa: BLE001
            log.exception("camera: the cycle failed")

    def _offline(self, error: Exception) -> dict:
        """The Hub couldn't be reached: said so in the status ("Paused" with this line in Settings), never silence."""
        return self._record("offline", OFFLINE + " Sync tries again on its own.", reason=str(error))

    def hub_refuses(self) -> bool:
        """The Hub doesn't let this account use Sync (any more): nothing leaves, whatever this device still holds."""
        return bool(self._refused(self.last or {}))

    @staticmethod
    def _refused(last: dict) -> str:
        return str(last.get("refused") or (last.get("code") if last.get("code") in ("not_enabled", "not_enrolled") else ""))

    def _come_back(self) -> bool:
        """Sync goes on by itself for an account that had it on this computer before it signed out (account.come_back)."""
        def before(device: str) -> dict | None:
            path = state_directory(device) / "state.sqlite"
            if not path.is_file():
                return None
            local = LocalState(path)
            return {key: value for key in ("last", "settings", "earlier_here") if (value := local.get(key)) is not None}
        try:
            with self.exclusive():
                return self.account.come_back(before)
        except (HubError, KeystoreError) as error:
            log.info("Sync will look again whether it was on here before: %s", error)
            return False

    def _record(self, state: str, detail: str, **extra) -> dict:
        prev = self.local.get("last", {})
        since = prev.get("since", prev.get("at")) if prev.get("state") == state else int(time.time())
        self.last = {"state": state, "detail": detail, "at": int(time.time()), "since": since, **extra}
        if state == "up_to_date":
            self.last["last_sync"] = int(time.time())
        else:
            self.last["last_sync"] = self.local.get("last", {}).get("last_sync")
        # Only the Hub's word ends a refusal, not an outage or a pause that comes after it.
        refused = self._refused(self.last) or (self._refused(prev) if state == "offline" or extra.get("code") == "rate_limited" else "")
        if refused:
            self.last["refused"] = refused
        self.local.put("last", self.last)
        blocked = lambda last: bool(self._refused(last)) or last.get("state") == "revoked"  # noqa: E731
        if blocked(prev) != blocked(self.last) and getattr(self, "apps_api", None) is not None:
            api = self.apps_api             # the apps' status follows (``no-account``): the service sends it after the cycle
            api.events.extend((key, "StatusChanged", "", {}) for key in list(api.status_seen))
        self.emit("StateChanged")
        return self.last

    # ------------------------------------------------------------ apps installed
    @staticmethod
    def _same(a: dict, b: dict) -> bool:
        strip = lambda value: {k: v for k, v in value.items() if k not in {"from", "class"}}  # noqa: E731
        return strip(a) == strip(b)

    def sync_apps(self) -> None:
        if _held(self, "apps"):
            return
        self.engine.fetch(apps.ZONE)
        published = self.engine.all(apps.ZONE)
        used = apps_used.local_records(self.hub.device, self.device_class)
        mine = apps.local_records(self.hub.device, self.device_class)
        owners = getattr(self, "owners", None)
        if owners is not None:
            owners.apps_seen(set(mine) | set(used), {**apps.install_times(), **apps_used.install_times()})
        if _recheck_sent_apps(self, published):
            published = self.engine.all(apps.ZONE)
        apart = _apps_apart(self, set(mine) | set(used))
        self._send_targets(published)
        mine = {name: value for name, value in mine.items() if name not in apart}
        used = {name: value for name, value in used.items() if name not in apart}
        for name, value in {**mine, **used}.items():
            current = published.get(name)
            if current is None or not self._same(current[1], value):
                self.engine.save(apps.ZONE, name, value)
        installed = apps.installed_names()
        # Every app here in any format, by its one id: Fedora's VLC here means Flathub's VLC never arrives as well.
        here = apps_used.present()
        listable = apps.listable_kinds() | {"used"}
        shipped = {f"flatpak:{app}" for app in apps.image_apps()}
        # Every app this device had installed gone at once is an installation that couldn't be read, not removals.
        had = {key[len("install:"):] for key, value in self._kv_prefix("install:").items() if value.get("state") == "ready"}
        self._unreadable = len(had) > 1 and not (had & installed)
        if not self._unreadable:
            self._publish_presence(published, set(mine) | set(used), listable)
        follow = self.settings()["apps_follow"]
        records = self.engine.all(apps.ZONE)
        in_use = self._apps_in_use(records)
        wanted = self._targets(records)
        everything = sorted((name, entry) for name, entry in records.items()
                            if name not in shipped and not name.startswith(NOT_APPS) and isinstance(entry[1], dict))
        apps_records = [(name, entry) for name, entry in everything if entry[1].get("kind") != "used"]
        # Valet's restore list shows every app at once: the ones not reached yet as Waiting.
        for name, (_version, value, _writer) in apps_records:
            if name not in installed and not apps_used.is_here(value, here) and follow == "on" and \
                    value.get("class", "computer") == self.device_class and not self.local.get(f"install:{name}") and \
                    (in_use is None or name in in_use):
                self._install_state(name, "waiting", value)
        handled: set[str] = set()
        for name, (_version, value, _writer) in apps_records:
            handled.add(apps_used.identity(value))
            if value.get("kind") == "store" and value.get("package"):
                handled.add(f"package:{value['package']}")
            if name in installed or apps_used.is_here(value, here):
                self._install_state(name, "ready", value)
                continue
            state = self.local.get(f"install:{name}", {})
            if self._kept_removed(name, value, state, listable):
                continue
            if not state.get("asked") and in_use is not None and name not in in_use:
                # No device of the account has it any more: offered under "Previously used", never installed on its own.
                self._install_state(name, "offered", value, reason="Not on any of your devices now", previous=True)
                continue
            want = wanted.get(apps_used.identity(value))
            asked = bool(state.get("asked"))
            if not asked and want is False:
                self._install_state(name, "offered", value, reason="Not added on this device")
                continue
            if not asked and want is not True and value.get("class", "computer") != self.device_class:
                self._install_state(name, "offered", value, reason="Installed on another kind of device")
                continue
            if not asked and want is not True and follow == "ask":
                self._install_state(name, "offered", value, reason="Waiting for you")
                continue
            if state.get("state") == "declined" and self._same(state.get("record") or {}, value):
                continue
            if not asked and state.get("state") == "unavailable" and self._same(state.get("record") or {}, value) and \
                    not (state.get("watch", True) and time.time() - state.get("at", 0) >= NOT_YET_RECHECK):
                # (Entries from before the watch have no flag: they are looked at once more, then carry one.)
                continue
            if not asked and state.get("state") == "failed" and time.time() - state.get("at", 0) < 3600 and state.get("record") == value:
                continue
            try:
                apps.check(value)
                self._install_state(name, "installing", value)
                apps.install(value)
            except apps.NotYet as error:
                # No build for this CPU: the same app's Android version, if the account has one, is offered instead.
                offer = self._android_instead(value, everything)
                if offer is not None:
                    self._install_state(name, "offered", value, reason="Android app", offer=offer)
                else:
                    self._install_state(name, "unavailable", value, reason=str(error), watch=True)
                continue
            except apps.Unavailable as error:
                self._install_state(name, "unavailable", value, reason=str(error))
                continue
            except Exception as error:  # noqa: BLE001 - one app's failure doesn't stop the rest
                log.warning("Installing %s failed: %s", name, str(error)[:200])
                self._install_state(name, "failed", value, reason=str(error)[:300])
                continue
            self._install_state(name, "ready", value)
        self._offer_used([(name, entry[1]) for name, entry in everything if entry[1].get("kind") == "used"], here, handled, listable)

    def _publish_presence(self, published: dict, mine: set[str], listable: set[str]) -> None:
        """This device's own list of the apps it has (``presence:<device>``), written only when it changes.

        The apps zone is a union of records that are never deleted (removing an app here must not remove it
        elsewhere). Presence is what retires them: an app no current device lists stops installing on its own.
        Kinds this device can't list right now keep what it said before.
        """
        name = PRESENCE + self.hub.device
        before = published.get(name)
        said = set((before[1] or {}).get("apps") or []) if before else set()
        kept = {app for app in said if app.split(":", 1)[0] not in listable}
        now = sorted(mine | kept)
        if before is None or sorted(said) != now:
            self.engine.save(apps.ZONE, name, {"apps": now})

    def _member_devices(self) -> set[str] | None:
        """The account's current devices, or None when that isn't known (nothing is retired then)."""
        try:
            devices = self.account.state(fresh=False).get("devices") or []
        except Exception:  # noqa: BLE001 - no account state yet: retire nothing
            return None
        members = {d["device"] for d in devices if d.get("state") == "member" and d.get("device")}
        return members or None

    def _apps_in_use(self, records: dict) -> set[str] | None:
        """Record names some current device still has: what its presence lists, or, for a device that publishes no
        presence yet (an older version), the records it wrote. None when the account's devices aren't known."""
        members = self._member_devices()
        if members is None:
            return None
        members.add(self.hub.device)
        in_use: set[str] = set()
        reporting: set[str] = set()
        for name, (_version, value, writer) in records.items():
            if not name.startswith(PRESENCE):
                continue
            device = name[len(PRESENCE):]
            # Only a device's own list counts (a record another writer put under its name is ignored).
            if device in members and writer == device and isinstance(value, dict) and isinstance(value.get("apps"), list):
                reporting.add(device)
                in_use.update(str(app) for app in value["apps"])
        for name, (_version, value, _writer) in records.items():
            if not name.startswith(NOT_APPS) and isinstance(value, dict) and value.get("from") in members - reporting:
                in_use.add(name)
        return in_use

    def _kept_removed(self, name: str, value: dict, state: dict, listable: set[str]) -> bool:
        """It was here and isn't now: the person removed it on this device. Never put it back on our own. (A list that
        can't be read right now says nothing either way.) Asking for it again (InstallOffer) brings it back."""
        if state.get("state") == "ready":
            if value.get("kind") in listable and not getattr(self, "_unreadable", False):
                self._install_state(name, "removed", value, reason="Removed on this device")
            return True
        return state.get("state") == "removed"

    def _offer_used(self, rows: list[tuple[str, dict]], here: set[str], handled: set[str], listable: set[str]) -> None:
        """Apps you use (apps_used.py) are offered in one tap, never installed on their own. One row per app however
        many formats the account has it in: the first that resolves on this device wins, a native build before Android."""
        groups: dict[str, list[dict]] = {}
        for _name, value in rows:
            groups.setdefault(apps_used.identity(value), []).append(value)
        order = {"rpm": 0, "appimage": 1, "android": 2}
        for key, values in sorted(groups.items()):
            if not key or key in handled or any(f"package:{v.get('package')}" in handled for v in values if v.get("source") == "rpm"):
                continue                          # the same app as a Depot or store record: that row speaks for it
            values.sort(key=lambda v: (order.get(str(v.get("source")), 3), str(v.get("from") or "")))
            name, value = f"{apps_used.PREFIX}{key}", values[0]
            if any(apps_used.is_here(v, here) for v in values):
                self._install_state(name, "ready", value)
                continue
            state = self.local.get(f"install:{name}", {})
            if self._kept_removed(name, value, state, listable):
                continue
            if state.get("asked") and state.get("offer"):
                self._take_used(name, state["record"], state["offer"])
                continue
            if state.get("state") in {"offered", "unavailable"} and state.get("records") == values and \
                    time.time() - state.get("at", 0) < NOT_YET_RECHECK:
                continue
            error: apps.Unavailable | None = None
            for candidate in values:
                try:
                    offer = apps_used.resolve(candidate)
                except apps.Unavailable as failure:
                    error = error if isinstance(error, apps.NotYet) else failure
                    continue
                self._install_state(name, "offered", candidate, reason=offer.get("label", ""), offer=offer, records=values)
                break
            else:
                self._install_state(name, "unavailable", value, reason=str(error or ""), watch=isinstance(error, apps.NotYet),
                                    records=values)

    def _take_used(self, name: str, value: dict, offer: dict) -> None:
        self._install_state(name, "installing", value, offer=offer)
        try:
            apps_used.install(value, offer)
        except apps.Unavailable as error:
            self._install_state(name, "unavailable", value, reason=str(error))
            return
        except Exception as error:  # noqa: BLE001
            log.warning("Installing %s failed: %s", name, str(error)[:200])
            self._install_state(name, "failed", value, reason=str(error)[:300], offer=offer)
            return
        self._install_state(name, "ready", value)

    def _android_instead(self, value: dict, everything: list) -> dict | None:
        key = apps_used.identity(value)
        for _name, (_version, other, _writer) in everything:
            if other.get("kind") == "used" and other.get("source") == "android" and apps_used.identity(other) == key:
                try:
                    return apps_used.resolve(other)
                except apps.Unavailable:
                    return None
        return None

    # ------------------------------------------------------------ one tap, and Depot's "Also on" chips
    def take_offer(self, app: str) -> dict:
        """The person asked for an offered app (Depot's shelf). Android and Depot listings answer at once (the store
        or Depot shows the app); the rest install on the next cycle, whatever this device's class or mode."""
        for name, entry in self._kv_prefix("install:").items():
            if entry.get("id") != app and name != f"install:{app}":
                continue
            if entry.get("state") not in {"offered", "removed", "unavailable", "failed", "declined"}:
                return {"result": entry.get("state")}
            offer = entry.get("offer") or {}
            if offer.get("via") == "depot":
                return {"result": "depot", "listing": offer.get("listing")}
            record = entry.get("record") or {}
            if offer.get("via") == "android":
                result = apps_used.install(record, offer)
                return {"result": result}
            self.local.put(name, {**entry, "state": "waiting", "asked": True, "at": int(time.time())})
            self.emit("RestoreChanged", str(entry.get("id")))
            return {"result": "queued"}
        raise SyncStateError("not_offered", f"{app} isn't offered on this device.")

    def app_targets(self, app: str, arches: list[str]) -> list[dict]:
        """For Depot's Install button: every other device of the account and whether the app goes there too. A
        device is ticked when it is the same kind as this one, has a build for its CPU and has Apps follow me on."""
        profiles = profile.read_all(self, fetch=False)
        out = []
        for device in self.devices(fresh=False):
            if device["this_device"] or device["state"] != "member":
                continue
            facts = profiles.get(device["device"]) or {}
            arch = apps.ARCHES.get(str(facts.get("arch") or "").lower(), "")
            available = not arches or not arch or arch in arches
            follow = facts.get("apps_follow") or "on"
            same = device["class"] == self.device_class
            out.append({"device": device["device"], "name": device["name"], "class": device["class"],
                        "form": facts.get("form") or "", "arch": arch, "follow": follow, "available": available,
                        "reason": "" if available else apps.not_yet_reason(arch),
                        "ticked": same and available and follow == "on"})
        return out

    def set_app_targets(self, app: str, choices: dict) -> None:
        """Depot's chips as the person left them: {device id: bool}. Sent before the app's own record (next cycle)."""
        pending = dict(self.local.get("targets_out", {}))
        for device, on in choices.items():
            pending[f"{TARGET}{device}:{app.casefold()}"] = {"want": bool(on), "app": app}
        self.local.put("targets_out", pending)

    def _send_targets(self, published: dict) -> None:
        pending = dict(self.local.get("targets_out", {}))
        for name, value in list(pending.items()):
            current = published.get(name)
            if current is None or current[1] != value:
                self.engine.save(apps.ZONE, name, value)
            pending.pop(name)
        if pending != self.local.get("targets_out", {}):
            self.local.put("targets_out", pending)

    def _targets(self, records: dict) -> dict[str, bool]:
        """What another device asked for this one, by app id (a chip ticked or unticked on its Install button)."""
        prefix = f"{TARGET}{self.hub.device}:"
        return {name[len(prefix):]: bool(value.get("want")) for name, (_version, value, _writer) in records.items()
                if name.startswith(prefix) and isinstance(value, dict)}

    def _install_state(self, name: str, state: str, value: dict, reason: str = "", watch: bool = False,
                       offer: dict | None = None, records: list | None = None, previous: bool = False) -> None:
        before = self.local.get(f"install:{name}", {})
        entry = {"state": state, "reason": reason, "record": value, "at": int(time.time()), "id": value.get("id"),
                 "name": value.get("name") or value.get("id"), "kind": value.get("kind"), "watch": watch, "previous": previous}
        if offer is not None:
            entry["offer"] = offer
        if records is not None:
            entry["records"] = records
        if before.get("state") != state or before.get("reason") != reason or before.get("offer") != entry.get("offer"):
            self.local.put(f"install:{name}", entry)
            self.emit("RestoreChanged", str(value.get("id")))
        elif watch or records is not None:
            self.local.put(f"install:{name}", entry)     # looked again: still the same; the next look is a recheck away

    # ------------------------------------------------------------ app data
    def sync_appdata(self, only_app: str | None = None) -> None:
        if _held(self, "app_data"):
            return
        targets = appdata.targets(self.hub.device)
        if device_data.returning(self.local, "app_data"):
            self.appdata.look_back("app_data", set(targets))
        if not _held(self, "sign_ins") and device_data.returning(self.local, "sign_ins"):
            self.appdata.look_back("sign_ins", set())
        waiting: set[str] = set()
        failed = {app: name for app, name in self.local.get("app_data_failed", {}).items() if only_app and app != only_app}
        for app, target in sorted(targets.items()):
            if only_app and app != only_app:
                continue
            quiet = self.watcher.quiet(app) if self.watcher else app not in quiet_points.running()
            release, version = apps.flatpak_build(app) if target.kind == "flatpak" else ("", 0)
            before = self.appdata.info(app).get("state")
            try:
                state = self.appdata.sync_app(target, quiet=quiet, version_date=version, version=release)
            except appdata.SnapshotAborted as error:
                log.info("%s: %s; trying again at the next quiet point", app, error)
                continue
            except HubError as error:
                if is_full(error):
                    self.appdata.no_room(target, error)
                    self._no_room(error)
                    continue
                if error.status == 404:         # a piece the Hub doesn't have: this app's trouble alone
                    log.warning("%s: the account hasn't all of its state: %s", app, error)
                    failed[app] = target.name or app
                    continue
                if error.code != "stale_generation":
                    raise
                log.info("%s: waiting for its zone key to be replaced", app)
                continue
            except (OSError, CryptoError, ValueError, KeyError, TypeError, OverflowError, RuntimeError, subprocess.SubprocessError) as error:
                # A file that can't be read, a full disk, a state that makes no sense, no answer from its sign-in helper: the others go on.
                log.warning("%s: not synced this time: %s: %s", app, type(error).__name__, error)
                failed[app] = target.name or app
                continue
            if state == "waiting" and not quiet:
                waiting.add(app)
            if state == "waiting_update":
                self._ask_for_update(app, target.kind)
            if state != before:
                self.emit("RestoreChanged", app)
        self.local.put("app_data_failed", failed)       # said by get_state, and the next cycle isn't idle
        if waiting and self.watcher is not None:
            self.watcher.wait_for(waiting)      # applied when each is quiet, whether or not its close is seen

    def _apps_failed(self) -> list[str]:
        """Names of the apps whose data couldn't be synced in the last pass; none while app data doesn't sync here."""
        on = self.settings()["categories"].get("app_data", True) and not _held(self, "app_data")
        return sorted(self.local.get("app_data_failed", {}).values()) if on else []

    def _ask_for_update(self, app: str, kind: str) -> None:
        """Data from a newer version of the app waits for this device's app to update (an older app may not read it).

        Depot owns updates and holds, so Sync only asks it to look now, at most every few hours per app, rather than
        waiting for its six-hourly round. An app the person held at its version stays as it is and says so.
        """
        if kind != "flatpak":
            return
        held = app in apps.masked()
        if bool(self.appdata.info(app).get("held")) != held:
            self.appdata.set_info(app, held=held)
            self.emit("RestoreChanged", app)
        if held:
            return
        asked = float(self.local.get(f"update_asked:{app}", 0) or 0)
        if time.time() - asked < UPDATE_ASK_SECONDS:
            return
        self.local.put(f"update_asked:{app}", int(time.time()))
        if apps.request_updates():
            log.info("%s: data from a newer version waits; asked Depot to look for updates", app)

    # ------------------------------------------------------------ settings, appearance, wallpaper, keyboard
    # The states a full cycle records for a member device with Sync on: settings may then go out between cycles.
    SETTINGS_ALONE = {"up_to_date", "syncing"}

    def cycle_settings(self, names: set[str] | None = None, seq: int | None = None) -> dict | None:
        """Settings alone, without the apps, app data or sessions: a change made here (``names``, "schema/key") or
        one another device made (None: every category that is on). Runs beside a full cycle, never inside it."""
        if not self.account.activated() or not self.settings()["enabled"] or self.last.get("state") not in self.SETTINGS_ALONE:
            return None                     # the full cycle decides first (signed out, paused, removed, offline)
        categories = self._setting_categories()
        if names is not None:
            categories &= self.system_settings.categories_of(names)
        if not categories:
            return None
        # The zones as listed for the sequence the Hub last answered: while that wait is still open nothing changed on
        # the Hub since, so a change made here goes out with one request (the save) and no second listing.
        return self.sync_settings(categories, listed=self._listed_for(seq))

    def sync_settings(self, categories: set[str] | None = None, listed: bool = False) -> dict | None:
        self._after_previous()
        if _held(self, "settings"):
            return None
        choices = self.system_settings.choices
        if choices.ask_if_new(fresh=not self._kv_prefix("setting:")):
            self.emit("StateChanged")           # Settings and Connect show the one join question
        if choices.waiting():
            return None
        try:
            with self._settings_lock:
                counts = self.system_settings.run(categories if categories is not None else self._setting_categories(), listed=listed)
                changes = list(self.system_settings.changes)
        except ImportError as error:            # pragma: no cover - an image without PyGObject
            log.warning("Settings don't sync on this device: %s", error)
            return None
        if categories is None and choices.seed() == "device":
            choices.seeded()                    # the first full pass after "keep this device's" ran
        shown = choices.record_pass(changes)
        if shown:
            self.emit("SettingsApplied", json.dumps(self.settings_pass_view(shown)))
        if counts["applied"] or counts["sent"]:
            log.info("Settings: %d from other devices, %d sent", counts["applied"], counts["sent"])
        self.local.put("settings_last", {**counts, "at": int(time.time())})
        return counts

    # ------------------------------------------------------------ Wi-Fi and passwords
    def _parts(self) -> list[tuple[str, object]]:
        categories = self.settings()["categories"]
        return [(name, getattr(self, name)) for name in ("wifi", "passwords") if categories.get(name) and hasattr(self, name) and not _held(self, name)]

    def _run_part(self, name: str, part) -> None:
        try:
            self.local.put(f"{name}_last", {**part.run(), "at": int(time.time())})
        except HubError as error:
            if error.code != "stale_generation":
                raise
            log.info("%s: waiting for its zone key to be replaced", name)
        except Offline:
            raise
        except Exception as error:  # noqa: BLE001 - no NetworkManager or keyring here (ImportError, GLib.Error): the rest syncs
            log.warning("%s doesn't sync this time: %s", name, str(error)[:200])

    # ------------------------------------------------------------ settings from other devices: the choice and undo
    def settings_pass_view(self, record: dict | None) -> dict | None:
        """The last visible pass for the toast and the apps: {id, at, from, from_name, categories, headline, keys}."""
        from .settings_choice import headline
        if not record:
            return None
        name = (self.device_map().get(record.get("from") or "") or {}).get("name", "")
        return {"id": record["id"], "at": record["at"], "from": record.get("from"), "from_name": name,
                "categories": record.get("categories", []), "headline": headline(record, name),
                "keys": [change["name"] for change in record.get("changes", [])]}

    def take_account_settings(self) -> None:
        """This device joined on a page that says that the person's settings follow them: the account's look at once, not
        after CHOICE_SECONDS of a question nobody shows. The notification of the first pass has Undo."""
        choices = self.system_settings.choices
        if not choices.join_state():
            choices.answer("account")

    def set_join_choice(self, choice: str) -> None:
        """The answer to the one question at join: "account" (use the account's look) or "device" (keep this one's)."""
        with self.exclusive():
            try:
                self.system_settings.choices.answer(choice)
            except ValueError as error:
                raise SyncStateError("bad_choice", str(error)) from None
        self.emit("StateChanged")

    def undo_settings(self, pass_id: str, keep_here: bool = False) -> int:
        """Undo the last visible pass (and with keep_here keep those keys on this device only). Sends nothing."""
        with self.exclusive():
            try:
                record = self.system_settings.choices.take_pass(pass_id)
            except KeyError:
                raise SyncStateError("no_such_change", "That change was already undone or replaced.") from None
            restored = self.system_settings.undo(record.get("changes", []), keep_here=keep_here)
        self.emit("StateChanged")
        return restored

    def device_only_settings(self) -> list[str]:
        return sorted(self.system_settings.choices.device_only())

    def set_setting_device_only(self, name: str, on: bool) -> None:
        with self.exclusive():
            self.system_settings.choices.set_device_only({name}, on)
        self.emit("StateChanged")
    # ------------------------------------------------------------ the dock group
    def dock(self, fresh: bool = True) -> dict:
        """Whose dock this device shares (its dock group), whether it does, the other devices in the group and, while
        it keeps its own, whether the group's dock differs from this one (``differs``: true, false or null when the
        group couldn't be read). {group, on, label, device_word, devices: [{device, name}], group_has_dock, differs}"""
        system = getattr(self, "system_settings", None)
        group = system.group if system is not None else settings_sync.dock_group(self.device_class)
        one, many = settings_sync.GROUP_WORDS[group]
        on = bool(self.settings()["categories"].get("dock"))
        devices = []
        try:
            self.account.bundle_to_show()
            profiles = profile.read_all(self, fetch=False) if self.account.activated() else {}
            for member in self.devices(fresh=False):
                if member["this_device"]:
                    continue
                form = (profiles.get(member["device"]) or {}).get("form", "")
                theirs = {"computer": "computer", "tv": "tv"}.get(member["class"], "tablet" if form == "tablet" else "phone")
                if theirs == group:
                    devices.append({"device": member["device"], "name": member["name"]})
        except (HubError, Offline, SyncStateError, KeystoreError):
            devices = []
        out = {"group": group, "on": on, "label": f"Use the same dock as your other {many}", "device_word": one,
               "devices": devices, "group_has_dock": None, "differs": None if not on else False}
        if not on and fresh:
            try:
                out["group_has_dock"], out["differs"] = self._dock_differs()
            except (HubError, Offline, SyncStateError):
                pass
        return out

    def _dock_differs(self) -> tuple[bool, bool]:
        """(the group has a dock, it looks different from this device's): the apps this device has, in their order,
        and every other dock key, compared with what the group holds."""
        system = self.system_settings
        if not self.account.activated():
            return False, False
        entries = system.entries({"dock"})
        if not entries:
            return False, False
        zone = system.zone_of(entries[0])
        if self.engine.zone(zone, create=False) is None:
            return False, False
        self.engine.fetch(zone)
        held = {name: value for name, (_version, value, _writer) in self.engine.all(zone).items() if system._valid(value)}
        if not held:
            return False, False
        backend = system.backend
        for entry in entries:
            record, current = held.get(entry.name), backend.read(entry.schema, entry.key)
            if record is None or current is None or "v" not in record:
                continue
            kind, text = current
            theirs, mine = backend.unpack(kind, record["v"]), backend.unpack(kind, text)
            if (entry.schema, entry.key) in settings_sync.APP_LISTS and isinstance(theirs, list) and isinstance(mine, list):
                theirs = [app for app in theirs if backend.has_app(app)]
                mine = [app for app in mine if backend.has_app(app)]
            elif (entry.schema, entry.key) == settings_sync.ARRANGEMENT and isinstance(mine, list):
                mine = settings_sync.shared_groups(mine)
            if theirs != mine:
                return True, True
        return True, False

    def set_dock(self, on: bool, keep: str = "") -> None:
        """Turn "Use the same dock as your other …" on or off here. Turning it on when the group's dock differs needs
        the person's answer, asked at that moment: ``keep`` "device" sends this device's dock to the group, "group"
        takes the group's. Off keeps this device's dock separate: nothing is sent from here or taken here."""
        if keep not in {"", "device", "group"}:
            raise SyncStateError("bad_choice", "keep is device or group")
        with self.exclusive():
            was = bool(self.settings()["categories"].get("dock"))
            if on and not was:
                if not keep:
                    try:
                        self.account.bundle()
                        _has, differs = self._dock_differs()
                    except (HubError, Offline, KeystoreError):
                        differs = True                 # couldn't look: ask rather than guess
                    if differs:
                        raise SyncStateError("dock_choice", "Choose which dock to keep: this one or your other devices'.")
                    keep = "group"
                for entry in self.system_settings.entries({"dock"}):
                    # Forget what was last synced: the next pass takes the group's (no state: the account's wins) …
                    self.local.delete(f"setting:dock:{entry.name}")
                if keep == "device":
                    self.local.put("dock_seed", "device")     # … or sends this device's over it
                else:
                    self.local.delete("dock_seed")
            elif not on:
                self.local.delete("dock_seed")
            self.set_setting(category="dock", on=on)

    def _remember_devices(self) -> None:
        devices = {d["device"]: {"name": d.get("name", ""), "class": d.get("class", "computer"), "last_seen": d.get("last_seen_at") or 0}
                   for d in self.account.state(fresh=False).get("devices", []) if d.get("state") != "revoked"}
        self.local.put("apps_devices", devices)

    def _publish_profile(self) -> None:
        # What this device says about itself for the other devices' Luma Connect (profile.py); never fails a cycle.
        try:
            profile.publish(self)
        except (Offline, HubError):
            raise
        except Exception as error:  # noqa: BLE001
            log.warning("Device profile not published: %s", error)

    # ------------------------------------------------------------ joins (existing devices)
    def _joins(self) -> None:
        seen = set(self.local.get("joins_seen", []))
        current = self.account.join_requests()
        ids = {row["id"] for row in current}
        for row in current:
            # A card for every request this device answered, before its code is ready (review B2): no silent answers.
            if row["id"] not in seen and not row.get("held"):
                # No code in the signal: every session-bus client hears signals; the card fetches it (review L8).
                self.emit("JoinRequested", row["id"], row["device"], row["name"], row["class"])
                seen.add(row["id"])
        for gone in seen - ids:
            self.emit("JoinCleared", gone, "answered")
        self.local.put("joins_seen", sorted(seen & ids))
        # A device that let itself in with the recovery key is shown on every member, with Remove. Known from the
        # statement the recovery key signed, not from what the Hub says (review M2); a device the Hub calls a member
        # without a signed statement is "suspicious" and gets no key.
        known = set(self.local.get("recovery_joins_seen", []))
        members = self.account.members()
        names = {d["device"]: d for d in self.account.state(fresh=False)["devices"]}
        for device, entry in members.items():
            key = f"{device}:{entry['sign']}"
            if entry.get("via") == "recovery" and device != self.hub.device and key not in known:
                row = names.get(device, {})
                self.emit("RecoveryJoined", device, row.get("name", ""), row.get("class", "computer"))
                known.add(key)
        self.local.put("recovery_joins_seen", sorted(known))
        self.local.put("suspicious", sorted(d for d, row in names.items() if row["state"] == "member" and d not in members))

    # ------------------------------------------------------------ what the UI reads
    def probe_account(self) -> dict:
        """One look at the account, asked for by the person turning Sync on here (Settings): does it have Sync, and is
        this device in it. Doesn't turn Sync on, and keeps nothing; until then the service makes no Hub request."""
        hub = self.account.state()
        mine = next((d for d in hub.get("devices", []) if d.get("device") == self.hub.device), None)
        return {"set_up": bool(hub.get("epoch")), "member": bool(mine and mine.get("state") == "member")}

    def turn_on(self) -> dict:
        """One button for whoever is signed in (Luma Connect's sheet, an app that says Sync is off): what is left to do here.

        next: "done" | "key" (this device set the account's Sync up now: words is its recovery key, given only this once;
        Sync works already, recovery.saved_at stays empty until RecoveryKeySaved) | "join" (the account has Sync: another
        device is asked, or the recovery key; the code is compared in Settings). Safe to repeat."""
        self.set_setting(enabled=True)
        hub = self.account.state()
        mine = next((d for d in hub.get("devices", []) if d.get("device") == self.hub.device), None)
        if mine and mine.get("state") == "member" and self.account.bundle() is not None:
            self.account.activate()
            return {"next": "done"}
        if not hub.get("epoch"):
            setup = self.account.begin_setup()
            try:
                self.account.setup(setup.entropy)
                self.local.put("recovery_made", self._key_id())     # nobody has it yet (recovery_owed)
                self.local.put("recovery_later", True)              # photos the server can read aren't locked before it is kept
                self._starts_as("syncing")
                return {"next": "key", "words": setup.words}
            except SyncStateError as error:
                if error.code != "already_set_up":          # another device of the account was quicker: join it
                    raise
        view = self.account.request_join()
        self._starts_as("pending")
        return {"next": "join", "state": view.state, "approvers": view.approvers}

    def _starts_as(self, state: str) -> None:
        """GetState right after turning Sync on, before the first cycle has ended, no longer says that it's off."""
        self.account.state()
        self.local.put("last", {**self.local.get("last", {}), "state": state, "detail": "", "code": None})

    def recovery_key_saved(self, words: list[str]) -> None:
        """The person has the key: whoever says so says the words too."""
        if crypto.normalise_words(" ".join(words)) != self.account.recovery_words():
            raise SyncStateError("check_failed", "Those words don't match your recovery key.")
        self.key_is_kept()

    def key_is_kept(self) -> None:
        self.local.put("recovery_saved_at", int(time.time()))
        self.local.put("recovery_kept", self._key_id())
        self.local.delete("recovery_replaced")
        self.local.delete("recovery_later")
        self.emit("StateChanged")

    def _key_id(self) -> str:
        """Which recovery key the account has, without the key: the first half of its public part."""
        bundle = self.account.bundle()
        return b64(bundle.recovery_auth_pub)[:22] if bundle is not None else ""

    def recovery_owed(self) -> bool:
        """Sync was turned on with "Later" for the recovery key, and nobody has said since that they have it, on any device
        of the account: each device's own record says which key it made and which one was kept there. What a device that is
        gone said is remembered here. An account whose record says nothing (older than this) owes nothing."""
        try:
            if getattr(self, "engine", None):
                self.account.bundle_to_show()       # remembers for a while that they can't be opened, so nothing waits again and again
            said = [entry.get("recovery") or {} for entry in profile.read_all(self, fetch=False).values()] if getattr(self, "engine", None) else []
        except KeystoreError:
            return False                    # this device's keys can't be opened: the state says that, and it comes first
        if not self.local.get("recovery_made") and not any(one.get("made") for one in said):
            return False                    # nobody chose Later: no look into the keystore for that
        try:
            key = Sync._key_id(self)
        except KeystoreError:
            return False
        if not key or key == self.local.get("recovery_kept") or any(key == one.get("kept") for one in said):
            return False
        if key != self.local.get("recovery_made") and any(key == one.get("made") for one in said):
            self.local.put("recovery_made", key)
        return key == self.local.get("recovery_made")

    def state(self) -> dict:
        last = dict(self.local.get("last", {}))
        settings = self.settings()
        try:
            if not self.account.activated():
                hub = {}
            elif self.account._state or last.get("state") == "offline":
                # Offline: what was last known (a fetch here would hold Settings for the length of a timeout).
                hub = self.account._state or self.local.get("account_seen", {})
            else:
                hub = self.account.state()
        except (Offline, HubError):
            hub = self.local.get("account_seen", {})
        if hub and hub is not self.local.get("account_seen"):
            seen = {"epoch": hub.get("epoch"), "usage": hub.get("usage") or {},
                    "devices": [{"device": d.get("device"), "state": d.get("state")} for d in hub.get("devices", [])]}
            if seen != self.local.get("account_seen"):
                self.local.put("account_seen", seen)
        usage = hub.get("usage") or {}
        state = last.get("state", "syncing")
        attention = None
        replaced, due = self.local.get("recovery_replaced"), self.account.recovery_due()
        if state == "revoked":
            attention = {"reason": "revoked", "detail": last.get("detail", ""), "at": last.get("since", last.get("at"))}
        elif replaced:
            # Review S1: never silent. Shown until the person reads the new words (RevealRecoveryKey) and acknowledges.
            attention = recovery_notice(replaced)
        elif last.get("code") in {"keys_unreadable", "not_enabled"}:
            attention = {"reason": last["code"], "detail": last.get("detail", "")}
        full = Sync._full(self, usage) if not attention else {}
        if full.get("reason") == "quota":
            attention = full
        failed = Sync._apps_failed(self)
        if failed and not attention:
            others = f" and {len(failed) - 1} more app{'s' if len(failed) > 2 else ''}" if failed[1:] else ""
            attention = {"reason": "app_data", "detail": f"{failed[0]}{others} couldn’t sync. Luma tries again by itself."}
        conflicts = Sync.recent_conflicts(self)
        if conflicts and not attention:
            name, lost = conflicts[-1]["name"], conflicts[-1].get("lost")
            attention = {"reason": "conflict", "detail": f"{name} lost its data on {conflicts[-1]['from']}" if lost else f"{name} changed on two devices",
                         "app": conflicts[-1]["app"], "from": conflicts[-1]["from"], "at": conflicts[-1]["at"]}
        shown = {"up_to_date": "up_to_date", "paused": "paused", "offline": "paused", "syncing": "syncing", "new": "off",
                 "pending": "joining", "revoked": "attention", "attention": "attention"}.get(state, "syncing")
        if full.get("reason") == "server_full" and not attention and shown in {"up_to_date", "syncing"}:
            shown, last["detail"] = "paused", full["detail"]        # nothing for the person to do: waiting, not a problem
        if attention and shown == "up_to_date":
            shown = "attention"
        mine = next((d for d in hub.get("devices", []) if d.get("device") == self.hub.device), None)
        # The Hub counts a device as a member once another one approved it; it is one when it has the account key, which it
        # takes only after the person compared the code here.
        asked = self.account.waiting_join()
        if asked in {"denied", "expired", "tampered"} and shown == "joining":
            shown = "off"                       # nobody waits for an answer any more: turning Sync on asks again
        # Why Sync is waiting, for a line in the Shell: the Hub paused this device ("Sync paused until 14:29."), or offline.
        reason = "rate_limited" if last.get("code") == "rate_limited" else "offline" if state == "offline" else \
            "server_full" if shown == "paused" and full.get("reason") == "server_full" else None
        return {"state": shown, "detail": last.get("detail", ""), "reason": reason, "attention": attention, "last_sync": last.get("last_sync"),
                # For Settings: turning Sync on sets the account up (no epoch yet) or asks to join it.
                "set_up": bool(hub.get("epoch")) or state == "revoked", "member": bool(mine and mine.get("state") == "member") and state != "revoked" and not asked,
                "join": asked or None,
                "device_name": self.hub.registration.name,
                # due: a device that is gone knew the recovery key ("removed" here by the person, or "left"). It still works.
                "recovery": {"saved_at": self.local.get("recovery_saved_at"), "due": due and due.get("why"),
                             "owed": bool(mine and mine.get("state") == "member") and not asked and Sync.recovery_owed(self)},
                "photos_locked": bool(self.local.get("files:photos-files:sealed")),        # nothing readable of a photo is left on the Hub
                "enabled": settings["enabled"], "categories": settings["categories"], "apps_follow": settings.get("apps_follow", "on"),
                "phase_one": sorted(PHASE_ONE),
                **_whose(getattr(self, "owners", None)),
                "storage": {"used": usage.get("bytes", 0), "quota": usage.get("quota_bytes", 0)},
                "devices": len([d for d in hub.get("devices", []) if d["state"] == "member"]), "this_device": self.hub.device,
                "join_requests_held": self.local.get("join_requests_held", 0),
                # The one question after joining: "pending" until answered (or 10 minutes pass), then "done".
                "settings_join": {k: v for k, v in Choices(self.local).join_state().items() if k in {"state", "choice"}},
                "settings_pass": Sync.settings_pass_view(self, Choices(self.local).last_pass())}

    def _full(self, usage: dict) -> dict:
        """Why something of this device waits for room on the Hub, or {}."""
        room = getattr(getattr(self, "engine", None), "room", None)
        if room is None:
            return {}
        code = room.note().get("code")
        if code == "server_full":
            return {"reason": code, "detail": "Luma Connect has no room right now. What’s new stays on this device and goes out by itself later."}
        if code == "quota":
            return {"reason": code, "used": usage.get("bytes"), "quota": usage.get("quota_bytes"),
                    "detail": "What’s new stays on this device until there’s room. To make room, delete the synced data of apps you don’t need on other devices."}
        if not self.settings()["categories"].get("app_data", True):
            return {}
        waiting = sorted(((row["no_room"].get("needs", 0), app[len("app:"):]) for app, row in self._kv_prefix("app:").items()
                          if isinstance(row, dict) and row.get("state") == "no_room" and row.get("no_room")), reverse=True) if hasattr(self, "_kv_prefix") else []
        if not waiting:
            return {}
        needs, app = waiting[0]
        name = next((target.name for one, target in appdata.targets(self.hub.device).items() if one == app), "") or app
        others = f" {len(waiting) - 1} more app{'s wait' if len(waiting) > 2 else ' waits'} too." if waiting[1:] else ""
        return {"reason": "quota", "used": usage.get("bytes"), "quota": usage.get("quota_bytes"), "app": app,
                "detail": f"{name} needs {amount(needs)} more than there is room for now, so its newest data stays on this device.{others}"
                if not room.free() else f"{name} needs {amount(needs)} and {amount(room.free())} is free, so its newest data stays on this device.{others}"}

    def recent_conflicts(self) -> list[dict]:
        """App data conflicts of the last day, for the card. None on a device where app data doesn't sync (a card
        recorded before app data was kept to computers no longer shows: both copies are kept either way)."""
        if not self.settings()["categories"].get("app_data", True):
            return []
        return [c for c in self.local.get("conflicts", []) if time.time() - c.get("at", 0) < 86400]

    def devices(self, fresh: bool = True) -> list[dict]:
        """The account's devices. Asked often (the Shell's Devices, Glide, Hop, Nearby, Settings): the Hub's list from
        the last DEVICES_MAX_AGE will do, since a device joining or leaving moves the sequence and the full cycle that
        follows fetches it again. When the Hub can't answer (offline, paused), the last list it gave."""
        if not self.account.activated():
            return []
        try:
            hub = self.account.state(fresh=fresh, max_age=DEVICES_MAX_AGE)
        except (Offline, HubError):
            hub = self.account.known_state()
            if hub is None:
                raise
        return [{"device": d["device"], "name": d["name"], "class": d.get("class", "computer"), "state": d["state"],
                 "this_device": d["device"] == self.hub.device, "last_sync": (d.get("last_seen_at") or 0) // 1000 or None}
                for d in hub["devices"] if d["state"] != "revoked"]

    def app_list(self) -> list[dict]:
        out = []
        for app, target in sorted(appdata.targets(self.hub.device).items()):
            info = self.appdata.info(app)
            out.append({"app": app, "name": target.name or app, "kind": target.kind,
                        "size": self._size(app, target),
                        "enabled": self.appdata.enabled(app), "denied": appdata.denied(app), "uses_api": False,
                        "state": info.get("state", "waiting"), "last_synced": info.get("last_synced"),
                        "syncs_when_closed": True, "only_here": sorted(appdata.apart(self.local, app))})
        return out

    SIZE_SECONDS = 600

    def _size(self, app: str, target) -> int:
        """An app's synced bytes, read again at most every 10 minutes: Settings asks for the list on every change."""
        now = time.monotonic()
        cached = self._sizes.get(app)
        if cached is None or now - cached[0] > self.SIZE_SECONDS:
            cached = self._sizes[app] = (now, appdata.folder_bytes(target.folder, self.appdata.patterns_for(target)))
        return cached[1]

    def restore(self) -> list[dict]:
        rows = []
        installs = {key[len("install:"):]: value for key, value in self._kv_prefix("install:").items()}
        for name, entry in sorted(installs.items()):
            if entry.get("state") == "removed" or entry.get("kind") == "used":
                continue                      # removed here: not coming back on its own; apps you use: Depot's shelf
            app = str(entry.get("id"))
            data = self.appdata.info(app)
            state, reason = entry["state"], entry.get("reason", "")
            if state == "ready" and data.get("state") == "restoring":
                state, progress = "restoring", data.get("progress")
            elif state == "ready" and data.get("state") == "waiting_update":
                state, progress = "waiting", None
                reason = "Held at this version" if data.get("held") else "Waiting for an update"
            elif state == "ready" and data.get("state") == "waiting":
                state, progress = "waiting", None
            else:
                progress = None
            record = entry.get("record") or {}
            rows.append({"app": app, "name": entry.get("name") or app, "kind": entry.get("kind"), "state": state,
                         "progress": progress, "reason": reason,
                         # Unavailable only until this device's CPU has a build: Sync keeps looking and installs it.
                         "watching": state == "unavailable" and bool(entry.get("watch")),
                         # Offered because a device once had it, though none does now ("Previously used").
                         "previous": bool(entry.get("previous")),
                         # The device the app came from (ListDevices names it) and, while its data comes over, its size.
                         "from": record.get("from"), "bytes": data.get("total") if state == "restoring" else None})
        return rows

    def offers(self) -> list[dict]:
        """Depot's "On your other devices" shelf: apps the account has that this device doesn't, each with what one
        tap does (offer.via: store | android | depot | none), apps with no build for this CPU yet (watching) and apps
        removed here (Restore). Nothing here installs on its own."""
        rows = []
        for name, entry in sorted(self._kv_prefix("install:").items()):
            state = entry.get("state")
            if state not in {"offered", "unavailable", "removed", "failed"}:
                continue
            record = entry.get("record") or {}
            offer = dict(entry.get("offer") or {})
            if not offer and state in {"offered", "removed", "failed"} and record.get("kind") in {"flatpak", "store"}:
                offer = {"via": "sync", "label": ""}
            rows.append({"app": entry.get("id"), "name": entry.get("name") or entry.get("id"), "kind": record.get("kind"),
                         "source": record.get("source") or record.get("kind"), "state": state, "reason": entry.get("reason", ""),
                         "watching": state == "unavailable" and bool(entry.get("watch")), "from": record.get("from"),
                         "class": record.get("class"), "offer": offer or {"via": "none"}})
        return rows

    def _kv_prefix(self, prefix: str) -> dict:
        with self.local.lock:
            rows = self.local.db.execute("SELECT key,value FROM kv WHERE key LIKE ?", (prefix + "%",)).fetchall()
        return {key: json.loads(value) for key, value in rows}


__all__ = ["Sync", "SyncStateError", "KeystoreError", "CATEGORIES"]


def apps_state_directory() -> Path:
    """The apps API's own folder: not per registration, so an app's data here outlives signing out and in."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "luma" / "connect-sync" / "apps"


def accounts_here(keystore=None) -> dict[str, str | None]:
    """Every device id this person signed in with here (each has its own state folder), and its account: None when this
    device can't tell any more. For the app stores of versions that kept one store for every account."""
    from .crypto import Bundle
    keystore = keystore or open_keystore()
    out: dict[str, str | None] = {}
    for state in sorted(apps_state_directory().parent.glob("*/state.sqlite")):
        device = state.parent.name
        if device == "apps":
            continue
        try:
            raw = keystore.get(device, "bundle")
            out[device] = Bundle.from_bytes(raw).account if raw else None
        except Exception:  # noqa: BLE001 - a locked keyring, keys of another security chip: not known
            out[device] = None
    return out


def make_apps():
    """The apps API (ADR-057) on this device, signed in or not: (AppsApi, AppsCycle), or (None, None) if it can't load."""
    try:
        from .apps_api.api import AppsApi
        from .apps_api.cycle import AppsCycle
        from .apps_api.metrics import Metrics
        from .apps_api.registry import Registry
    except ImportError as error:          # pragma: no cover - a broken install
        log.error("The apps API is unavailable: %s", error)
        return None, None
    base = apps_state_directory()
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    klass = device_class()
    from .apps_api.metrics import REPORT_URL
    from .apps_api.registry import REGISTRY_URL
    # The URLs may point at a test Hub (two-VM proof); what is accepted is still decided by the registry key on the image.
    api = AppsApi(engine=None, account=None, local=LocalState(base / "state.sqlite"), device="", device_name=socket.gethostname(),
                  device_class=klass, folder=base / "stores",
                  registry=Registry(base / "registry", url=os.environ.get("LUMA_SYNC_REGISTRY_URL") or REGISTRY_URL),
                  metrics=Metrics(base / "metrics.sqlite", klass, report_url=os.environ.get("LUMA_SYNC_METRICS_URL") or REPORT_URL),
                  accounts_here=accounts_here)
    return api, AppsCycle(api)
