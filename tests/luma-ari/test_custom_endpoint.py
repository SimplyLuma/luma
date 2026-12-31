# SPDX-License-Identifier: Apache-2.0
"""The rules for a server the person added, against real sockets on this computer."""
import json
import socket
import unittest
from unittest.mock import patch

from ari import custom_endpoint
from ari.providers import OpenAICompatible, OwnServer as Provider

from own_server import OwnServer, stream

KEY = "fake-test-key-123456"
PUBLIC = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80))]


def chat(server, key=KEY, model="test-chat", **options):
    provider = Provider(server.url + "/v1", key, model, allow_remote=False)
    return list(provider.chat([{"role": "user", "content": "hi"}], **options))


class Address(unittest.TestCase):
    def test_normalise_url_accepts_base_or_chat_completions_url(self):
        for given, wanted in {
                "https://example.test": "https://example.test/v1",
                "https://example.test/v1": "https://example.test/v1",
                "https://example.test/v1/": "https://example.test/v1",
                "https://example.test/v1/chat/completions": "https://example.test/v1",
                "https://example.test/v1/models": "https://example.test/v1",
                "https://example.test/api/chat/completions": "https://example.test/api",
                "https://example.test/openai": "https://example.test/openai/v1",
                "localhost:11434": "http://localhost:11434/v1",
                "127.0.0.1:1234/v1": "http://127.0.0.1:1234/v1",
                "http://0.0.0.0:8080": "http://127.0.0.1:8080/v1",
                "http://[::1]:8080": "http://[::1]:8080/v1",
                "192.168.1.20:11434": "http://192.168.1.20:11434/v1"}.items():
            self.assertEqual(custom_endpoint.normalise_url(given), wanted, given)

    def test_a_bare_public_name_means_https(self):
        with patch("ari.custom_endpoint.socket.getaddrinfo", return_value=PUBLIC):
            self.assertEqual(custom_endpoint.normalise_url("example.test"), "https://example.test/v1")

    def test_other_schemes_credentials_and_noise_are_refused(self):
        for value in ("", "ftp://example.test", "file:///etc/passwd", "https://me:pass@example.test", "http://a b", "http://",
                      "http://x\r\nHost: y", "https://example.test:99999"):
            with self.assertRaises(custom_endpoint.EndpointError, msg=value):
                custom_endpoint.normalise_url(value)

    def test_local_addresses(self):
        for address in ("127.0.0.1", "::1", "10.1.2.3", "172.16.0.1", "172.31.9.9", "192.168.0.9", "fd00::1", "fe80::1%eth0",
                        "169.254.1.1", "::ffff:192.168.1.2"):
            self.assertTrue(custom_endpoint.is_local(address), address)
        for address in ("8.8.8.8", "172.32.0.1", "100.64.0.1", "2001:4860::8888", "::ffff:8.8.8.8", "64:ff9b::808:808", "0.0.0.0", "nonsense"):
            self.assertFalse(custom_endpoint.is_local(address), address)


