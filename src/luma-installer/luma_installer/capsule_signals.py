"""Signals between two connections of one application.

The filtered bus (xdg-dbus-proxy) drops a signal that is addressed to a
connection by its unique name, unless the sender may talk to a well-known name
the receiver owns. An application whose processes signal each other this way
waits for ever: the runtime service of Steam tells its client with such a
signal that a program has ended.

Both connections pass the application's own relay (`capsule_secrets.Relay`),
which hands the signal over itself. It does so only when all of this holds, and
sends the message to the filtered bus as before when anything does not:

* it is a signal, complete and well formed, not large, without descriptors;
* sender and receiver are two connections of this relay, which belongs to one
  start of one application. Their unique names come from the bus's own answer
  to `Hello`, never from the application;
* the message names no sender. The relay writes the sender in, from its table.

The order of messages between the two stays: a signal waits until what its
sender sent the receiver before it has come out of the bus, for `PATIENCE`
seconds at most, because the filtered bus may have dropped that.
"""
from __future__ import annotations

import re
import socket
import struct
import threading
import time
from collections import deque
from collections.abc import Callable

BUS = b"org.freedesktop.DBus"
REPLY, SIGNAL = 2, 4
PATH, INTERFACE, MEMBER, ERROR_NAME, REPLY_SERIAL, DESTINATION, SENDER, SIGNATURE, UNIX_FDS = range(1, 10)
_TYPES = {PATH: b"o", INTERFACE: b"s", MEMBER: b"s", ERROR_NAME: b"s", REPLY_SERIAL: b"u",
          DESTINATION: b"s", SENDER: b"s", SIGNATURE: b"g", UNIX_FDS: b"u"}
_UNIQUE = re.compile(rb":[0-9]{1,20}\.[0-9]{1,20}")
_SHAPES = {PATH: re.compile(rb"/|(?:/[A-Za-z0-9_]+)+"),
           INTERFACE: re.compile(rb"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+"),
           MEMBER: re.compile(rb"[A-Za-z_][A-Za-z0-9_]*")}
_SIGNATURE = re.compile(rb"[ybnqiuxtdsogav(){}]*")

MAX_SIGNAL = 1 << 18
MAX_WAITING = 256
MAX_WAITING_BYTES = 1 << 21
MAX_TRANSIT = 256
PATIENCE = 1.0


class Header:
    """The header of one whole D-Bus message; ValueError when it is not one."""

    def __init__(self, message: bytes):
        if len(message) < 16 or message[:1] not in (b"l", b"B") or message[3] != 1:
            raise ValueError("not a D-Bus message")
        self.order = order = "<" if message[:1] == b"l" else ">"
        self.kind = message[1]
        self.body_size, self.serial, size = struct.unpack_from(order + "III", message, 4)
        self.end = 16 + size
        self.body = (self.end + 7) // 8 * 8
        if size > 1 << 16 or self.body + self.body_size != len(message) or not self.serial:
            raise ValueError("wrong length")
        if any(message[self.end:self.body]):
            raise ValueError("padding")
        self.fields: dict[int, bytes | int] = {}
        at = 16
        while at < self.end:
            start = (at + 7) // 8 * 8
            if start + 4 > self.end or any(message[at:start]):
                raise ValueError("field out of bounds")
            code = message[start]
            kind = _TYPES.get(code, b"")
            if not kind or code in self.fields or message[start + 1:start + 4] != b"\1" + kind + b"\0":
                raise ValueError("unknown field")
            at = start + 4
            if kind == b"g":
                if at >= self.end:
                    raise ValueError("field out of bounds")
                size, at = message[at], at + 1
            else:
                if at + 4 > self.end:
                    raise ValueError("field out of bounds")
                size, = struct.unpack_from(order + "I", message, at)
                at += 4
            if kind == b"u":
                self.fields[code] = size
                continue
            if at + size + 1 > self.end or message[at + size] or b"\0" in message[at:at + size]:
                raise ValueError("string out of bounds")
            self.fields[code] = message[at:at + size]
            at += size + 1


def hello_name(message: bytes) -> bytes:
    """The unique name the bus gives in its answer to Hello, or b""."""
    try:
        header = Header(message)
    except ValueError:
        return b""
    name = header.fields.get(DESTINATION, b"")
    said = struct.pack(header.order + "I", len(name)) + name + b"\0"
    if header.kind != REPLY or header.fields.get(SENDER) != BUS or header.fields.get(SIGNATURE) != b"s" \
            or not _UNIQUE.fullmatch(name) or message[header.body:] != said:
        return b""
    return name


def with_sender(message: bytes, header: Header, name: bytes) -> bytes:
    """`message`, which names no sender, with `name` as its sender."""
    order = header.order
    field = bytes((SENDER, 1)) + b"s\0" + struct.pack(order + "I", len(name)) + name + b"\0"
    fields = message[16:header.end] + b"\0" * (header.body - header.end) + field
    return (message[:12] + struct.pack(order + "I", len(fields)) + fields
            + b"\0" * (-len(fields) % 8) + message[header.body:])


