#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Every switch about who can send, against the service that receives the files.

    who_can_send.py [--phone] -- DRIVER [ARGS...]

Settings and Quick Options once set a service that only beams, while luma-nearby-hand went on receiving: "Nobody" did
not stop anybody. This starts the real luma-nearby-hand on a bus of its own and runs DRIVER on that bus: the switch's
own code (gnome-shell: tests/gnome-shell/nearby-who-can-send.js with
src/luma-shell-presentation/nearbyModel.js; gnome-control-center:
shell/test-luma-live-nearby.c with LUMA_NEARBY_DRIVER). Each choice is made with the switch, and then three made-up
devices, a stranger, another person's saved one and an own one, really try to send. It fails when the switch shows
something else than what gets through, and when its words aren't those of data/who-can-send.json.

DRIVER reads a command a line, "show", "reach REACH", "ask on|off", "quit", and answers each with a line of JSON:
{"reach", "ask", "ask_fixed", "texts": [every text shown, in order]}.

luma-nearbyd (Beam) is played here unless LUMA_NEARBYD names the real one. Runs when gnome-shell, gnome-control-center
and luma-nearby-hand are built (there with the Shell's switch). Nothing leaves the machine: the devices find each other through a directory.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from luma_nearby_hand.transport import Identity  # noqa: E402

WORDS = json.loads((ROOT / "data/who-can-send.json").read_text())
HAND, PATH, BEAM = "org.projectluma.Nearby1.Hand", "/org/projectluma/Nearby1", "org.projectluma.Nearby1"
NAME = "Studio laptop"
LIMIT = 240  # the whole run, whatever hangs

BEAM_XML = f"""<node><interface name="{BEAM}"><property name="Reach" type="s" access="read"/>
<method name="SetReach"><arg type="s" direction="in"/></method>
<method name="GetTrusted"><arg type="aa{{sv}}" direction="out"/></method></interface></node>"""
# `luma-nearby reach X`, the one command of luma-nearbyd the service uses.
COMMAND = f"""#!/bin/sh
exec gdbus call --session -d {BEAM} -o {PATH} -m {BEAM}.SetReach "$2"
"""

# Who gets something through, and whether this device is asked about it: docs/nearby/protocol.md §5.
OWN, SAVED, STRANGER = "own", "another person's", "stranger"
GETS_THROUGH = {"nobody": {}, "my-devices": {OWN: False}, "contacts": {OWN: False, SAVED: "ask first"},
                "everyone": {OWN: False, SAVED: True, STRANGER: True}}


class Failed(AssertionError):
    pass


def check(ok, what):
    if not ok:
        raise Failed(what)


class Rig:
    def __init__(self, tmp: Path, driver: list[str] | None, phone: bool, saved: bool):
        with socket.create_server(("127.0.0.1", 0)) as s:
            self.port = s.getsockname()[1]
        self.tmp, self.phone, self.procs, self.beam_reach, self.asked = tmp, phone, [], "contacts", []
        tmp.mkdir()
        run = tmp / "run"
        run.mkdir(mode=0o700)
        (tmp / "discovery").mkdir()
        state = tmp / "state"
        self.people = {who: Identity(tmp / who.replace(" ", "-")) for who in (OWN, SAVED, STRANGER)}
        state.mkdir()
        devices = {self.people[OWN].id: {"name": "Kitchen tablet", "as": "device", "kind": "tablet"},
                   self.people[SAVED].id: {"name": "Pocket", "as": "contact", "kind": "phone"}} if saved else {}
        (state / "hand.json").write_text(json.dumps({"reach": "my-devices", "previous": "my-devices",
                                                     "ask_first": True, "devices": devices}))
        (tmp / "luma-nearby").write_text(COMMAND)
        (tmp / "luma-nearby").chmod(0o755)
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address=1"], stdout=subprocess.PIPE,
                               text=True, stdin=subprocess.DEVNULL)
        self.procs.append(bus)
        self.env = {**os.environ, "DBUS_SESSION_BUS_ADDRESS": bus.stdout.readline().strip(), "PYTHONPATH": str(ROOT),
                    "XDG_RUNTIME_DIR": str(run), "XDG_STATE_HOME": str(tmp / "xdg-state"), "XDG_DATA_HOME": str(tmp / "data"),
                    "XDG_CONFIG_HOME": str(tmp / "config"), "HOME": str(tmp), "LUMA_NEARBY_NAME": NAME,
                    "LUMA_NEARBY_HAND_DISCOVERY": f"dir:{tmp / 'discovery'}", "LUMA_NEARBY_BRIDGE_DIR": "/nonexistent",
                    "LUMA_NEARBY_COMMAND": str(tmp / "luma-nearby"), "LC_ALL": "C.UTF-8", "LANGUAGE": ""}
        self.conn = Gio.DBusConnection.new_for_address_sync(
            self.env["DBUS_SESSION_BUS_ADDRESS"], Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
            Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION, None, None)
        self.conn.signal_subscribe(None, HAND, "OfferReceived", PATH, None, Gio.DBusSignalFlags.NONE, self.offer)
        self.start_beam()
        self.hand = subprocess.Popen([sys.executable, "-m", "luma_nearby_hand.cli", "daemon", "--state", str(state),
                                      "--port", str(self.port), "--dest", str(tmp / "Downloads"), "--form-factor", "computer"],
                                     env=self.env, cwd=ROOT, stdin=subprocess.DEVNULL)
        self.procs.append(self.hand)
        self.until(lambda: self.owned(HAND), "luma-nearby-hand never started")
        self.driver = None
        if driver:
            self.driver = subprocess.Popen(driver, env={**self.env, "LUMA_NEARBY_DRIVER": "1"}, stdin=subprocess.PIPE,
                                           stdout=subprocess.PIPE, text=True, bufsize=1)
            self.procs.append(self.driver)

    # ── the two services ──

    def start_beam(self):
        real = os.environ.get("LUMA_NEARBYD")
        if real:
            (self.tmp / "luma-nearby").unlink()
            (self.tmp / "luma-nearby").symlink_to(real)  # as packaged: the command is a link to the service
            self.procs.append(subprocess.Popen([real, "--service"], stdin=subprocess.DEVNULL, env={
                **self.env, "LUMA_NEARBY_KEYS_FILE": "1", "LUMA_NEARBY_PORT": "0"}))
            self.until(lambda: self.owned(BEAM), "luma-nearbyd never started")
            return

        def call(_c, _s, _p, _i, method, params, invocation):
            if method == "GetTrusted":
                invocation.return_value(GLib.Variant("(aa{sv})", ([],)))
                return
            self.set_beam(params.unpack()[0])
            invocation.return_value(None)
        self.conn.register_object(PATH, Gio.DBusNodeInfo.new_for_xml(BEAM_XML).interfaces[0], call,
                                  lambda *_a: GLib.Variant("s", self.beam_reach), None)
        self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "RequestName",
                            GLib.Variant("(su)", (BEAM, 4)), None, 0, 5000, None)

    def set_beam(self, reach: str):
        """On Beam's own page: nothing of Nearby's changes."""
        if os.environ.get("LUMA_NEARBYD"):
            subprocess.run([str(self.tmp / "luma-nearby"), "reach", reach], env=self.env, check=True, timeout=30,
                           stdin=subprocess.DEVNULL)
            return
        self.beam_reach = reach
        self.conn.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                              GLib.Variant("(sa{sv}as)", (BEAM, {"Reach": GLib.Variant("s", reach)}, [])))

    def beam(self) -> str:
        return self.prop("Reach", BEAM) if os.environ.get("LUMA_NEARBYD") else self.beam_reach

    def owned(self, name: str) -> bool:
        return self.conn.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                                   "NameHasOwner", GLib.Variant("(s)", (name,)), None, 0, 5000, None).unpack()[0]

    def prop(self, name: str, service: str = HAND):
        return self.conn.call_sync(service, PATH, "org.freedesktop.DBus.Properties", "Get",
                                   GLib.Variant("(ss)", (service, name)), None, 0, 10000, None).unpack()[0]

    def offer(self, _c, _s, _p, _i, _sig, params):
        offer = params.unpack()[0]
        if not offer.get("accepted"):
            self.asked.append(offer["id"])
            self.conn.call(HAND, PATH, HAND, "Answer", GLib.Variant("(ss)", (offer["id"], "accept")), None, 0, 10000,
                           None, None)

    def until(self, test, what: str, seconds: float = 30):
        end = time.monotonic() + seconds
        while not test():
            check(time.monotonic() < end, what)
            self.spin(0.05)

    @staticmethod
    def spin(seconds: float):
        ctx, end = GLib.MainContext.default(), time.monotonic() + seconds
        while time.monotonic() < end:
            while ctx.iteration(False):
                pass
            time.sleep(0.005)

    # ── three people with a device each ──

    def tries(self) -> dict:
        """{who: asked} of those whose text arrives, each sent by a real sender."""
        got = {}
        for who in self.people:
            self.asked.clear()
            p = subprocess.Popen([sys.executable, "-m", "luma_nearby_hand.cli", "--state",
                                  str(self.tmp / who.replace(" ", "-")), "send", f"127.0.0.1:{self.port}", "--text", "hello"],
                                 env=self.env, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 stdin=subprocess.DEVNULL, text=True)
            self.until(lambda: p.poll() is not None, f"sending as {who} never ended", 60)
            if json.loads(p.stdout.read().strip().splitlines()[-1])["outcome"] == "sent":
                got[who] = bool(self.asked)
        return got

    # ── the switch ──

    def say(self, command: str) -> dict:
        self.driver.stdin.write(command + "\n")
        self.driver.stdin.flush()
        end = time.monotonic() + 30
        while True:
            check(time.monotonic() < end and self.driver.poll() is None, f"the switch didn't answer {command!r}")
            self.spin(0.02)  # the driver's calls are answered from here
            if not select.select([self.driver.stdout], [], [], 0)[0]:
                continue
            line = self.driver.stdout.readline().strip()
            if line.startswith("{"):
                return json.loads(line)

    def shown(self, want, what: str) -> dict:
        """What the switch shows once `want` holds, at most a few seconds after the service said so."""
        end = time.monotonic() + 8
        while True:
            seen = self.say("show")
            if want(seen):
                return seen
            check(time.monotonic() < end, f"{what}; it shows {seen}")
            self.spin(0.2)

    def close(self):
        for p in reversed(self.procs):
            p.terminate()
        for p in self.procs:
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()


