# SPDX-License-Identifier: Apache-2.0
"""OpenCode: the key, the person's models, answers, refusals and signing out."""
import json
import logging
import re
import socket
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from ari import audit, cloud, opencode, service

from opencode_server import KEY, OpenCodeServer, answer, listing, model, refusal
from own_server import stream
from test_own_server_service import Keyring

SHARE = Path(__file__).resolve().parents[2] / "src/luma-ari/data"
ASK = [{"role": "system", "content": "You are Ari."}, {"role": "user", "content": "Hello"}]
TOOLS = [{"type": "function", "function": {"name": "calculate", "description": "", "parameters": {"type": "object"}}}]


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.keyring = Keyring()
        self.use(patch.object(service.paths, "config_path", return_value=self.folder / "config.json"),
                 patch.object(service.paths, "share_dir", return_value=SHARE),
                 patch.object(audit.paths, "audit_path", return_value=self.folder / "audit.jsonl"),
                 patch.object(opencode, "_secret", return_value=(self.keyring, None)),
                 patch.object(service.cloud, "load_key", return_value=""))
        self.daemon = self.start()

    def use(self, *patchers):
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def serve(self, **kinds):
        server = OpenCodeServer(**kinds)
        server.__enter__()
        self.addCleanup(server.__exit__)
        self.use(patch.multiple(opencode, **server.addresses()))
        return server

    def start(self):
        daemon = service.Daemon.__new__(service.Daemon)
        daemon.config = service._load_config()
        daemon.catalogue, daemon.runtime, daemon.downloads, daemon.requests = [], Mock(), {}, {}
        daemon.hardware = SimpleNamespace(summary=lambda: "test computer", tier="small", as_dict=dict)
        daemon.opencode_ledger = cloud.Ledger(self.folder / "opencode-spending.json")
        return daemon

    def connect(self, **kinds):
        server = self.serve(**kinds)
        self.assertEqual(self.daemon.set_opencode_key(KEY), (True, "Connected."))
        return server

    def ask(self, identity, messages=ASK, tools=None):
        provider = self.daemon._model("opencode:" + identity)[0]
        provider.use_conversation("conversation-1")
        return provider, list(provider.chat(messages, tools))

    def error(self, identity, reply):
        server = self.connect(chat=lambda _request: reply)
        _provider, events = self.ask(identity)
        self.assertEqual([event["type"] for event in events], ["error"], events)
        self.assertNotIn(KEY, events[0]["message"])
        self.assertTrue(server.seen)
        return events[0]["message"]


class Key(Base):
    def test_a_key_of_another_service_or_none_is_named_without_asking_anyone(self):
        server = self.serve()
        for pasted, said in (("sk-or-v1-abcdefabcdef", "a key for OpenRouter"), ("sk-ant-abcdefabcdef", "a key for Anthropic"),
                             ("hello there", "doesn't look like an OpenCode key"), ("oc_sk_12", "isn't complete"),
                             ("oc_sk_0000 0000_abcdef", "isn't complete"), ("", "doesn't look like")):
            with self.subTest(pasted):
                ok, message = self.daemon.set_opencode_key(pasted)
                self.assertFalse(ok)
                self.assertIn(said, message)
        self.assertEqual((server.seen, self.keyring.items), ([], {}))

    def test_connecting_checks_the_key_with_the_list_and_keeps_it_only_in_the_keyring(self):
        with self.assertNoLogs(logging.getLogger(), "DEBUG"):
            server = self.connect()
        self.assertEqual([request["path"] for request in server.seen], ["/console/api/v1/models"])
        self.assertEqual(server.seen[0]["headers"]["User-Agent"], "Luma-Ari/0.1.0")
        self.assertEqual(list(self.keyring.items.values()), [KEY])
        for file in self.folder.iterdir():
            self.assertNotIn("madeUpForTests", file.read_text(), file.name)
        self.assertNotIn("madeUpForTests", self.daemon.models_json())

    def test_a_refused_key_is_not_kept_and_the_old_one_stays(self):
        self.connect()
        ok, message = self.daemon.set_opencode_key("oc_sk_111111111111_wrong_wrong")
        self.assertFalse(ok)
        self.assertIn("doesn't know that key", message)
        self.assertEqual(list(self.keyring.items.values()), [KEY])
        self.assertTrue(self.daemon.opencode_account()["connected"])

    def test_a_key_without_models_network_gone_and_nonsense(self):
        server = self.serve()
        for reply, said in (((403, {}, b"{}"), "may not use models"), ((429, {}, b"{}"), "busy"), ((500, {}, b"x"), "has a problem"),
                            ((200, {}, b"<html>"), "doesn't understand"), ((200, {}, b"[]"), "doesn't understand"),
                            ((200, {}, b"{}"), "no models Ari can use"), ((302, {"Location": "http://127.0.0.1:1/"}, b""), "has a problem")):
            with self.subTest(said):
                server.models = lambda _request, reply=reply: reply
                ok, message = self.daemon.set_opencode_key(KEY)
                self.assertFalse(ok)
                self.assertIn(said, message)
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            with patch.object(opencode, "LIST", f"http://127.0.0.1:{unused.getsockname()[1]}/v1/models"):
                self.assertIn("couldn't be reached", self.daemon.set_opencode_key(KEY)[1])
        self.assertEqual(self.keyring.items, {})

    def test_a_locked_keyring_is_said(self):
        self.serve()
        self.keyring.password_store_sync = Mock(side_effect=RuntimeError("locked"))
        self.assertEqual(self.daemon.set_opencode_key(KEY), (False, "The keyring didn't accept the key."))
        self.assertFalse(self.daemon.opencode_account()["connected"])


