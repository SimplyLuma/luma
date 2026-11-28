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
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from . import apps, appdata, camera, passwords, portal_secrets, profile, sessions, settings_sync, wifi
from . import quiet as quiet_points
from .account import Account, SyncStateError
from .engine import Engine, LocalState, state_directory
from .hub import Hub, HubError, Offline, load_registration
from .keystore import KeystoreError, open_keystore
from .settings_choice import Choices

log = logging.getLogger("luma-connect-sync")
CATEGORIES = ("apps", "app_data", "settings", "appearance", "wallpaper", "keyboard", "wifi", "passwords", "browser")
PHASE_ONE = {"apps", "app_data", *settings_sync.CATEGORIES, "wifi", "passwords"}   # the categories that sync today; the browser follows
# Wi-Fi is on everywhere (every class shares it). Passwords are on for computers and handhelds, where only items apps mark
# syncable go; off on a TV, which never reads that vault (turned on, a TV shares only its own apps' sign-ins with TVs).
DEFAULT_OFF = {"wallpaper"}
# A TV's home is drawn over the shared wallpaper (luma-shell !644): it follows the other devices' unless turned off.
DEFAULT_ON_FOR = {("wallpaper", "tv")}
DEFAULT_OFF_BY_CLASS = {"tv": {"passwords"}}
# An app with no build for this CPU yet is looked for again this often (Sync installs it once one appears).
NOT_YET_RECHECK = 12 * 3600
# An app waiting for an update before newer data applies asks Depot to look at most this often.
UPDATE_ASK_SECONDS = 6 * 3600
# Each device's list of the apps it has, in the apps zone: "presence:<device id>".
PRESENCE = "presence:"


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

