# SPDX-License-Identifier: Apache-2.0
"""The person's own server end to end: real app, bus, service, keyring and tools; a small server on this computer.

Run with ARI_NATIVE_TEST=tests/luma-ari/native_own_server.py run-chatgpt-native.sh. ARI_OWN_SERVER_CAPTURE keeps
pictures, dark ones with LUMA_APPKIT_FIXED_DARK=1.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import time

KEY = "fake-test-key-123456"


def daemon():
    from ari import cloud, service
    service.TOOL_SERVERS = ("answers",)
    cloud.load_key = lambda: ""
    cloud.catalogue = lambda **_kwargs: []
    service.Daemon().run()


def answers(request):
    from own_server import stream
    messages = request["body"]["messages"]
    if messages[-1]["role"] == "tool":
        assert "391" in messages[-1]["content"], messages[-1]
        return 200, {}, (bytes(piece) for piece in (stream({"content": "Your server says "})[:-len(b"data: [DONE]\n\n")],
                                                    stream({"content": "17 × 23 is 391."})))
    assert any(tool["function"]["name"] == "calculate" for tool in request["body"]["tools"])
    call = stream({"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "calculate", "arguments": '{"expres'}}]},
                  {"tool_calls": [{"index": 0, "function": {"arguments": 'sion": "17 * 23"}'}}]})

    def thinks_first():
        yield stream({"reasoning": "That is 17 times 23."}, {"reasoning": " I need"})[:-len(b"data: [DONE]\n\n")]
        time.sleep(2)
        yield call
    return 200, {}, thinks_first()


def main():
    if os.environ.get("ARI_CHATGPT_PRIVATE_TEST") != "1":
        raise RuntimeError("Use an explicitly isolated private-bus fixture")
    import gi
    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    gi.require_version("Secret", "1")
    from gi.repository import GLib, Graphene, Gtk
    from ari_ui.lumaui_app import AriApplication, AriWindow
    from own_server import OwnServer

    def settle(predicate, what, seconds=20):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            while GLib.MainContext.default().pending():
                GLib.MainContext.default().iteration(False)
            if predicate():
                return
            time.sleep(.01)
        raise AssertionError("Not reached: " + what)

    def descendants(widget):
        yield widget
        child = widget.get_first_child()
        while child:
            yield from descendants(child)
            child = child.get_next_sibling()

    def pause(seconds):
        end = time.monotonic() + seconds
        settle(lambda: time.monotonic() > end, "time", seconds + 5)

    def capture(window, name):
        folder = os.environ.get("ARI_OWN_SERVER_CAPTURE")
        if not folder:
            return
        pause(.9)
        snapshot = Gtk.Snapshot()
        width, height = window.get_width(), window.get_height()
        Gtk.WidgetPaintable(widget=window).snapshot(snapshot, width, height)
        texture = window.get_native().get_renderer().render_texture(snapshot.to_node(), Graphene.Rect().init(0, 0, width, height))
        scheme = "dark" if os.environ.get("LUMA_APPKIT_FIXED_DARK") == "1" else "light"
        texture.save_to_png(str(Path(folder) / f"ari-own-server-{name}-{scheme}.png"))

    def named(window, name):
        return next((item for item in descendants(window) if item.get_mapped() and name in (item.get_name(), item.get_name().removeprefix("ari-"))), None)

    def labels(window):
        return " | ".join(item.get_label() for item in descendants(window) if isinstance(item, Gtk.Label) and item.get_mapped())

    def click(window, name):
        button = lambda: window.connect_button if name == "provider-connect" else named(window, name)
        settle(lambda: button() is not None and button().get_sensitive(), name)
        button().emit("clicked")

    children = []
    if os.environ.get("ARI_TEST_KEYRING_DAEMON"):
        keyring = subprocess.Popen([os.environ["ARI_TEST_KEYRING_DAEMON"], "--foreground", "--components=secrets", "--unlock"],
                                   stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        keyring.stdin.write(b"Ari private test keyring password\n")
        keyring.stdin.close()
        children.append(keyring)
        pause(2)

    def service():
        children.append(subprocess.Popen([sys.executable, __file__, "--daemon"]))
        return children[-1]

    app = AriApplication()
    assert app.register(None)

    def open_window(width=1180, height=800):
        window = AriWindow(app)
        window.set_default_size(width, height)
        window.present()
        settle(lambda: window.own_server, "the service describes the server")
        return window

    from gi.repository import Secret
    schema = Secret.Schema.new("org.projectluma.Ari.OpenAIEndpoint", Secret.SchemaFlags.NONE, {"service": Secret.SchemaAttributeType.STRING})
    stored = lambda: Secret.password_lookup_sync(schema, {"service": "custom"}, None)
    config = Path(os.environ["XDG_CONFIG_HOME"])
    settings = lambda: "".join(path.read_text(errors="replace") for folder in (config, Path(os.environ["XDG_DATA_HOME"]))
                               for path in folder.rglob("*") if path.is_file() and "keyrings" not in path.parts)
    running = service()
    try:
        with OwnServer(key=KEY, chat=answers) as server:
            window = open_window()
            window.show_models()
            pause(.5)
            capture(window, "desktop-models-before")
            click(window, "provider-own")
            settle(lambda: window.modal, "sheet")
            assert not window.connect_button.get_sensitive(), "Connect is on without an address"
            window.provider_field.entry.set_text(server.address)
            assert window.connect_button.get_sensitive(), "a key is not required"
            capture(window, "desktop-address")
            click(window, "provider-connect")
            settle(lambda: window.provider_state["test"] == "bad", "a missing key is refused")
            assert "This server needs a key" in labels(window), labels(window)
            capture(window, "desktop-refused")
            window.provider_key_field.entry.set_text(KEY)
            click(window, "provider-connect")
            settle(lambda: window.provider_state["test"] == "ok", "connected")
            assert "Connected. 3 models available" in labels(window), labels(window)
            assert "on this computer or your home network" in labels(window)
            capture(window, "desktop-connected")
            click(window, "provider-limits-open")
            settle(lambda: named(window, "provider-limit-context"), "the limits")
            named(window, "provider-limit-context").set_text("32768")
            named(window, "provider-limit-answer").set_text("5000")
            capture(window, "desktop-limits")
            click(window, "provider-connect")
            settle(lambda: window.state["model"] == "own:test-chat", "the model is used")
            pause(1)
            capture(window, "desktop-models-after")
            window.new_chat() if hasattr(window, "new_chat") else None
            window.state["view"] = "chat"
            window.render()
            seen = []
            on_event = window.daemon.event
            window.daemon.event = lambda request, raw: (seen.append(json.loads(raw).get("label", "")), on_event(request, raw))
            window.send("Please use your sums tool for seventeen times twenty-three")
            settle(lambda: any(label.startswith("Thinking: ") for label in seen), "a thought")
            capture(window, "desktop-thinking")
            settle(lambda: "17 × 23 is 391." in json.dumps(window.data["conversations"], ensure_ascii=False, default=str), "answer")
            settle(lambda: not window.state["busy"], "idle")
            pause(.6)
            capture(window, "desktop-chat")
            chats = [request for request in server.seen if request["body"]]
            assert {request["body"]["max_tokens"] for request in chats} == {5000}, "the limits are used"
            thoughts = [label for label in seen if label.startswith("Thinking: ")]
            assert thoughts == ["Thinking: That is 17 times 23."], thoughts
            assert "17 times 23" not in json.dumps(window.data["conversations"], default=str), "a thought stayed"
            assert len(chats) >= 2 and {request["key"] for request in chats} == {"Bearer " + KEY}, len(chats)
            assert stored() == KEY and KEY not in settings()
            print("PASS connect, streamed answer and tool call")

            window.close()
            pause(.5)
            running.terminate()
            running.wait(20)
            running = service()
            pause(2)
            window = open_window(390, 844)
            settle(lambda: window.state["model"] == "own:test-chat", "the choice after a restart")
            window.show_models()
            pause(.8)
            capture(window, "phone-models")
            click(window, "provider-own")
            settle(lambda: window.modal, "sheet")
            assert window.provider_state["test"] == "ok"
            capture(window, "phone-connected")
            click(window, "provider-limits-open")
            settle(lambda: named(window, "provider-limit-context"), "the limits")
            assert named(window, "provider-limit-context").get_text() == "32768", "the limits stay"
            capture(window, "phone-limits")
            window.provider_field.entry.set_text(server.address + "0")
            settle(lambda: window.provider_state["test"] is None, "a changed address starts over")
            pause(.4)
            assert window.provider_field.entry.get_text() == server.address + "0"
            capture(window, "phone-address")
            window.close_sheet()
            print("PASS the choice after a restart")

            click(window, "provider-own")
            click(window, "provider-disconnect")
            settle(lambda: not window.own_server.get("connected"), "disconnected")
            pause(1)
            assert not stored(), "the key stayed"
            assert server.address not in "".join(path.read_text() for path in config.rglob("*.json"))
            capture(window, "phone-disconnected")
            print("PASS disconnect")
            window.close()
            pause(.3)
    finally:
        for child in reversed(children):
            child.terminate()


if __name__ == "__main__":
    daemon() if "--daemon" in sys.argv else main()