class Models(Base):
    def test_the_list_is_what_the_person_can_use_go_first_and_once(self):
        self.connect()
        account = self.daemon.opencode_account()
        self.assertEqual([row["id"] for row in account["models"]],
                         ["go/claude-haiku-5-5", "go/glm-5.3", "go/kimi-k3", "credit/claude-opus-5-6", "credit/gpt-6.1-sol", "credit/gpt-5"])
        self.assertEqual((account["workspace"], account["go"], account["model"]), ("Example Workshop", True, "go/claude-haiku-5-5"))
        notes = {row["id"]: (row["note"], row["expensive"]) for row in account["models"]}
        self.assertEqual(notes["go/kimi-k3"], ("In your Go plan", False))
        self.assertTrue(notes["credit/claude-opus-5-6"][1])
        self.assertRegex(notes["credit/gpt-6.1-sol"][0], "¢ a question")

    def test_free_models_belong_to_the_opencode_program(self):
        self.connect()
        self.assertFalse([row for row in self.daemon.opencode_account()["models"] if re.search("pickle|contributor|free", row["id"], re.I)])

    def test_without_the_suggestions_the_cheapest_comes_first(self):
        rows = opencode.parse({"opencode": {"models": {"dear": model("Dear", 5, 5), "cheap": model("Cheap", .1, .1)}}})
        self.assertEqual(opencode.suggestion(rows, SHARE / "cloud-models.json"), "credit/cheap")
        self.assertEqual(opencode.suggestion(rows, self.folder / "missing.json"), "credit/cheap")
        self.assertEqual(opencode.suggestion([]), "")

    def test_a_broken_list_breaks_nothing(self):
        for value in ({}, {"opencode": []}, {"opencode": {"models": {"a": None, "b": {}, "c": {"name": 1, "cost": [], "type": "chat"}}}},
                      {"opencode": {"models": {"../x": model("Path", 1, 1), "a b": model("Space", 1, 1), "é": model("Accent", 1, 1),
                                               "n": model("New\nline", 1, 1), "p": model("Negative", -1, 1), "s": model("Text", "1", 1)}}}):
            self.assertEqual([row for row in opencode.parse(value) if row["id"] != "credit/../x"], [])
        row = opencode.parse({"opencode": {"models": {"big": model("Big", 1, 1, context=float("inf"))}}})[0]
        self.assertEqual(row["context_window"], 0)

    def test_an_expensive_model_needs_a_yes(self):
        self.connect()
        self.assertEqual(self.daemon.set_opencode_model("credit/claude-opus-5-6", False), (False, "confirm-cost"))
        with self.assertRaisesRegex(LookupError, "costs a lot"):
            self.daemon._model("opencode:credit/claude-opus-5-6")
        self.assertEqual(self.daemon.set_opencode_model("credit/claude-opus-5-6", True), (True, ""))
        self.assertEqual(self.daemon.set_brain("opencode"), (True, ""))
        self.assertEqual(self.daemon._model()[1:3], ("Claude Opus 5.6", "through OpenCode"))
        self.assertFalse(self.daemon.set_opencode_model("credit/made-up", True)[0])

    def test_the_list_is_read_again_after_a_while_and_the_choice_follows_the_plan(self):
        server = self.connect()
        self.daemon.set_opencode_model("go/glm-5.3", False)
        self.daemon.opencode_json(False)
        self.assertEqual(len(server.seen), 1)
        self.daemon.config["opencode_checked"] = 0
        server.value["opencode"]["models"]["glm-5.3"] = server.value.pop("opencode-go")["models"]["glm-5.3"]
        account = json.loads(self.daemon.opencode_json(False))
        self.assertEqual((account["go"], account["model"]), (False, "credit/glm-5.3"))

    def test_a_key_that_stopped_working_is_said_and_no_network_changes_nothing(self):
        server = self.connect()
        server.models = lambda _request: (503, {}, b"")
        self.assertEqual(json.loads(self.daemon.opencode_json(True))["problem"], "")
        server.key = "another"
        account = json.loads(self.daemon.opencode_json(True))
        self.assertTrue(account["connected"] and account["problem"])
        server.key, server.models = KEY, lambda _request: (200, {}, json.dumps(listing()).encode())
        self.assertEqual(self.daemon.set_opencode_key(KEY)[0], True)
        self.assertEqual(self.daemon.opencode_account()["problem"], "")

    def test_everything_survives_a_restart(self):
        self.connect()
        self.daemon.set_opencode_model("credit/gpt-6.1-sol", False)
        self.daemon.set_brain("opencode")
        again = self.start()
        self.assertEqual(json.loads(again.models_json())["cloud_model"]["id"], "opencode:credit/gpt-6.1-sol")
        self.assertEqual(again._model_label(), "GPT-6.1 Sol through OpenCode")

    def test_signing_out_removes_the_key_the_list_and_every_use(self):
        self.connect()
        self.daemon.set_brain("opencode")
        self.daemon.config["task_models"] = {"code": "opencode:go/kimi-k3", "long": "own:other"}
        self.assertTrue(self.daemon.forget_opencode_key()[0])
        self.assertEqual((self.keyring.items, self.daemon.brain, self.daemon.config["task_models"]), ({}, "local", {"long": "own:other"}))
        saved = json.loads((self.folder / "config.json").read_text())
        self.assertFalse([key for key in saved if key.startswith("opencode")])
        self.assertFalse(self.daemon.opencode_account()["connected"])
        with self.assertRaisesRegex(LookupError, "Connect OpenCode"):
            self.daemon._model("opencode:go/kimi-k3")

    def test_signing_out_with_a_locked_keyring_changes_nothing(self):
        self.connect()
        self.keyring.password_clear_sync = Mock(side_effect=RuntimeError("locked"))
        self.assertFalse(self.daemon.forget_opencode_key()[0])
        self.assertTrue(self.daemon.opencode_account()["connected"])