class Sync:
    def __init__(self, apps=None) -> None:
        registration = load_registration()
        if registration is None:
            raise SyncStateError("signed_out", "Sign in to Luma Connect first.")
        self.registration = registration
        self.hub = Hub(registration)
        self.local = LocalState(state_directory(registration.device) / "state.sqlite")
        self.keystore = open_keystore()
        self.device_class = device_class()
        self.account = Account(self.hub, self.keystore, self.local, self.device_class)
        self.engine = Engine(self.hub, self.account, self.local)
        self.appdata = appdata.AppData(self.engine, self.local, registration.device, registration.name or socket.gethostname())
        # Checked again, live, right before a snapshot is published or an update swapped in (review M3).
        self.appdata.still_quiet = lambda app: app not in quiet_points.running()
        self.sessions = sessions.Sessions(self.engine, self.account, self.local, registration.device,
                                           lambda: self.devices(fresh=False))   # as of the last cycle: no request per publish
        self.cameras = camera.Cameras(self.engine, self.account, self.local, registration.device, self.devices, self.keystore)
        self.system_settings = settings_sync.SystemSettings(self.engine, self.local, registration.device, self.device_class)
        self.wifi = wifi.Wifi(self.engine, self.local, registration.device)
        self.passwords = passwords.Passwords(self.engine, self.local, registration.device, self.device_class)
        self._watcher = None
        self.events: list[tuple[str, tuple]] = []
        self._sizes: dict[str, tuple[float, int]] = {}
        self._settings_lock = threading.Lock()
        self._listing: dict[str, object] | None = None    # each zone's sequence at the last finished cycle
        self.listed_seq: int | None = None                  # the Hub sequence the zones were last listed for (list_zones)
        self.last: dict[str, object] = self.local.get("last", {})
        self.apps_api, self.apps_cycle = apps if apps is not None else make_apps()
        if self.apps_api is not None:
            self.apps_api.attach(self)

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
        return {"enabled": values.get("enabled", True), "categories": categories}

    def set_setting(self, *, enabled: bool | None = None, category: str | None = None, on: bool | None = None) -> None:
        values = self.local.get("settings", {})
        if enabled is not None:
            values["enabled"] = enabled
        if category is not None:
            if category not in CATEGORIES:
                raise SyncStateError("unknown_category", f"There is no {category} category.")
            values.setdefault("categories", {})[category] = bool(on)
        self.local.put("settings", values)
        self.emit("StateChanged")

    @contextmanager
    def exclusive(self):
        """One cycle or key change at a time, between the service and the CLI."""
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
        parts = sorted(apps.installed_names())
        data_on = self.settings()["categories"]["app_data"]
        for app, target in sorted(appdata.targets(self.hub.device).items()):
            if not data_on or not target.syncs or not self.appdata.enabled(app):
                continue                    # a folder that never syncs (Steam, an app turned off) is never read
            if self.watcher is None or self.watcher.quiet(app):
                parts.append(app + json.dumps(appdata.quick_state(target.folder, self.appdata.patterns_for(target)), sort_keys=True))
                parts.append(json.dumps(portal_secrets._stamp(target.app)))   # sign-ins change without the synced folder changing
        try:
            # A new session snapshot is a local change too (Continue publishes it).
            parts.append(str(sessions.snapshot_path().stat().st_mtime_ns))
        except OSError:
            pass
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
        if remote_seq is None or remote_seq != self.local.get("cycle_seq"):
            return False
        if self.apps_cycle is not None and self.apps_cycle.has_work():
            return False
        if self.waiting_and_quiet():
            return False
        return self.local_fingerprint() == self.local.get("cycle_local")

    def waiting_and_quiet(self) -> bool:
        """Newer state waited on an app that is quiet now (it may have closed while the last cycle ran)."""
        for app in appdata.targets(self.hub.device):
            if self.appdata.info(app).get("state") == "waiting" and (self.watcher.quiet(app) if self.watcher else app not in quiet_points.running()):
                return True
        return False

    def list_zones(self, seq: int) -> None:
        """The Hub answered a wait with ``seq``: list the zones once for it (service.poller). The settings pass and
        a light cycle for that sequence use this listing instead of each asking again."""
        if self.account.activated() and self.last.get("state") == "up_to_date":
            self.engine.refresh_zones()
            self.listed_seq = seq

    def _listed_for(self, seq: int | None) -> bool:
        return seq is not None and self.listed_seq == seq

    def cycle(self, *, only_app: str | None = None, remote_seq: int | None = None) -> dict:
        settings = self.settings()
        started = time.time()
        requests_at_start = self.hub.requests
        if only_app is None and self.idle(remote_seq):
            return self.last
        if not self.account.activated():
            # Off until the person turns it on here: no Hub request, no network at all.
            return self._record("new", "Sync is off on this device.")
        with self.exclusive():
            if (only_app is None and self._listed_for(remote_seq) and self.last.get("state") == "up_to_date"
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
                    self.listed_seq = seq_at_start
            except Offline as error:
                return self._record("offline", str(error))
            except HubError as error:
                if error.status == 401:
                    return self._record("revoked", "This device was removed from Luma Connect.")
                if error.code == "not_enabled":     # the Hub lets only some accounts use Sync (owner-only for now)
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
            self.engine.listing_fresh = True
            listing = self._listed()
            if only_app is None and remote_seq is not None and self._only_light_zones_changed():
                # Another device's Continue session or settings moved the sequence (a Continue snapshot goes out on
                # every window change): bring the sessions in; settings have their own pass. No apps or app data
                # pass, no per-app requests: that pass ran ~27 Hub requests on every other device's window change.
                return self._light(listing=listing, seq=seq_at_start, started=started, requests_at_start=requests_at_start)
            try:
                self._joins()
                if settings["categories"]["apps"] and not only_app:
                    self.sync_apps()
                if settings["categories"]["app_data"]:
                    self.sync_appdata(only_app)
                if not only_app and self._setting_categories():
                    self.sync_settings()
                for name, part in self._parts() if not only_app else ():
                    self._run_part(name, part)
                if only_app is None:
                    self._cameras()
                    self.sessions.refresh()
                    self.sessions.publish()
                    if self.sessions.take_arrived():
                        self.emit("ContinueOfferChanged")
                    self._publish_profile()
                if self.apps_cycle is not None and not only_app:
                    self._remember_devices()
                    self.apps_cycle.run()
            except Offline as error:
                return self._record("offline", str(error))
            except HubError as error:
                if error.code == "quota":
                    return self._record("attention", "New changes stay on this device until there's room.", code="quota")
                if error.code == "rekey_pending":
                    return self._record("syncing", "Replacing keys after a device was removed.")
                if error.status == 429:
                    return self._record("syncing", str(error), code="rate_limited")
                raise
            finally:
                self.engine.listing_fresh = False
            if only_app is None:
                self._listing = listing
                # Our own writes raised the sequence; the next cycle sees them once and is then idle.
                self.local.put("cycle_seq", seq_at_start)
                self.local.put("cycle_local", self.local_fingerprint())
            if time.time() - self.local.get("pruned", 0) > 86400:
                self.appdata.prune_versions()
                self.local.put("pruned", int(time.time()))
            requests = self.hub.requests - requests_at_start
            if requests > 40:
                log.info("A full cycle took %d Hub requests in %.1f s", requests, time.time() - started)
            return self._record("up_to_date", "", seconds=round(time.time() - started, 2), requests=requests)

    def _light(self, *, listing: dict, seq: int, started: float, requests_at_start: int) -> dict:
        self.engine.listing_fresh = True
        try:
            self.sessions.refresh()
            if self.sessions.take_arrived():
                self.emit("ContinueOfferChanged")
        except Offline as error:
            return self._record("offline", str(error))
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

    def _only_light_zones_changed(self) -> bool:
        """Every zone with something new since this device last read it is the Continue zone or a settings zone,
        nothing changed here, and the sequence moved because of one (not a join, a device or a key change)."""
        if self.idle_local_changed():
            return False
        if self._listing is None:
            return False                    # the first cycle of this process looks at everything
        light = {self.engine.zone_id(sessions.ZONE)} | {self.engine.zone_id(f"settings-{c}-{k}") for c in settings_sync.CATEGORIES
                                                       for k in ("shared", *settings_sync.CLASSES)}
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

    def _record(self, state: str, detail: str, **extra) -> dict:
        prev = self.local.get("last", {})
        since = prev.get("since", prev.get("at")) if prev.get("state") == state else int(time.time())
        self.last = {"state": state, "detail": detail, "at": int(time.time()), "since": since, **extra}
        if state == "up_to_date":
            self.last["last_sync"] = int(time.time())
        else:
            self.last["last_sync"] = self.local.get("last", {}).get("last_sync")
        self.local.put("last", self.last)
        self.emit("StateChanged")
        return self.last

    # ------------------------------------------------------------ apps installed
    @staticmethod
    def _same(a: dict, b: dict) -> bool:
        strip = lambda value: {k: v for k, v in value.items() if k not in {"from", "class"}}  # noqa: E731
        return strip(a) == strip(b)

    def sync_apps(self) -> None:
        self.engine.fetch(apps.ZONE)
        published = self.engine.all(apps.ZONE)
        mine = apps.local_records(self.hub.device, self.device_class)
        for name, value in mine.items():
            current = published.get(name)
            if current is None or not self._same(current[1], value):
                self.engine.save(apps.ZONE, name, value)
        installed = apps.installed_names()
        listable = apps.listable_kinds()
        shipped = {f"flatpak:{app}" for app in apps.image_apps()}
        # Every app this device had installed gone at once is an installation that couldn't be read, not removals.
        had = {key[len("install:"):] for key, value in self._kv_prefix("install:").items() if value.get("state") == "ready"}
        unreadable = len(had) > 1 and not (had & installed)
        if not unreadable:
            self._publish_presence(published, set(mine), listable)
        records = self.engine.all(apps.ZONE)
        in_use = self._apps_in_use(records)
        everything = sorted((name, entry) for name, entry in records.items() if name not in shipped and not name.startswith(PRESENCE))
        # Valet's restore list shows every app at once: the ones not reached yet as Waiting.
        for name, (_version, value, _writer) in everything:
            if name not in installed and value.get("class", "computer") == self.device_class and not self.local.get(f"install:{name}") \
                    and (in_use is None or name in in_use):
                self._install_state(name, "waiting", value)
        for name, (_version, value, _writer) in everything:
            if name in installed:
                self._install_state(name, "ready", value)
                continue
            state = self.local.get(f"install:{name}", {})
            if state.get("state") in {"ready", "removed"}:
                # It was here and isn't now: the person removed it on this device. It stays removed here (another
                # device's copy keeps its record in the account) until it is installed here again. A list that can't
                # be read right now, or every app gone at once, says nothing either way.
                if state.get("state") == "ready" and value.get("kind") in listable and not unreadable:
                    self._install_state(name, "removed", value, reason="Removed on this device")
                continue
            if in_use is not None and name not in in_use:
                # No device of the account has it any more: offered under "Previously used", never installed on its own.
                self._install_state(name, "offered", value, reason="Not on any of your devices now", previous=True)
                continue
            if value.get("class", "computer") != self.device_class:
                self._install_state(name, "offered", value, reason="Installed on another kind of device")
                continue
            if state.get("state") == "declined" and self._same(state.get("record") or {}, value):
                continue
            if state.get("state") == "unavailable" and self._same(state.get("record") or {}, value) and \
                    not (state.get("watch", True) and time.time() - state.get("at", 0) >= NOT_YET_RECHECK):
                # (Entries from before the watch have no flag: they are looked at once more, then carry one.)
                continue
            if state.get("state") == "failed" and time.time() - state.get("at", 0) < 3600 and state.get("record") == value:
                continue
            try:
                apps.check(value)
                self._install_state(name, "installing", value)
                apps.install(value)
            except apps.Unavailable as error:
                self._install_state(name, "unavailable", value, reason=str(error), watch=isinstance(error, apps.NotYet))
                continue
            except Exception as error:  # noqa: BLE001 - one app's failure doesn't stop the rest
                log.warning("Installing %s failed: %s", name, str(error)[:200])
                self._install_state(name, "failed", value, reason=str(error)[:300])
                continue
            self._install_state(name, "ready", value)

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
            if not name.startswith(PRESENCE) and isinstance(value, dict) and value.get("from") in members - reporting:
                in_use.add(name)
        return in_use

    def _install_state(self, name: str, state: str, value: dict, reason: str = "", watch: bool = False,
                       previous: bool = False) -> None:
        before = self.local.get(f"install:{name}", {})
        entry = {"state": state, "reason": reason, "record": value, "at": int(time.time()), "id": value.get("id"),
                 "name": value.get("name") or value.get("id"), "kind": value.get("kind"), "watch": watch, "previous": previous}
        if before.get("state") != state or before.get("reason") != reason:
            self.local.put(f"install:{name}", entry)
            self.emit("RestoreChanged", str(value.get("id")))
        elif watch:
            self.local.put(f"install:{name}", entry)     # looked again: still none; the next look is a recheck away

    # ------------------------------------------------------------ app data
    def sync_appdata(self, only_app: str | None = None) -> None:
        targets = appdata.targets(self.hub.device)
        waiting: set[str] = set()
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
                if error.code != "stale_generation":
                    raise
                log.info("%s: waiting for its zone key to be replaced", app)
                continue
            if state == "waiting" and not quiet:
                waiting.add(app)
            if state == "waiting_update":
                self._ask_for_update(app, target.kind)
            if state != before:
                self.emit("RestoreChanged", app)
        if waiting and self.watcher is not None:
            self.watcher.wait_for(waiting)      # applied when each is quiet, whether or not its close is seen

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
        return [(name, getattr(self, name)) for name in ("wifi", "passwords") if categories.get(name) and hasattr(self, name)]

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

    def state(self) -> dict:
        last = dict(self.local.get("last", {}))
        settings = self.settings()
        try:
            hub = {} if not self.account.activated() else \
                self.account.state(fresh=False) if self.account._state else self.account.state()
        except (Offline, HubError):
            hub = {}
        usage = hub.get("usage") or {}
        state = last.get("state", "syncing")
        attention = None
        replaced = self.local.get("recovery_replaced")
        if state == "revoked":
            attention = {"reason": "revoked", "detail": last.get("detail", ""), "at": last.get("since", last.get("at"))}
        elif replaced:
            # Review S1: never silent. Shown until the person reads the new words (RevealRecoveryKey) and acknowledges.
            attention = recovery_notice(replaced)
        elif last.get("code") in {"keys_unreadable", "not_enabled"}:
            attention = {"reason": last["code"], "detail": last.get("detail", "")}
        elif last.get("code") == "quota":
            attention = {"reason": "quota", "detail": last.get("detail", ""), "used": usage.get("bytes"), "quota": usage.get("quota_bytes")}
        conflicts = Sync.recent_conflicts(self)
        if conflicts and not attention:
            attention = {"reason": "conflict", "detail": f"{conflicts[-1]['name']} changed on two devices",
                         "app": conflicts[-1]["app"], "from": conflicts[-1]["from"], "at": conflicts[-1]["at"]}
        shown = {"up_to_date": "up_to_date", "paused": "paused", "offline": "paused", "syncing": "syncing", "new": "off",
                 "pending": "joining", "revoked": "attention", "attention": "attention"}.get(state, "syncing")
        if attention and shown == "up_to_date":
            shown = "attention"
        mine = next((d for d in hub.get("devices", []) if d.get("device") == self.hub.device), None)
        return {"state": shown, "detail": last.get("detail", ""), "attention": attention, "last_sync": last.get("last_sync"),
                # For Settings: turning Sync on sets the account up (no epoch yet) or asks to join it.
                "set_up": bool(hub.get("epoch")) or state == "revoked", "member": bool(mine and mine.get("state") == "member") and state != "revoked",
                "device_name": self.hub.registration.name,
                "recovery": {"saved_at": self.local.get("recovery_saved_at")},
                "enabled": settings["enabled"], "categories": settings["categories"], "phase_one": sorted(PHASE_ONE),
                "storage": {"used": usage.get("bytes", 0), "quota": usage.get("quota_bytes", 0)},
                "devices": len([d for d in hub.get("devices", []) if d["state"] == "member"]), "this_device": self.hub.device,
                "join_requests_held": self.local.get("join_requests_held", 0),
                # The one question after joining: "pending" until answered (or 10 minutes pass), then "done".
                "settings_join": {k: v for k, v in Choices(self.local).join_state().items() if k in {"state", "choice"}},
                "settings_pass": Sync.settings_pass_view(self, Choices(self.local).last_pass())}

    def recent_conflicts(self) -> list[dict]:
        """App data conflicts of the last day, for the card. None on a device where app data doesn't sync (a card
        recorded before app data was kept to computers no longer shows: both copies are kept either way)."""
        if not self.settings()["categories"].get("app_data", True):
            return []
        return [c for c in self.local.get("conflicts", []) if time.time() - c.get("at", 0) < 86400]

    def devices(self, fresh: bool = True) -> list[dict]:
        if not self.account.activated():
            return []
        hub = self.account.state(fresh=fresh)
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
                        "syncs_when_closed": True})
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
            if entry.get("state") == "removed":
                continue                      # the person removed it here; it isn't coming back on its own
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

    def _kv_prefix(self, prefix: str) -> dict:
        with self.local.lock:
            rows = self.local.db.execute("SELECT key,value FROM kv WHERE key LIKE ?", (prefix + "%",)).fetchall()
        return {key: json.loads(value) for key, value in rows}


__all__ = ["Sync", "SyncStateError", "KeystoreError", "CATEGORIES"]


def apps_state_directory() -> Path:
    """The apps API's own folder: not per registration, so an app's data here outlives signing out and in."""
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    return base / "luma" / "connect-sync" / "apps"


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
                  metrics=Metrics(base / "metrics.sqlite", klass, report_url=os.environ.get("LUMA_SYNC_METRICS_URL") or REPORT_URL))
    return api, AppsCycle(api)
