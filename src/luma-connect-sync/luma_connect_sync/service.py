# SPDX-License-Identifier: Apache-2.0
"""luma-connect-syncd: the user service and org.projectluma.ConnectSync1.

The interface is what Settings, the shell's approval card and status
island, Valet and the launcher read (data/org.projectluma.ConnectSync1.xml).
Structured answers are JSON strings. The recovery key leaves the service
only in the reply to BeginSetup and, after a polkit check, RevealRecoveryKey;
it is never a property, a signal or a log line.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from functools import wraps
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import appdata, callers, camera_media, crypto, handoff  # noqa: E402
from .account import SyncStateError  # noqa: E402
from .hub import HubError, Offline, SignIn  # noqa: E402
from .hub import refuses as hub_turns_away  # noqa: E402
from .logind_lock import LockedHintWatch  # noqa: E402
from .longpoll import LongPoll  # noqa: E402
from .quiet import Watcher  # noqa: E402
from .sync import Sync, make_apps  # noqa: E402
from .apps_api.dbus import AppsPortal  # noqa: E402
from .overview_dbus import OverviewMethods, register as register_overview  # noqa: E402
from .files_dbus import METHODS as FILE_METHODS, FilesMethods, register as register_files  # noqa: E402
from .records_dbus import RecordsMethods, register as register_records  # noqa: E402

BUS_NAME = "org.projectluma.ConnectSync1"
OBJECT_PATH = "/org/projectluma/ConnectSync1"
INTERFACE = "org.projectluma.ConnectSync1"
ERROR = "org.projectluma.ConnectSync1.Error"
REVEAL_ACTION = "org.projectluma.connect-sync.reveal-recovery-key"
MANAGE_ACTION = "org.projectluma.connect-sync.manage"      # approve a device, remove one, delete synced data, turn Sync off
IDLE_WAIT = 240           # long-poll: about 15 requests an hour while nothing happens
REFUSED_RETRY = 60.0      # the longest pause before asking again while the Hub turns this device away
BURST_SETTLE = 1.0        # a burst of wakes (one Hub notice per change of a slider drag) is one full cycle,
BURST_MAX = 5.0           # BURST_SETTLE after the last, at most BURST_MAX after the first
log = logging.getLogger("luma-connect-sync")


# Methods that hand out keys or take a recovery key answer only the Shell and Settings, by verified process (review M4;
# callers.py). The luma-sync command works in-process and never asks the service.
TRUSTED_ONLY = {"ReplaceRecoveryKey", "ProbeAccount", "ConfirmJoin", "AcknowledgeRecoveryKey", "UseVersion", "ApproveJoin", "RemoveDevice", "JoinWithRecoveryKey", "RevealRecoveryKey", "BeginSetup", "FinishSetup", "ListJoinRequests", "GetJoin", "RequestJoin",
                "DeleteAllSyncedData", "GetContinueOffer", "TakeContinue", "DeclineContinue", "PublishContinue", "ClearContinue"}
# Join approvals: also Luma's approvals agent (luma-approvals, Approvers= in /usr/lib/luma-os/session-shells.d), which
# shows them in sessions whose shell has no Luma approval card. It reaches nothing else here.
APPROVAL_METHODS = {"ListJoinRequests", "ApproveJoin", "DenyJoin"}
# Calls on the offers thread (see Service.offers_pool).
OFFER_METHODS = {"PublishGlideOffer", "WithdrawGlideOffer", "PublishHopOffer", "WithdrawHopOffer", "PublishNearbyOffer",
                 "WithdrawNearbyOffer"}
# Seconds between tries to offer again while the Hub can't be reached after the network came back (about a minute).
OFFER_RETRY = (1, 2, 4, 8, 15, 30)
# Universal Clipboard: only the Shell reads and writes the clipboard (clipboard.py).
TRUSTED_ONLY |= {"PublishClipboard", "GetClipboard", "TakeClipboard", "CopiedHere"}
# Continuity Camera: only the Shell and Settings turn a camera on another device on.
# Turning Sync on with one button (Luma Connect's sheet) and keeping the key: the words are in the answer. Another program
# outside a sandbox gets nothing here; it could still run luma-sync itself (see callers.py for what that boundary is).
TRUSTED_ONLY |= {"TurnOn", "RecoveryKeySaved"}
TRUSTED_ONLY |= {"ListCameras", "UseCamera", "StopCamera", "SetCameraOffer"}
# Depot runs in its own sandbox and shows apps follow you: the account's devices, the offers here, one tap on one,
# and its Install button's chips. Nothing else, and no other sandboxed app.
SANDBOXED_CALLERS = {"org.projectluma.Depot": {"GetState", "ListDevices", "GetDevices", "GetOffers", "InstallOffer",
                                              "GetAppTargets", "SetAppTargets"},
                     # Luma Connect is the page about all this: what it shows, its switches, turning Sync on here (a new
                     # account's key, or asking another device and comparing the code), and Settings for the rest (Sync
                     # off, showing the key there is, removing a device). ReplaceRecoveryKey asks for the password.
                     "org.projectluma.Connect": {"GetState", "GetDevices", "GetCategories", "GetStorage", "GetProgress", "SyncNow",
                                                 "SetCategory", "GetDock", "SetDock", "AnswerDeviceData", "OpenSettings",
                                                 "TurnOn", "RecoveryKeySaved", "ReplaceRecoveryKey", "RequestJoin", "GetJoin", "ConfirmJoin",
                                                 "CancelJoin", "JoinWithRecoveryKey"}}
# Apps whose things follow a person: is mine on here, and open the page that turns it on. Nothing about the account.
for _app in ("Notes", "Photos", "Contacts", "Calendar", "Tasks", "Files"):
    SANDBOXED_CALLERS[f"org.projectluma.{_app}"] = {"GetHere", "OpenConnect"}
SETTINGS_PAGES = {"sync": ("users", ("sync",)), "join": ("users", ("sync", "join")), "system": ("system", ())}


def introspection() -> str:
    # The interface shipped beside this code first: a source tree (a preview, a test) runs its own methods, not the
    # image's older list (seen: a preview without ReplaceRecoveryKey or the clipboard calls). Packages have no data/
    # beside the module, so an installed service reads /usr/share.
    for path in (Path(__file__).resolve().parent.parent / "data" / "org.projectluma.ConnectSync1.xml",
                 Path("/usr/share/dbus-1/interfaces/org.projectluma.ConnectSync1.xml")):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError("org.projectluma.ConnectSync1.xml")


def for_one_sign_in(method):
    """A piece of work for the account signed in when it starts, to its end (Service.sync)."""
    @wraps(method)
    def call(self, *args, **kwargs):
        with self.one_sign_in():
            return method(self, *args, **kwargs)
    return call


class Service(OverviewMethods, RecordsMethods, FilesMethods):
    _sync: Sync | None = None
    _pins = threading.local()
    sign_in: SignIn | None = None       # the registration on disk; None: a test handed the Sync over

    @property
    def sync(self) -> Sync | None:
        """The Sync of the account signed in, or of the one this thread's work began with (None: signed out)."""
        return self._pins.sync if getattr(self._pins, "service", None) is self else self._sync

    @sync.setter
    def sync(self, sync: Sync | None) -> None:
        self._sync = sync

    @property
    def seq(self) -> int:
        """The newest sequence heard of the account's changes. Every account counts for itself."""
        return getattr(self.sync, "heard_seq", 0)

    @seq.setter
    def seq(self, value: int) -> None:
        if self.sync is not None:
            self.sync.heard_seq = value

    @contextmanager
    def one_sign_in(self):
        before = self._pins.__dict__.copy()
        sync = self._sync if before.get("service") is not self else self._pins.sync
        self._pins.service, self._pins.sync = self, sync
        try:
            binding = getattr(sync, "apps_binding", None)
            with sync.apps_api.pinned(binding) if binding is not None else nullcontext():
                yield sync
        finally:
            self._pins.__dict__.clear()
            self._pins.__dict__.update(before)

    def next_sign_in(self) -> None:
        """For a thread that loops: from here on it works for the account signed in now."""
        try:
            self._try_sign_in()
        except Exception:  # noqa: BLE001 - logged; the thread goes on, and a Hub whose sign-in ended sends nothing
            log.exception("Following the sign-in failed")
        self._pins.service, self._pins.sync = self, self._sync

    def __init__(self, sync: Sync | None = None) -> None:
        self.apps = (sync.apps_api, sync.apps_cycle) if sync is not None else make_apps()
        self.sync = sync
        self.portal = AppsPortal(lambda: self.apps[0], wake=lambda: self.wake.set())
        if self.apps[0] is not None:
            self.apps[0].wake = lambda: self.wake.set()
            self.apps[0].offer = self._offer
        self.loop = GLib.MainLoop()
        self.wake = threading.Event()
        self.poll_wake = threading.Event()  # set once Sync is on here: the long-poll starts
        self.stop = threading.Event()
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="dbus")
        # Glide, Hop and Nearby offers never wait behind other calls (a Continue snapshot, a camera offer): a device
        # waking up is listed on the others as soon as its offer is out. One thread keeps publish and withdraw in order.
        self.offers_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="offers")
        # Photos take long: one at a time, and never one of the threads everything else is answered on.
        self.files_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="files")
        self._offers_round = 0
        self.connection: Gio.DBusConnection | None = None
        self.setup = None
        self.new_key = None         # (the Sync, its entropy): words of a new recovery key that were shown and don't count yet
        self.key_shown = {}         # caller: which words it showed last, as a digest. Only those can it say are kept
        self.closed_at: dict[str, float] = {}
        self.settings_wake = threading.Event()
        self._settings_names: set[str] | None = set()
        self._settings_names_lock = threading.Lock()
        self.watcher = Watcher(on_closed=self._closed, on_installed=self.wake.set, on_settings=self._settings_changed)
        self.offers: dict[int, tuple[str, object]] = {}       # notification id -> the app, and the sign-in it is asked for
        self.settings_toasts: dict[int, str] = {}     # notification id -> the settings pass it offers to undo
        self.extra_callers = callers.extra_callers()
        self.refusals_logged: set[tuple[str, str]] = set()
        # Continue: the session goes out as it changes and before sleep (handoff.py).
        self.handoff = handoff.Handoff()
        self.network = threading.Event()
        self.network.set()
        self._sleep_lock = threading.Lock()
        self._sleep_fd: int | None = None
        self._suspend_snapshot = threading.Event()
        self._change_timer = 0
        self._change_first = 0.0
        self._publish_timer = 0
        self._last_publish = -1e9
        self._pacing = False
        self._gate_timer = 0
        self._settle_timer = 0
        self._fresh_wanted = False
        self._system: Gio.DBusConnection | None = None
        self._monitor: Gio.NetworkMonitor | None = None
        # A Hub wake reads the clipboard zone at once, apart from the full cycle (clipboard.py).
        self.clipboard_wake = threading.Event()
        self._sign_in_lock = threading.Lock()     # the sync thread and a D-Bus call may both notice a sign-in
        self.registration_moved = threading.Event()
        self.switched = threading.Event()         # another sign-in since the long-poll began its own
        if sync is not None:
            self._equip(sync)
        else:
            self.sign_in = SignIn()
            self._try_sign_in()         # not signed in: the apps API still answers (no-account), Sync waits for a sign-in
            self.portal.follow = self._try_sign_in

    # ------------------------------------------------------------ background work
    def _closed(self, apps: set[str]) -> None:
        # The watcher calls once these apps are quiet (closed QUIET_SECONDS ago, or holding newer state that
        # waited on them); its own helpers' runs never count (quiet.Helpers).
        now = time.monotonic()
        sync = self.sync
        for app in apps:
            self.closed_at[app] = now
            if sync is not None:
                sync.appdata.mark_opened(app)
        self.wake.set()

    def _settings_changed(self, names: set[str] | None) -> None:
        """Synced settings changed here (names), or on another device (None: look at every category)."""
        with self._settings_names_lock:
            self._settings_names = None if names is None or self._settings_names is None else self._settings_names | names
        self.settings_wake.set()

    def settings_worker(self) -> None:
        """Settings go out and come in on their own, at once: the full cycle (apps, app data) can take a while."""
        attempt = 0
        while not self.stop.is_set():
            self.settings_wake.wait()
            self.settings_wake.clear()
            with self._settings_names_lock:
                names, self._settings_names = self._settings_names, set()
            self.next_sign_in()
            if self.sync is None or names == set():
                continue
            try:
                started, requests = time.monotonic(), self.sync.hub.requests
                counts = self.sync.cycle_settings(names, seq=self.seq)
                if counts and (counts["sent"] or counts["applied"]):
                    log.info("Settings (%s): %d applied, %d sent in %.2f s, %d Hub requests", "here" if names else "Hub",
                             counts["applied"], counts["sent"], time.monotonic() - started, self.sync.hub.requests - requests)
                attempt = 0
            except (Offline, HubError) as error:
                attempt += 1
                retry = getattr(error, "retry_after", 0) or backoff(attempt)
                log.info("Settings wait %.0f s: %s", retry, error)
                self._settings_changed(names)        # what didn't go out is tried again
                self.stop.wait(retry)
            except Exception:  # noqa: BLE001 - logged; the next full cycle sends what is left
                log.exception("Settings sync failed")
            self._flush_events()

    def _log_rate(self) -> None:
        """Hub requests in the last 10 minutes, every 10 minutes, with the busiest kinds (the Hub allows 3600 an hour
        per device)."""
        if self.sync is None:
            return
        now = time.monotonic()
        if now - self._rate_at >= 600:
            kinds = self.sync.hub.take_kinds()
            if self._rate_at:
                busiest = ", ".join(f"{kind} {count}" for kind, count in sorted(kinds.items(), key=lambda item: -item[1])[:8])
                log.info("Hub requests: %d in %.0f min (%s)", self.sync.hub.requests - self._rate_count,
                         (now - self._rate_at) / 60, busiest or "none")
            self._rate_at, self._rate_count = now, self.sync.hub.requests

    def worker(self) -> None:
        self._rate_at, self._rate_count = 0.0, 0
        offline = 0                         # cycles in a row that couldn't reach the Hub
        while not self.stop.is_set():
            self.next_sign_in()
            self._log_rate()
            try:
                if self.sync is not None:
                    self.sync.cycle(remote_seq=self.seq if self.seq else None)
                # Signed out: nothing reaches the network, the registry included.
            except Exception:  # noqa: BLE001 - logged once; the next cycle starts clean
                log.exception("Sync cycle failed")
            try:
                self._flush_events()
                self.portal.flush()
            except Exception:  # noqa: BLE001 - the sync thread outlives any one pass
                log.exception("Sending sync signals failed")
            if self.sync is not None and self.sync.account.activated():
                self.poll_wake.set()        # Sync is on: the long-poll starts now, not up to 30 s later
            # Woken by the Hub (another device changed something), an app closing,
            # an install or removal here, or a D-Bus call; otherwise a local look every 5 minutes.
            # Couldn't reach the Hub: try again soon, further apart each time (10 s, 20 s ... 5 min, with jitter),
            # not only at the next 5-minute look; a poor link otherwise looked like a service doing nothing.
            offline = offline + 1 if self.sync is not None and self.sync.last.get("state") == "offline" else 0
            woke = self.wake.wait(min(300.0, 10.0 * 2 ** min(offline - 1, 5)) * random.uniform(0.8, 1.2) if offline else 300)
            self.wake.clear()
            self.next_sign_in()
            if not woke:
                self._continue_look()
            if woke:
                deadline = time.monotonic() + BURST_MAX
                while not self.stop.is_set() and self.wake.wait(max(0.0, min(BURST_SETTLE, deadline - time.monotonic()))):
                    self.wake.clear()
                    if time.monotonic() >= deadline:
                        break

    @for_one_sign_in
    def _continue_look(self) -> None:
        """Every 5 minutes: a Continue snapshot SnapshotTaken didn't bring out (missed, or the service started after
        it) goes out now. Publishing reads the snapshot file and sends nothing when it went out already."""
        if not self._continue_ready():
            return
        try:
            self.sync.sessions.publish()
        except (Offline, HubError):
            pass                            # the next snapshot or look tries again
        except Exception:  # noqa: BLE001 - logged; the next look tries again
            log.exception("continue: the 5-minute look failed")

    def _ask_account(self) -> None:
        """The Hub turned a wait away, or takes them again: the next cycle asks for the account, however idle this
        device is. Only that second answer changes the status."""
        self.sync.recheck = True
        self.wake.set()

    def hub_wait(self) -> None:
        """The long-poll, for one sign-in after the other: each waits on its own Hub connection from its own sequence."""
        while not self.stop.is_set():
            self.next_sign_in()
            self.poller()

    def poller(self) -> None:
        attempt, poll = 0, LongPoll()
        self.switched.clear()
        while not self.stop.is_set() and self.sync is self._sync:
            if self.sync is None or not self.sync.account.activated():
                # Nothing to wait for on the Hub until Sync is turned on here (the sync thread says when it is).
                self.poll_wake.wait(30)
                self.poll_wake.clear()
                continue
            try:
                query, timeout = f"after={self.seq}", IDLE_WAIT
                if self.apps[1] is not None:
                    version, timeout, fetch = poll.ask(self.apps[0].registry.version, IDLE_WAIT)
                    query += f"&registry={version}"
                    if fetch:
                        self.apps[1].hint = poll.registry   # the registry changed: fetch it now, not in 6 hours (§10.3)
                        self.wake.set()
                if self.sync.hub_refuses():
                    timeout = 0                         # answered at once when the Hub takes this device again
                started = poll.clock()
                answer = self.sync.hub.get(f"wait?{query}&timeout={timeout}", timeout=timeout + 30)
                seq = int(answer["seq"])
                attempt = 0
                news = poll.told(answer.get("registry")) or seq > self.seq
                if self.sync.hub_refuses():
                    self._ask_account()
                if self.sync.engine.heard(seq):
                    self.seq = max(self.seq, seq)       # only this device's own writes since the last listing
                elif seq != self.seq:
                    first = self.seq == 0
                    self.seq = seq
                    # One zone listing for this sequence, shared by the settings pass, the light cycle below and every
                    # read until the next change (Engine.listing_current).
                    try:
                        self.sync.list_zones(seq)
                        self.sync.offers_heard()        # an offer that moved is read now, not after a long first cycle
                        self._flush_events()
                    except (Offline, HubError):
                        pass                            # each pass then lists for itself
                    if not first:
                        self._settings_changed(None)    # another device's settings apply before the full cycle runs
                    self.clipboard_wake.set()           # after the listing, so the clipboard reads it
                    self.wake.set()
                    self._pace()
                self._pause(poll.hold(started, timeout, news))
            except Offline:
                attempt += 1
                self._pause(backoff(attempt))
            except HubError as error:
                attempt += 1
                pause = error.retry_after or backoff(attempt)
                if hub_turns_away(error):
                    pause = min(pause, REFUSED_RETRY)
                    if not self.sync.hub_refuses():
                        self._ask_account()
                self._pause(pause)
            except Exception:  # noqa: BLE001 - an answer that makes no sense: this thread outlives it
                attempt += 1
                log.exception("The Hub's answer to a wait couldn't be read")
                self._pause(backoff(attempt))

    def _pause(self, seconds: float) -> None:
        """The long-poll's pauses are for one sign-in: the next one's first wait starts at once."""
        self.switched.wait(seconds)

    def _pace(self) -> None:
        """Past half the Hub's hourly allowance, changes elsewhere gather for a while before the next wait: a busy
        hour (a wallpaper demo, four devices moving windows) slows sync down instead of pausing it for the hour."""
        delay = self.sync.hub.pace()
        if delay <= 0:
            return
        if not self._pacing:
            log.info("Hub requests: %d in the last hour; changes from other devices are gathered for %.0f s",
                     self.sync.hub.last_hour(), delay)
        self._pacing = True
        self._pause(delay)
        if self.sync.hub.pace() <= 0:
            self._pacing = False

    def clipboard_reader(self) -> None:
        while not self.stop.is_set():
            self.clipboard_wake.wait()
            self.clipboard_wake.clear()
            self.next_sign_in()
            if self.sync is None:
                continue
            if self.sync.account.waiting_join():
                continue                        # no account key yet: nothing here can be read
            try:
                offer = self.sync.clipboard.refresh(listed=self.sync._listed_for(self.seq))
            except Offline:
                continue
            except Exception:  # noqa: BLE001 - the next wake tries again
                log.exception("Reading the clipboard zone failed")
                continue
            if offer is not None:
                GLib.idle_add(self._signal, "ClipboardChanged", (json.dumps(offer),))

    def _flush_events(self) -> None:
        sync = self.sync
        if sync is None:                    # signed out: no Sync, nothing to announce
            return
        events, sync.events = sync.events, []
        for name, args in events:
            GLib.idle_add(self._signal, name, args)

    def _signal(self, name: str, args: tuple) -> bool:
        if self.connection is None:
            return False
        signature = {"StateChanged": "()", "AppsChanged": "()", "RestoreChanged": "(s)", "JoinChanged": "(s)",
                     "JoinRequested": "(ssss)", "JoinCleared": "(ss)", "RecoveryJoined": "(sss)",
                     "ContinueOfferChanged": "()", "ClipboardChanged": "(s)", "CamerasChanged": "()", "GlidePeersChanged": "()", "HopPeersChanged": "()", "NearbyPeersChanged": "()",
                     "SettingsApplied": "(s)", "FilesChanged": "(s)"}[name]
        if name == "SettingsApplied":
            self._settings_toast(json.loads(args[0]))
        self.connection.emit_signal(None, OBJECT_PATH, f"{INTERFACE}.Files" if name == "FilesChanged" else INTERFACE, name,
                                    GLib.Variant(signature, tuple(args)))
        return False

    # ------------------------------------------------------------ D-Bus
    def run(self) -> None:
        node = Gio.DBusNodeInfo.new_for_xml(introspection())
        threading.Thread(target=self.watcher.run, daemon=True, name="quiet").start()
        threading.Thread(target=self.reporter, daemon=True, name="reports").start()
        threading.Thread(target=self.worker, daemon=True, name="sync").start()
        threading.Thread(target=self.hub_wait, daemon=True, name="hub-wait").start()
        threading.Thread(target=self.clipboard_reader, daemon=True, name="clipboard").start()
        threading.Thread(target=self.settings_worker, daemon=True, name="settings").start()
        threading.Thread(target=self.sign_in_watcher, daemon=True, name="sign-in").start()
        if self.sign_in is not None:
            # Connect writes the registration at a sign-in and removes it at a sign-out (a rename in, an unlink).
            self._registration_monitor = Gio.File.new_for_path(str(self.sign_in.path.parent)).monitor_directory(Gio.FileMonitorFlags.WATCH_MOVES, None)
            self._registration_monitor.set_rate_limit(0)
            self._registration_monitor.connect("changed", lambda *_args: self.registration_moved.set())
            self.registration_moved.set()           # changed since __init__ looked

        def acquired(connection: Gio.DBusConnection, _name: str) -> None:
            self.connection = connection
            connection.register_object(OBJECT_PATH, node.interfaces[0], self._call, None, None)
            register_overview(connection, OBJECT_PATH, self._call)
            register_records(connection, OBJECT_PATH, self._call)
            register_files(connection, OBJECT_PATH, self._call)
            self.portal.register(connection)
            connection.signal_subscribe("org.freedesktop.Notifications", "org.freedesktop.Notifications", "ActionInvoked",
                                        "/org/freedesktop/Notifications", None, Gio.DBusSignalFlags.NONE, self._offer_answered)
            self._watch_continue(connection)

        def lost(*_args) -> None:
            # Another process holds the name: never queue behind it or take it back silently (review M4).
            log.error("Lost or never got %s: another process owns it. Sync stops; clients must not trust that owner.", BUS_NAME)
            self.loop.quit()

        Gio.bus_own_name(Gio.BusType.SESSION, BUS_NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, acquired,
                         lambda *_: self.portal.restore(), lost)
        try:
            self.loop.run()
        finally:
            self.stop.set()
            self.settings_wake.set()
            self.registration_moved.set()
            self.switched.set()
            if self.sync is not None:
                self.sync.cameras.shutdown()      # streams end with the service; asks are withdrawn
            self.watcher.stop()

    def _call(self, connection, sender, _path, _interface, method, parameters, invocation) -> None:
        handler = getattr(self, f"m_{method}", None)
        if handler is None:
            invocation.return_dbus_error(f"{ERROR}.UnknownMethod", method)
            return
        kind, why, pid = callers.refusal(lambda: callers.broker_credentials(connection, sender), trusted_only=method in TRUSTED_ONLY,
                                         name_owner=lambda name: callers.name_owner(connection, name), sender=sender, extra=self.extra_callers,
                                         approvers=callers.session_approvers() if method in APPROVAL_METHODS else None)
        if kind == "sandbox" and pid > 0 and method in SANDBOXED_CALLERS.get(callers.flatpak_app(pid), ()):
            kind = ""
        if kind:
            if (sender, method) not in self.refusals_logged and len(self.refusals_logged) < 256:
                self.refusals_logged.add((sender, method))
                log.warning("refused %s from %s (pid %s): %s", method, sender, pid, why)
            invocation.return_dbus_error(f"{ERROR}.NotAuthorized", "Apps in a sandbox can't use Luma Connect Sync." if kind == "sandbox"
                                         else "Only the Shell or Settings may do this.")
            return

        def run() -> None:
            # Signed in since the last look (Settings asks right after the sign-in): Sync starts now, not at the next cycle.
            try:
                self._try_sign_in()
                with self.one_sign_in() as sync:
                    if sync is None:
                        raise SyncStateError("signed_out", "Sign in to Luma Connect first.")
                    result = handler(sender, *parameters.unpack())
            except SyncStateError as error:
                GLib.idle_add(invocation.return_dbus_error, f"{ERROR}.{_camel(error.code)}", str(error))
                return
            except Offline as error:
                GLib.idle_add(invocation.return_dbus_error, f"{ERROR}.Offline", str(error))
                return
            except HubError as error:
                GLib.idle_add(invocation.return_dbus_error, f"{ERROR}.{_camel(error.code or 'hub')}", str(error))
                return
            except Exception as error:  # noqa: BLE001
                log.exception("%s failed", method)
                GLib.idle_add(invocation.return_dbus_error, f"{ERROR}.Failed", type(error).__name__)
                return
            self._flush_events()
            GLib.idle_add(invocation.return_value, result)
        (self.offers_pool if method in OFFER_METHODS else self.files_pool if method in FILE_METHODS else self.pool).submit(run)

    @staticmethod
    def _json(value) -> GLib.Variant:
        return GLib.Variant("(s)", (json.dumps(value),))

    # State
    def m_GetState(self, _sender):
        return self._json(self.sync.state())

    def m_ProbeAccount(self, _sender):
        return self._json(self.sync.probe_account())

    def m_SetEnabled(self, sender, on):
        if not on:
            self._require(sender, MANAGE_ACTION)
        self.sync.set_setting(enabled=on)
        self._apps_status_changed()
        self.wake.set()
        return None

    def _apps_status_changed(self) -> None:
        """Every app that subscribed hears StatusChanged when something it can't see changed its status."""
        api = self.apps[0]
        if api is not None:
            with api.lock:
                api.events.extend((key, "StatusChanged", "", {}) for key in list(api.status_seen))
            self.portal.flush()

    def m_SetCategory(self, _sender, category, on):
        if category == "dock":
            return self.m_SetDock(_sender, on, "")    # turning it back on asks which dock to keep when they differ
        self.sync.set_setting(category=category, on=on)
        self.wake.set()
        return None

    def m_GetDock(self, _sender):
        return self._json(self.sync.dock())

    def m_SetDock(self, _sender, on, keep):
        self.sync.set_dock(on, keep)
        self._settings_changed(None)                   # a settings pass now, not after a full cycle
        return None

    def m_OpenSettings(self, _sender, page, token):
        """Settings at one of SETTINGS_PAGES, for an app that can't start it itself; ``token`` lets it come to the front."""
        if page not in SETTINGS_PAGES:
            raise SyncStateError("bad_page", "Settings has no such page.")
        panel, rest = SETTINGS_PAGES[page]
        launch = GLib.Variant("(sav)", (panel, [GLib.Variant("s", part) for part in rest]))
        platform = {"activation-token": GLib.Variant("s", token), "desktop-startup-id": GLib.Variant("s", token)} if token else {}
        Gio.bus_get_sync(Gio.BusType.SESSION, None).call_sync(
            "org.gnome.Settings", "/org/gnome/Settings", "org.freedesktop.Application", "ActivateAction",
            GLib.Variant("(sava{sv})", ("launch-panel", [launch], platform)), None, Gio.DBusCallFlags.NONE, 20000, None)
        return None

    def m_GetHere(self, _sender, service):
        """For the line an app shows when its things stay on this device (LumaUI's OffHere): {signed_in, on, sync, joining, locks}.
        ``on``: this service is on here (null: not known now); ``sync``: this device has the account's Sync; ``locks``: photos
        turned on here would go up encrypted (connect_sync.status)."""
        state = self.sync.state()
        services = self.overview.prairie().get("services") or []
        row = next((r for r in services if isinstance(r, dict) and r.get("id") == service), None)
        return self._json({"signed_in": True, "on": bool(row.get("enabled")) if row else None, "sync": bool(state.get("member")),
                           "joining": state.get("state") == "joining", "locks": bool(row and row.get("locks"))})

    def m_OpenConnect(self, _sender, token):
        """Luma Connect's page that turns things on, for an app that can't start it itself. A Luma Connect from before that
        page has no such action and would stay silent: then Settings' Sync page, which turns Sync on too."""
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        try:
            actions = bus.call_sync("org.projectluma.Connect", "/org/projectluma/Connect", "org.gtk.Actions", "List", None,
                                    GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, 20000, None).unpack()[0]
        except GLib.Error:
            actions = []
        if "welcome" not in actions:
            return self.m_OpenSettings(_sender, "sync", token)
        platform = {"activation-token": GLib.Variant("s", token), "desktop-startup-id": GLib.Variant("s", token)} if token else {}
        bus.call_sync(
            "org.projectluma.Connect", "/org/projectluma/Connect", "org.freedesktop.Application", "ActivateAction",
            GLib.Variant("(sava{sv})", ("welcome", [], platform)), None, Gio.DBusCallFlags.NONE, 20000, None)
        return None

    def m_SyncNow(self, _sender):
        self.wake.set()
        return None

    # Turning Sync on
    def m_TurnOn(self, _sender):
        """The words are those of a key made in this very call, for an account without Sync. Asked again, or for an account that
        has one, it gives none. A program that got here first and kept them has nothing for long: until the person says they
        have the key, every place that shows it makes a new one (ReplaceRecoveryKey), and that one counts once they do."""
        with self.sync.exclusive():
            answer = self.sync.turn_on()
            if answer["next"] == "key":         # the account has no settings yet: nothing to choose, this device's go out
                self.sync.take_account_settings()
        self._apps_status_changed()
        self.wake.set()
        self.poll_wake.set()
        return self._json(answer)

    def m_RecoveryKeySaved(self, sender, words):
        """The person has these words: the key there is, or the new one shown since (it counts from now on)."""
        shown_for, entropy = self.new_key or (None, None)
        if shown_for is self.sync:
            if crypto.normalise_words(" ".join(words)) != crypto.recovery_words(entropy):
                raise self._shown_again()
            self.key_shown[sender] = self._which(crypto.recovery_words(entropy))
            return self.m_AcknowledgeRecoveryKey(sender)
        self.sync.recovery_key_saved(list(words))
        self.wake.set()
        return None

    def m_BeginSetup(self, _sender):
        setup = self.sync.account.begin_setup()
        self.setup = (self.sync, setup)
        return GLib.Variant("(asai)", (setup.words, setup.check))

    def m_FinishSetup(self, _sender, answers):
        setup_for, setup = self.setup or (None, None)
        if setup is None or setup_for is not self.sync:         # or it was begun for another account's sign-in
            raise SyncStateError("no_setup", "Start again: the key wasn't shown on this device.")
        with self.sync.exclusive():
            self.sync.account.finish_setup(setup, {int(k): str(v) for k, v in answers.items()})
        self.sync.key_is_kept()
        self.setup = None
        self.wake.set()
        self.poll_wake.set()                # Sync is on: the long-poll starts now, not after the first cycle
        return None

    def m_CancelSetup(self, _sender):
        self.setup = None
        return None

    def m_RevealRecoveryKey(self, sender):
        self._require(sender, REVEAL_ACTION)
        words = self.sync.account.recovery_words()
        self.key_shown[sender] = self._which(words)
        return GLib.Variant("(as)", (words,))

    def m_ReplaceRecoveryKey(self, sender):
        """The words of a new recovery key, after the same check as RevealRecoveryKey. They count from
        AcknowledgeRecoveryKey on, when the person has them; until then, and when they close the window, the old ones do."""
        self._require(sender, REVEAL_ACTION)
        with self.sync.exclusive():
            _kept, left_out = self.sync.account.replace_recovery_preview()
        return GLib.Variant("(ass)", (self._new_words(sender), json.dumps({"epoch": self.sync.account.bundle().epoch, "left_out": left_out})))

    @staticmethod
    def _which(words) -> bytes:
        return hashlib.sha256(" ".join(words).encode()).digest()

    @staticmethod
    def _shown_again() -> SyncStateError:
        return SyncStateError("shown_again", "Your recovery key was shown again somewhere else, so these words don’t count. Show it once more.")

    def _new_words(self, sender) -> list[str]:
        setup = self.sync.account.begin_setup()
        self.new_key = (self.sync, setup.entropy)
        self.key_shown[sender] = self._which(setup.words)
        return setup.words

    def m_AcknowledgeRecoveryKey(self, sender):
        """The person has the words that this caller showed. New ones (ReplaceRecoveryKey, RemoveDevice) replace the old key
        now. Settings and Luma Connect can both have a page with words open: only the last ones count, and whoever showed
        others is told so instead of confirming words that are on nobody's paper."""
        shown_for, entropy = self.new_key or (None, None)
        waiting = shown_for is self.sync
        if self.key_shown.get(sender) != self._which(crypto.recovery_words(entropy) if waiting else self.sync.account.recovery_words()):
            raise self._shown_again()
        if waiting:
            with self.sync.exclusive():
                self.sync.account.replace_recovery(entropy)
            self.wake.set()
        self.new_key = None
        self.sync.key_is_kept()
        return None

    # Joining (this device)
    def _join_json(self, view) -> GLib.Variant:
        value = {"state": view.state, "code": view.code, "join": view.join, "approvers": view.approvers, "approved": view.approved}
        GLib.idle_add(self._signal, "JoinChanged", (json.dumps(value),))
        return self._json(value)

    def m_RequestJoin(self, _sender):
        with self.sync.exclusive():
            return self._join_json(self.sync.account.request_join())

    def m_GetJoin(self, _sender):
        with self.sync.exclusive():
            return self._join_json(self.sync.account.join_view())

    def m_ConfirmJoin(self, _sender, matched):
        with self.sync.exclusive():
            view = self.sync.account.confirm_join(bool(matched))
            if matched:
                self.sync.take_account_settings()
        self.wake.set()
        self.poll_wake.set()                # in the account now: other devices' offers are heard as they move
        return self._join_json(view)

    def m_CancelJoin(self, _sender):
        self.sync.account.cancel_join()
        return None

    def m_JoinWithRecoveryKey(self, _sender, words):
        with self.sync.exclusive():
            self.sync.account.join_with_recovery(crypto.normalise_words(words))
            self.sync.take_account_settings()
        self.wake.set()
        self.poll_wake.set()
        return None

    # Approving (other devices)
    # Settings from other devices: the one question at join, and undo
    def m_SetJoinChoice(self, _sender, choice):
        self.sync.set_join_choice(choice)
        self.wake.set()
        return None

    def m_ClaimDeviceData(self, sender, kind):
        self._require(sender, MANAGE_ACTION)
        done = self.sync.claim_device_data(kind)
        self.wake.set()
        return self._json(done)

    def m_AnswerDeviceData(self, sender, answer, kinds, device):
        self._require(sender, MANAGE_ACTION)
        done = self.sync.answer_device_data(answer, kinds, device)
        self.wake.set()
        return self._json(done)

    def m_UndoSettings(self, _sender, pass_id, keep_here):
        return GLib.Variant("(u)", (self.sync.undo_settings(pass_id, keep_here=keep_here),))

    def m_ListDeviceOnlySettings(self, _sender):
        return self._json(self.sync.device_only_settings())

    def m_SetSettingDeviceOnly(self, _sender, name, on):
        self.sync.set_setting_device_only(name, on)
        self.wake.set()
        return None

    def m_ListJoinRequests(self, _sender):
        return self._json(self.sync.account.join_requests())

    def m_ApproveJoin(self, sender, join_id, code):
        self._require(sender, MANAGE_ACTION)
        self.sync.account.approve(join_id, code)
        self.sync.emit("JoinCleared", join_id, "approved")
        return None

    def m_DenyJoin(self, _sender, join_id):
        self.sync.account.deny(join_id)
        self.sync.emit("JoinCleared", join_id, "denied")
        return None

    # App data
    def m_ListApps(self, _sender):
        return self._json(self.sync.app_list())

    def m_SetAppEnabled(self, _sender, app, on):
        self.sync.appdata.set_info(app, enabled=bool(on))
        self.sync.emit("AppsChanged")
        self.wake.set()
        return None

    def m_DeleteAppData(self, sender, app):
        self._require(sender, MANAGE_ACTION)

        target = appdata.targets(self.sync.hub.device).get(app)
        if target is None:
            raise SyncStateError("unknown_app", "That app isn't on this device.")
        with self.sync.exclusive():
            self.sync.appdata.delete_synced(target)
        self.sync.emit("AppsChanged")
        return None

    def m_ApplyPending(self, _sender, app):
        """Called by a launcher before it starts an app: bring the newest state in now if there is one."""
        if self.sync.watcher.is_running(app):
            return GLib.Variant("(b)", (False,))
        self.sync.watcher.requested.add(app)
        try:
            self.sync.cycle(only_app=app)
        finally:
            self.sync.watcher.requested.discard(app)
        return GLib.Variant("(b)", (self.sync.appdata.info(app).get("state") == "synced",))

    def m_Quiesce(self, _sender, app):
        """An app that never exits asks for a snapshot now, while it is idle (ADR-054 §4.3)."""
        self.sync.watcher.requested.add(app)
        self.wake.set()
        return None

    # Devices
    def m_ListDevices(self, _sender):
        return self._json(self.sync.devices())

    def m_RemoveDevice(self, sender, device, lost):
        """Remove a device. Returns the words of a new recovery key when the device knew the one there is; as with
        ReplaceRecoveryKey they count from AcknowledgeRecoveryKey on. ``lost``: lost or stolen; the old words end now
        and the new ones, returned, already count."""
        self._require(sender, MANAGE_ACTION)
        if lost:
            self.new_key = None
            with self.sync.exclusive():
                words = self.sync.account.lost(device)
            self.key_shown[sender] = self._which(words)         # shown there and nowhere else: its Done counts
            self.wake.set()
            self.sync.emit("StateChanged")
            return GLib.Variant("(as)", (words,))
        with self.sync.exclusive():
            self.sync.account.revoke(device)
        due = self.sync.account.recovery_due()
        self.sync.emit("StateChanged")
        return GLib.Variant("(as)", (self._new_words(sender) if due and due["why"] == "removed" else [],))

    def m_DeleteAllSyncedData(self, sender, words):
        """Everything synced for the account, from the Hub. The Hub asks for the recovery key (review C2.4)."""
        self._require(sender, MANAGE_ACTION)
        with self.sync.exclusive():
            self.sync.account.delete_everything(crypto.normalise_words(words))
        self.sync.emit("StateChanged")
        return None

    # Restore
    def m_GetRestore(self, _sender):
        return self._json(self.sync.restore())

    # Apps follow you
    def m_GetOffers(self, _sender):
        return self._json(self.sync.offers())

    def m_InstallOffer(self, _sender, app):
        result = self.sync.take_offer(app)
        self.wake.set()
        return self._json(result)

    def m_SetAppsFollow(self, _sender, mode):
        self.sync.set_setting(apps_follow=mode)
        self.wake.set()
        return None

    def m_GetAppTargets(self, _sender, app, arches):
        return self._json(self.sync.app_targets(app, list(arches)))

    def m_SetAppTargets(self, _sender, app, choices):
        try:
            value = json.loads(choices)
        except ValueError:
            value = None
        if not isinstance(value, dict):
            raise SyncStateError("bad_choices", "Choices are {device: true|false}.")
        self.sync.set_app_targets(app, {str(device): bool(on) for device, on in value.items()})
        self.wake.set()
        return None

    def m_GetAppState(self, _sender, app):
        row = next((r for r in self.sync.restore() if r["app"] == app), None)
        info = self.sync.appdata.info(app)
        return self._json(row or {"app": app, "state": "ready" if info.get("state") == "synced" else info.get("state", "none"),
                                  "progress": info.get("progress")})

    # Continue (ADR-055 §5)
    def m_GetContinueOffer(self, _sender):
        """The newest unexpired session of another device shared with this one: {id, device, name, taken, expires, windows, apps}, or null.

        Asked as the device wakes or unlocks, often before the network is back:
        it waits for the network a few seconds, then answers from the records it holds."""
        started = time.monotonic()
        source = "hub"
        try:
            offer = self._offer_now()
        except Offline:
            source = "held"
            offer = self.sync.sessions.offer(fetch=False)
        finally:
            held = source == "held"
            self.handoff.offer_answered(held=held)
            GLib.idle_add(self._arm_gate if held else self._gate_passed)
        log.info("continue: offer asked: %s (%s, %d ms)", offer["id"] if offer else "none", source,
                 (time.monotonic() - started) * 1000)
        return self._json(offer)

    def _offer_now(self) -> dict | None:
        deadline = time.monotonic() + handoff.OFFER_NETWORK_WAIT
        while True:
            try:
                return self.sync.sessions.offer()
            except Offline:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise
                # Just woken: wait for the network to come back, then a moment for it to carry.
                if not self.network.wait(left):
                    raise
                self.stop.wait(min(1.0, max(0.0, deadline - time.monotonic())))

    def m_TakeContinue(self, _sender, offer_id):
        """The offer's whole snapshot, after one sync cycle so closed-app data is current."""
        self.sync.cycle()
        return self._json(self.sync.sessions.take(offer_id))

    def m_DeclineContinue(self, _sender, offer_id):
        self.sync.sessions.decline(offer_id)
        return None

    def m_PublishContinue(self, _sender):
        return self._json({"result": self.sync.sessions.publish()})

    def m_ClearContinue(self, _sender):
        self.sync.sessions.clear()
        return None

    # Universal Clipboard (clipboard.py)
    def m_PublishClipboard(self, _sender, items, mimetypes, app, copied):
        return self._json({"result": self.sync.clipboard.publish({m: bytes(d) for m, d in items.items()}, mimetypes, app, copied)})

    def m_CopiedHere(self, _sender, copied):
        self.sync.clipboard.copied_here(copied)

    def m_GetClipboard(self, _sender):
        return self._json(self.sync.clipboard.offer())

    def m_TakeClipboard(self, _sender, offer_id):
        try:
            content = self.sync.clipboard.take(offer_id)
        except KeyError:
            raise SyncStateError("expired", "That copy is no longer available.") from None
        items = content.pop("items")
        return GLib.Variant("(a{say}s)", ({m: bytes(d) for m, d in items.items()}, json.dumps(content)))

    def m_ListConflicts(self, _sender):
        """{recent: conflicts merged on this device, versions: {app: [labelled siblings kept in the app's zone]}}"""
        versions = {}
        for app, target in appdata.targets(self.sync.hub.device).items():
            kept = self.sync.appdata.siblings(target)
            if kept:
                versions[app] = [{k: v for k, v in entry.items() if k != "file"} for entry in kept]
        kept = {app: rows for app in appdata.targets(self.sync.hub.device) if (rows := self.sync.appdata.kept_versions(app))}
        return self._json({"recent": self.sync.recent_conflicts(), "versions": versions, "kept": kept})

    def m_UseVersion(self, _sender, app, label):
        """Settings' Use this one…: a copy kept after a conflict goes back in the app's folder while the app is closed."""
        target = appdata.targets(self.sync.hub.device).get(app)
        if target is None:
            raise SyncStateError("unknown_app", "That app isn't on this device.")
        if self.sync.watcher.is_running(app):
            raise SyncStateError("app_running", f"Close {target.name or app} first.")
        with self.sync.exclusive():
            try:
                self.sync.appdata.use_version(target, label)
            except appdata.SnapshotAborted as error:
                raise SyncStateError("no_version", str(error)) from None
        self.sync.emit("AppsChanged")
        self.wake.set()
        return None

    # Sync for apps (ADR-057 §4, §9): what Settings shows and changes
    def _apps_ready(self):
        api, cycle = self.apps
        if api is None or cycle is None:
            raise SyncStateError("apps_unavailable", "Sync for apps isn't available on this device.")
        return api, cycle

    def m_ListSyncApps(self, _sender):
        api, _cycle = self._apps_ready()
        snapshot = api.registry.snapshot
        rows = []
        local = {(o, a) for o, a in api.known_stores()}
        for (owner, app), record in sorted(api.directory.cache.items()):
            entry = snapshot.entry(owner, app) if snapshot else None
            usage = api.store(owner, app).usage() if (owner, app) in local else None
            rows.append({"owner": owner, "app": app, "name": record.get("name", {}).get("v", app),
                         "luma_state": entry["state"] if entry else "not-approved", "off": bool(record.get("off", {}).get("v")),
                         "here": (owner, app) in local, "usage": usage,
                         "on_devices": sorted(d for d, e in record.get("devices", {}).items() if e.get("on")),
                         "purged": int(record.get("purged", {}).get("v", 0)),
                         "bin": [{"label": label, "epoch": int(epoch), "at": int(item.get("at", 0))}
                                 for label, zones in record.get("zones", {}).items()
                                 for epoch, item in (zones.get("bin") or {}).items() if item.get("state") == "bin"]})
        for owner, app in sorted(local - set(api.directory.cache)):
            rows.append({"owner": owner, "app": app, "name": app, "luma_state": "not-approved" if owner.startswith("key:") else
                         ((snapshot.entry(owner, app) or {}).get("state", "not-approved") if snapshot else "not-approved"),
                         "off": api.answer(app) == "off", "here": True, "usage": api.store(owner, app).usage(),
                         "on_devices": [], "purged": 0, "bin": []})
        return self._json(rows)

    def m_SetSyncAppEnabled(self, _sender, owner, app, on):
        _api, cycle = self._apps_ready()
        with self.sync.exclusive():
            cycle.set_enabled(owner, app, bool(on))
        self._apps_status_changed()
        self.wake.set()
        return None

    def m_DeleteSyncAppData(self, sender, owner, app):
        self._require(sender, MANAGE_ACTION)
        _api, cycle = self._apps_ready()
        with self.sync.exclusive():
            cycle.delete_synced(owner, app)
        self.wake.set()
        return None

    def m_RestoreSyncAppZone(self, sender, owner, app, label, epoch):
        self._require(sender, MANAGE_ACTION)
        _api, cycle = self._apps_ready()
        with self.sync.exclusive():
            cycle.restore_zone(owner, app, label, int(epoch))
        self.wake.set()
        return None

    # Glide (glide.py, ADR-063): luma-glide offers itself and reads which devices it may reach. Not TRUSTED_ONLY:
    # sandboxed apps are refused like everywhere; an unsandboxed program of the person's could read the keystore anyway.
    def m_PublishGlideOffer(self, _sender, port, key):
        return GLib.Variant("(s)", (self.sync.glide.publish(int(port), bytes(key)),))

    def m_WithdrawGlideOffer(self, _sender):
        self.sync.glide.withdraw()
        return None

    def m_GlidePeers(self, _sender):
        return self._json(self._peers(self.sync.glide))

    # Hop (hop.py): luma-hop offers its transport key while it serves and reads which devices may connect.
    def m_PublishHopOffer(self, _sender, port, key):
        return GLib.Variant("(s)", (self.sync.hop.publish(int(port), bytes(key)),))

    def m_WithdrawHopOffer(self, _sender):
        self.sync.hop.withdraw()
        return None

    def m_HopPeers(self, _sender):
        return self._json(self._peers(self.sync.hop))

    # Nearby (nearby.py, ADR-059/060): luma-nearbyd offers its transport and token keys and reads which devices are
    # "mine". Same gate as Glide.
    def m_PublishNearbyOffer(self, _sender, port, key, token):
        return GLib.Variant("(s)", (self.sync.nearby.publish(int(port), bytes(key), token=bytes(token)),))

    def m_WithdrawNearbyOffer(self, _sender):
        self.sync.nearby.withdraw()
        return None

    def m_NearbyPeers(self, _sender):
        return self._json(self._peers(self.sync.nearby))

    @staticmethod
    def _peers(offers) -> list[dict]:
        """The offers as last read when the Hub can't answer now (offline, paused): Hop, Glide and Nearby keep the
        devices they know instead of losing them for the pause."""
        try:
            return offers.peers()
        except (Offline, HubError) as error:
            if error.status == 401:
                raise
            return offers.peers(fetch=False)

    # Continuity Camera (camera.py)
    def _cameras_changed(self) -> None:
        GLib.idle_add(self._signal, "CamerasChanged", ())

    def m_ListCameras(self, _sender):
        self.sync.cameras.on_change = self._cameras_changed
        return self._json(self.sync.cameras.list())

    def m_UseCamera(self, _sender, device, camera):
        self.sync.cameras.on_change = self._cameras_changed
        try:
            started = self.sync.cameras.use(device, camera or None)
        except KeyError:
            raise SyncStateError("no_camera", "That device doesn't offer this camera now.") from None
        except camera_media.Unavailable as error:
            raise SyncStateError("camera_unavailable", error.code) from None
        self._cameras_changed()
        return self._json(started)

    def m_StopCamera(self, _sender, device):
        self.sync.cameras.stop(device or None)
        self._cameras_changed()
        return None

    def m_SetCameraOffer(self, _sender, on):
        self.sync.cameras.set_offering(on)
        self.wake.set()
        return None

    def sign_in_watcher(self) -> None:
        while not self.stop.is_set():
            self.registration_moved.wait()
            self.registration_moved.clear()
            try:
                self._try_sign_in()
            except Exception:  # noqa: BLE001 - logged; the next call or cycle looks again
                log.exception("Following the sign-in failed")

    def _try_sign_in(self) -> bool:
        """Follow the Connect registration: the Sync of the account signed in now, none when signed out. True when
        signed in. Asked before every D-Bus call and cycle and when the file changes; cheap while nothing did: one stat.

        Whatever this answers, a request never goes out for a sign-in that has ended: the old Sync's Hub asks the same
        file before each one (Hub.signed_in). Work under way keeps the Sync it began with and ends at its next request.
        Raises when it can't tell who is signed in, or can't take the apps' data away from the one who was: then no call
        is answered, rather than with another person's data."""
        if self.sign_in is None or self._follows(self.sign_in.look()):
            return self._sync is not None
        with self._sign_in_lock:
            old, now = self._sync, self.sign_in.look()
            if self._follows(now):
                return old is not None
            if old is not None:
                old.hub.retire()
            api, device, moved = self.apps[0], now.device if now is not None else "", False
            if api is not None and api.binding.device != device:
                api.detach(device)          # before anything can fail: from here on apps have this sign-in's own data
                moved = True
            sync = None
            if now is not None:
                try:
                    sync = Sync(apps=self.apps, service=True)
                except SyncStateError as error:
                    if error.code != "signed_out":
                        log.warning("Sync can't start yet: %s", error)
                except Exception:  # noqa: BLE001 - logged; signed out until it can start
                    log.exception("Sync can't start for this sign-in")
            if sync is None and old is None and not moved:
                return False
            if sync is not None:
                self._equip(sync, old)
            elif api is not None and api.binding.engine is not None:
                api.detach(device)          # Sync got as far as the apps before it failed
            self._sync = sync               # published last: other threads only see a ready Sync
        log.info("Signed in to Luma Connect: Sync is ready" if sync is not None else "Signed out of Luma Connect: Sync waits")
        self._signed_in(old)
        return sync is not None

    def _follows(self, registration) -> bool:
        """Sync and the apps' data are those of this registration."""
        api, device = self.apps[0], registration.device if registration is not None else ""
        return self._is_for(self._sync, registration) and (api is None or api.binding.device == device)

    @staticmethod
    def _is_for(sync: Sync | None, registration) -> bool:
        if sync is None or registration is None:
            return sync is None and registration is None
        mine = sync.registration
        return (mine.device, mine.token, mine.hub) == (registration.device, registration.token, registration.hub)

    def _equip(self, sync: Sync, old: Sync | None = None) -> None:
        sync.watcher = self.watcher
        sync.sessions.may_withdraw = self.handoff.may_withdraw
        if self.sign_in is not None:
            sync.hub.signed_in = lambda: self.sign_in.holds(sync.registration)
        if old is not None:
            sync.previous = old
            for name in ("glide", "hop", "nearby"):     # what those services listen on is offered to this account's devices next
                getattr(sync, name)._asked = getattr(old, name)._asked

    def _signed_in(self, old: Sync | None) -> None:
        """Another sign-in, or none, is the device's now: whoever shows or uses the account's things looks again."""
        self.setup, self.new_key, self.key_shown, self.settings_toasts, self._rate_at = None, None, {}, {}, 0.0
        if old is not None:
            try:
                old.cameras.shutdown()
            except Exception:  # noqa: BLE001 - logged; its Hub is closed to it anyway
                log.exception("Ending the account's cameras failed")
            for name in ("StateChanged", "AppsChanged", "ContinueOfferChanged", "CamerasChanged", "GlidePeersChanged",
                         "HopPeersChanged", "NearbyPeersChanged"):
                GLib.idle_add(self._signal, name, ())
        self._apps_status_changed()
        self.switched.set()
        self.poll_wake.set()
        self.wake.set()                     # the first cycle runs now

    def reporter(self) -> None:
        """Daily usage reports, each at its own random time, never alongside a sync request (§10.5)."""
        while not self.stop.is_set():
            api = self.apps[0]
            if api is None:
                return
            self.next_sign_in()
            if self.sync is None or not api.account_ready() or not self.sync.settings().get("enabled", True):
                self.stop.wait(600)         # reports only while Sync is on: no network otherwise
                continue
            for day, owner, app in api.metrics.due():
                if self.stop.is_set():
                    return
                api.metrics.send_one(day, owner, app, api.registry.current())
                self.stop.wait(30 + 600 * (os.urandom(1)[0] / 255))
            upcoming = api.metrics.next_due()
            self.stop.wait(max(60.0, min(3600.0, (upcoming or 0) - time.time())) if upcoming else 3600)

    def _offer(self, app: str, owner: str) -> None:
        """One quiet, non-blocking offer (§4.3): Allow or Not now. The name is the installation's, never the app's."""
        if self.connection is None:
            return
        from .apps_api.cycle import _app_name
        api = self.apps[0]
        name = _app_name(api.store(owner, app), app) if api else app
        try:
            reply = self.connection.call_sync(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify",
                GLib.Variant("(susssasa{sv}i)", ("Luma Connect", 0, "emblem-synchronizing-symbolic", "Sync this app's data?",
                                                 f"Let {name} sync its data with your devices?",
                                                 ["allow", "Allow", "not-now", "Not now"],
                                                 {"urgency": GLib.Variant("y", 0), "desktop-entry": GLib.Variant("s", "org.projectluma.Settings")},
                                                 -1)),
                GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
            self.offers[int(reply.unpack()[0])] = (app, api.now if api else None)
        except GLib.Error as error:
            log.info("The sync offer couldn't be shown: %s", error.message)

    def _settings_toast(self, shown: dict) -> None:
        """One quiet notification for a pass that changed something visible here: Undo or Keep on this device only.
        A newer pass replaces the last one's notification."""
        if self.connection is None:
            return
        previous = next((n for n, p in self.settings_toasts.items()), 0)
        try:
            reply = self.connection.call_sync(
                "org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications", "Notify",
                GLib.Variant("(susssasa{sv}i)", ("Luma Connect", previous, "emblem-synchronizing-symbolic", shown["headline"], "",
                                                 ["undo", "Undo", "keep-here", "Keep on this device only"],
                                                 {"urgency": GLib.Variant("y", 0), "transient": GLib.Variant("b", True),
                                                  "desktop-entry": GLib.Variant("s", "org.projectluma.Settings")}, -1)),
                GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None)
            self.settings_toasts = {int(reply.unpack()[0]): shown["id"]}
        except GLib.Error as error:
            log.info("The settings notice couldn't be shown: %s", error.message)

    def _settings_toast_answered(self, sender: str, pass_id: str, action: str) -> None:
        if action not in {"undo", "keep-here"} or self.sync is None:
            return
        try:
            owner = self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                              GLib.Variant("(s)", ("org.freedesktop.Notifications",)), GLib.VariantType("(s)"),
                                              Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        except GLib.Error:
            return
        if sender != owner:
            return                              # only the notification server answers a notice

        @for_one_sign_in
        def run(self) -> None:
            if self.sync is None:
                return
            try:
                self.sync.undo_settings(pass_id, keep_here=action == "keep-here")
            except SyncStateError:
                return
            self._flush_events()
        self.pool.submit(run, self)

    def _offer_answered(self, _conn, sender, _path, _iface, _signal, params) -> None:
        notification, action = params.unpack()
        if int(notification) in self.settings_toasts:
            self._settings_toast_answered(sender, self.settings_toasts.pop(int(notification)), action)
            return
        app, asked_for = self.offers.pop(int(notification), (None, None))
        api = self.apps[0]
        if app is None or api is None:
            return
        # Only the notification server may answer, so an app can't click Allow for itself.
        try:
            owner = self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                              GLib.Variant("(s)", ("org.freedesktop.Notifications",)), GLib.VariantType("(s)"),
                                              Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        except GLib.Error:
            return
        if sender != owner:
            return
        with api.pinned(asked_for):             # an answer counts for the account it was asked for, whoever is here now
            api.set_answer(app, "on" if action == "allow" else "off")
        self._apps_status_changed()
        self.wake.set()

    # ------------------------------------------------------------ Continue: when the session goes out
    def _watch_continue(self, connection: Gio.DBusConnection) -> None:
        """Lock, windows, the shell's snapshots, sleep and the network (handoff.py)."""
        flags = Gio.DBusSignalFlags.NONE
        connection.signal_subscribe("org.gnome.ScreenSaver", "org.gnome.ScreenSaver", "ActiveChanged", "/org/gnome/ScreenSaver",
                                    None, flags, lambda *a: self._screensaver_changed(bool(a[5].unpack()[0])))
        connection.signal_subscribe("org.gnome.Shell", "org.gnome.Shell.Introspect", None, "/org/gnome/Shell/Introspect",
                                    None, flags, self._introspect_signal)
        connection.signal_subscribe("org.projectluma.Session", "org.projectluma.Session1", "SnapshotTaken", "/org/projectluma/Session",
                                    None, flags, lambda *a: self._snapshot_taken(str(a[5].unpack()[0])))
        connection.call("org.gnome.ScreenSaver", "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", "GetActive", None,
                        GLib.VariantType("(b)"), Gio.DBusCallFlags.NO_AUTO_START, 5000, None, self._lock_state_read)
        try:
            system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            # logind's LockedHint: the lock state of every desktop's lock screen (KDE has no org.gnome.ScreenSaver).
            self._locked_hint = LockedHintWatch(self._locked_hint_changed, system)
            hint = self._locked_hint.locked()
            if hint:
                self._locked_hint_changed(True)
            system.signal_subscribe("org.freedesktop.login1", "org.freedesktop.login1.Manager", "PrepareForSleep",
                                    "/org/freedesktop/login1", None, flags, lambda *a: self._prepare_for_sleep(bool(a[5].unpack()[0])))
            self._system = system
            self._take_sleep_inhibitor()
        except GLib.Error as error:
            log.info("continue: no logind (%s); nothing goes out before sleep", error.message)
        monitor = Gio.NetworkMonitor.get_default()
        if not monitor.get_network_available():
            self.network.clear()
        monitor.connect("network-changed", self._network_changed)
        self._monitor = monitor

    def _lock_state_read(self, connection, result) -> None:
        try:
            self._screensaver_locked = bool(connection.call_finish(result).unpack()[0])
        except GLib.Error:
            return          # no screen saver yet: unlocked until it (or logind) says otherwise
        self.handoff.set_locked(self._screensaver_locked or self._logind_locked)

    # Locked while either says so: org.gnome.ScreenSaver (GNOME Shell) or logind's LockedHint (any desktop).
    _screensaver_locked = False
    _logind_locked = False

    def _screensaver_changed(self, locked: bool) -> None:
        self._screensaver_locked = locked
        self._lock_changed(locked or self._logind_locked)

    def _locked_hint_changed(self, locked: bool) -> None:
        self._logind_locked = locked
        self._lock_combined()

    def _lock_combined(self) -> None:
        locked = self._screensaver_locked or self._logind_locked
        if locked == self.handoff.locked:
            return
        self._lock_changed(locked)

    def _continue_ready(self) -> bool:
        sync = self.sync
        return sync is not None and sync.account.activated() and sync.settings().get("enabled", True)

    def _lock_changed(self, locked: bool) -> None:
        self.handoff.set_locked(locked)
        if locked:
            return          # the shell's lock snapshot follows and goes out (SnapshotTaken)
        # In use again: a fresh snapshot once the shell has asked for another device's session.
        self._fresh_wanted = True
        self._arm_gate()
        self._arm_settle()

    def _arm_gate(self) -> bool:
        if self._gate_timer:
            GLib.source_remove(self._gate_timer)
        self._gate_timer = GLib.timeout_add(int(self.handoff.gate_remaining() * 1000) + 100, self._gate_timer_fired)
        return False

    def _gate_timer_fired(self) -> bool:
        self._gate_timer = 0
        return self._gate_passed()

    def _gate_passed(self) -> bool:
        if self._gate_timer:
            GLib.source_remove(self._gate_timer)
            self._gate_timer = 0
        if self._fresh_wanted and self.handoff.may_snapshot():
            self._fresh_wanted = False
            # A moment after the offer's answer, so the shell compares it with its snapshot from before.
            GLib.timeout_add(2000, lambda: self._take_snapshot() and False)
        return False

    def _arm_settle(self) -> None:
        """At the end of the settle time, an empty desktop may end the published session."""
        if self._settle_timer:
            GLib.source_remove(self._settle_timer)
        self._settle_timer = GLib.timeout_add(int(self.handoff.settle_remaining() * 1000) + 1000, self._settled)

    def _settled(self) -> bool:
        self._settle_timer = 0
        self.pool.submit(self._publish_continue, "settled")
        return False

    def _introspect_signal(self, _conn, _sender, _path, _iface, signal, _params) -> None:
        if signal not in ("WindowsChanged", "RunningApplicationsChanged") or not self.handoff.may_snapshot():
            return
        # Gathered for a moment; a stream of changes still gets a snapshot every few seconds.
        now = time.monotonic()
        if self._change_timer:
            GLib.source_remove(self._change_timer)
        else:
            self._change_first = now
        delay = min(handoff.CHANGE_SETTLE_MS, max(0, int((self._change_first - now) * 1000) + handoff.CHANGE_MAX_MS))
        self._change_timer = GLib.timeout_add(delay, self._changes_settled)

    def _changes_settled(self) -> bool:
        self._change_timer = 0
        if self.handoff.may_snapshot():
            self._take_snapshot()
        return False

    def _take_snapshot(self) -> bool:
        """Ask the shell for a snapshot; its SnapshotTaken sends it."""
        if self.connection is None or not self._continue_ready():
            return False

        def done(connection, result) -> None:
            try:
                connection.call_finish(result)
            except GLib.Error as error:
                log.info("continue: the shell took no snapshot: %s", error.message)
        self.connection.call("org.projectluma.Session", "/org/projectluma/Session", "org.projectluma.Session1", "Snapshot",
                             GLib.Variant("(s)", ("handoff",)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NO_AUTO_START,
                             10000, None, done)
        return True

    def _snapshot_taken(self, reason: str) -> None:
        if reason == "suspend":
            self._suspend_snapshot.set()
            return          # sent by _before_sleep, under the inhibitor
        wait = self._last_publish + handoff.PUBLISH_MIN_SECONDS - time.monotonic()
        if reason in handoff.LEAVING or wait <= 0:
            self.pool.submit(self._publish_continue, reason)
        elif not self._publish_timer:
            # The newest snapshot then, once: publish reads the snapshot file when it runs.
            self._publish_timer = GLib.timeout_add(int(wait * 1000) + 1, self._publish_due, reason)

    def _publish_due(self, reason: str) -> bool:
        self._publish_timer = 0
        self.pool.submit(self._publish_continue, reason)
        return False

    @for_one_sign_in
    def _publish_continue(self, why: str) -> str:
        if not self._continue_ready():
            return "off"
        started = time.monotonic()
        try:
            result = self.sync.sessions.publish()
        except Offline:
            self.handoff.pending = True
            log.info("continue: offline after a %s snapshot; it goes out when the network is back", why)
            return "offline"
        except HubError as error:
            if error.status != 429:
                log.exception("continue: publishing after a %s snapshot failed", why)
                return "failed"
            self.handoff.pending = True
            if not self._publish_timer:
                self._publish_timer = GLib.timeout_add((error.retry_after or 60) * 1000, self._publish_due, why)
            log.info("continue: %s", error)
            return "paused"
        except Exception:  # noqa: BLE001 - logged; the next snapshot or cycle tries again
            log.exception("continue: publishing after a %s snapshot failed", why)
            return "failed"
        self.handoff.pending = False
        if result == "published":
            self._last_publish = time.monotonic()
        if result != "current":
            log.info("continue: %s after a %s snapshot (%d ms)", result, why, (time.monotonic() - started) * 1000)
        return result

    # -- sleep
    def _take_sleep_inhibitor(self) -> None:
        if self._system is None:
            return
        with self._sleep_lock:
            if self._sleep_fd is not None:
                return
        try:
            reply, fds = self._system.call_with_unix_fd_list_sync(
                "org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager", "Inhibit",
                GLib.Variant("(ssss)", ("sleep", "Luma Connect Sync", "Sending the open windows to your other devices", "delay")),
                GLib.VariantType("(h)"), Gio.DBusCallFlags.NONE, 5000, None, None)
            fd = fds.get(reply.unpack()[0])
        except GLib.Error as error:
            log.info("continue: no sleep delay lock: %s", error.message)
            return
        with self._sleep_lock:
            self._sleep_fd = fd

    def _release_sleep(self) -> bool:
        with self._sleep_lock:
            fd, self._sleep_fd = self._sleep_fd, None
        if fd is not None:
            os.close(fd)
        return False

    def _prepare_for_sleep(self, start: bool) -> None:
        if start:
            self.handoff.suspending()
            self.network.clear()
            GLib.timeout_add(int(handoff.SLEEP_BUDGET_SECONDS * 1000), self._release_sleep)
            threading.Thread(target=self._before_sleep, daemon=True, name="continue-sleep").start()
            return
        self.handoff.resumed()
        self._take_sleep_inhibitor()
        self._fresh_wanted = not self.handoff.locked
        self._arm_gate()
        self._arm_settle()
        if self._monitor is None or self._monitor.get_network_available():
            self.network.set()
        self.pool.submit(self._publish_continue, "resume")      # a session that didn't go out before sleep
        if self.network.is_set():
            self._offers_back("resume")
        self.wake.set()

    def _before_sleep(self) -> None:
        """The shell's suspend snapshot, sent while logind waits (it rarely gets out: the network goes down now too)."""
        try:
            self._suspend_snapshot.wait(1.0)
            self._suspend_snapshot.clear()
            self._publish_continue("suspend")
        finally:
            GLib.idle_add(self._release_sleep)

    def _network_changed(self, monitor, available: bool) -> None:
        if not available:
            self.network.clear()
            return
        was = self.network.is_set()
        self.network.set()
        if not was:
            self._offers_back("network")
        if self.handoff.pending:
            self.pool.submit(self._publish_continue, "network")
        if not was:
            self.wake.set()

    def _offers_back(self, why: str) -> None:
        """The network is (maybe) back: this device's offers go out again now, on their own thread, and again after
        OFFER_RETRY while the Hub can't be reached yet (Wi-Fi up a moment before DNS). A newer round replaces this one."""
        self._offers_round += 1
        self.offers_pool.submit(self._offers_try, why, self._offers_round, 0, time.monotonic())

    def _offers_try(self, why: str, round_: int, attempt: int, started: float) -> None:
        sync = self.sync                    # another account may sign in meanwhile
        if round_ != self._offers_round or sync is None or not self.network.is_set():
            return
        try:
            results = sync.refresh_offers()
        except Exception:  # noqa: BLE001 - logged; the clients' own renewals still come
            log.exception("offers: offering again after the %s failed", why)
            return
        self._flush_events()
        waiting = sorted(zone for zone, result in results.items() if result in ("offline", "paused"))
        if not waiting:
            if any(result == "published" for result in results.values()):
                log.info("offers: %s after the %s (%d ms)", ", ".join(f"{z} {r}" for z, r in sorted(results.items())),
                         why, (time.monotonic() - started) * 1000)
            return
        if attempt >= len(OFFER_RETRY):
            log.info("offers: %s still waiting for the Hub after the %s; the clients renew them", ", ".join(waiting), why)
            return

        def again() -> bool:
            self.offers_pool.submit(self._offers_try, why, round_, attempt + 1, started)
            return False
        GLib.timeout_add(int(OFFER_RETRY[attempt] * 1000), again)

    # ------------------------------------------------------------ callers and polkit
    def _pid(self, sender: str) -> int:
        try:
            return int(self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionUnixProcessID",
                                                 GLib.Variant("(s)", (sender,)), GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None).unpack()[0])
        except Exception:  # noqa: BLE001
            return 0

    def _require(self, sender: str, action: str) -> None:
        if not self._authorized(sender, action):
            raise SyncStateError("not_authorized", "Your password is needed for this.")

    def _authorized(self, sender: str, action: str) -> bool:
        try:
            pid = self._pid(sender)
            if not pid:
                return False
            start = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            subject = ("unix-process", {"pid": GLib.Variant("u", pid), "start-time": GLib.Variant("t", start), "uid": GLib.Variant("i", os.getuid())})
            result = system.call_sync("org.freedesktop.PolicyKit1", "/org/freedesktop/PolicyKit1/Authority", "org.freedesktop.PolicyKit1.Authority",
                                      "CheckAuthorization", GLib.Variant("((sa{sv})sa{ss}us)", (subject, action, {}, 1, "")),
                                      GLib.VariantType("((bba{ss}))"), Gio.DBusCallFlags.NONE, 120000, None).unpack()[0]
            return bool(result[0])
        except Exception:  # noqa: BLE001 - no polkit, no answer: refuse
            return False


def backoff(attempt: int) -> float:
    """Full-jitter exponential backoff: 1 s base, 5 minutes at most, so devices that lost the Hub together don't
    come back together."""
    return max(1.0, random.uniform(0, min(300.0, 2.0 ** min(attempt, 9))))


def _camel(code: str) -> str:
    return "".join(part.capitalize() for part in code.replace("-", "_").split("_")) or "Failed"


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        Service().run()
    except SyncStateError as error:
        log.error("%s", error)
        return 1
    return 0
