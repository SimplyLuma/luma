# SPDX-License-Identifier: Apache-2.0
"""Every change to the message store ends its transaction, whatever happens in it, and a send ends with it."""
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
from prairie_apps import messages_app_rpc, messages_backend  # noqa: E402
from prairie_apps.messages_accounts import AccountStore  # noqa: E402
from prairie_apps.messages_app_client import ApplicationStore  # noqa: E402
from prairie_apps.messages_app_rpc import ApplicationMailbox, described, reason, request  # noqa: E402
from prairie_apps.messages_backend import MessageStore  # noqa: E402
from prairie_apps.phone_backend import CallStore  # noqa: E402

WAITS = messages_backend.WRITE_WAITS
LIMIT = messages_app_rpc.SEND_SECONDS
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
        files = [*(ROOT / "prairie_apps").glob("messages*.py"), ROOT / "bin/prairie-messages-daemon",
                 ROOT / "prairie_apps/phone_backend.py", ROOT / "bin/prairie-phone-daemon"]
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

    def test_the_call_history_too(self):
        path = self.path.with_name("calls.db")
        store, other = CallStore(path), CallStore(path)
        self.addCleanup(store.close); self.addCleanup(other.close)
        store.add("+12025550100", direction="incoming", started=1, uid="one")
        changes = {"add": lambda: store.add("+12025550100", direction="outgoing"), "finish": lambda: store.finish("one", duration=1, outcome="completed"),
                   "delete": lambda: store.delete("one"), "delete_address": lambda: store.delete_address("+12025550100")}
        for number, (name, change) in enumerate(changes.items(), 2):
            with self.subTest(name):
                other._connection.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError): change()
                other._connection.rollback()
                self.assertFalse(store._connection.in_transaction)
                other.add("+12025550100", direction="incoming", started=number, uid=name)
                self.assertEqual(len(store.list()), number, "the next call is shown")
        # Found nothing to change: nothing stays open that would keep the next call out.
        self.assertFalse(store.finish("gone", duration=1, outcome="completed")); self.assertFalse(store.delete("gone"))
        other.add("+12025550100", direction="incoming", started=9)


class Late(unittest.TestCase):
    """A send the window has given up on (it waits ten seconds) is still in the person's field: it isn't taken any more."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "messages.db"
        self.network = AccountStore(self.path); self.addCleanup(self.network.close)
        self.network.add("chat.one", "one", direction="incoming", state="received", timestamp=1, uid="m1")
        self.network.set_draft("chat.one", "answer")
        # The times of the real thing, a tenth and less of them: one wait .4 + .2 for 5 + 3, .7 for 9.
        for change in (mock.patch.object(messages_backend, "WRITE_WAITS", (.4, .2)), mock.patch.object(messages_app_rpc, "SEND_SECONDS", .7)):
            change.start(); self.addCleanup(change.stop)
        agent = SimpleNamespace(services={ACCOUNT: SimpleNamespace(store_path=self.path)}, _schedule_idle_exit=lambda: None)
        self.box = ApplicationMailbox(agent)
        self.addCleanup(self.box.transport_worker.shutdown); self.addCleanup(self.box.worker.shutdown)
        self.addCleanup(lambda: self.box.worker.submit(lambda: [store.close() for store in self.box.stores.values()]).result())
        self.answers = []

    def ask(self, operation, *arguments, **options):
        """A request as the window's connection brings it: call(), the one worker, the answer."""
        done, answers = threading.Event(), self.answers
        class Invocation:
            def return_value(self, value): answers.append((operation, "done", value.unpack()[0])); done.set()
            def return_dbus_error(self, name, _text): answers.append((operation, name.rsplit(".", 1)[1], "")); done.set()
        parameters = SimpleNamespace(unpack=lambda: (ACCOUNT, operation, request(*arguments, **options)))
        with mock.patch.object(ApplicationMailbox, "authenticate"):
            self.box.call(None, ":1.42", "ApplicationStore", parameters, Invocation())
            return done

    def send(self):
        """What Send asks for (messages_app_client.add_and_authorize)."""
        def write(_account, writes):
            self.asked = self.ask("batch", [list(item) for item in writes], [])
            raise EOFError  # the answer comes later
        with mock.patch.object(ApplicationStore, "__init__", lambda store, client, account: store.__dict__.update(client=client, account=account)):
            with self.assertRaises(EOFError): ApplicationStore(SimpleNamespace(write=write), ACCOUNT).add_and_authorize("chat.one", "answer")
        return self.asked

    def busy(self, seconds, *asked):
        """Ask while another writer keeps the store for so long; the answers."""
        other = sqlite3.connect(self.path, check_same_thread=False); other.execute("BEGIN IMMEDIATE")
        with mock.patch.object(ApplicationMailbox, "authenticate"), mock.patch.object(messages_app_rpc.GLib, "idle_add", lambda call, *rest: call(*rest)):
            waiting = [ask() for ask in asked]
            time.sleep(seconds); other.rollback(); other.close()
            for event in waiting: self.assertTrue(event.wait(5))
        return [(name, how) for name, how, _value in self.answers]

    def kept(self):
        """What is in the store of a send: its texts, those that may go out, and the draft."""
        return ([m.body for m in self.network.thread("chat.one") if m.direction == "outgoing"],
                self.network._connection.execute("SELECT COUNT(*) FROM send_tokens").fetchone()[0], self.network.draft("chat.one"))

    def test_waits_in_a_row_come_to_more_than_the_window_waits(self):
        """Marking read waits its whole time, and the send behind it gets the store: too late."""
        with self.assertLogs("luma.messages.mailbox", "WARNING") as log:
            answers = self.busy(.75, lambda: self.ask("mark_received_read", ["m1"]), self.send)
        self.assertEqual(answers, [("mark_received_read", "Failed"), ("batch", "Failed")])
        self.assertEqual(self.kept(), ([], 0, "answer"), "nothing of it is left to go out, and the draft is")
        self.assertNotIn("chat.one", "".join(log.output))
        # The person sends again: taken at once, and once.
        self.assertEqual(self.busy(0, self.send)[-1], ("batch", "done"))
        self.assertEqual(self.kept(), (["answer"], 1, ""))

    def test_a_store_that_stays_busy_refuses_the_send_and_takes_the_next(self):
        with self.assertLogs("luma.messages.mailbox", "WARNING"): self.assertEqual(self.busy(.8, self.send), [("batch", "Failed")])
        self.assertEqual(self.kept(), ([], 0, "answer"))
        self.assertEqual(self.busy(0, self.send)[-1], ("batch", "done"))
        self.assertEqual(self.kept(), (["answer"], 1, ""))

    def test_a_send_that_waited_within_its_time_is_taken(self):
        self.assertEqual(self.busy(.3, self.send), [("batch", "done")])
        self.assertEqual(self.kept(), (["answer"], 1, ""))

    def test_a_window_that_asks_one_by_one_gets_no_late_authorization(self):
        """The windows installed before a batch: the message without its authorization is never sent by itself."""
        self.network.add("chat.one", "answer", direction="outgoing", state="sending", uid="o1")
        with self.assertLogs("luma.messages.mailbox", "WARNING"):
            answers = self.busy(.75, lambda: self.ask("mark_received_read", ["m1"]), lambda: self.ask("authorize_send", "o1"))
        self.assertEqual(answers[-1], ("authorize_send", "Failed"))
        self.assertIsNone(self.network.authorized_token("o1"))

    def test_the_limit_is_less_than_the_window_waits(self):
        self.assertLess(LIMIT, 10)
        self.assertGreater(LIMIT, sum(WAITS), "one whole wait still ends in a send")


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
