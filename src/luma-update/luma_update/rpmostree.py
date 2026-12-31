# SPDX-License-Identifier: Apache-2.0
"""rpm-ostree over its D-Bus API (org.projectatomic.rpmostree1), not its CLI.

Interfaces used, as published by rpm-ostree 2026.1
(src/daemon/org.projectatomic.rpmostree1.xml):

* ``Sysroot``: ``RegisterClient``, ``Reload``, ``ReloadConfig``, ``GetOS``, and
  the ``Deployments`` and ``ActiveTransaction`` properties;
* ``OS``: ``UpdateDeployment(modifiers, options)``, ``Rollback(options)``,
  ``RefreshMd(options)`` and
  ``KernelArgs(existing, added, replaced, removed, options)``, each returning
  the address of a private transaction bus, and ``GetDeploymentBootConfig``;
* ``Transaction`` on that private bus: ``Start``, then ``Finished``,
  ``DownloadProgress``, ``PercentProgress`` and ``Message`` signals.

``UpdateDeployment`` defaults ``allow-downgrade`` to true whenever
``set-revision`` is given, so every call here states it explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
import time

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

from . import bootmenu  # noqa: E402
from .own_packages import replacements_of  # noqa: E402
from .errors import BusyError, StalledError, TransactionError  # noqa: E402

__all__ = ("Deployment", "RpmOstree", "TransactionError", "BusyError", "parse_deployment")

BUS = "org.projectatomic.rpmostree1"
SYSROOT_PATH = "/org/projectatomic/rpmostree1/Sysroot"
SYSROOT_IFACE = "org.projectatomic.rpmostree1.Sysroot"
OS_IFACE = "org.projectatomic.rpmostree1.OS"
TRANSACTION_IFACE = "org.projectatomic.rpmostree1.Transaction"
CLIENT_ID = "luma-update"
DRIVER_NAME = "Luma Update"
CALL_TIMEOUT_MS = 120 * 1000
DEPLOY_ROOT = Path("/ostree/deploy")


@dataclass(frozen=True)
class Deployment:
    id: str
    osname: str
    checksum: str
    base_checksum: str
    version: str
    origin: str
    booted: bool
    staged: bool
    pinned: bool
    timestamp: int
    layered: bool
    serial: int = 0
    extra: dict = field(default_factory=dict, compare=False, repr=False)
    #: On the booted deployment: the commit whose content ``rpm-ostree apply-live``
    #: made the running system (a package added with ``dnf install``), else "".
    live_replaced: str = ""
    #: What ``rpm-ostree install`` added: repository requests and local packages (NEVRA).
    requested_packages: tuple[str, ...] = ()
    requested_local_packages: tuple[str, ...] = ()
    #: Image packages another build stands in for: (its NEVRA, the image's NEVRA).
    replacements: tuple[tuple[str, str], ...] = ()

    @property
    def base_commit(self) -> str:
        """The OSTree commit the deployment is built on (before local layering)."""
        return self.base_checksum or self.checksum


def _unpack(value):
    return value.unpack() if isinstance(value, GLib.Variant) else value


def parse_deployment(values: dict) -> Deployment:
    values = {key: _unpack(value) for key, value in values.items()}
    base_meta = values.get("base-commit-meta") or {}
    version = values.get("base-version") or values.get("version") or base_meta.get("version") or ""
    layered = bool(values.get("packages") or values.get("requested-packages")
                   or values.get("base-local-replacements") or values.get("base-removals")
                   or values.get("requested-local-packages"))
    return Deployment(
        id=str(values.get("id", "")),
        osname=str(values.get("osname", "")),
        checksum=str(values.get("checksum", "")),
        base_checksum=str(values.get("base-checksum", "")),
        version=str(version),
        origin=str(values.get("origin", "")),
        booted=bool(values.get("booted", False)),
        staged=bool(values.get("staged", False)),
        pinned=bool(values.get("pinned", False)),
        timestamp=int(values.get("timestamp", 0) or 0),
        layered=layered,
        serial=int(values.get("serial", 0) or 0),
        extra={},
        live_replaced=str(values.get("live-replaced", "") or ""),
        requested_packages=tuple(str(item) for item in values.get("requested-packages") or ()),
        requested_local_packages=tuple(str(item) for item in values.get("requested-local-packages") or ()),
        replacements=replacements_of(values),
    )


class RpmOstree:
    """A thin, synchronous client. Call from a worker thread, never the main loop."""

    def __init__(self, connection: Gio.DBusConnection | None = None) -> None:
        self._connection = connection
        self._registered = False
        self._lock = threading.Lock()

    @property
    def connection(self) -> Gio.DBusConnection:
        if self._connection is None:
            self._connection = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        return self._connection

    def _call(self, path: str, interface: str, method: str, args: GLib.Variant | None,
              reply: str | None, timeout: int = CALL_TIMEOUT_MS):
        result = self.connection.call_sync(
            BUS, path, interface, method, args,
            GLib.VariantType.new(reply) if reply else None,
            Gio.DBusCallFlags.NONE, timeout, None)
        return result.unpack() if result is not None else None

    def _property(self, path: str, interface: str, name: str):
        (value,) = self._call(path, "org.freedesktop.DBus.Properties", "Get",
                              GLib.Variant("(ss)", (interface, name)), "(v)")
        return value

    def register(self) -> None:
        with self._lock:
            if self._registered:
                return
            self._call(SYSROOT_PATH, SYSROOT_IFACE, "RegisterClient",
                       GLib.Variant("(a{sv})", ({"id": GLib.Variant("s", CLIENT_ID)},)), None)
            self._registered = True

    def unregister(self) -> None:
        with self._lock:
            if not self._registered:
                return
            try:
                self._call(SYSROOT_PATH, SYSROOT_IFACE, "UnregisterClient",
                           GLib.Variant("(a{sv})", ({},)), None)
            except GLib.Error:
                pass
            self._registered = False

    def reload(self, config: bool = False) -> None:
        self.register()
        self._call(SYSROOT_PATH, SYSROOT_IFACE, "ReloadConfig" if config else "Reload", None, None)

    def os_path(self) -> str:
        self.register()
        return self._property(SYSROOT_PATH, SYSROOT_IFACE, "Booted")

    def deployments(self) -> list[Deployment]:
        self.register()
        return [parse_deployment(item) for item in self._property(SYSROOT_PATH, SYSROOT_IFACE, "Deployments")]

    def active_transaction(self) -> tuple[str, str, str] | None:
        self.register()
        method, sender, path = self._property(SYSROOT_PATH, SYSROOT_IFACE, "ActiveTransaction")
        return (method, sender, path) if method or path else None

    def default_deployment_is_rollback(self) -> bool:
        """True when the next boot is an older, non-staged deployment (after Rollback)."""
        deployments = self.deployments()
        if not deployments:
            return False
        first = deployments[0]
        return not first.booted and not first.staged

    # ── Transactions ─────────────────────────────────────────────────────

    def update_deployment(self, *, revision: str, refspec: str | None, allow_downgrade: bool,
                          progress=None, message=None, cancellable: Gio.Cancellable | None = None,
                          register_driver: bool = True, cache_only: bool = False,
                          download_only: bool = False, no_overrides: bool = False,
                          uninstall: tuple[str, ...] = (), watch_speed: bool = False) -> None:
        modifiers = {"set-revision": GLib.Variant("s", revision)}
        if refspec:
            modifiers["set-refspec"] = GLib.Variant("s", refspec)
        if uninstall:
            # rpm-ostree uninstall: a repository request by name, a local package by NEVRA.
            modifiers["uninstall-packages"] = GLib.Variant("as", list(uninstall))
        options = {
            "allow-downgrade": GLib.Variant("b", bool(allow_downgrade)),
            "reboot": GLib.Variant("b", False),
            "initiating-command-line": GLib.Variant("s", "luma-updated (deploy %s)" % revision[:12]),
        }
        if register_driver:
            options["register-driver"] = GLib.Variant("s", DRIVER_NAME)
        if cache_only:
            options["cache-only"] = GLib.Variant("b", True)
        if download_only:
            options["download-only"] = GLib.Variant("b", True)
        if no_overrides:
            # Remove every base package override (rpm-ostree reset --overrides); layered packages stay.
            options["no-overrides"] = GLib.Variant("b", True)
        self._run("UpdateDeployment",
                  GLib.Variant("(a{sv}a{sv})", (modifiers, options)), progress, message, cancellable,
                  StallWatch() if watch_speed else None)

    def commit_target_metadata(self, revision: str) -> dict:
        """Read typed immutable metadata from the fetched exact commit.

        The native sysroot owns the repository location; do not infer it from
        an origin ref, mirror URL, or working directory.
        """
        import re
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise TransactionError("update commit identity is invalid")
        gi.require_version("OSTree", "1.0")
        from gi.repository import OSTree
        sysroot = OSTree.Sysroot.new_default()
        if not sysroot.load(None):
            raise TransactionError("cannot load the native update sysroot")
        ok, repo = sysroot.get_repo(None)
        if not ok:
            raise TransactionError("cannot read the native update repository")
        ok, commit, _state = repo.load_commit(revision)
        if not ok:
            raise TransactionError("cannot read the fetched update commit")
        metadata = commit.get_child_value(0)
        result = {}
        for key in ("org.projectluma.hardware-target", "org.projectluma.architecture"):
            value = metadata.lookup_value(key, None)
            if value is not None:
                result[key] = value.unpack()
        return result

    def deployment_root(self, deployment: Deployment) -> Path:
        """The deployment's checked-out tree. A staged deployment is written out
        when it is staged; finalization at shutdown only adds the boot entry."""
        return DEPLOY_ROOT / deployment.osname / "deploy" / f"{deployment.checksum}.{deployment.serial}"

    def refresh_boot_menu(self, deployment: Deployment) -> str | None:
        """Bring GRUB's hidden-menu piece up to date from ``deployment``'s own
        helper (bootmenu.py). None when that release carries none."""
        return bootmenu.refresh(self.deployment_root(deployment))

    def boot_entries_unprepared(self) -> bool:
        """Whether a deployment staged now could not start (bootmenu.unprepared)."""
        return bootmenu.unprepared()

    def prepare_boot_entries(self) -> None:
        bootmenu.prepare()

    def boot_config(self, *, pending: bool = True) -> dict:
        """``GetDeploymentBootConfig`` for the pending deployment (the staged one when
        there is one, else the default), or the booted one. Keys: ``options``, ``staged``."""
        self.register()
        (config,) = self._call(self.os_path(), OS_IFACE, "GetDeploymentBootConfig",
                               GLib.Variant("(sb)", ("", bool(pending))), "(a{sv})")
        return {key: _unpack(value) for key, value in config.items()}

    def kernel_args(self, *, existing: str, append_if_missing=(), delete_if_present=(), message=None) -> None:
        """Change the pending deployment's kernel arguments. rpm-ostree appends each
        ``append_if_missing`` argument that is not already there and deletes each
        ``delete_if_present`` argument that is, then redeploys the pending
        deployment's base commit with them (no pull)."""
        options = {
            "reboot": GLib.Variant("b", False),
            "lock-finalization": GLib.Variant("b", False),
            "initiating-command-line": GLib.Variant("s", "luma-updated (kernel arguments from kargs.d)"),
        }
        if append_if_missing:
            options["append-if-missing"] = GLib.Variant("as", list(append_if_missing))
        if delete_if_present:
            options["delete-if-present"] = GLib.Variant("as", list(delete_if_present))
        self._run("KernelArgs", GLib.Variant("(sasasasa{sv})", (existing, [], [], [], options)),
                  None, message, None)

    def new_cancellable(self) -> Gio.Cancellable:
        return Gio.Cancellable.new()

    def rollback(self, *, message=None) -> None:
        self._run("Rollback", GLib.Variant("(a{sv})", ({"reboot": GLib.Variant("b", False)},)),
                  None, message, None)

    def refresh_md(self, *, force: bool = True, message=None) -> None:
        """Download fresh rpm-md metadata for the configured repositories
        (``rpm-ostree refresh-md --force``), so a release published to a
        device repository resolves now rather than when the cache expires."""
        self._run("RefreshMd", GLib.Variant("(a{sv})", ({"force": GLib.Variant("b", bool(force))},)),
                  None, message, None)

    def cleanup_pending(self, *, message=None) -> None:
        """Remove the staged (pending) deployment only."""
        self._run("Cleanup", GLib.Variant("(as)", (["pending-deploy"],)), None, message, None)

    def _run(self, method: str, args: GLib.Variant, progress, message, cancellable,
             watch: StallWatch | None = None) -> None:
        if cancellable is not None and cancellable.is_cancelled():
            raise TransactionError("the operation was cancelled before it started")
        self.register()
        if self.active_transaction() is not None:
            raise BusyError("another rpm-ostree transaction is in progress")
        os_path = self.os_path()
        try:
            (address,) = self._call(os_path, OS_IFACE, method, args, "(s)")
        except GLib.Error as error:
            text = error.message or str(error)
            if "Transaction in progress" in text:
                raise BusyError("another rpm-ostree transaction is in progress") from None
            raise TransactionError(text) from None
        _TransactionRunner(address, progress, message, cancellable, watch, self.stop_daemon).run()

    def stop_daemon(self) -> None:
        """Stop rpm-ostreed; the next call starts it again. Doesn't wait."""
        self._registered = False
        self.connection.call("org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                             "org.freedesktop.systemd1.Manager", "StopUnit",
                             GLib.Variant("(ss)", ("rpm-ostreed.service", "replace")), None,
                             Gio.DBusCallFlags.NONE, CALL_TIMEOUT_MS, None, None)


