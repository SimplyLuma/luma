# SPDX-License-Identifier: Apache-2.0
"""Every change to the message store ends its transaction, whatever happens in it."""
import ast
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from prairie_apps import messages_backend  # noqa: E402
from prairie_apps.messages_accounts import AccountStore  # noqa: E402
from prairie_apps.messages_app_rpc import ApplicationMailbox, described, reason, request  # noqa: E402
from prairie_apps.messages_backend import MessageStore  # noqa: E402

WAITS = messages_backend.WRITE_WAITS
ACCOUNT = "gmessages-0123456789abcdef"
WRITES = ("INSERT", "UPDATE", "DELETE", "REPLACE", "BEGIN", "COMMIT", "ROLLBACK", "SAVEPOINT")


def loose_writes(source: str) -> list[str]:
    """Writes to a store outside `with store.writing():`, and transactions handled by hand."""
    found = []

    def text(node):
        """The start of an SQL text, also of one put together."""
        while isinstance(node, ast.BinOp): node = node.left
        if isinstance(node, ast.JoinedStr): node = node.values[0] if node.values else node
        return node.value.strip().upper() if isinstance(node, ast.Constant) and isinstance(node.value, str) else ""

    def visit(node, function, inside):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "writing": return
            function, inside = node.name, False
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                what = ast.unparse(item.context_expr)
                if what.endswith(".writing()"): inside = True
                elif what.endswith("_connection"): found.append(f"{function}: with {what}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner, name = ast.unparse(node.func.value), node.func.attr
            if owner.endswith("_connection"):
                if name in ("commit", "rollback"): found.append(f"{function}: {owner}.{name}()")
                if name in ("execute", "executemany") and node.args and text(node.args[0]).startswith(WRITES) and not inside:
                    found.append(f"{function}: {text(node.args[0])[:40]}")
        for child in ast.iter_child_nodes(node): visit(child, function, inside)

    visit(ast.parse(source), "", False)
    return found


class EveryWrite(unittest.TestCase):
    def test_no_write_goes_past_the_one_helper(self):
        files = [*(ROOT / "prairie_apps").glob("messages*.py"), ROOT / "bin/prairie-messages-daemon"]
        self.assertGreater(len(files), 10)
        found = {path.name: loose_writes(path.read_text()) for path in files}
        self.assertEqual({name: writes for name, writes in found.items() if writes}, {})

    def test_the_check_sees_what_it_is_for(self):
        for line in ("self._connection.execute('UPDATE messages SET state=1')", "self._connection.commit()",
                     "store._connection.executemany('INSERT INTO a VALUES(?)', rows)",
                     "self._connection.execute(f'DELETE FROM {table}')",
                     "with self._connection: pass"):
            self.assertEqual(len(loose_writes(f"def change(self):\n    {line}\n")), 1, line)
        self.assertEqual(loose_writes("def change(self):\n    with self.writing():\n        self._connection.execute('DELETE FROM a')\n"), [])
        # What is defined in a block runs later, outside it.
        self.assertEqual(len(loose_writes("def change(self):\n    with self.writing():\n        def later(): self._connection.execute('DELETE FROM a')\n")), 1)


class Store(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "messages.db"
        self.window, self.network = AccountStore(self.path), AccountStore(self.path)
        self.addCleanup(self.window.close); self.addCleanup(self.network.close)
        self.arrives("m1", 1000)
        waits = mock.patch.object(messages_backend, "WRITE_WAITS", (.1, .1)); waits.start(); self.addCleanup(waits.stop)

    def arrives(self, uid, when):
        self.network.add("chat.one", uid, direction="incoming", state="received", timestamp=when, uid=uid)

    def shown(self):
        return [message.uid for message in self.window.thread("chat.one")]

    def held(self, change):
        """change(), while another writer keeps the store."""
        self.network._connection.execute("BEGIN IMMEDIATE")
        try: change()
        finally: self.network._connection.rollback()

    def test_a_write_that_had_to_give_up_leaves_nothing_behind(self):
        changes = {
            "mark_read": lambda s: s.mark_read("chat.one"), "mark_received_read": lambda s: s.mark_received_read(("m1",)),
            "mark_unread": lambda s: s.mark_unread("chat.one"), "set_draft": lambda s: s.set_draft("chat.one", "text"),
            "delete_draft": lambda s: s.delete_draft("chat.one"), "set_draft_reply": lambda s: s.set_draft_reply("chat.one", "m1"),
            "add": lambda s: s.add("chat.one", "answer", direction="outgoing", state="queued"),
            "set_display_name": lambda s: s.set_display_name("chat.one", "Name"), "update_state": lambda s: s.update_state("m1", "sent"),
            "delete_message": lambda s: s.delete_message("m1"), "delete_thread": lambda s: s.delete_thread("chat.one"),
            "remember_conversation": lambda s: s.remember_conversation({"id": "chat.one"}),
            "mark_message_read": lambda s: s.mark_message_read("m1"), "mark_read_through": lambda s: s.mark_read_through("chat.one", 2000),
            "set_receipt": lambda s: s.set_receipt("m1", "read"), "set_sender": lambda s: s.set_sender("m1", "a", "A"),
            "correct_to_outgoing": lambda s: s.correct_to_outgoing("m1", "sent"), "authorize_send": lambda s: s.authorize_send("m1"),
            "set_reaction": lambda s: s.set_reaction("m1", "self", "👍", state="queued"),
        }
        for number, (name, change) in enumerate(changes.items(), 2):
            with self.subTest(name):
                def refused():
                    with self.assertRaises(sqlite3.OperationalError): change(self.window)
                self.held(refused)
                self.assertFalse(self.window._connection.in_transaction)
                before = self.shown()
                self.arrives(f"m{number}", 1000 + number)
                self.assertEqual(self.shown(), [*before, f"m{number}"], "what arrives afterwards is shown")
                # The person's next message is taken at once.
                self.window.add("chat.one", "sent", direction="outgoing", state="queued", timestamp=1000 + number, uid=f"o{number}")

    def test_a_write_about_a_message_that_is_gone_keeps_nobody_out(self):
        with self.assertRaises(KeyError): self.window.update_state("gone", "sent")
        self.assertFalse(self.window._connection.in_transaction)
        self.arrives("m2", 1001)
        self.assertEqual(self.shown(), ["m1", "m2"])

    def test_another_writer_is_waited_for_once_more(self):
        with mock.patch.object(messages_backend, "WRITE_WAITS", (.1, 5)):
            locked, other = threading.Event(), sqlite3.connect(self.path, check_same_thread=False)
            other.execute("BEGIN IMMEDIATE")
            def free():
                locked.wait(); time.sleep(.4); other.rollback(); other.close()
            thread = threading.Thread(target=free); thread.start(); locked.set()
            started = time.monotonic()
            with self.assertLogs("luma.messages.store", "INFO") as log:
                self.window.set_draft("chat.one", "a private text")
            thread.join()
        self.assertGreater(time.monotonic() - started, .3)
        self.assertEqual(self.window.draft("chat.one"), "a private text")
        self.assertEqual(len(log.output), 1); self.assertNotIn("private", log.output[0])

    def test_the_waits_end_before_the_window_stops_waiting(self):
        self.assertLess(sum(WAITS), 10)

    def test_a_block_in_a_block_is_one_change(self):
        with self.assertRaises(RuntimeError), self.window.writing():
            self.window.set_draft("chat.one", "text")
            self.window.add("chat.one", "answer", direction="outgoing", state="queued")
            raise RuntimeError
        self.assertEqual((self.window.draft("chat.one"), self.shown()), ("", ["m1"]))

    def test_a_change_left_open_by_hand_is_dropped_and_said(self):
        self.window._connection.execute("UPDATE messages SET body='changed'")
        with self.assertLogs("luma.messages.store", "WARNING"): self.window.set_draft("chat.one", "text")
        self.assertEqual([m.body for m in self.window.thread("chat.one")], ["m1"])
        self.assertEqual(self.window.draft("chat.one"), "text")

    def test_the_phone_numbers_store_too(self):
        path = self.path.with_name("native.db")
        store, other = MessageStore(path), MessageStore(path)
        self.addCleanup(store.close); self.addCleanup(other.close)
        store.add("+12025550100", "one", direction="incoming", state="received", timestamp=1)
        other._connection.execute("BEGIN IMMEDIATE")
        with self.assertRaises(sqlite3.OperationalError): store.mark_read("+12025550100")
        other._connection.rollback()
        other.add("+12025550100", "two", direction="incoming", state="received", timestamp=2)
        self.assertEqual([m.body for m in store.thread("+12025550100")], ["one", "two"])


class Journal(unittest.TestCase):
    """The agent says why it refused, without anything a person wrote or whom to."""

    def test_the_reason_is_a_kind_and_a_line(self):
        try: raise KeyError("a private text")
        except KeyError as error: said = reason(error)
        self.assertRegex(said, r"^KeyError at messages_store_writes_unit\.py:\d+$")
        connection = sqlite3.connect(":memory:")
        try: connection.execute("SELECT private FROM text")
        except sqlite3.Error as error: self.assertRegex(reason(error), r"^SQLITE_ERROR at ")

    def test_the_request_is_named_by_its_operations_only(self):
        values = (ACCOUNT, "batch", request([["set_draft", request("chat.one", "a private text")], ["private", request()]], []))
        self.assertEqual(described("ApplicationStore", values), "batch set_draft ?")
        self.assertEqual(described("ApplicationStore", (ACCOUNT, "add", request("chat.one"))), "add")
        self.assertEqual(described("ApplicationStore", (ACCOUNT, "private", "{")), "?")
        self.assertEqual(described("ApplicationStore", (ACCOUNT, "batch", "{")), "batch")
        self.assertEqual(described("ApplicationInfo", ()), "ApplicationInfo")

    def test_the_agents_own_requests_recover(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(messages_backend, "WRITE_WAITS", (.05, .05)):
            path = Path(folder) / "messages.db"
            network = AccountStore(path)
            box = ApplicationMailbox.__new__(ApplicationMailbox)
            box.agent = SimpleNamespace(services={ACCOUNT: SimpleNamespace(store_path=path)})
            box.phones, box.stores, box.delivery_stores = None, {}, {}
            network.add("chat.one", "one", direction="incoming", state="received", timestamp=1, uid="m1")
            box.execute(ACCOUNT, "thread", request("chat.one"))
            network._connection.execute("BEGIN IMMEDIATE")
            with self.assertRaises(sqlite3.OperationalError): box.execute(ACCOUNT, "mark_received_read", request(["m1"]))
            network._connection.rollback()
            network.add("chat.one", "two", direction="incoming", state="received", timestamp=2, uid="m2")
            self.assertEqual(len(box.execute(ACCOUNT, "thread", request("chat.one"))), 2)
            box.execute(ACCOUNT, "add", request("chat.one", "answer", direction="outgoing", state="queued"))
            network.close(); box.stores[ACCOUNT].close()


if __name__ == "__main__":
    unittest.main()
