#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The window's part of a send: all of it is kept or nothing, and what went out is never a failed one."""
import ast
from contextlib import nullcontext
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from gi.repository import GLib  # noqa: E402
from prairie_apps.messages_accounts import AccountStore  # noqa: E402
from prairie_apps.messages_backend import MessageStore  # noqa: E402


def methods(*names):
    """The window's own code, without constructing a display for it."""
    source = ROOT / "prairie_apps/messages.py"
    window = next(n for n in ast.parse(source.read_text()).body if isinstance(n, ast.ClassDef) and n.name == "MessagesWindow")
    space = {"GLib": SimpleNamespace(Error=GLib.Error, idle_add=lambda call, *rest: call(*rest)), "Path": Path, "os": os, "sys": sys,
             "nullcontext": nullcontext, "tempfile": tempfile, "__package__": "prairie_apps", "__name__": "prairie_apps.messages",
             "threading": SimpleNamespace(Thread=lambda **_options: SimpleNamespace(start=lambda: None))}
    body = [ast.parse("from __future__ import annotations").body[0], *(n for n in window.body if getattr(n, "name", "") in names)]
    exec(compile(ast.Module(body=body, type_ignores=[]), str(source), "exec"), space)
    return [space[name] for name in names]


transmit, send_message = methods("_transmit", "_send_message")
LOCKED = sqlite3.OperationalError("database is locked")


class WindowSend(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "messages.db"
        self.store = AccountStore(self.path); self.addCleanup(self.store.close)
        self.said = []

    def transmit(self, provider=None, carrier=None, refused=0):
        record = self.store.add("+12025550100", "one press", direction="outgoing", state="sending")
        writer, left = MessageStore(self.path), [refused]
        def update(uid, state, transport_id=None):
            if state == "sent" and left[0]:
                left[0] -= 1; raise LOCKED
            return MessageStore.update_state(writer, uid, state, transport_id)
        writer.update_state = update
        service = SimpleNamespace(provider=provider, writer=lambda: writer, transport=SimpleNamespace(send=carrier))
        window = SimpleNamespace(_finish_transmit=lambda _service, _uid, state, error, _address: self.said.append((state, bool(error))))
        transmit(window, service, record.uid, record.address, record.body, "token")
        now = self.store.message(record.uid)
        return self.said[-1], (now.state, now.send_status)

    def test_a_text_the_modem_took_is_never_a_failed_one(self):
        out = []
        carrier = lambda _address, body: out.append(body)
        self.assertEqual(self.transmit(carrier=carrier), (("sent", False), ("sent", "")))
        self.assertEqual(self.transmit(carrier=carrier, refused=1), (("sent", False), ("sent", "")))
        self.assertEqual(self.transmit(carrier=carrier, refused=9), (("uncertain", False), ("sending", "uncertain")))
        self.assertEqual(len(out), 3)
        def refused(_address, _body): raise RuntimeError("no modem")
        self.assertEqual(self.transmit(carrier=refused), (("failed", True), ("failed", "")))

    def test_a_send_the_agent_never_answered_is_not_a_failed_one(self):
        def provider(problem):
            def send_message(_uid, _token): raise problem
            return SimpleNamespace(requires_user_token=True, send_message=send_message)
        for problem in (GLib.Error("Timeout was reached"), TimeoutError()):
            self.assertEqual(self.transmit(provider(problem)), (("uncertain", False), ("sending", "")))
        refused = GLib.Error("GDBus.Error:org.projectluma.Messages.Agent1.Error.Failed: The mailbox operation failed")
        self.assertEqual(self.transmit(provider(refused)), (("failed", True), ("failed", "")))

    def test_a_send_that_is_refused_on_the_way_leaves_nothing_to_go_out(self):
        self.store.set_draft("chat.one", "answer")
        fields = []
        window = SimpleNamespace(current_address="chat.one", store=self.store, _composer_text=lambda: "answer", _fixture_mode=False,
                                 _set_composer_text=fields.append, _render_messages=lambda **_o: None, _reload_threads=lambda: None,
                                 _render_draft_content=lambda: None, _transmit=None,
                                 send_button=SimpleNamespace(get_sensitive=lambda: True, set_sensitive=lambda _on: None),
                                 service=SimpleNamespace(provider=SimpleNamespace(requires_user_token=True)))
        with mock.patch.object(self.store, "set_draft_reply", side_effect=LOCKED), self.assertRaises(sqlite3.OperationalError):
            send_message(window)
        self.assertEqual((self.store.thread("chat.one"), self.store.draft("chat.one"), fields), ((), "answer", []))
        self.assertEqual(self.store._connection.execute("SELECT COUNT(*) FROM send_tokens").fetchone()[0], 0)
        send_message(window)
        self.assertEqual(([m.body for m in self.store.thread("chat.one")], self.store.draft("chat.one"), fields), (["answer"], "", [""]))


if __name__ == "__main__":
    unittest.main()
