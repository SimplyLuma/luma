"""Signals between two connections of one application need no bus; all else does."""
from __future__ import annotations

import os
import random
import socket
import struct
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from luma_installer import capsule_secrets as secrets
from luma_installer import capsule_signals as signals

INNER, OUTER = "org.freedesktop.secrets", "io.luma.Secrets.s00700a"
AUTH = b"\0AUTH EXTERNAL 31303030\r\nNEGOTIATE_UNIX_FD\r\nBEGIN\r\n"
OK = b"OK 1234deadbeef\r\nAGREE_UNIX_FD\r\n"


def build(kind: int, serial: int, fields: list[tuple[int, bytes | int]], body: bytes = b"", order: str = "<") -> bytes:
    data = b""
    for code, value in fields:
        data += b"\0" * (-len(data) % 8) + bytes((code, 1)) + signals._TYPES[code] + b"\0"
        if isinstance(value, int):
            data += struct.pack(order + "I", value)
        elif code == signals.SIGNATURE:
            data += bytes((len(value),)) + value + b"\0"
        else:
            data += struct.pack(order + "I", len(value)) + value + b"\0"
    return ((b"l" if order == "<" else b"B") + bytes((kind, 0, 1)) + struct.pack(order + "III", len(body), serial, len(data))
            + data + b"\0" * (-len(data) % 8) + body)


def signal(serial: int, to: bytes, *extra, body: bytes = b"\7\0\0\0", order: str = "<") -> bytes:
    said = [(signals.SIGNATURE, b"u")] if body else []
    return build(signals.SIGNAL, serial, [(signals.PATH, b"/org/example/Launcher1"),
                                          (signals.INTERFACE, b"org.example.Launcher1"),
                                          (signals.MEMBER, b"ProcessExited"), (signals.DESTINATION, to),
                                          *said, *extra], body, order)


def reply(serial: int, to: bytes, sender: bytes | None = None) -> bytes:
    return build(signals.REPLY, serial, [(signals.REPLY_SERIAL, 3), (signals.DESTINATION, to),
                                         *([(signals.SENDER, sender)] if sender else [])])


def hello_answer(name: bytes, sender: bytes = signals.BUS, kind: int = signals.REPLY, said: bytes | None = None) -> bytes:
    said = name if said is None else said
    return build(kind, 1, [(signals.DESTINATION, name), (signals.REPLY_SERIAL, 1), (signals.SIGNATURE, b"s"),
                           (signals.SENDER, sender)], struct.pack("<I", len(said)) + said + b"\0")


def read(end: socket.socket, size: int) -> bytes:
    data = b""
    while len(data) < size:
        chunk = end.recv(size - len(data))
        if not chunk:
            break
        data += chunk
    return data


def read_message(end: socket.socket) -> bytes:
    start = read(end, 16)
    return start + read(end, secrets.message_length(start) - 16)