def _deliverable(header: Header, message: bytes) -> bool:
    """A signal that says nothing but where, what and to whom. What its body
    holds is for the receiver to check, which is the same application."""
    fields = header.fields
    signature = fields.get(SIGNATURE, b"")
    return (header.kind == SIGNAL and len(message) <= MAX_SIGNAL
            and fields.keys() - {SIGNATURE} == {PATH, INTERFACE, MEMBER, DESTINATION}
            and all(shape.fullmatch(fields[code]) and (code == PATH or len(fields[code]) < 256)
                    for code, shape in _SHAPES.items())
            and _SIGNATURE.fullmatch(signature) is not None and bool(signature) == bool(header.body_size))


class Connection:
    """One connection of the application: who it is and what waits for it."""

    def __init__(self, table: "Table", client: socket.socket):
        self.table, self.client = table, client
        self.name = b""
        self._asked = False
        self._write = threading.Lock()
        self._state = threading.Condition()
        self._waiting: deque[tuple[bytes, bytes, int, float]] = deque()
        self._size = 0
        # By sender: the serials on their way to this connection through the bus.
        self._transit: dict[bytes, deque[int]] = {}
        self._running = self._closed = False

    # What the application sends.

    def outgoing(self, message: bytes, descriptors: bool) -> bool:
        """Whether `message` was handed over here, and is not for the bus."""
        if not self.name or not self.table.others(self.name):
            return False
        try:
            header = Header(message)
        except ValueError:
            return False
        receiver = self.table.find(header.fields.get(DESTINATION, b""))
        if receiver is None or receiver is self:
            return False
        if not descriptors and _deliverable(header, message) \
                and receiver._offer(self.name, with_sender(message, header, self.name)):
            return True
        receiver._expect(self.name, header.serial)
        return False

    # What reaches the application.

    def incoming(self, message: bytes, send: Callable[[], None]) -> None:
        """Pass on one message of the bus with `send`, then what waited for it."""
        if not self._asked:
            # The first message of a connection is the answer to its Hello.
            self._asked = True
            self.table.enter(self, hello_name(message))
        with self._write:
            send()
            if self._transit and self._arrived(message):
                self._flush()

    def _expect(self, sender: bytes, serial: int) -> None:
        with self._state:
            if not self._closed:
                self._transit.setdefault(sender, deque(maxlen=MAX_TRANSIT)).append(serial)

    def _arrived(self, message: bytes) -> bool:
        try:
            header = Header(message)
        except ValueError:
            return False
        with self._state:
            return self._passed(header.fields.get(SENDER, b""), header.serial)

    def _passed(self, sender: bytes, serial: int) -> bool:
        """The bus keeps the order: what was sent before `serial` is through or dropped."""
        serials = self._transit.get(sender, ())
        if serial not in serials:
            return False
        while serials.popleft() != serial:
            pass
        if not serials:
            del self._transit[sender]
        return True

    def _offer(self, sender: bytes, message: bytes) -> bool:
        with self._state:
            if self._closed or len(self._waiting) >= MAX_WAITING or self._size + len(message) > MAX_WAITING_BYTES:
                return False
            before = self._transit.get(sender)
            self._waiting.append((message, sender, before[-1] if before else 0, time.monotonic() + PATIENCE))
            self._size += len(message)
            if not self._running:
                self._running = True
                threading.Thread(target=self._deliver, daemon=True, name="luma-capsule-bus-signals").start()
            self._state.notify_all()
            return True

    def _ready(self) -> bool:
        """Whether the first waiting signal may go; the state is locked."""
        _message, sender, serial, until = self._waiting[0]
        if serial not in self._transit.get(sender, ()):
            return True
        if time.monotonic() < until:
            return False
        return self._passed(sender, serial)

    def _flush(self) -> None:
        """Send the waiting signals that may go; the client's socket is locked."""
        while True:
            with self._state:
                if self._closed or not self._waiting or not self._ready():
                    return
                message = self._waiting.popleft()[0]
                self._size -= len(message)
            self.client.sendall(message)

    def _deliver(self) -> None:
        while True:
            with self._state:
                while not self._closed and not (self._waiting and self._ready()):
                    self._state.wait(max(0.0, self._waiting[0][3] - time.monotonic()) if self._waiting else None)
                if self._closed:
                    return
            try:
                with self._write:
                    self._flush()
            except OSError:
                self.close()

    def close(self) -> None:
        self.table.leave(self)
        with self._state:
            self._closed = True
            self._waiting.clear()
            self._transit.clear()
            self._state.notify_all()


class Table:
    """The connections of one relay by the names the bus gave them."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._names: dict[bytes, Connection] = {}

    def enter(self, connection: Connection, name: bytes) -> None:
        with self._lock:
            if name and name not in self._names:
                self._names[name] = connection
                connection.name = name

    def leave(self, connection: Connection) -> None:
        with self._lock:
            if self._names.get(connection.name) is connection:
                del self._names[connection.name]

    def find(self, name: bytes) -> Connection | None:
        with self._lock:
            return self._names.get(name)

    def others(self, name: bytes) -> bool:
        with self._lock:
            return len(self._names) > 1 and name in self._names
