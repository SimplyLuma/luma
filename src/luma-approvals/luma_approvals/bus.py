# SPDX-License-Identifier: Apache-2.0
"""requests.Bus on a GDBus session connection: the application's own, which owns org.projectluma.Approvals."""
from __future__ import annotations

from typing import Any, Callable

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402


class GioBus:
    def __init__(self, connection: Gio.DBusConnection) -> None:
        self.connection = connection
        self._subscriptions: list[int] = []
        self._watches: list[int] = []

    def call(self, service: tuple[str, str, str], method: str, signature: str | None, args: tuple,
             on_done: Callable[[Any, Exception | None], None], timeout_ms: int = 25_000) -> None:
        name, path, interface = service
        parameters = GLib.Variant(signature, args) if signature else None

        def finished(connection: Gio.DBusConnection, result: Gio.AsyncResult) -> None:
            try:
                reply = connection.call_finish(result)
            except GLib.Error as error:
                on_done(None, error)
                return
            on_done(reply.unpack() if reply is not None else (), None)
        self.connection.call(name, path, interface, method, parameters, None, Gio.DBusCallFlags.NONE, timeout_ms,
                             None, finished)

    def subscribe(self, service: tuple[str, str, str], signal: str, handler: Callable[[tuple], None]) -> None:
        name, path, interface = service

        def received(_connection, _sender, _path, _interface, _signal, parameters: GLib.Variant) -> None:
            try:
                handler(parameters.unpack())
            except Exception as error:  # noqa: BLE001 - a malformed signal is dropped, never fatal
                print(f"luma-approvals: {signal}: {error}", flush=True)
        # The sender is the service's well-known name: GDBus matches it against the name's current owner, so
        # another program on the bus cannot put a card up by sending the same signal.
        self._subscriptions.append(self.connection.signal_subscribe(
            name, interface, signal, path, None, Gio.DBusSignalFlags.NONE, received))

    def watch(self, name: str, appeared: Callable[[], None], vanished: Callable[[], None]) -> None:
        self._watches.append(Gio.bus_watch_name_on_connection(
            self.connection, name, Gio.BusNameWatcherFlags.NONE,
            lambda *_a: appeared(), lambda *_a: vanished()))

    def timeout(self, seconds: int, callback: Callable[[], bool]) -> int:
        return GLib.timeout_add_seconds(seconds, callback)

    def cancel(self, source: int) -> None:
        GLib.source_remove(source)