#: A pull that gets less than this many bytes in this many seconds is stopped, so
#: it can be tried again. libostree only drops a request below 1000 B/s for 30 s;
#: it has no limit for a large file that keeps arriving at 1500 B/s for days.
STALL_WINDOW_SECONDS = 180.0
STALL_WINDOW_BYTES = 900_000
STALL_CHECK_SECONDS = 10
#: libostree looks at a Cancel only when one of its open requests ends, and the one
#: for a large file can take an hour. A pull still fetching this long after Cancel
#: ends with rpm-ostreed itself. The finished files stay, as after any other Cancel.
CANCEL_GRACE_SECONDS = 3


#: Without a delta libostree doesn't know how much there is to fetch, only how many
#: files, and a few of them hold most of the bytes. The bar then also follows the
#: bytes, and is halfway at this many.
UNKNOWN_SIZE_HALF_BYTES = 300_000_000


def pull_fraction(metadata, delta, content, transfer) -> float | None:
    """How much of a pull is done, from rpm-ostree's DownloadProgress counts.

    metadata: (scanned, fetched, outstanding) objects. delta: (total parts, fetched
    parts, super blocks, total bytes); the total includes the whole files fetched
    beside the parts (delta fallbacks), which can be most of the download. content:
    (fetched, requested) objects, metadata included. transfer: (bytes, bytes/s)."""
    if delta[3]:
        return min(1.0, transfer[0] / delta[3])
    if metadata[2] or not content[1]:
        return None  # the list of files still grows
    return min(content[0] / content[1], transfer[0] / (transfer[0] + UNKNOWN_SIZE_HALF_BYTES))


