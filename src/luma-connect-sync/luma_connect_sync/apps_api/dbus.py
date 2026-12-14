# SPDX-License-Identifier: Apache-2.0
"""org.projectluma.impl.portal.Sync on the session bus (ADR-057 §3.1, §3.2).

Only the portal frontend may call it: the current owner of
org.freedesktop.portal.Desktop, running in xdg-desktop-portal.service. An
app that reaches the session bus directly can't call it with an identity of
its choosing. The frontend passes the caller (app ID, kind, pidfd, its bus
name); the service checks the process itself (identity.resolve_caller).

Each app (app ID, installation, commit) gets its own small worker pool, at
most 4 calls in flight, 600 a minute, and every call has a deadline, so a
slow or stuck call only ties up that app. Signals go to the frontend naming
the app connection they are for, and only for zones that connection
subscribed to. Subscriptions outlive a restart of the service (kept.py, AppsPortal.restore).
"""
from __future__ import annotations

import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import gi
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import directory as dirmod  # noqa: E402
from . import identity  # noqa: E402
from .kept import Kept  # noqa: E402
from .limits import (CALL_DEADLINE, COPY_DEADLINE, IN_FLIGHT, MAX_LEASE_SECONDS, ApiError, check_label,  # noqa: E402
                     check_options)

log = logging.getLogger("luma-connect-sync")
OBJECT_PATH = "/org/projectluma/ConnectSync1/Apps"
INTERFACE = "org.projectluma.impl.portal.Sync"
ERROR = "org.projectluma.portal.Sync.Error"
PORTAL_NAME = "org.freedesktop.portal.Desktop"
PORTAL_UNIT = "xdg-desktop-portal.service"
PROC = Path("/proc")
MAX_SUBSCRIBED = 64                   # zones in one call, and kept per connection
KEPT_PER_APP = 64                     # connections of one app whose subscriptions outlive a restart, the newest


def introspection() -> str:
    # Beside this code first (a source tree), then the image's (service.introspection).
    for path in (Path(__file__).resolve().parent.parent.parent / "data" / "org.projectluma.impl.portal.Sync.xml",
                 Path("/usr/share/dbus-1/interfaces/org.projectluma.impl.portal.Sync.xml")):
        if path.is_file():
            return path.read_text()
    raise FileNotFoundError("org.projectluma.impl.portal.Sync.xml")


def unit_of(pid: int, proc: Path = PROC) -> str:
    try:
        line = (proc / str(pid) / "cgroup").read_text().strip().splitlines()[-1]
    except (OSError, IndexError):
        return ""
    return line.split("::", 1)[-1].rstrip("/").rsplit("/", 1)[-1]


def pidfd_unit(pidfd: int, proc: Path = PROC) -> str:
    """The unit of the process a pidfd names: alive, with the same pid, before and after its cgroup is read."""
    pid = identity.pidfd_pid(pidfd)
    if not pid or not identity.alive(pidfd):
        return ""
    unit = unit_of(pid, proc)
    if not identity.alive(pidfd) or identity.pidfd_pid(pidfd) != pid:
        return ""
    return unit


# ---------------------------------------------------------------- marshalling

def v_device(device: dict | None) -> GLib.Variant:
    device = device or {}
    return GLib.Variant("a{sv}", {"handle": GLib.Variant("s", device.get("handle", "")), "name": GLib.Variant("s", device.get("name", "")),
                                  "class": GLib.Variant("s", device.get("class", "")), "mine": GLib.Variant("b", bool(device.get("mine")))})