class Parsing(unittest.TestCase):
    def test_a_signal_is_read_and_its_sender_written_in_either_byte_order(self):
        for order in ("<", ">"):
            for to in (b":1.2", b":1.23", b":1.234567"):
                message = signal(9, to, order=order)
                header = signals.Header(message)
                self.assertEqual((header.kind, header.serial, header.fields[signals.DESTINATION]), (4, 9, to))
                sent = signals.with_sender(message, header, b":1.77")
                self.assertEqual(len(sent), secrets.message_length(sent[:16]))
                again = signals.Header(sent)
                self.assertEqual(again.fields, {**header.fields, signals.SENDER: b":1.77"})
                self.assertEqual(sent[again.body:], message[header.body:])

    def test_the_buss_answer_to_hello_gives_the_name_and_nothing_else_does(self):
        self.assertEqual(signals.hello_name(hello_answer(b":1.42")), b":1.42")
        for other in (hello_answer(b":1.42", sender=b":1.3"), hello_answer(b":1.42", kind=3),
                      hello_answer(b":1.42", said=b":1.43"), hello_answer(b"org.example.App"),
                      reply(1, b":1.42", signals.BUS), b"l\2\0\1", b""):
            self.assertEqual(signals.hello_name(other), b"")

    def test_fuzz_cut_changed_and_oversized_messages(self):
        """No input raises anything but ValueError, and what is accepted is a whole message."""
        chance = random.Random(20261212)
        seeds = [signal(5, b":1.2"), signal(5, b":1.2", order=">"), hello_answer(b":1.42"),
                 reply(7, b":1.2", b":1.3"), signal(5, b":1.2", (signals.UNIX_FDS, 1))]
        for seed in seeds:
            for size in range(len(seed)):
                with self.assertRaises(ValueError):
                    signals.Header(seed[:size])
            with self.assertRaises(ValueError):
                signals.Header(seed + b"\0")
        accepted = 0
        for _turn in range(30000):
            data = bytearray(chance.choice(seeds))
            for _change in range(chance.randint(1, 4)):
                at = chance.randrange(len(data))
                how = chance.randrange(4)
                if how == 0:
                    data[at] = chance.randrange(256)
                elif how == 1:
                    data[at] ^= 1 << chance.randrange(8)
                elif how == 2:
                    struct.pack_into("<I", data, min(at // 4 * 4, len(data) - 4),
                                     chance.choice((0, 1, 0x7fffffff, 0xffffffff, 1 << 27, len(data))))
                else:
                    del data[at:at + chance.randint(1, 9)]
                if not data:
                    break
            message = bytes(data)
            signals.hello_name(message)
            try:
                header = signals.Header(message)
            except ValueError:
                continue
            accepted += 1
            self.assertEqual(secrets.message_length(message[:16]), len(message))
            if signals._deliverable(header, message):
                sent = signals.with_sender(message, header, b":1.9")
                self.assertEqual(signals.Header(sent).fields[signals.SENDER], b":1.9")
                self.assertEqual(secrets.message_length(sent[:16]), len(sent))
        self.assertGreater(accepted, 100)


class Relayed(unittest.TestCase):
    """Two connections A (:1.1) and B (:1.2) of one application; the bus ends are ours."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.upstream = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.upstream.bind(str(self.root / "up"))
        self.upstream.listen(8)
        self.addCleanup(self.upstream.close)
        self.relay = self.start("app")
        self.a, self.bus_a = self.connect("app", b":1.1")
        self.b, self.bus_b = self.connect("app", b":1.2")

    def start(self, name: str) -> secrets.Relay:
        relay = secrets.Relay(self.root / name, self.root / "up", INNER, OUTER)
        relay.start()
        self.addCleanup(relay.stop)
        return relay

    def connect(self, relay: str, name: bytes, answer: bytes | None = None) -> tuple[socket.socket, socket.socket]:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(str(self.root / relay))
        bus, _ = self.upstream.accept()
        for end in (client, bus):
            end.settimeout(5)
            self.addCleanup(end.close)
        client.sendall(AUTH)
        self.assertEqual(read(bus, len(AUTH)), AUTH)
        answer = hello_answer(name) if answer is None else answer
        bus.sendall(OK + answer)
        self.assertEqual(read(client, len(OK) + len(answer)), OK + answer)
        return client, bus

    def silent(self, end: socket.socket, seconds: float = 0.15) -> None:
        end.settimeout(seconds)
        with self.assertRaises(TimeoutError):
            end.recv(1)
        end.settimeout(5)

    def on_the_bus(self, message: bytes, descriptors: tuple[int, ...] = ()) -> None:
        """A sends `message`; it takes the bus and B hears nothing."""
        socket.send_fds(self.a, [message], list(descriptors)) if descriptors else self.a.sendall(message)
        self.assertEqual(read(self.bus_a, len(message)), message)
        self.silent(self.b)

    def test_a_signal_reaches_the_other_connection_with_the_senders_name(self):
        self.a.sendall(signal(5, b":1.2"))
        got = signals.Header(read_message(self.b))
        self.assertEqual((got.kind, got.serial), (signals.SIGNAL, 5))
        self.assertEqual(got.fields[signals.SENDER], b":1.1")
        self.silent(self.bus_a)
        self.b.sendall(signal(6, b":1.1", order=">"))
        self.assertEqual(signals.Header(read_message(self.a)).fields[signals.SENDER], b":1.2")

    def test_everything_else_takes_the_bus(self):
        self.on_the_bus(signal(5, b":1.2", (signals.SENDER, b":1.3")))
        self.on_the_bus(signal(5, b":1.2", (signals.SENDER, b":1.1")))
        self.on_the_bus(signal(5, b":1.2", (signals.UNIX_FDS, 1)))
        self.on_the_bus(signal(5, b":1.99"))
        self.on_the_bus(signal(5, b":1.1"))
        self.on_the_bus(signal(5, b"org.example.App"))
        self.on_the_bus(signal(5, b":1.2", body=b"\0" * signals.MAX_SIGNAL))
        self.on_the_bus(build(1, 5, [(signals.PATH, b"/a"), (signals.MEMBER, b"Do"), (signals.DESTINATION, b":1.2")]))
        self.on_the_bus(reply(5, b":1.2"))
        broken = bytearray(signal(5, b":1.2"))
        broken[16] = 77
        self.on_the_bus(bytes(broken))

    def test_a_signal_that_brings_a_descriptor_takes_the_bus(self):
        reader, writer = os.pipe()
        self.addCleanup(os.close, reader)
        self.addCleanup(os.close, writer)
        self.on_the_bus(signal(5, b":1.2"), (writer,))

    def test_another_relays_connection_is_not_reached(self):
        self.start("other")
        stranger, _bus = self.connect("other", b":1.3")
        self.on_the_bus(signal(5, b":1.3"))
        self.silent(stranger)

    def test_a_name_the_bus_did_not_give_is_never_learnt(self):
        for answer in (hello_answer(b":1.5", sender=b":1.1"), signal(5, b":1.5", (signals.SENDER, signals.BUS))):
            impostor, bus = self.connect("app", b":1.5", answer)
            bus.sendall(hello_answer(b":1.5"))
            read_message(impostor)
            self.on_the_bus(signal(5, b":1.5"))
            impostor.sendall(signal(6, b":1.2"))
            self.assertEqual(read_message(bus), signal(6, b":1.2"))

    def test_a_name_goes_with_its_connection_and_cannot_be_taken(self):
        self.connect("app", b":1.2")
        self.a.sendall(signal(5, b":1.2"))
        read_message(self.b)
        self.b.close()
        self.bus_b.close()
        until = time.monotonic() + 5
        while self.relay.connections.find(b":1.2") and time.monotonic() < until:
            time.sleep(0.01)
        self.a.sendall(signal(6, b":1.2"))
        self.assertEqual(read_message(self.bus_a), signal(6, b":1.2"))

    def test_a_signal_does_not_overtake_the_answer_sent_before_it(self):
        self.a.sendall(reply(5, b":1.2") + signal(6, b":1.2") + reply(7, b":1.2"))
        self.assertEqual(read_message(self.bus_a), reply(5, b":1.2"))
        self.assertEqual(read_message(self.bus_a), reply(7, b":1.2"))
        self.silent(self.b)
        self.bus_b.sendall(reply(5, b":1.2", b":1.1") + reply(7, b":1.2", b":1.1"))
        self.assertEqual([signals.Header(read_message(self.b)).serial for _ in range(3)], [5, 6, 7])

    def test_a_message_the_bus_dropped_holds_a_signal_for_a_moment_only(self):
        with mock.patch.object(signals, "PATIENCE", 0.2):
            self.a.sendall(reply(5, b":1.2") + signal(6, b":1.2"))
            self.assertEqual(signals.Header(read_message(self.b)).serial, 6)
            began = time.monotonic()
            self.a.sendall(signal(7, b":1.2"))
            self.assertEqual(signals.Header(read_message(self.b)).serial, 7)
            self.assertLess(time.monotonic() - began, 0.15)

    def test_a_connection_that_does_not_read_holds_nobody_and_its_queue_ends(self):
        third, _bus = self.connect("app", b":1.3")
        size, count = 4000, 1200
        message = signal(5, b":1.2", body=b"\0" * size)
        sender = threading.Thread(target=self.a.sendall, args=(message * count,), daemon=True)
        sender.start()
        overflow = 0
        self.bus_a.settimeout(1)
        try:
            while True:
                if len(read(self.bus_a, len(message))) < len(message):
                    break
                overflow += 1
        except TimeoutError:
            pass
        sender.join(5)
        self.assertFalse(sender.is_alive())
        waiting = self.relay.connections.find(b":1.2")
        self.assertGreater(overflow, 0)
        self.assertLessEqual(len(waiting._waiting), signals.MAX_WAITING)
        self.assertLessEqual(waiting._size, signals.MAX_WAITING_BYTES)
        self.a.sendall(signal(6, b":1.3"))
        self.assertEqual(signals.Header(read_message(third)).serial, 6)
        for _ in range(count - overflow):
            self.assertEqual(signals.Header(read_message(self.b)).fields[signals.SENDER], b":1.1")
        self.silent(self.b)


if __name__ == "__main__":
    unittest.main()