class Connection(unittest.TestCase):
    def test_http_to_a_public_address_is_refused_before_connecting(self):
        with patch("ari.custom_endpoint.socket.getaddrinfo", return_value=PUBLIC), \
                patch("ari.custom_endpoint.socket.socket", side_effect=AssertionError("connected")):
            with self.assertRaises(custom_endpoint.EndpointError) as refused:
                custom_endpoint.discover("http://printer.local/v1", KEY)  # the name decides nothing
            events = list(Provider("http://printer.local/v1", KEY, "m", allow_remote=True).chat([]))
        self.assertEqual(str(refused.exception), custom_endpoint.PLAIN_REFUSED)
        self.assertEqual(events, [{"type": "error", "message": custom_endpoint.PLAIN_REFUSED}])

    def test_the_connected_peer_decides_not_the_lookup(self):
        with OwnServer() as server, patch("ari.custom_endpoint.is_local", side_effect=[True, False]):
            with self.assertRaises(custom_endpoint.EndpointError) as refused:
                custom_endpoint.discover(server.url + "/v1", KEY)
        self.assertEqual(str(refused.exception), custom_endpoint.PLAIN_REFUSED)
        self.assertEqual(server.seen, [])

    def test_a_local_server_that_moved_outside_needs_agreement(self):
        with patch("ari.custom_endpoint.socket.getaddrinfo", return_value=PUBLIC), \
                patch("ari.custom_endpoint.socket.socket", side_effect=AssertionError("connected")):
            events = list(Provider("https://home.example.test/v1", KEY, "m", allow_remote=False).chat([]))
        self.assertEqual(events, [{"type": "error", "message": custom_endpoint.OUTSIDE}])

    def test_environment_proxy_never_sees_the_key(self):
        with OwnServer() as proxy, OwnServer() as server, \
                patch.dict("os.environ", {"http_proxy": proxy.url, "HTTP_PROXY": proxy.url, "no_proxy": ""}):
            custom_endpoint.discover(server.url + "/v1", KEY)
            chat(server)
        self.assertEqual((len(proxy.seen), len(server.seen)), (0, 2))

    def test_redirects_are_refused_for_models_and_chat(self):
        with OwnServer() as other:
            def away(_request):
                return 307, {"Location": other.url + "/v1/models"}, b""
            with OwnServer(models=away, chat=away) as server:
                with self.assertRaises(custom_endpoint.EndpointError) as refused:
                    custom_endpoint.discover(server.url + "/v1", KEY)
                events = chat(server)
        self.assertEqual(str(refused.exception), custom_endpoint.REDIRECTED)
        self.assertEqual(events, [{"type": "error", "message": custom_endpoint.REDIRECTED}])
        self.assertEqual(other.seen, [])

    def test_the_shared_adapter_does_not_follow_redirects_with_a_key(self):
        with OwnServer() as other, OwnServer(chat=lambda _r: (302, {"Location": other.url + "/v1/models"}, b"")) as server:
            events = list(OpenAICompatible(server.url + "/v1", KEY, "m").chat([]))
        self.assertEqual([event["type"] for event in events], ["error"])
        self.assertEqual(other.seen, [])


class Key(unittest.TestCase):
    def test_a_server_without_a_key_gets_no_authorization_header(self):
        with OwnServer() as server:
            found = custom_endpoint.discover(server.url + "/v1", "")
            events = chat(server, key="")
        self.assertEqual([row["id"] for row in found.models], ["test-chat", "test-small", "test-embed"])
        self.assertEqual(found.models[0]["context_window"], 0)
        self.assertTrue(found.local)
        self.assertEqual([request["key"] for request in server.seen], [None, None])
        self.assertEqual("".join(event.get("text", "") for event in events), "Hello")

    def test_a_refused_key_is_never_in_the_message(self):
        quoted = lambda _r: (200, {}, f'data: {json.dumps({"error": {"message": "Incorrect key " + KEY}})}\n\n'.encode())
        with OwnServer(key="other") as server, OwnServer(chat=quoted) as quoting:
            with self.assertRaises(custom_endpoint.EndpointError) as refused:
                custom_endpoint.discover(server.url + "/v1", KEY)
            events = chat(server) + chat(quoting) + list(OpenAICompatible(quoting.url + "/v1", KEY, "m").chat([]))
        self.assertEqual(len(events), 3)
        self.assertNotIn(KEY, str(refused.exception) + json.dumps(events))

    def test_a_key_that_cannot_be_a_header_is_refused_without_quoting_it(self):
        with self.assertRaises(custom_endpoint.EndpointError) as refused:
            custom_endpoint.check_key("fake\r\nX-Other: 1")
        self.assertNotIn("fake", str(refused.exception))