class StallWatch:
    """Says when a pull with requests open has received too little for too long."""

    def __init__(self, window: float = STALL_WINDOW_SECONDS, least: int = STALL_WINDOW_BYTES,
                 clock=time.monotonic) -> None:
        self.window, self.least, self.clock = window, least, clock
        self.fetching, self.received = 0, 0
        self.mark = (clock(), 0)

    def update(self, fetching: int, received: int) -> None:
        if (not self.fetching and fetching) or received < self.mark[1]:
            self.mark = (self.clock(), received)
        self.fetching, self.received = fetching, received

    def stalled(self) -> bool:
        now = self.clock()
        if not self.fetching or now - self.mark[0] < self.window:
            return False
        short = self.received - self.mark[1] < self.least
        self.mark = (now, self.received)
        return short


class _TransactionRunner:
    def __init__(self, address: str, progress, message, cancellable, watch: StallWatch | None = None,
                 stop_daemon=None) -> None:
        self.watch = watch
        self.stop_daemon = stop_daemon
        self.fetching = False
        self.stalled = False
        self.parts_before = None
        self.address = address
        self.progress = progress
        self.message = message
        self.cancellable = cancellable
        self.result: tuple[bool, str] | None = None

    def finished_files(self, metadata, delta, content) -> int:
        """Files and delta parts this pull finished: they are kept if it fails. Parts
        an earlier pull finished count as fetched from the first report on."""
        if delta[0] and self.parts_before is None:
            self.parts_before = delta[1]
        return int(content[0] - metadata[1] + delta[1] - (self.parts_before or 0))

    def run(self) -> None:
        context = GLib.MainContext.new()
        context.push_thread_default()
        try:
            connection = Gio.DBusConnection.new_for_address_sync(
                self.address, Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT, None, None)
            loop = GLib.MainLoop.new(context, False)

            def on_signal(_conn, _sender, _path, _iface, name, params):
                values = params.unpack()
                if name == "Finished":
                    self.result = (bool(values[0]), str(values[1]))
                    loop.quit()
                elif name == "DownloadProgress" and self.progress:
                    _time, outstanding, metadata, delta, content, transfer = values
                    self.fetching = outstanding[0] > 0
                    if self.watch is not None:
                        self.watch.update(int(outstanding[0]), int(transfer[0]))
                    self.progress(pull_fraction(metadata, delta, content, transfer), int(transfer[0]),
                                  int(delta[3]), self.finished_files(metadata, delta, content))
                elif name == "PercentProgress" and self.progress:
                    self.fetching = False
                    self.progress(values[1] / 100.0, None, 0)
                elif name == "Message" and self.message:
                    self.message(str(values[0]))
                elif name == "TaskBegin":
                    if self.progress:
                        self.progress(0.0, None, 0)  # the first one, "Staging deployment", comes after the pull
                    if self.message:
                        self.message(str(values[0]))

            def on_closed(_conn, _remote_peer_vanished, _error):
                if self.result is None:
                    self.result = (False, "rpm-ostree closed the transaction without finishing")
                loop.quit()

            subscription = connection.signal_subscribe(None, TRANSACTION_IFACE, None, "/", None,
                                                       Gio.DBusSignalFlags.NONE, on_signal)
            closed = connection.connect("closed", on_closed)

            def force_cancel(_data=None):
                if not self.fetching or self.stop_daemon is None:
                    return GLib.SOURCE_CONTINUE
                self.stop_daemon()  # on_closed ends the loop
                return GLib.SOURCE_REMOVE

            force_source = GLib.timeout_source_new_seconds(CANCEL_GRACE_SECONDS)
            force_source.set_callback(force_cancel)

            def ask_cancel():
                # Ask without waiting; Finished(false) ends the loop.
                connection.call(None, "/", TRANSACTION_IFACE, "Cancel", None, None,
                                Gio.DBusCallFlags.NONE, 10000, None, None)
                if force_source.get_context() is None and not force_source.is_destroyed():
                    force_source.attach(context)

            cancel_id = 0
            if self.cancellable is not None:
                # g_cancellable_connect() calls back without the cancellable, on the
                # thread that cancelled (luma-updated's main loop for Cancel()).
                cancel_id = self.cancellable.connect(lambda *_args: ask_cancel())

            def check_speed(_data=None):
                if self.watch.stalled():
                    self.stalled = True
                    ask_cancel()
                    return GLib.SOURCE_REMOVE
                return GLib.SOURCE_CONTINUE

            speed_source = None
            if self.watch is not None:
                speed_source = GLib.timeout_source_new_seconds(STALL_CHECK_SECONDS)
                speed_source.set_callback(check_speed)
                speed_source.attach(context)
            try:
                connection.call_sync(None, "/", TRANSACTION_IFACE, "Start", None,
                                     GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, -1, None)
                if self.result is None:
                    loop.run()
            finally:
                force_source.destroy()
                if speed_source is not None:
                    speed_source.destroy()
                connection.signal_unsubscribe(subscription)
                connection.disconnect(closed)
                if cancel_id and self.cancellable is not None:
                    self.cancellable.disconnect(cancel_id)
                try:
                    connection.close_sync(None)
                except GLib.Error:
                    pass
        except GLib.Error as error:
            raise TransactionError(error.message or str(error)) from None
        finally:
            context.pop_thread_default()
        success, text = self.result or (False, "no result")
        if not success and self.stalled:
            raise StalledError(f"the download was too slow and was stopped ({text})")
        if not success:
            raise TransactionError(text or "rpm-ostree transaction failed")