class Answers(Base):
    def test_a_streamed_answer_in_the_plan_and_from_credit(self):
        server = self.connect()
        for identity, path in (("go/glm-5.3", "/inference/go/openai/v1/chat/completions"),
                               ("credit/gpt-6.1-sol", "/inference/openai/v1/chat/completions")):
            _provider, events = self.ask(identity)
            self.assertEqual("".join(event.get("text", "") for event in events), "Hello")
            self.assertNotIn("cost", [event["type"] for event in events])  # counted here, not with OpenRouter
            request = server.seen[-1]
            self.assertEqual((request["path"], request["body"]["model"]), (path, identity.split("/")[1]))
            self.assertEqual(request["headers"]["User-Agent"], "Luma-Ari/0.1.0")
            self.assertEqual(request["body"]["stream_options"], {"include_usage": True})
            self.assertEqual("temperature" in request["body"], identity == "go/glm-5.3")
        self.assertAlmostEqual(self.daemon.opencode_ledger.spent(), .004)
        self.assertEqual(self.daemon.opencode_account()["spent"], .004)

    def test_the_session_number_is_the_conversations_and_says_nothing_about_it(self):
        server = self.connect()
        first, second, third = (self.daemon._model("opencode:go/glm-5.3")[0] for _ in range(3))
        for provider, conversation in ((first, "one"), (second, "one"), (third, "two")):
            provider.use_conversation(conversation)
            list(provider.chat(ASK))
        numbers = [request["headers"]["x-opencode-session"] for request in server.seen[1:]]
        self.assertEqual(numbers[0], numbers[1])
        self.assertNotEqual(numbers[0], numbers[2])
        self.assertRegex(numbers[0], r"^ses_[0-9a-f]{32}$")

    def test_a_tool_call_and_the_thought_that_led_to_it(self):
        call = stream({"reasoning_content": "Multiply."},
                      {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "calculate", "arguments": '{"expres'}}]},
                      {"tool_calls": [{"index": 0, "function": {"arguments": 'sion": "17*23"}'}}]})
        server = self.connect(chat=lambda request: (200, {}, call) if request["body"]["messages"][-1]["role"] != "tool"
                              else answer({"content": "391"}))
        provider, events = self.ask("go/kimi-k3", tools=TOOLS)
        found = next(event for event in events if event["type"] == "tool_call")
        self.assertEqual((found["name"], found["arguments"]), ("calculate", {"expression": "17*23"}))
        lookup = {"role": "assistant", "content": None, "tool_calls": [{"id": "lookup", "type": "function", "function": {"name": "x", "arguments": "{}"}}]}
        made = {**lookup, "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": "calculate", "arguments": "{}"}}]}
        history = [*ASK, lookup, {"role": "tool", "tool_call_id": "lookup", "content": ""}, made, {"role": "tool", "tool_call_id": "call_1", "content": "391"}]
        self.assertEqual("".join(event.get("text", "") for event in provider.chat(history, TOOLS)), "391")
        sent = server.seen[-1]["body"]["messages"]
        self.assertEqual([message.get("reasoning_content") for message in sent], [None, None, "", None, "Multiply.", None])
        self.assertNotIn("reasoning_content", history[4])

    def test_refusals_in_plain_words(self):
        for identity, reply, said in (
                ("credit/gpt-6.1-sol", refusal(401, "authentication_error", "Invalid credential " + KEY), "Connect OpenCode again"),
                ("credit/gpt-6.1-sol", refusal(402, "CreditsError", "Insufficient balance"), "credit has run out"),
                ("credit/gpt-6.1-sol", refusal(401, "CreditsError", "No payment method. Add credits"), "credit has run out"),
                ("credit/gpt-6.1-sol", refusal(429, "rate_limit_error", "Slow down", Retry_After="3"), "is busy"),
                ("credit/gpt-6.1-sol", refusal(403, "BudgetError", "Member budget exceeded"), "spending limit"),
                ("credit/gpt-6.1-sol", refusal(403, "forbidden", "Model disabled"), "doesn't allow this model"),
                ("credit/gpt-6.1-sol", refusal(410, "gone", "Deprecated"), "doesn't have this model any more"),
                ("credit/gpt-6.1-sol", refusal(400, "invalid_request_error", "maximum context length is 8"), "more than the model can take"),
                ("credit/gpt-6.1-sol", refusal(503, "x", "<html>"), "has a problem with this model"),
                ("go/kimi-k3", refusal(429, "GoUsageLimitError", "5-hour usage limit reached", Retry_After="9000"),
                 "limit of your OpenCode Go plan. It opens again in about 3 hours."),
                ("go/kimi-k3", refusal(429, "rate_limit_error", "Slow down", Retry_After="3"), "is busy"),
                ("go/kimi-k3", (302, {"Location": "http://127.0.0.1:1/"}, b""), "answered with an error (302)")):
            with self.subTest(said):
                self.assertIn(said, self.error(identity, reply))

    def test_a_key_that_stops_working_during_a_chat_shows_in_models(self):
        self.error("credit/gpt-5", refusal(401, "authentication_error", "Invalid credential"))
        self.assertIn("Connect again", self.daemon.opencode_account()["problem"])

    def test_an_error_inside_the_answer(self):
        late = b'data: {"error": {"type": "GoUsageLimitError", "message": "Usage limit reached"}}\n\n'
        self.assertIn("limit of your OpenCode Go plan", self.error("go/kimi-k3", (200, {}, late)))
        self.assertIn("has a problem", self.error("credit/gpt-5", (200, {}, b'data: {"error": "' + KEY.encode() + b'"}\n\n')))

    def test_the_network_goes_away(self):
        server = self.connect()
        server.shutdown()
        server.server_close()
        message = self.ask("go/kimi-k3")[1][0]["message"]
        self.assertEqual(message, "OpenCode couldn't be reached. Check the connection.")


if __name__ == "__main__":
    unittest.main()
