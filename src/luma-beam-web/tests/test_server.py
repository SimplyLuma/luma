# SPDX-License-Identifier: MPL-2.0
"""The server and gateway in-process: static page, /beam/info, and a full join over
the WebSocket up to a signed offer from webrtcbin. Skipped without GStreamer's
webrtcbin and libsoup 3."""

import json
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tests.test_session import Browser

try:
    import gi

    gi.require_version("Gst", "1.0")
    gi.require_version("Soup", "3.0")
    from gi.repository import GLib, Gst, Soup

    Gst.init(None)
    HAVE_STACK = all(Gst.ElementFactory.find(name) for name in ("webrtcbin", "vp8enc", "opusenc", "nicesrc"))
except (ImportError, ValueError):
    HAVE_STACK = False

WEB = Path(__file__).resolve().parent.parent / "web"


@unittest.skipUnless(HAVE_STACK, "GStreamer webrtcbin/libnice/vp8enc or libsoup 3 missing")
class ServerTest(unittest.TestCase):
    def setUp(self):
        from luma_beam_web import gateway, server, session

        self.room = session.Room(sender_name="Test sender")
        self.gw = gateway.Gateway("test", "vp8enc", 320, 180, 15, 500)
        self.approvals = []
        self.web = server.WebServer(self.room, WEB, port=0, gateway=self.gw, log=lambda line: None,
                                    approve=lambda peer, done: (self.approvals.append(peer.name), done(True)))
        self.web.listen("127.0.0.1")
        self.gw.start()
        self.loop = GLib.MainLoop()
        self.http = Soup.Session()
        self.base = f"http://127.0.0.1:{self.web.port}"

    def run_loop(self, seconds):
        """Run the main loop until a callback quits it or `seconds` pass. The timeout
        is removed afterwards so it cannot end a later test's loop."""
        fired = []

        def expire():
            fired.append(True)
            self.loop.quit()
            return False

        source = GLib.timeout_add_seconds(seconds, expire)
        self.loop.run()
        if not fired:
            GLib.source_remove(source)

    def tearDown(self):
        self.gw.stop()
        self.web.server.disconnect()

    def request(self, path, method="GET", body=None):
        result = {}

        def fetch():
            request = urllib.request.Request(self.base + path, data=body, method=method)
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    result.update(status=response.status, headers=response.headers, body=response.read())
            except urllib.error.HTTPError as error:
                result.update(status=error.code, headers=error.headers, body=b"")
                error.close()
            GLib.idle_add(self.loop.quit)

        threading.Thread(target=fetch, daemon=True).start()
        self.loop.run()
        return result

    def test_hls_and_remote_need_the_token(self):
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, "index.m3u8").write_text("#EXTM3U\n")
            token = "t" * 32
            path = self.web.enable_hls(Path(directory), token)
            remote = []
            self.web.on_remote = remote.append
            ok = self.request(path)
            self.assertEqual(ok["status"], 200)
            self.assertEqual(ok["headers"]["Content-Type"], "application/vnd.apple.mpegurl")
            self.assertEqual(self.request(path.replace(token, "u" * 32))["status"], 404)
            self.assertEqual(self.request(f"/beam/hls/{token}/../../etc/passwd")["status"], 404)
            self.assertEqual(self.request(f"/beam/remote/{token}", "POST", b'{"key": "select"}')["status"], 204)
            self.assertEqual(self.request(f"/beam/remote/{token}", "POST", b'{"key": "power"}')["status"], 400)
            self.assertEqual(self.request(f"/beam/remote/{'u' * 32}", "POST", b'{"key": "up"}')["status"], 404)
            self.assertEqual(remote, [{"k": "remote", "key": "select"}])

    def get(self, path):
        """GET from a thread while the main loop serves (a synchronous Soup request
        on this thread would block the server)."""
        result = {}

        def fetch():
            request = urllib.request.Request(self.base + path)
            try:
                with urllib.request.urlopen(request, timeout=10) as response:
                    result.update(status=response.status, headers=response.headers, body=response.read())
            except urllib.error.HTTPError as error:
                result.update(status=error.code, headers=error.headers, body=b"")
            GLib.idle_add(self.loop.quit)

        threading.Thread(target=fetch, daemon=True).start()
        self.loop.run()
        return result

    def test_static_and_info(self):
        page = self.get("/")
        self.assertEqual(page["status"], 200)
        self.assertIn(b"<title>Beam</title>", page["body"])
        self.assertIn("default-src 'self'", page["headers"]["Content-Security-Policy"])
        script = self.get("/beam-crypto.mjs")
        self.assertTrue(script["headers"]["Content-Type"].startswith("text/javascript"))
        info = json.loads(self.get("/beam/info")["body"])
        self.assertEqual(info["name"], "Test sender")
        self.assertNotIn("code", json.dumps(info))
        self.assertEqual(self.get("/server.py")["status"], 404)

    def test_join_reaches_signed_offer(self):
        browser = Browser(self.room.code)
        seen = {}

        def connected(session, result):
            ws = session.websocket_connect_finish(result)
            seen["ws"] = ws

            def on_message(_ws, _kind, data):
                message = json.loads(data.get_data())
                seen.setdefault("kinds", []).append(message["t"])
                if message["t"] == "welcome":
                    ws.send_text(json.dumps(browser.hello(message)))
                elif message["t"] == "spake":
                    ws.send_text(json.dumps(browser.confirm(message)))
                elif message["t"] == "offer":
                    seen["offer"] = message
                    seen["verified"] = browser.verify(message)
                    self.loop.quit()
                elif message["t"] == "bye":
                    self.loop.quit()

            ws.connect("message", on_message)

        msg = Soup.Message.new("GET", f"ws://127.0.0.1:{self.web.port}/beam/ws")
        self.http.websocket_connect_async(msg, None, None, GLib.PRIORITY_DEFAULT, None, connected)
        self.run_loop(90)
        self.assertEqual(seen.get("kinds", [])[:4], ["welcome", "spake", "waiting", "allow"], seen.get("kinds"))
        self.assertTrue(browser.ok)
        self.assertTrue(seen.get("verified"), seen.get("kinds"))
        sdp = seen["offer"]["sdp"]
        self.assertIn("m=video", sdp)
        self.assertIn("VP8/90000", sdp)
        self.assertIn("m=audio", sdp)
        self.assertIn("m=application", sdp)
        self.assertIn("a=fingerprint:sha-256", sdp)
        self.assertEqual(self.approvals, ["Test browser"])
        seen["ws"].close(Soup.WebsocketCloseCode.NORMAL, None)

    def test_foreign_origin_refused(self):
        refused = {}

        def connected(session, result):
            try:
                ws = session.websocket_connect_finish(result)
                ws.connect("closed", lambda w: (refused.setdefault("code", w.get_close_code()), self.loop.quit()))
            except GLib.Error as error:
                refused["error"] = error.message
                self.loop.quit()

        msg = Soup.Message.new("GET", f"ws://127.0.0.1:{self.web.port}/beam/ws")
        self.http.websocket_connect_async(msg, "http://evil.example", None, GLib.PRIORITY_DEFAULT, None, connected)
        self.run_loop(30)
        self.assertTrue(refused.get("code") == Soup.WebsocketCloseCode.POLICY_VIOLATION or "error" in refused, refused)


if __name__ == "__main__":
    unittest.main()