def words(rig: Rig, seen: dict, reach: str, *, beam: bool, saved: bool):
    """Every choice with its line under it, the heading, the notes: as in who-can-send.json, and nothing else."""
    texts, kind = seen["texts"], "phone" if rig.phone else "named"

    def said(text):
        return text.replace("%s", NAME)
    check(said(WORDS["heading"][kind]) in texts, f"no heading {said(WORDS['heading'][kind])!r} in {texts}")
    for choice, w in WORDS["choices"].items():
        check(w["title"] in texts, f"no choice {w['title']!r} in {texts}")
        line = texts[texts.index(w["title"]) + 1]
        if choice == "everyone" and reach == "everyone":
            check(re.fullmatch(re.escape(w["counting"]).replace("%s", r"(10:00|9:\d\d)"), line), f"counting: {line!r}")
        else:
            want = said(w["beam"] if choice == "nobody" and beam else w[kind] if choice == "nobody" else w["line"])
            check(line == want, f"under {w['title']}: {line!r}, not {want!r}")
    for text in WORDS["ask"].values():
        check(text in texts, f"no {text!r} in {texts}")
    for note, there in (("beam", beam), ("none saved", not saved)):
        check((WORDS["notes"][note] in " ".join(texts)) == there,
              f"{WORDS['notes'][note]!r} is {'missing' if there else 'shown'} in {texts}")
    for text in WORDS["nowhere"]:
        check(text not in texts, f"{text!r} is offered; nothing in Luma takes a code yet")