class Bounds(unittest.TestCase):
    def test_too_much_too_slow_and_odd_model_lists(self):
        endless = lambda _r: (200, {}, (b" " * 65536 for _ in range(200)))
        with OwnServer(models=endless) as server, self.assertRaisesRegex(custom_endpoint.EndpointError, "too large"):
            custom_endpoint.discover(server.url + "/v1", "")
        with OwnServer() as server, patch.object(custom_endpoint, "LIST_DEADLINE", -1), \
                self.assertRaisesRegex(custom_endpoint.EndpointError, "too long"):
            custom_endpoint.discover(server.url + "/v1", "")
        for body in (b"<html>", b"null", b"7", b'{"data": 7}', b'{"data": [null, 3, {"id": 4}, {"id": ""}]}', b"[" * 100000):
            with OwnServer(models=lambda _r, body=body: (200, {}, body)) as server, self.assertRaises(custom_endpoint.EndpointError):
                custom_endpoint.discover(server.url + "/v1", "")
        many = [{"id": f"m{n}", "name": ["odd"]} for n in range(2000)] + [{"id": "x" * 5000}]
        self.assertEqual(len(custom_endpoint.parse_models({"data": many})), custom_endpoint.MAX_MODELS)
        self.assertEqual(custom_endpoint.parse_models({"models": [{"model": "a"}, {"model": "a"}]}),
                         [{"id": "a", "name": "a", "context_window": 0, "max_output_tokens": 0}])

    def test_odd_chunks_do_not_break_an_answer(self):
        odd = [b"data: 7\n\n", b"data: [1]\n\n", b'data: {"choices": null, "usage": []}\n\n', b'data: {"choices": [null, {"delta": 3}]}\n\n',
               b'data: {"choices": [{"delta": {"content": ["x"], "tool_calls": [null, {"function": null}]}}]}\n\n', b": ping\n\n"]
        with OwnServer(chat=lambda _r: (200, {}, [*odd, stream({"content": "ok"})])) as server:
            events = chat(server)
        self.assertEqual([event["text"] for event in events if event["type"] == "text"], ["ok"])

    def test_model_metadata_is_preserved_and_reasoning_is_streamed(self):
        models = {"data": [{"id": "thinking", "name": "Thinking", "context_length": 32768,
                             "max_output_tokens": 4096}]}
        with OwnServer(models=lambda _r: (200, {}, json.dumps(models).encode()),
                       chat=lambda _r: (200, {}, stream({"reasoning_content": "plan "}, {"content": "answer"}))) as server:
            found = custom_endpoint.discover(server.url + "/v1", "")
            events = chat(server, key="", model="thinking")
        self.assertEqual(found.models[0]["context_window"], 32768)
        self.assertEqual(found.models[0]["max_output_tokens"], 4096)
        self.assertIn({"type": "reasoning", "text": "plan "}, events)

    def test_custom_limits_bound_request_and_context(self):
        with OwnServer(chat=lambda request: (200, {}, stream({"content": "ok"}))) as server:
            provider = Provider(server.url + "/v1", KEY, "test-chat", allow_remote=False)
            provider.context_window = 20
            provider.max_output_tokens = 3
            list(provider.chat([{"role": "system", "content": "system"},
                                {"role": "user", "content": "old " * 20},
                                {"role": "user", "content": "new"}], max_tokens=800))
        self.assertEqual(server.seen[-1]["body"]["max_tokens"], 3)
        self.assertEqual([item["content"] for item in server.seen[-1]["body"]["messages"]], ["system", "new"])

    def test_the_limits_each_server_really_reports(self):
        for row, limits in (
                ({"object": "model", "created": 1, "owned_by": "library"}, (0, 0)),                              # Ollama
                ({"max_model_len": 8192, "root": "x"}, (8192, 0)),                                               # vLLM
                ({"meta": {"n_ctx": 4096, "n_ctx_train": 262144}}, (4096, 0)),                                   # llama.cpp
                ({"meta": {"n_ctx_train": 262144}}, (0, 0)), ({"meta": None}, (0, 0)),                           # an older one, loading
                ({"max_context_length": 131072, "loaded_context_length": 4096}, (4096, 0)),                      # LM Studio
                ({"context_length": 200000, "top_provider": {"context_length": 128000, "max_completion_tokens": None}}, (128000, 0)),
                ({"context_length": 200000, "top_provider": {"max_completion_tokens": 64000}}, (200000, 64000))):  # OpenRouter
            found = custom_endpoint.parse_models({"data": [{"id": "m", **row}]})[0]
            self.assertEqual((found["context_window"], found["max_output_tokens"]), limits, row)

    def test_numbers_that_are_no_limit_are_unknown(self):
        odd = '[0, -1, true, null, 1.5, 1e400, NaN, "x", "", "-5", "\u00b2", 99999999999, "%s", [], {}]' % ("9" * 5000)
        for value in json.loads(odd):
            self.assertEqual(custom_endpoint.token_limit(value), 0, str(value)[:20])
        self.assertEqual(custom_endpoint.token_limit("4096"), 4096)
        body = b'{"data": [{"id": "m", "context_length": 1e400, "max_tokens": -1, "meta": [], "top_provider": "x"}]}'
        with OwnServer(models=lambda _r: (200, {}, body)) as server:
            self.assertEqual(custom_endpoint.discover(server.url + "/v1", "").models,
                             [{"id": "m", "name": "m", "context_window": 0, "max_output_tokens": 0}])

    def request(self, messages, tools=None, wanted=8000, **limits):
        """What the server is sent for these limits."""
        with OwnServer() as server:
            provider = Provider(server.url + "/v1", "", "m", allow_remote=False)
            for name, value in limits.items():
                setattr(provider, name, value)
            list(provider.chat(messages, tools, max_tokens=wanted))
        return server.seen[-1]["body"]

    def test_a_long_chat_keeps_the_request_and_its_tool_results(self):
        system = {"role": "system", "content": "s" * 3000}
        past = [{"role": role, "content": f"{n} " + "o" * 900} for n in range(20) for role in ("user", "assistant")]
        turn = [{"role": "user", "content": "now"},
                {"role": "assistant", "content": None, "tool_calls": [{"id": "1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "1", "content": "r" * 1200}]
        tools = [{"type": "function", "function": {"name": "f", "description": "d" * 1500, "parameters": {}}}]
        sent = self.request([system, *past, *turn], tools, context_window=8192)
        self.assertEqual(([sent["messages"][0]], sent["messages"][-3:]), ([system], turn))
        kept = sent["messages"][1:-3]
        self.assertTrue(kept and kept == past[-len(kept):], "the newest turns stay")
        self.assertEqual(kept[0]["role"], "user")
        self.assertGreaterEqual(sent["max_tokens"], 2048)
        self.assertLessEqual(len(json.dumps([sent["messages"], sent["tools"]])) // 3 + sent["max_tokens"], 8192)
        # Never less than the request, however small the context; the server says so if it's too much.
        self.assertEqual(self.request([system, *past, *turn], tools, context_window=2048)["messages"], [system, *turn])
        # Room enough, or an unknown context: nothing changes.
        for window in (0, 1_000_000):
            sent = self.request([system, *past, *turn], tools, context_window=window)
            self.assertEqual((sent["messages"], sent["max_tokens"]), ([system, *past, *turn], 8000))

    def test_the_longest_answer(self):
        ask = [{"role": "user", "content": "hi"}]
        for limits, sent in (({}, 8000), ({"max_output_tokens": 4096}, 4096), ({"max_output_tokens": 64000}, 8000),
                             ({"max_output_tokens": 32000, "output_chosen": True}, 32000),
                             ({"max_output_tokens": 32000, "output_chosen": True, "context_window": 16384}, 16384 - 11)):
            self.assertAlmostEqual(self.request(ask, **limits)["max_tokens"], sent, delta=5, msg=str(limits))

    def test_a_thought_sent_under_two_names_is_one_thought(self):
        with OwnServer(chat=lambda _r: (200, {}, stream({"reasoning": "hm", "reasoning_content": "hm"}, {"reasoning": ["x"]},
                                                        {"content": "ok"}))) as server:
            events = chat(server)
        self.assertEqual([event["text"] for event in events if event["type"] == "reasoning"], ["hm"])

    def test_thinking_that_used_up_the_answer_says_so(self):
        cut = b'data: {"choices": [{"delta": {"reasoning": "hm"}, "finish_reason": null}]}\n\n' \
              b'data: {"choices": [{"delta": {}, "finish_reason": "length"}]}\n\ndata: [DONE]\n\n'
        with OwnServer(chat=lambda _r: (200, {}, cut)) as server:
            self.assertRegex(chat(server)[-1]["message"], "longest answer before it said anything")

    def test_a_chat_the_model_cannot_hold_says_so(self):
        for words in ("the request exceeds the available context size, try increasing it",
                      "This model's maximum context length is 8192 tokens. However, you requested 9000 tokens (1000 of tool input)."):
            with OwnServer(chat=lambda _r, words=words: (400, {}, json.dumps({"error": {"message": words}}).encode())) as server:
                self.assertRegex(chat(server)[-1]["message"], "more than the model can hold")

    def test_an_endless_answer_is_stopped(self):
        endless = lambda _r: (200, {}, (b"data: " + b"x" * 65536 for _ in range(400)))
        with OwnServer(chat=endless) as server:
            events = chat(server)
        self.assertEqual(events, [{"type": "error", "message": "The model's answer was too long, so I stopped it."}])

    def test_tool_call_pieces_join(self):
        pieces = stream({"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "look", "arguments": '{"a"'}}]},
                        {"tool_calls": [{"index": 0, "function": {"arguments": ": 1}"}}]})
        with OwnServer(chat=lambda _r: (200, {}, pieces)) as server:
            events = chat(server, tools=[{"type": "function"}])
        self.assertIn({"type": "tool_call", "id": "c1", "name": "look", "arguments": {"a": 1}}, events)

    def test_a_model_without_tools_is_explained(self):
        with OwnServer(chat=lambda _r: (400, {}, b'{"error": {"message": "test-chat does not support tools"}}')) as server:
            self.assertIn("can't use Ari's tools", chat(server)[0]["message"])


if __name__ == "__main__":
    unittest.main()