def v_record(record: dict) -> dict:
    out = {"name": GLib.Variant("s", record["name"]), "version": GLib.Variant("s", record.get("version", "")),
           "value": GLib.Variant("ay", bytes(record.get("value", b""))), "time_ms": GLib.Variant("x", int(record.get("time_ms", 0))),
           "flags": GLib.Variant("u", int(record.get("flags", 0))),
           "assets": GLib.Variant("aa{sv}", [{"name": GLib.Variant("s", a["name"]), "size": GLib.Variant("t", int(a["size"])),
                                              "flags": GLib.Variant("u", int(a["flags"]))} for a in record.get("assets", [])]),
           "siblings": GLib.Variant("aa{sv}", [v_record(s) for s in record.get("siblings", [])])}
    if record.get("writer"):
        out["writer"] = v_device(record["writer"])
    if record.get("resolved_by"):
        out["resolved_by"] = v_device(record["resolved_by"])
    return out


def v_result(result: dict) -> dict:
    return {"name": GLib.Variant("s", result["name"]), "outcome": GLib.Variant("s", result["outcome"].replace("_", "-")),
            "record": GLib.Variant("a{sv}", v_record(result["record"]))}


def v_lease(lease: dict) -> dict:
    out = {"record": GLib.Variant("s", lease["record"]), "until_ms": GLib.Variant("x", int(lease["until_ms"])),
           "mine": GLib.Variant("b", bool(lease["mine"])), "active": GLib.Variant("b", bool(lease["active"]))}
    if lease.get("holder"):
        out["holder"] = v_device(lease["holder"])
    return out


def v_plain(value) -> GLib.Variant:
    if isinstance(value, bool):
        return GLib.Variant("b", value)
    if isinstance(value, int):
        return GLib.Variant("x", value)
    if isinstance(value, str):
        return GLib.Variant("s", value)
    if isinstance(value, list):
        return GLib.Variant("as", [str(v) for v in value])
    if isinstance(value, dict):
        if value and all(isinstance(v, dict) for v in value.values()) and "handle" in next(iter(value.values()), {}):
            pass
        if set(value) >= {"handle", "name", "class"}:
            return v_device(value)
        return GLib.Variant("a{sv}", {k: v_plain(v) for k, v in value.items()})
    return GLib.Variant("s", str(value))


def v_asset(info: dict) -> dict:
    """An asset's details, ``size`` and ``flags`` typed as in a record."""
    types = {"size": "t", "flags": "u"}
    return {k: GLib.Variant(types[k], int(v)) if k in types else v_plain(v) for k, v in info.items()}


def v_status(status: dict) -> dict:
    return {k: v_plain(v) for k, v in status.items()}