def run(tmp: Path, driver: list[str], phone: bool) -> None:
    rig = Rig(tmp / "saved", driver, phone, saved=True)
    try:
        seen = rig.shown(lambda s: s.get("reach") == "my-devices", "at the start it doesn't show the service's My devices")
        words(rig, seen, "my-devices", beam=False, saved=True)
        # Everyone first: it goes back to a choice, and Nobody is reached from the loosest.
        for reach in ("everyone", "nobody", "contacts", "my-devices", "everyone", "nobody"):
            rig.say(f"reach {reach}")
            rig.until(lambda: rig.prop("Reach") == reach, f"{reach} was chosen and the service has {rig.prop('Reach')}")
            seen = rig.shown(lambda s: s.get("reach") == reach, f"the service has {reach}")
            if reach != "everyone":
                rig.until(lambda: rig.beam() == reach, f"Beam isn't at {reach}")
            seen = rig.shown(lambda s: WORDS["notes"]["beam"] not in " ".join(s["texts"]), "Beam follows")
            words(rig, seen, reach, beam=False, saved=True)
            everyone = reach == "everyone"
            check(seen["ask"] is True and bool(seen["ask_fixed"]) == everyone, f"Ask before receiving at {reach}: {seen}")
            want = {who: bool(asked) for who, asked in GETS_THROUGH[reach].items()}
            got = rig.tries()
            check(got == want, f"at {reach} this gets through (True: after asking): {got}, not {want}")
            print(f"ok   {reach}: {', '.join(got) or 'nobody'}", flush=True)

        rig.say("reach contacts")
        rig.until(lambda: rig.prop("Reach") == "contacts", "Contacts")
        rig.say("ask off")
        rig.until(lambda: rig.prop("AskFirst") is False, "Ask before receiving was turned off and the service still asks")
        rig.shown(lambda s: s["ask"] is False, "Ask before receiving is off")
        check(rig.tries() == {OWN: False, SAVED: False}, "with Ask before receiving off a saved device isn't asked about")
        # While everyone can send it is always on, and every switch shows that.
        rig.say("reach everyone")
        rig.until(lambda: rig.prop("Reach") == "everyone", "Everyone")
        rig.shown(lambda s: s["ask"] is True and s["ask_fixed"], "it always asks at Everyone")
        check(rig.tries() == {OWN: False, SAVED: True, STRANGER: True}, "at Everyone a saved device is asked about too")
        print("ok   Ask before receiving", flush=True)

        rig.say("reach nobody")
        rig.until(lambda: rig.prop("Reach") == "nobody" and rig.beam() == "nobody", "Nobody, for both")
        rig.set_beam("contacts")
        seen = rig.shown(lambda s: WORDS["notes"]["beam"] in " ".join(s["texts"]), "Beam is open and it isn't said")
        words(rig, seen, "nobody", beam=True, saved=True)
        check(rig.tries() == {}, "Beam's own page let somebody send files")
        rig.driver.stdin.write("quit\n")
        print("ok   Beam opened on its own page is said", flush=True)
    finally:
        rig.close()
    rig = Rig(tmp / "none", driver, phone, saved=False)
    try:
        seen = rig.shown(lambda s: s.get("reach") == "my-devices", "without a saved device it doesn't show My devices")
        words(rig, seen, "my-devices", beam=False, saved=False)
        rig.say("reach contacts")
        rig.until(lambda: rig.prop("Reach") == "contacts", "Contacts")
        check(rig.tries() == {}, "without a saved device only Everyone lets anything in")
        print("ok   no saved device", flush=True)
    finally:
        rig.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--phone", action="store_true", help="the driver shows a phone's words")
    ap.add_argument("driver", nargs="+")
    a = ap.parse_args()
    for tool in ("dbus-daemon", "gdbus"):
        check(shutil.which(tool), f"{tool} is needed")
    signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(Failed(f"not done after {LIMIT} seconds")))
    signal.alarm(LIMIT)
    tmp = Path(tempfile.mkdtemp(prefix="nearby-"))
    try:
        run(tmp, a.driver, a.phone)
    except Failed as e:
        print(f"FAIL who can send: {e}", flush=True)
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("who can send: the switch and the service agree")
    return 0


if __name__ == "__main__":
    sys.exit(main())
