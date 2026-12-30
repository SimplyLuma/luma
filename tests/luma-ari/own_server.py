# SPDX-License-Identifier: Apache-2.0
"""A small OpenAI-compatible server on this computer, for tests. Fake keys only."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = {"object": "list", "data": [{"id": "test-embed", "object": "model"}, {"id": "test-chat", "object": "model"},
                                     {"id": "test-small", "object": "model"}]}


def stream(*deltas):
    lines = [json.dumps({"choices": [{"index": 0, "delta": delta}]}) for delta in deltas]
    return "".join(f"data: {line}\n\n" for line in [*lines, "[DONE]"]).encode()


class OwnServer(ThreadingHTTPServer):
    """`models` and `chat` answer with (status, headers, body); every request is kept in `seen`."""
    daemon_threads = True

    def __init__(self, *, key="", models=None, chat=None, tls=None):
        super().__init__(("127.0.0.1", 0), Handler)
        self.key, self.seen = key, []
        self.models = models or (lambda _request: (200, {}, json.dumps(MODELS).encode()))
        self.chat = chat or (lambda _request: (200, {}, stream({"content": "Hel"}, {"content": "lo"})))
        if tls:
            self.socket = tls.wrap_socket(self.socket, server_side=True)
        self.address = f"127.0.0.1:{self.server_port}"
        self.url = f"{'https' if tls else 'http'}://{self.address}"

    def handle_error(self, *_args):  # a client that refuses to go on is what some tests want
        pass

    def __enter__(self):
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        return self

    def __exit__(self, *_exc):
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def answer(self, body=None):
        request = {"path": self.path, "key": self.headers.get("Authorization"), "body": body,
                   "headers": self.headers}
        self.server.seen.append(request)
        if self.server.key and request["key"] != "Bearer " + self.server.key:
            status, headers, reply = 401, {}, json.dumps({"error": {"message": f"Bad key {request['key']}"}}).encode()
        elif self.path.endswith("/v1/models") and body is None:
            status, headers, reply = self.server.models(request)
        elif self.path.endswith("/v1/chat/completions") and body is not None:
            status, headers, reply = self.server.chat(request)
        else:
            status, headers, reply = 404, {}, b"{}"
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        for piece in [reply] if isinstance(reply, bytes) else reply:
            self.wfile.write(piece)
            self.wfile.flush()

    def do_GET(self):
        self.answer()

    def do_POST(self):
        self.answer(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