class AppsPortal:
    """The implementation object. ``api_provider()`` gives the current AppsApi (it changes when the person signs in)."""

    def __init__(self, api_provider, wake=None, proc: Path = PROC, trust_any_portal: bool = False, roots=None,
                 kept: Kept | None = None) -> None:
        self.api_provider = api_provider
        self.roots = roots                            # tests only: Flatpak installations to accept
        self.wake = wake or (lambda: None)
        self.follow = lambda: None                    # the service: take up a sign-in that changed, before a call is answered
        self.proc = proc
        self.trust_any_portal = trust_any_portal      # tests only: a session bus without a real portal service
        self.connection: Gio.DBusConnection | None = None
        self.lock = threading.Lock()
        self.pools: dict[tuple, ThreadPoolExecutor] = {}
        self.subs: dict[str, dict] = {}               # app connection -> {"key", "caller", "zones"}
        self.heard: dict[str, str] = {}               # app connection -> the scope of the last StatusChanged to it
        self.kept = kept if kept is not None else Kept()
        self.bus_id = ""
        self.missed = False                           # signals had no portal to go to: told when it is back
        self.portal_owner = ""
        self.verified_portal = ""

    # ------------------------------------------------------------ registration
    def register(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        self.main_context = GLib.MainContext.ref_thread_default()
        node = Gio.DBusNodeInfo.new_for_xml(introspection())
        connection.register_object(OBJECT_PATH, node.interfaces[0], self._call, None, None)
        connection.signal_subscribe("org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged", "/org/freedesktop/DBus",
                                    None, Gio.DBusSignalFlags.NONE, self._name_owner_changed)
        GLib.timeout_add_seconds(60, self._reclaim_copies)
        self._recall_told()

    def _reclaim_copies(self) -> bool:
        """Once a minute: free the asset copies apps have let go of (review N9)."""
        api = self.api_provider()
        if api is not None and api.copies.tracked():
            threading.Thread(target=api.copies.reclaim, name="luma-sync-copies", daemon=True).start()
        return True

    def _name_owner_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        name, _old, new = params.unpack()
        if name == PORTAL_NAME:
            self.portal_owner = new
            self.verified_portal = ""
            if new and self.missed:
                self.missed = False
                self._tell_missed()
                self.flush()
        elif name.startswith(":") and not new:
            with self.lock:
                self.subs.pop(name, None)
            self.heard.pop(name, None)
            api = self.api_provider()
            if api is not None:
                api.forget_connection(name)

    # ------------------------------------------------------------ subscriptions over a restart
    def _bus_id(self) -> str:
        """This message bus's own id: connection names are never given twice on one bus, but start over on another."""
        if not self.bus_id:
            self.bus_id = self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetId",
                                                    None, GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE, 2000, None).unpack()[0]
        return self.bus_id

    def _recall_told(self) -> None:
        """Before any call: which account each connection was last told about. An app that ran on while another account
        signed in must not be taken for a new one."""
        api, told = self.api_provider(), (self.kept.value or {}).get("told")
        try:
            if api is None or not isinstance(told, dict) or self.kept.value.get("bus") != self._bus_id():
                return
            here = set(self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames",
                                                 None, GLib.VariantType("(as)"), Gio.DBusCallFlags.NONE, 2000, None).unpack()[0])
        except GLib.Error:
            return
        with api.lock:
            api.told.update({str(sender): [str(value[0]), str(value[1])] for sender, value in told.items()
                             if isinstance(value, list) and len(value) == 2 and sender in here})

    def _keep(self) -> None:
        """Hand the subscriptions to the user manager for the next start (kept.py). Called with the lock held."""
        out, count = [], {}
        for sender, sub in reversed(self.subs.items()):
            caller = sub["caller"]
            count[caller.app] = count.get(caller.app, 0) + 1
            if count[caller.app] <= KEPT_PER_APP:
                out.append({"sender": sender, "app": caller.app, "kind": caller.kind, "installation": str(caller.installation),
                            "commit": caller.commit, "zones": sorted(sub["zones"])[:MAX_SUBSCRIBED]})
        api = self.api_provider()
        told = {}
        if api is not None:
            with api.lock:
                told, api.told_changed = dict(api.told), False
        try:
            self.kept.save({"bus": self._bus_id(), "subscriptions": out[::-1], "told": told})
        except GLib.Error as error:
            log.warning("Subscriptions won't outlive a restart of this service: %s", error.message)

    def restore(self) -> None:
        """After the service took its name: the subscriptions of the run before go on. The portal made them (nothing else
        may call Subscribe) and doesn't make them again, and the apps can't see that the service restarted."""
        if self.kept.value is not None:
            threading.Thread(target=self._restore, name="luma-sync-restore", daemon=True).start()

    def _restore(self) -> None:
        saved, self.kept.value = self.kept.value, None
        api = self.api_provider()
        try:
            if api is None or saved.get("bus") != self._bus_id():
                return
        except GLib.Error:
            return
        for item in saved.get("subscriptions", []):
            try:
                caller = self._subscriber(item)
                ctx = api.context(caller)
                if ctx.store is None:
                    continue
                zones = {check_label(z) for z in item["zones"]}
            except (ApiError, KeyError, TypeError, AttributeError):
                continue                # gone, or not what it was: it may subscribe again through the portal
            except Exception:  # noqa: BLE001 - one app's trouble never costs the others their signals
                log.exception("A subscription couldn't be restored")
                continue
            with self.lock:
                entry = self.subs.setdefault(caller.sender, {"key": ctx.store.key, "owner": ctx.owner, "caller": caller, "zones": set()})
                entry["zones"] |= zones
        with self.lock:
            self._keep()
        self._tell_missed()
        self.flush()

    def _subscriber(self, item: dict) -> identity.Caller:
        """The saved subscriber, checked as the portal checks a caller: the bus says which process holds the connection,
        and that process's sandbox must still name the same app, installation and commit."""
        pidfd = self.peer_handle(item["sender"])
        try:
            caller = identity.resolve_caller(item["app"], item["kind"], pidfd, item["sender"], proc=self.proc, roots=self.roots)
        finally:
            if pidfd >= 0:
                os.close(pidfd)
        if (str(caller.installation), caller.commit) != (item["installation"], item["commit"]):
            raise ApiError("refused", "Another app has this connection.")
        return caller

    def _tell_missed(self) -> None:
        """Signals may have been lost: every subscribed app fetches its zones from the start (Changed with ``reset``),
        looks again at the leases that could have changed, and gets its status."""
        api = self.api_provider()
        if api is None:
            return
        with self.lock:
            subs = list(self.subs.values())
        events = []
        for key, zone in sorted({(sub["key"], zone) for sub in subs for zone in sub["zones"]}):
            store = api.stores.get(key)
            leases = store.leases_since(zone, api.wall() - MAX_LEASE_SECONDS * 1000) if store is not None else []
            events.append((key, "Changed", zone, {"reset": True, **({"leases": leases} if leases else {})}))
        events.extend((key, "StatusChanged", "", {}) for key in sorted({sub["key"] for sub in subs}))
        with api.lock:
            api.events.extend(events)

    def _current_portal(self) -> str:
        try:
            return self.connection.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetNameOwner",
                                             GLib.Variant("(s)", (PORTAL_NAME,)), GLib.VariantType("(s)"), Gio.DBusCallFlags.NONE,
                                             2000, None).unpack()[0]
        except GLib.Error:
            return ""

    def peer_handle(self, sender: str) -> int:
        """A pidfd of the process that holds a bus connection (GetConnectionCredentials' ProcessFD), or -1; the caller
        closes it."""
        try:
            result, fds = self.connection.call_with_unix_fd_list_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "GetConnectionCredentials",
                GLib.Variant("(s)", (sender,)), GLib.VariantType("(a{sv})"), Gio.DBusCallFlags.NONE, 2000, None, None)
        except GLib.Error:
            return -1
        credentials = result.unpack()[0]
        if "ProcessFD" not in credentials or fds is None:
            log.error("The bus gives no ProcessFD for %s; the caller can't be checked safely", sender)
            return -1
        try:
            return fds.get(credentials["ProcessFD"])
        except GLib.Error:
            return -1

    def peer_unit(self, sender: str) -> str:
        """The systemd unit a bus peer runs in, read through its pidfd and checked to be the same live process before and
        after the read, so a recycled PID can't pass (review follow-up)."""
        pidfd = self.peer_handle(sender)
        if pidfd < 0:
            return ""
        try:
            return pidfd_unit(pidfd, self.proc)
        finally:
            os.close(pidfd)

    def portal_peer(self, sender: str) -> bool:
        """The sender is org.freedesktop.portal.Desktop's owner and runs in xdg-desktop-portal.service.

        Checked once per portal connection and remembered until the name changes hands, so a call costs no bus
        round trips on the main loop (review M7).
        """
        if sender and sender == self.verified_portal:
            return True
        if self._current_portal() != sender:
            return False
        if not self.trust_any_portal and self.peer_unit(sender) != PORTAL_UNIT:
            return False
        self.verified_portal = sender
        return True

    # ------------------------------------------------------------ calls
    def _call(self, connection, sender, path, interface, method, parameters, invocation) -> None:
        try:
            self._dispatch_call(sender, method, parameters, invocation)
        except Exception:  # noqa: BLE001 - every call gets an answer, whatever went wrong before its worker started
            log.exception("%s failed before it ran", method)
            invocation.return_dbus_error(f"{ERROR}.Failed", "The call couldn't be handled.")

    def _dispatch_call(self, sender, method, parameters, invocation) -> None:
        if not self.portal_peer(sender):
            invocation.return_dbus_error(f"{ERROR}.Refused", "Only the Sync portal may call this.")
            return
        fds = invocation.get_message().get_unix_fd_list()
        args = list(parameters.unpack())
        caller_info = args.pop(0)
        try:
            pidfd = fds.get(caller_info["pidfd"]) if fds is not None and "pidfd" in caller_info else -1
        except (GLib.Error, KeyError, TypeError):
            pidfd = -1
        extra_fd = -1
        if method == "PutAsset":
            try:
                extra_fd = fds.get(int(args[3])) if fds is not None else -1     # (zone, record, name, fd, base, options)
            except (GLib.Error, TypeError, ValueError, IndexError):
                extra_fd = -1
        try:
            caller = identity.resolve_caller(str(caller_info.get("app_id", "")), str(caller_info.get("kind", "")), pidfd,
                                             str(caller_info.get("sender", "")), proc=self.proc, roots=self.roots)
        except ApiError as error:
            if extra_fd >= 0:
                os.close(extra_fd)
            invocation.return_dbus_error(f"{ERROR}.{ApiError.KINDS[error.kind]}", str(error))
            return
        finally:
            # The handle is needed only for the check above; each descriptor is closed exactly once.
            if pidfd >= 0:
                os.close(pidfd)
        pool_key = (caller.app, str(caller.installation), caller.commit)
        with self.lock:
            pool = self.pools.get(pool_key)
            if pool is None:
                if len(self.pools) > 64:
                    for old in list(self.pools.values())[:16]:
                        old.shutdown(wait=False)
                    self.pools = dict(list(self.pools.items())[16:])
                pool = self.pools[pool_key] = ThreadPoolExecutor(max_workers=IN_FLIGHT, thread_name_prefix="app")
        answered = threading.Lock()
        done = [False]

        def reply(fn, *a, ctx=None) -> bool:
            # GDBus invocations may be answered from any thread; exactly one answer goes out.
            with answered:
                if done[0]:
                    return False
                done[0] = True
            for gives in (ctx.answer or ()) if ctx is not None else ():
                ctx.store.given.record(caller.sender, *gives)      # before the app can act on it; never for a late answer
            fn(*a)
            return True

        def timeout() -> bool:
            reply(invocation.return_dbus_error, f"{ERROR}.TimedOut", "The call ran past its deadline.")
            return False

        api_now = self.api_provider()
        gate_key = "\n".join(map(str, pool_key))
        if api_now is not None:
            try:
                api_now.gate.enter(gate_key)       # before any work on the call, identity included (review M7)
            except ApiError as error:
                if extra_fd >= 0:
                    os.close(extra_fd)
                invocation.return_dbus_error(f"{ERROR}.RateLimited", f"{error.limit}: {error}")
                return
        deadline = COPY_DEADLINE + CALL_DEADLINE if method in ("PutAsset", "OtherState") else CALL_DEADLINE
        source = GLib.timeout_source_new(int(deadline * 1000))
        source.set_callback(lambda *_: timeout())
        source.attach(self.main_context)

        def run() -> None:
            api = ctx = None
            try:
                self.follow()
                api = self.api_provider()
                if api is None:
                    raise ApiError("failed", "Sync for apps isn't ready on this device.")
                ctx = api.context(caller)
                ctx.answer = []
                if method == "GetStatus":
                    if ctx.store is not None:
                        api.metrics.call(ctx.owner, ctx.app, method)
                    self._answer_status(api, caller, ctx, lambda variant: reply(invocation.return_value, variant))
                    return
                with api.pinned(ctx.binding):
                    variant, out_fds = self._dispatch(api, ctx, method, args, extra_fd, sender)
                self._keep_told(api)
                if ctx.store is not None:
                    api.metrics.call(ctx.owner, ctx.app, method)
                self._flush(api)
                if out_fds:
                    fd_list = Gio.UnixFDList.new()
                    for fd in out_fds:
                        fd_list.append(fd)
                        os.close(fd)
                    reply(invocation.return_value_with_unix_fd_list, variant, fd_list)
                else:
                    reply(invocation.return_value, variant, ctx=ctx)
            except ApiError as error:
                if api is not None and ctx is not None and ctx.store is not None:
                    api.metrics.error(ctx.owner, ctx.app, error.kind)
                    if error.limit:
                        api.metrics.refusal(ctx.owner, ctx.app, error.limit)
                message = f"{error.limit}: {error}" if error.limit else str(error)
                reply(invocation.return_dbus_error, f"{ERROR}.{ApiError.KINDS[error.kind]}", message)
            except Exception as error:  # noqa: BLE001
                log.exception("%s failed", method)
                if api is not None and ctx is not None and ctx.store is not None:
                    api.metrics.error(ctx.owner, ctx.app, "failed")
                reply(invocation.return_dbus_error, f"{ERROR}.Failed", type(error).__name__)
            finally:
                if extra_fd >= 0:
                    try:
                        os.close(extra_fd)
                    except OSError:
                        pass
                if api_now is not None:
                    api_now.gate.leave(gate_key)
        try:
            pool.submit(run)
        except RuntimeError:
            if api_now is not None:
                api_now.gate.leave(gate_key)
            reply(invocation.return_dbus_error, f"{ERROR}.Failed", "The service is stopping.")

    def _dispatch(self, api, ctx, method: str, args: list, fd: int, portal_sender: str) -> tuple[GLib.Variant | None, list[int]]:
        if ctx.store is None:
            raise ApiError("refused", "This app's publisher can't be verified, so Sync keeps nothing for it.")
        if method == "Subscribe":
            zones = [str(z) for z in args[0]][:MAX_SUBSCRIBED]
            limit = api._limits(ctx)["zones"]
            for label in zones:
                api.zone_status(ctx, check_label(label))      # a bad label is refused before it is remembered
                # Only labels Luma approved, and only within the zone limit, become zones here (review L1).
                approved = ctx.entry is not None and label in ctx.entry["labels"]
                if approved and ctx.store.zone(label, create=False) is None and len(ctx.store.labels()) < limit:
                    ctx.store.zone(label, epoch=dirmod.Directory.epoch(api.directory.get(ctx.owner, ctx.app), label))
            with self.lock:
                known = self.subs.get(ctx.caller.sender)
                entry = self.subs.setdefault(ctx.caller.sender, {"key": ctx.store.key, "owner": ctx.owner, "caller": ctx.caller, "zones": set()})
                if known is None or not entry["zones"].issuperset(zones):
                    entry["zones"] |= set(zones)
                    self._keep()
            self.wake()
            return None, []
        if method == "Save":
            zone, records, options = args
            records = [[name, bytes(value), base] for name, value, base in records]
            return GLib.Variant("(aa{sv})", ([v_result(r) for r in api.save(ctx, zone, records, dict(options))],)), []
        if method == "Delete":
            zone, items, options = args
            check_options(dict(options))
            return GLib.Variant("(aa{sv})", ([v_result(r) for r in api.delete(ctx, zone, [list(i) for i in items])],)), []
        if method == "FetchChanges":
            zone, token, options = args
            check_options(dict(options))
            out = api.fetch_changes(ctx, zone, token, int(dict(options).get("limit", 200)))
            return GLib.Variant("(aa{sv}sb)", ([v_record(r) for r in out["records"]], out["token"], out["more"])), []
        if method == "Get":
            zone, name = args
            record = api.get(ctx, zone, name)
            return GLib.Variant("(ba{sv})", (record is not None, v_record(record) if record else {})), []
        if method == "List":
            zone, after, limit = args
            out = api.list(ctx, zone, after, int(limit))
            return GLib.Variant("(aa{sv}s)", ([v_record(r) for r in out["records"]], out["next"])), []
        if method == "PutAsset":
            zone, record, name, _fd_index, base, options = args
            return GLib.Variant("(a{sv})", (v_result(api.put_asset(ctx, zone, record, name, fd, base, dict(options))),)), []
        if method == "RemoveAsset":
            zone, record, name, base = args
            return GLib.Variant("(a{sv})", (v_result(api.remove_asset(ctx, zone, record, name, base)),)), []
        if method == "OpenAsset":
            zone, record, name, version = args
            state, info, out_fd = api.open_asset(ctx, zone, record, name, version)
            payload = v_asset(info)
            if out_fd is not None:
                payload["fd"] = GLib.Variant("h", 0)
                return GLib.Variant("(sa{sv})", (state, payload)), [out_fd]
            return GLib.Variant("(sa{sv})", (state, payload)), []
        if method in ("RequestAsset", "PinAsset", "EvictAsset"):
            zone, record, name = args[:3]
            fn = {"RequestAsset": lambda: api.request_asset(ctx, zone, record, name),
                  "PinAsset": lambda: api.pin_asset(ctx, zone, record, name, bool(args[3])),
                  "EvictAsset": lambda: api.evict_asset(ctx, zone, record, name)}[method]
            state, info = fn()
            return GLib.Variant("(sa{sv})", (state, v_asset(info))), []
        if method == "Lease":
            zone, record, seconds, take_over = args
            return GLib.Variant("(a{sv})", (v_lease(api.lease(ctx, zone, record, int(seconds), bool(take_over))),)), []
        if method == "Release":
            zone, record = args
            return GLib.Variant("(a{sv})", (v_lease(api.release(ctx, zone, record)),)), []
        if method == "GetLease":
            zone, record = args
            return GLib.Variant("(a{sv})", (v_lease(api.get_lease(ctx, zone, record)),)), []
        if method == "ResolveSiblings":
            zone, record, keep = args
            return GLib.Variant("(a{sv})", (v_result(api.resolve_siblings(ctx, zone, record, keep)),)), []
        if method == "OtherState":
            return GLib.Variant("(sssx)", api.one_state.other_state(ctx)), []
        if method == "Merged":
            api.one_state.merged(ctx, str(args[0]))
            return None, []
        if method == "LeftOut":
            return GLib.Variant("(a(ss))", (api.one_state.left_out(ctx),)), []
        if method == "SetDeviceFiles":
            api.one_state.set_device_files(ctx, args[0])
            return None, []
        if method == "DeleteZone":
            api.delete_zone(ctx, args[0])
            return None, []
        raise ApiError("not_supported", method)

    # ------------------------------------------------------------ whose data a connection was told it works with
    def _keep_told(self, api) -> None:
        """What was told is in the user manager's hands when this returns, also when another thread hands it over."""
        if self.kept.notify:
            with self.lock:
                if api.told_changed:
                    self._keep()

    def _answer_status(self, api, caller, ctx, send) -> None:
        """GetStatus. The answer goes out only while it is about the sign-in of that moment: one that a switch overtook
        would reach the app after the signal about the next one. An app that goes by the signals has the one about this
        sign-in first. The connection knows once the answer has left."""
        signalled = api.told.get(caller.sender, ["", ""])[1] == "" or caller.sender in self.subs
        while True:
            scope = ctx.binding.scope
            variant = GLib.Variant("(a{sv})", (v_status(api.status_out(ctx)),))
            if ctx.store is None:
                self._flush(api)
                send(variant)
                return
            api.unsettle(caller.sender, caller.app, scope)
            self._keep_told(api)
            self._flush(api)
            with api.lock:
                now = scope == api.binding.scope
                owed = signalled and api.told.get(caller.sender, ["", ""])[1] == "" and self.heard.get(caller.sender) != scope
                if now and not owed:
                    if send(variant):
                        api.tell(ctx)
                    break
            if now:
                self._signal_status(api, self._current_portal(), caller)
            ctx = api.context(caller)
        self._keep_told(api)

    def _signal_status(self, api, portal: str, caller: identity.Caller) -> None:
        """StatusChanged to one connection, about the sign-in of the moment it goes out. If that is another one than the
        connection asked about, it knows nothing from here on, and that is kept before it can hear."""
        while True:
            api.unsettle(caller.sender, caller.app, api.told.get(caller.sender, ["", ""])[1])      # forgotten: it must ask
            try:
                ctx = api.context(caller)
                scope = ctx.binding.scope
                args = GLib.Variant("(sa{sv})", (caller.sender, v_status(api.status_out(ctx))))
            except ApiError:
                return
            if ctx.store is not None:
                api.unsettle(caller.sender, caller.app, scope)
                self._keep_told(api)
            with api.lock:
                if ctx.store is None or (scope == api.binding.scope and api.told.get(caller.sender, ["", ""])[1] in ("", scope)):
                    self._emit(portal, "StatusChanged", args)
                    self.heard[caller.sender] = scope
                    return

    # ------------------------------------------------------------ signals
    def _emit(self, portal: str, signal: str, args: GLib.Variant) -> None:
        try:
            self.connection.emit_signal(portal, OBJECT_PATH, INTERFACE, signal, args)
        except GLib.Error:
            pass

    def _follow_account(self, api) -> None:
        """Subscriptions go on with the store of the account signed in now. Every change is signalled with StatusChanged,
        and to an app that hasn't asked since also with Changed and ``reset`` for its zones; nothing of the other
        account's is signalled to it."""
        api.settle_account()                # it may have joined Sync: the stores move before the signals go out
        with self.lock, api.lock:
            moved = []
            for sender, sub in self.subs.items():
                key = api.store(sub["owner"], sub["caller"].app).key
                if key != sub["key"]:
                    sub["key"] = key
                    moved.append((key, () if api.knows(sender) else sorted(sub["zones"])))
            for key, zones in moved:
                if (key, "StatusChanged", "", {}) not in api.events:
                    api.events.append((key, "StatusChanged", "", {}))
                api.events.extend((key, "Changed", zone, {"reset": True}) for zone in zones)

    def _flush(self, api) -> None:
        if api is None or self.connection is None:
            return
        self._follow_account(api)
        with api.lock:
            events, api.events = api.events, []
        with self.lock:
            subs = dict(self.subs)
        events = [e for e in events if any(sub["key"] == e[0] and e[3].get("writer") != to for to, sub in subs.items())]
        if not events:
            return          # nobody to tell: an app's only connection writing costs no bus round trip
        portal = self._current_portal()
        if not portal:
            self.missed = True
            return
        for key, signal, zone, details in events:
            for destination, sub in subs.items():
                if sub["key"] != key:
                    continue
                if signal == "StatusChanged":
                    self._signal_status(api, portal, sub["caller"])
                    continue
                if zone not in sub["zones"]:
                    continue
                elif signal in ("Changed", "ChangedHere"):
                    # ChangedHere: a write through one of the app's connections here, for its other ones.
                    if details.get("writer") == destination:
                        continue
                    args = GLib.Variant("(ssa{sv})", (destination, zone, {k: v_plain(v) for k, v in details.items() if k != "writer"}))
                else:
                    progress = {k: v_plain(v) for k, v in details.items() if k not in ("record", "name")}
                    args = GLib.Variant("(ssssa{sv})", (destination, zone, details.get("record", ""), details.get("name", ""), progress))
                self._emit(portal, "Changed" if signal == "ChangedHere" else signal, args)

    def flush(self) -> None:
        """Called after each sync cycle: send what the cycle found to subscribed apps."""
        GLib.idle_add(lambda: self._flush(self.api_provider()) and False)
