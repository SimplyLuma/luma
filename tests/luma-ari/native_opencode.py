# SPDX-License-Identifier: Apache-2.0
"""OpenCode end to end: real app, bus, service, keyring and tools; a server on this computer that behaves like theirs.

Run with ARI_NATIVE_TEST=tests/luma-ari/native_opencode.py run-chatgpt-native.sh. ARI_OPENCODE_CAPTURE keeps
pictures, dark ones with LUMA_APPKIT_FIXED_DARK=1. No account and no real key: the browser is never opened.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from opencode_server import KEY, OpenCodeServer, answer, refusal
from own_server import stream

WRONG = "oc_sk_111111111111_wrong_wrong_wrong"


def daemon():
    from ari import cloud, opencode, service
    service.TOOL_SERVERS = ("answers",)
    cloud.load_key = lambda: ""
    cloud.catalogue = lambda **_kwargs: []
    for name, value in json.loads(os.environ["ARI_OPENCODE_TEST"]).items():
        setattr(opencode, name, value)
    service.Daemon().run()


def answers(request):
    messages = request["body"]["messages"]
    if "poem" in messages[-1]["content"]:
        return refusal(429, "GoUsageLimitError", "5-hour usage limit reached", Retry_After="9000")
    if messages[-1]["role"] == "tool":
        assert "391" in messages[-1]["content"], messages[-1]
        return answer({"content": "17 × 23 "}, {"content": "is 391."}, source="go")
    assert any(tool["function"]["name"] == "calculate" for tool in request["body"]["tools"])
    return 200, {}, stream({"reasoning_content": "That is 17 times 23. "},
                           {"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "calculate", "arguments": '{"expression": "17 * 23"}'}}]})


class Walk:
    """The person's way through the window."""

    def __init__(self, open_window, stored, settings, folder=os.environ.get("ARI_OPENCODE_CAPTURE")):
        self.open_window, self.stored, self.settings, self.folder = open_window, stored, settings, folder

    def settle(self, predicate, what, seconds=20):
        from gi.repository import GLib
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError("Not reached: " + what)

    def pause(self, seconds):
        end = time.monotonic() + seconds
        self.settle(lambda: time.monotonic() > end, "time", seconds + 5)

    def descendants(self, widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from self.descendants(child)
            child = child.get_next_sibling()

    def named(self, name):
        return next((item for item in self.descendants(self.window)
                     if item.get_mapped() and name in (item.get_name(), item.get_name().removeprefix("ari-"))), None)

    def labels(self):
        from gi.repository import Gtk
        return " | ".join(item.get_label() for item in self.descendants(self.window) if isinstance(item, Gtk.Label) and item.get_mapped())

    def click(self, name):
        self.settle(lambda: self.named(name) is not None and self.named(name).get_sensitive(), name)
        self.named(name).emit("clicked")

    def capture(self, name):
        if not self.folder:
            return
        from gi.repository import Graphene, Gtk
        self.pause(.9)
        window, snapshot = self.window, Gtk.Snapshot()
        width, height = window.get_width(), window.get_height()
        Gtk.WidgetPaintable(widget=window).snapshot(snapshot, width, height)
        texture = window.get_native().get_renderer().render_texture(snapshot.to_node(), Graphene.Rect().init(0, 0, width, height))
        scheme = "dark" if os.environ.get("LUMA_APPKIT_FIXED_DARK") == "1" else "light"
        texture.save_to_png(str(Path(self.folder) / f"ari-opencode-{name}-{scheme}.png"))

    def sheet(self):
        self.click("provider-opencode")
        self.settle(lambda: self.window.modal, "the sheet")

    def connect_and_choose(self):
        """Desktop: a key of another service, a wrong key, the right one pasted, an expensive model, the plan's."""
        self.window = window = self.open_window(1180, 800)
        window.show_models()
        self.pause(.5)
        self.capture("desktop-models-before")
        self.sheet()
        assert self.named("provider-open") and not self.named("provider-connect"), "the first step is getting a key"
        self.capture("desktop-start")
        window.provider_field.entry.set_text("sk-or-v1-0123456789")
        self.click("provider-connect")
        self.settle(lambda: window.provider_state["test"] == "bad", "another service's key is refused")
        assert "That's a key for OpenRouter" in self.labels(), self.labels()
        window.provider_field.entry.set_text(WRONG)  # a whole key: nothing to press
        self.settle(lambda: "doesn't know that key" in self.labels(), "a wrong key is refused")
        assert self.named("provider-open-again")
        self.capture("desktop-refused")
        window.provider_field.entry.set_text(KEY)
        self.settle(lambda: window.provider_state["test"] == "ok", "connected")
        assert "Connected. 46 models available" in self.labels(), self.labels()
        assert window.provider_state["sel"]["opencode:go/claude-haiku-5-5"], "a sensible model is chosen"
        self.capture("desktop-connected")
        self.named("provider-find").set_text("opus")
        self.pause(.2)
        self.click("provider-model-opencode:credit/claude-opus-5-6")
        self.settle(lambda: self.named("provider-cost-warning"), "what an expensive model means")
        self.capture("desktop-expensive")
        self.named("provider-find").set_text("")
        self.click("provider-model-opencode:go/claude-haiku-5-5")
        self.pause(.3)
        self.click("provider-connect")
        self.settle(lambda: window.state["model"] == "opencode:go/claude-haiku-5-5", "the model is used")
        assert self.stored() == KEY and KEY not in self.settings()
        self.pause(1)
        self.capture("desktop-models-after")
        print("PASS connect and choose")

    def chat(self, server):
        window = self.window
        window.new_chat() if hasattr(window, "new_chat") else None
        window.state["view"] = "chat"
        window.render()
        for text, said in (("Please use your sums tool for seventeen times twenty-three", "17 × 23 is 391."),
                           ("Now write a poem about it", "limit of your OpenCode Go plan. It opens again in about 3 hours.")):
            window.send(text)
            self.settle(lambda: said in json.dumps(window.data["conversations"], ensure_ascii=False, default=str), said)
            self.settle(lambda: not window.state["busy"], "idle")
        self.pause(.6)
        self.capture("desktop-chat")
        window.model_picker()
        self.pause(.5)
        assert "OpenCode" in self.labels() and "More OpenCode models…" in self.labels(), self.labels()
        self.capture("desktop-picker")
        window.close_picker()
        chats = [request for request in server.seen if request["body"]]
        assert {request["path"] for request in chats} == {"/inference/go/openai/v1/chat/completions"}
        assert len({request["headers"]["x-opencode-session"] for request in chats}) == 1, "one number per conversation"
        assert {request["headers"]["User-Agent"].split("/")[0] for request in chats} == {"Luma-Ari"}
        print("PASS streamed answer, tool call and the plan's limit")

    def expired(self, window):
        """The service found that the key no longer works."""
        account = window.opencode
        window._opencode_loaded({**account, "problem": "Your key doesn't work any more. Connect again"})
        window.render()
        self.pause(.4)
        self.capture("phone-expired-row")
        self.sheet()
        assert "doesn't work any more" in self.labels() and self.named("provider-open"), self.labels()
        self.capture("phone-expired")
        window.close_sheet()
        window._opencode_loaded(account)
        window.render()
        self.sheet()

    def phone(self):
        """A narrow window after a restart: the choice stays, the sheet is a drawer, signing out leaves nothing."""
        self.window = window = self.open_window(390, 844)
        self.settle(lambda: window.state["model"] == "opencode:go/claude-haiku-5-5", "the choice after a restart")
        window.show_models()
        self.pause(.8)
        self.capture("phone-models")
        window.model_picker()
        self.pause(.5)
        self.capture("phone-picker")
        window.close_picker()
        self.pause(.5)
        window.use_model("opencode:credit/claude-opus-5-6")
        self.settle(lambda: self.named("provider-cost-warning"), "an expensive model is asked about before it is used")
        assert window.state["model"] == "opencode:go/claude-haiku-5-5"
        window.close_sheet()
        self.pause(.5)
        self.sheet()
        assert window.provider_state["test"] == "ok"
        self.capture("phone-connected")
        window.close_sheet()
        self.expired(window)
        self.click("provider-disconnect")
        self.settle(lambda: not window.opencode.get("connected"), "signed out")
        self.pause(1)
        assert not self.stored(), "the key stayed"
        assert '"opencode_' not in self.settings(), "something stayed"
        self.sheet()
        self.capture("phone-start")
        window.close_sheet()
        self.capture("phone-signed-out")
        print("PASS the choice after a restart, and signing out")


def main():
    if os.environ.get("ARI_CHATGPT_PRIVATE_TEST") != "1":
        raise RuntimeError("Use an explicitly isolated private-bus fixture")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Secret", "1")
    from gi.repository import Gtk, Secret
    from ari_ui.lumaui_app import AriApplication, AriWindow
    schema = Secret.Schema.new("org.projectluma.Ari.OpenCode", Secret.SchemaFlags.NONE, {"service": Secret.SchemaAttributeType.STRING})
    folders = [Path(os.environ[name]) for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME")]
    children = []
    keyring = subprocess.Popen([os.environ["ARI_TEST_KEYRING_DAEMON"], "--foreground", "--components=secrets", "--unlock"],
                               stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
    keyring.stdin.write(b"Ari private test keyring password\n")
    keyring.stdin.close()
    children.append(keyring)
    app = AriApplication()
    assert app.register(None)

    def service():
        children.append(subprocess.Popen([sys.executable, __file__, "--daemon"]))
        return children[-1]

    def open_window(width, height):
        window = AriWindow(app)
        window.set_default_size(width, height)
        window.present()
        walk.settle(lambda: window.opencode, "the service describes the account")
        return window

    walk = Walk(open_window, lambda: Secret.password_lookup_sync(schema, {"service": "opencode"}, None),
                lambda: "".join(path.read_text(errors="replace") for folder in folders for path in folder.rglob("*.json")))
    walk.pause(2)
    try:
        with OpenCodeServer(chat=answers, more=40) as server:
            os.environ["ARI_OPENCODE_TEST"] = json.dumps(server.addresses())
            running = service()
            walk.connect_and_choose()
            walk.chat(server)
            walk.window.close()
            walk.pause(.5)
            running.terminate()
            running.wait(20)
            service()
            walk.pause(2)
            walk.phone()
            walk.window.close()
            walk.pause(.3)
    finally:
        for child in reversed(children):
            child.terminate()


if __name__ == "__main__":
    daemon() if "--daemon" in sys.argv else main()
