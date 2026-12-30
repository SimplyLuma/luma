#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""The steps over the two VMs of vms.sh (up, install and account ran). vmrun.py STEP…, or all of them in order.
Hands are the VMs' own mouse, keyboard and touchscreen; what arrived is what app.py wrote down."""
import json, os, re, statistics, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
VM = os.environ.get("V", "/srv/ssd-build/borrow-c/vm")
PW, start = "rig pass 1", time.time()
B = ["gdbus", "call", "--session", "-d", "org.projectluma.Borrow1", "-o", "/org/projectluma/Borrow1", "-m"]


def vms(*a, check=True, t=100):
    r = subprocess.run(["bash", f"{HERE}/vms.sh", *a], capture_output=True, text=True, timeout=t, stdin=subprocess.DEVNULL)
    if check and r.returncode: raise SystemExit(f"FAILED: {' '.join(a)[:140]}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout.strip()
def do(m, *c, **k): return vms("do", m, *c, **k)
def root(m, c, **k): return vms("root", m, c, **k)
def hands(m, *a): vms("hands", m, *map(str, a))
def shot(m, name): vms("shot", m, f"{VM}/out/{name}.png")
def rows(m):
    try: return json.loads(do(m, "cat", "/run/user/1000/rig.json", check=False))["windows"]
    except (ValueError, KeyError): return []
def call(m, method, *a): return do(m, *B, f"org.projectluma.Borrow1.{method}", *map(str, a))
def prop(m, name): return do(m, *B, "org.freedesktop.DBus.Properties.Get", "org.projectluma.Borrow1", name)
def states(m): return re.findall(r"'state': <'(\w+)'>", prop(m, "Sessions"))
def session(m): return re.search(r"'session': <'(\w+)'>", prop(m, "Sessions"))[1]
def failed(m, request): return re.findall(rf"request {request}: ([\w-]+)", root(m, f"journalctl -b --no-pager -t luma-borrowd -o cat --since -{int(time.time() - start) + 1}s | tail -40"))
def log(name):
    out = []
    for l in do("pc", "cat", f"/run/user/1000/{name}.log", check=False).splitlines():
        try: out.append(json.loads(l))
        except ValueError: pass
    return out
def said(name, what): return [r for r in log(name) if r["what"] == what]


def until(what, f, seconds=20, quiet=False):
    end = time.time() + seconds
    while time.time() < end:
        r = f()
        if r:
            if not quiet: print(f"ok   {what} ({time.time() - start:.0f} s)", flush=True)
            return r
        time.sleep(.25)
    for m in ("pc", "surface"): print(f"--- {m}\n" + root(m, "journalctl -b --no-pager -t luma-borrowd -t luma-borrow-view -o cat | grep -vE '^(HOST|VIEW) ' | tail -8", check=False)); shot(m, f"failed-{m}")
    raise SystemExit(f"FAILED: {what}")


def running():
    try: return json.loads(do("pc", "cat", "/run/user/1000/rig.json", check=False))["running"]
    except (ValueError, KeyError): return []
def shells(): return [root(m, "pgrep -x -u tester gnome-shell") for m in ("pc", "surface")]
def stop(name): root("pc", f"systemctl --user -M tester@ stop rig-{name} 2>/dev/null; true")


def app(name, *more, quiet=False):
    root("pc", f"systemctl --user -M tester@ stop rig-{name} 2>/dev/null; sleep .3; true")
    do("pc", "systemd-run", "--user", "--collect", "-q", f"--unit=rig-{name}", "python3", "/var/w/app.py", name, f"/run/user/1000/{name}.log", *more)
    return until(f"{name} runs on the pc", lambda: next((w for w in rows("pc") if w["title"] == name), None), quiet=quiet)
def shown(title): return next((w for w in rows("surface") if w["title"] == title and w["w"] > 100 and w["tag"].startswith("borrow:")), None)
def borrow(w, options="{}"): return int(re.search(r"uint32 (\d+)", call("surface", "Borrow", device("surface"), "", w["id"], options))[1])
def device(m): return re.search(r"'id': <'([\w-]+)'>", prop(m, "Devices"))[1]
def password(request, words):
    """Into the Shell's own card, by hand; past it only with a Shell that has none."""
    if (json.loads(do("surface", "cat", "/run/user/1000/rig.json")).get("borrow")) is not None:
        time.sleep(.8); hands("surface", "key", "ctrl+a", "type", words, "wait", .2, "key", "ret"); return
    do("surface", "sh", "-c", f"echo '{request} {words}' > /run/user/1000/rig.password.new; mv /run/user/1000/rig.password.new /run/user/1000/rig.password")


def first():
    """The password, and a window crosses."""
    until("both know each other", lambda: all("'reachable': <true>" in prop(m, "Devices") for m in ("pc", "surface")))
    assert '"unsafe":false' in do("pc", "cat", "/run/user/1000/rig.json"), "Mutter runs in unsafe mode"
    assert "Enforcing" == root("pc", "getenforce")
    for m in ("pc", "surface"):
        do(m, "gsettings", "set", "org.gnome.desktop.session", "idle-delay", "0")
        # At the screen's edge Glide takes the mouse to the other computer, and then no click arrives here any more.
        root(m, "systemctl --user -M tester@ stop luma-glide 2>/dev/null; true")
        assert int(root(m, "df --output=pcent /run/user/1000 | tail -1").strip(" %")) < 60, "no room for the rig's own files"
    w = app("One")
    r = borrow(w)
    until("the password is asked for", lambda: failed("surface", r) == ["need-password"])
    password(r, "wrong"); until("a wrong one is refused", lambda: failed("surface", r)[-1:] == ["wrong-password"]); shot("surface", "wrong-password")
    assert not states("surface")
    password(r, PW)
    until("the window is on the surface, a real one of its own", lambda: shown("One"))
    until("both say so", lambda: states("pc") == ["shown"] and states("surface") == ["shown"])
    assert next(x for x in rows("pc") if x["id"] == w["id"])["hidden"], "it is still on the pc's screen"
    assert str(shown("One")["pid"]) in re.findall(r"'pid': <uint32 (\d+)>", prop("surface", "Sessions")), "another process than the session names"
    assert root("pc", "loginctl show-session $(loginctl show-user tester -p Display --value) -p LockedHint").endswith("no")


def typing():
    w = shown("One"); hands("surface", "click", w["x"] + 300, w["y"] + 330); time.sleep(.5)
    hands("surface", "type", "the quick brown fox jumps over the lazy dog")
    until("every letter arrived, in order", lambda: (said("One", "text") or [{}])[-1].get("text") == "the quick brown fox jumps over the lazy dog")
    time.sleep(.6); shot("surface", "typed")


def pick(entry):
    """The menu of the app, by hand: a popup of a borrowed window."""
    w = shown("One"); hands("surface", "click", w["x"] + w["w"] - 128, w["y"] + 22); time.sleep(.8)
    if entry == 1: shot("surface", "menu")
    hands("surface", *sum((["key", "down"] for _ in range(entry - 1)), []), "key", "ret")


def menu():
    pick(1); until("an entry of the menu was picked", lambda: said("One", "picked"))


def dialog():
    if not shown("One"): borrow(next(x for x in rows("pc") if x["title"] == "One")); until("borrowed again", lambda: shown("One")); time.sleep(1)
    pick(3); until("the dialog opened on the pc, its window is on the surface", lambda: said("One", "dialog"))
    d = until("it is on the surface, over its window", lambda: next((w for w in rows("surface") if w["title"] == "A question" and w["parent"] and w["w"] > 100), None))
    time.sleep(.6); shot("surface", "dialog")
    hands("surface", "click", d["x"] + d["w"] / 2, d["y"] + d["h"] - 60)
    until("its button works", lambda: said("One", "yes")); until("and it closed there", lambda: not any(w["title"] == "A question" for w in rows("surface")))


def second_window():
    pick(2); w = until("a new window of the app comes along", lambda: shown("One two"))
    assert not any(x["title"] == "One two" and not x["hidden"] for x in rows("pc")), "it opened on the pc"
    assert states("surface") == ["shown"], "one session"
    hands("surface", "click", w["x"] + w["w"] - 24, w["y"] + 22); until("closed from there", lambda: said("One", "closed") and not shown("One two"))


def touch():
    w = shown("One"); root("surface", f"python3 /var/w/finger.py {w['x'] + 200} {w['y'] + 100}")
    t = until("a finger is a finger in the app", lambda: said("One", "touch"))[-1]
    assert abs(t["x"] - 200) < 4 and abs(t["y"] - 54) < 4, t
    root("surface", f"python3 /var/w/finger.py {w['x'] + 200} {w['y'] + 100} {w['x'] + 400} {w['y'] + 120}")
    d = until("it drags", lambda: said("One", "dragged") and [x for x in said("One", "dragged") if x["x"] > 150])[-1]
    assert abs(d["x"] - 200) < 12, d


def second_session():
    w = app("Two", "long"); borrow(w)
    until("a second app without a password", lambda: shown("Two")); until("two sessions", lambda: states("surface") == ["shown"] * 2)
    # After a finger Mutter wants a click before it gives the wheel to any window, its own computer's too.
    w = shown("Two"); hands("surface", "click", w["x"] + 300, w["y"] + 300); root("surface", "python3 /var/w/finger.py wheel 6; python3 /var/w/finger.py wheel -8")
    until("the wheel scrolls it", lambda: (said("Two", "scrolled") or [{"to": 0}])[-1]["to"] > 20 or max([x["to"] for x in said("Two", "scrolled")] or [0]) > 100); time.sleep(.8); shot("surface", "two")
    n = len(said("One", "text")); p = len(said("One", "press")); hands("surface", "click", w["x"] + 300, w["y"] + 300, "type", "xyz"); until("keys go to the one that is clicked", lambda: said("Two", "text")); assert (len(said("One", "text")), len(said("One", "press"))) == (n, p), "the other window heard it too"
    sid = next(re.search(r"'session': <'(\w+)'>", x)[1] for x in re.findall(r"\{[^{}]*\}", prop("surface", "Sessions")) if "RigTwo" in x or "'Two'" in x)
    call("surface", "GiveBack", sid)
    until("given back alone", lambda: states("surface") == ["shown"] and not shown("Two")); until("on the pc again", lambda: any(x["title"] == "Two" and not x["hidden"] for x in rows("pc")))


def resize():
    w = shown("One"); hands("surface", "click", w["x"] + w["w"] - 57, w["y"] + 22)
    until("maximised: the app draws at the new size", lambda: shown("One")["max"] and said("One", "size")[-1]["w"] > 1200); time.sleep(.7); shot("surface", "maximised")
    m = shown("One"); hands("surface", "click", m["x"] + m["w"] - 57, m["y"] + 22); until("and back", lambda: said("One", "size")[-1]["w"] == 700)


def goes_on(words):
    """Without a click: the keys are where they were."""
    # At once: what is typed in the first moment counts as well.
    hands("surface", "type", words)
    until(f"typing goes on without a click: {words}", lambda: (said("One", "text") or [{}])[-1].get("text", "").endswith(words))


def line():
    w = shown("One"); hands("surface", "click", w["x"] + 300, w["y"] + 330)
    vms("line", "cut"); until("a lost line: both wait", lambda: states("pc") == ["waiting"] and "'line': <'lost'>" in prop("surface", "Sessions"), 40)
    vms("line", "clean"); until("the line is back: shown again", lambda: states("pc") == ["shown"] and states("surface") == ["shown"], 60); goes_on("after the line")


def seat(m, verb): root(m, "loginctl " + verb + " $(loginctl show-user tester -p Display --value)")


def lock():
    seat("surface", "lock-session"); until("the surface locks: the window waits", lambda: states("pc") == ["waiting"], 25)
    seat("surface", "unlock-session"); until("unlocked: shown again", lambda: states("pc") == ["shown"] and states("surface") == ["shown"], 25); goes_on("after the lock")
    seat("pc", "lock-session"); until("the pc locks", lambda: root("pc", "loginctl show-session $(loginctl show-user tester -p Display --value) -p LockedHint") == "LockedHint=yes")
    time.sleep(1); w = shown("One"); n = len(said("One", "text")); hands("surface", "click", w["x"] + 300, w["y"] + 330, "type", "locked")
    until("a locked pc goes on working for the surface", lambda: len(said("One", "text")) >= n + 6); shot("pc", "pc-locked"); assert states("surface") == ["shown"]
    seat("pc", "unlock-session"); hands("pc", "move", 640, 400, "move", 660, 420)


def lost_compositor():
    """luma-borrowd on the pc loses its connection to Mutter (here: it is killed, eight times in a row at the end)."""
    root("pc", "pkill -KILL -x luma-borrowd"); until("the window is on the pc's screen, in its size", lambda: any(x["title"] == "One" and not x["hidden"] and x["w"] == 700 for x in rows("pc")))
    until("and gone from the surface", lambda: not shown("One") and states("surface") == [], 30)
    for _ in range(8): root("pc", "pkill -KILL -x luma-borrowd; true"); time.sleep(2.3)
    until("it is there again", lambda: "'reachable': <true>" in prop("pc", "Devices"), 30)
    w = next(x for x in rows("pc") if x["title"] == "One")
    def again():
        r = borrow(w); time.sleep(2)
        if "need-password" in failed("surface", r): print("     (it asks for the password again)"); password(r, PW); time.sleep(2)
        return shown("One")
    until("and borrows again", again, 60); time.sleep(1)


def back():
    before = said("One", "size")[-1]; call("surface", "GiveBack", session("surface"))
    until("given back", lambda: states("pc") == [] and states("surface") == []); until("on the pc's screen, in its size", lambda: any(x["title"] == "One" and not x["hidden"] and x["w"] == 700 for x in rows("pc")))
    shot("pc", "pc-back"); return before


def show_on():
    w = next(x for x in rows("pc") if x["title"] == "One"); call("pc", "ShowOn", device("pc"), w["id"], "{}")
    until("Show on: it went to the surface from the pc", lambda: shown("One") and states("pc") == ["shown"])
    call("pc", "GiveBack", session("pc")); until("Bring back on the pc", lambda: states("surface") == [] and not shown("One"))


def others(after):
    """Two other apps open and end: a Shell whose count of windows went wrong dies here."""
    for n in ("Three", "Four"): app(n, quiet=True)
    want = {"org.projectluma.RigThree.desktop 1", "org.projectluma.RigFour.desktop 1"}
    until(f"{after}: two other apps run", lambda: want <= set(running()), quiet=True)
    for n in ("Three", "Four"): stop(n); until(f"{after}: {n} ended", lambda: not any("Rig" + n in r for r in running()), quiet=True)
    time.sleep(.5); assert shells() == SHELLS, f"{after}: a Shell started again"
    print(f"ok   {after}: two other apps came and went, both Shells live", flush=True)


def ends():
    """Every way a window ends while it is borrowed, alone and with company."""
    if shown("One"): call("surface", "GiveBack", session("surface")); until("nothing is borrowed", lambda: not states("pc"), quiet=True)
    # Killed many times before: systemd waits longer each time, up to five minutes. A new count.
    root("pc", "systemctl --user -M tester@ restart luma-borrowd"); until("it runs again", lambda: "'reachable': <true>" in prop("pc", "Devices"), 30, quiet=True)
    for extra in os.environ.get("ENDS", ",dialog,second,popup").split(","):
        for how in ("closed there", "killed", "ended", "part", "given back", "luma-borrowd killed"):
            name = f"{how}{extra and ' with a ' + extra}"
            if how == "part" and extra not in ("dialog", "second") or how == "closed there" and extra == "dialog": continue
            w = app("One", extra, quiet=True); time.sleep(1.2)
            # What it opens by itself has to be there before it is counted: on a busy server that takes longer.
            if extra in ("dialog", "second"): until(f"{name}: both its windows", lambda: "org.projectluma.RigOne.desktop 2" in running(), quiet=True)
            before = [r for r in running() if "RigOne" in r]
            borrow(w); until(f"{name}: on the surface", lambda: shown("One"), quiet=True); time.sleep(.8)
            if extra == "dialog": until(f"{name}: the dialog too", lambda: any(x["title"] == "A question" for x in rows("surface")), quiet=True)
            if extra == "popup": shot("surface", "popup")
            if how == "closed there":
                x = shown("One")
                # OPEN: without this move a click is lost when the window before was closed at this very spot and this one came
                # with its menu open. Under a pointer that merely rests every click counts.
                hands("surface", "move", 640, 700)
                # With a menu open the first click only closes the menu, as it does at home.
                for _ in range(1 + (extra == "popup")): hands("surface", "click", x["x"] + x["w"] - 24, x["y"] + 22); time.sleep(.5)
            elif how == "killed": root("pc", "systemctl --user -M tester@ kill -s KILL rig-One")
            elif how == "ended": stop("One")
            elif how == "part": root("pc", "systemctl --user -M tester@ kill -s USR1 rig-One")
            elif how == "given back": call("surface", "GiveBack", session("surface"))
            else: root("pc", "pkill -KILL -x luma-borrowd")
            if how in ("given back", "luma-borrowd killed"):
                until(f"{name}: home", lambda: any(x["title"] == "One" and not x["hidden"] for x in rows("pc")) and [r for r in running() if "RigOne" in r] == before, quiet=True)
            elif how == "part": time.sleep(1); assert shown("One"), name
            elif not (how == "closed there" and extra == "second"): until(f"{name}: over", lambda: not shown("One") and not states("pc"), quiet=True)
            if how == "luma-borrowd killed": until(f"{name}: gone from the surface", lambda: not shown("One"), 30, quiet=True); until(f"{name}: there again", lambda: all("'reachable': <true>" in prop(m, "Devices") for m in ("pc", "surface")), 30, quiet=True)
            others(name); stop("One"); until(f"{name}: nothing left", lambda: not any("RigOne" in r for r in running()) and not shown("One"), quiet=True)
            others(name + ", the app gone")
    app("One")


BROWSERS = {"epiphany": ["epiphany", "--private-instance"], "viola": ["viola-browser"],
            "chromium": ["viola-browser-stable", "--user-data-dir=/var/tmp/rig/v", "--no-first-run", "--ozone-platform=wayland", "--password-store=basic"],
            "firefox": ["env", "MOZ_ENABLE_WAYLAND=1", "LD_LIBRARY_PATH=/var/w/firefox/l", "/var/w/firefox/firefox", "--profile", "/var/tmp/rig/f", "--no-remote"]}


def web():
    """Browsers draw by their own clock: a page is typed in, scrolled, and plays a film. On a locked computer none starts to draw."""
    seat("pc", "unlock-session"); time.sleep(1); assert root("pc", "loginctl show-session $(loginctl show-user tester -p Display --value) -p LockedHint").endswith("no")
    assert int(root("pc", "df --output=pcent /run/user/1000 | tail -1").strip(" %")) < 60, "no room"
    if shown("One"): call("surface", "GiveBack", session("surface")); until("nothing is borrowed", lambda: not states("pc"), quiet=True)
    root("pc", "test -f /run/user/1000/page/film.webm || { install -d -o tester /run/user/1000/page /var/tmp/rig /var/tmp/rig/v /var/tmp/rig/f; cp /var/w/page.html /run/user/1000/page/; runuser -u tester -- gst-launch-1.0 -q videotestsrc num-buffers=300 pattern=ball ! video/x-raw,width=640,height=360,framerate=30/1 ! vp8enc deadline=1 ! webmmux ! filesink location=/run/user/1000/page/film.webm; }", t=60)
    def end(name): root("pc", f"systemctl --user -M tester@ kill -s KILL rig-{name} 2>/dev/null; true")
    for name in BROWSERS: end(name)
    until("no browser runs", lambda: not any("P y=" in (w["title"] or "") for m in ("pc", "surface") for w in rows(m)))
    for name in os.environ.get("WEB", "epiphany,viola").split(","):
        # Firefox counts how often it was killed (end) and then asks whether to start in its troubleshoot mode.
        if name == "firefox": do("pc", "sh", "-c", """rm -rf /var/tmp/rig/f; mkdir -p /var/tmp/rig/f; echo 'user_pref("toolkit.startup.max_resumed_crashes", -1); user_pref("browser.aboutwelcome.enabled", false); user_pref("browser.shell.checkDefaultBrowser", false); user_pref("datareporting.policy.dataSubmissionEnabled", false);' > /var/tmp/rig/f/user.js""")
        do("pc", "systemd-run", "--user", "--collect", "-q", "--property=ExitType=cgroup", f"--unit=rig-{name}", *BROWSERS[name], "file:///run/user/1000/page/page.html")
        page = lambda m: next((w for w in rows(m) if "P y=" in (w["title"] or "") and (m == "pc" or w["tag"].startswith("borrow:"))), None)
        said = lambda: {k: v for k, v in re.findall(r"(\w)=(\S*)", (page("surface") or {"title": ""})["title"] or "")}
        w = until(f"{name} runs on the pc", lambda: page("pc"), 60); time.sleep(2)
        borrow(w); until(f"{name} is on the surface", lambda: page("surface")); time.sleep(2)
        a = said(); time.sleep(2); b = said(); print(f"     at rest: {(int(b['f']) - int(a['f'])) / 2:.0f} frames a second")
        w = page("surface"); side = {"viola": 197, "chromium": 197}.get(name, 0); X, Y = w["x"] + side + 120, w["y"] + 420
        hands("surface", "click", X, Y - 420 + w["h"] - 300, "wait", .3); shot("surface", f"{name}-1")
        root("surface", "python3 /var/w/finger.py wheel 5"); time.sleep(1); shot("surface", f"{name}-2")
        until(f"{name}: the wheel scrolls the page", lambda: int(said().get("y", 0)) > 100); root("surface", "python3 /var/w/finger.py wheel -9")
        until(f"{name}: and back", lambda: said().get("y") == "0")
        top = w["y"] + int(os.environ.get("TOP", {"epiphany": 47, "chromium": 33, "viola": 33}.get(name, 90)))
        hands("surface", "click", w["x"] + side + 100, top + 36, "wait", .3, "type", "hello"); until(f"{name}: typed in", lambda: said().get("i") == "hello")
        # WebKit in this image doesn't play it at home either.
        if name != "epiphany": hands("surface", "click", w["x"] + side + 180, top + 140); until(f"{name}: the film plays", lambda: float(said().get("v", 0)) > 1.5); a = said(); time.sleep(3); b = said()
        shot("surface", f"{name}-3")
        if name != "epiphany": print(f"     film: {float(b['v']) - float(a['v']):.1f} s of it in 3 s, {(int(b['f']) - int(a['f'])) / 3:.0f} frames a second")
        if os.environ.get("STAY"): return
        call("surface", "GiveBack", session("surface")); until(f"{name} is home", lambda: not shown("P") and not states("pc")); time.sleep(1); c = page("pc"); print("     home:", c and c["title"], c and c["hidden"]); end(name); time.sleep(1)


def tabs(m): return [e.get("words") for e in (json.loads(do(m, "cat", "/run/user/1000/rig.json", check=False)).get("borrow") or {}).get("edges", [])]
def asking(m): return "'asking': <true>" in prop(m, "Sessions")
def questions():
    """What this computer asks its person stays here, nobody answers it from another one; but the window over there says that it asks.
    s: a dialog of the Shell. a, o: windows of the portals in front of the borrowed one. f: a file dialog of Filer comes along."""
    if states("surface"): call("surface", "GiveBack", session("surface")); time.sleep(1)
    root("pc", "systemctl --user -M tester@ stop rig-ask 2>/dev/null; true"); do("pc", "systemd-run", "--user", "--collect", "-q", "--unit=rig-ask", "python3", "/var/w/ask.py")
    w = until("a window that will ask", lambda: next((w for w in rows("pc") if w["title"] == "Ask"), None)); time.sleep(1)
    borrow(w); v = until("it is on the surface", lambda: shown("Ask")); time.sleep(1.5)
    for k in os.environ.get("ASK", "saof"):
        before = {w["id"] for w in rows("pc")}; hands("surface", "click", v["x"] + 300, v["y"] + 200, "wait", .3, "type", k)
        if k == "f":
            d = until("f: the file dialog came along", lambda: next((w for w in rows("surface") if w["tag"].startswith("borrow:") and w["id"] != v["id"] and w["w"] > 200), None)); shot("surface", "question-f")
            assert not asking("surface"), "a file dialog is no question"
            hands("surface", "key", "esc"); until("f: closed from the surface", lambda: d["id"] not in {w["id"] for w in rows("surface")}); continue
        until(f"{k}: the surface knows that the pc asks", lambda: asking("surface")); until(f"{k}: the tab says so", lambda: any("asking you something" in (t or "") for t in tabs("surface"))); time.sleep(1); shot("pc", f"question-{k}-pc"); shot("surface", f"question-{k}")
        new = [w for w in rows("pc") if w["id"] not in before and w["w"] > 60]; assert (k == "s") == (not new), new
        assert len([w for w in rows("surface") if w["tag"].startswith("borrow:")]) == 1, "a question left"
        for w in new: r = borrow(w); until(f"{k}: {w['app']} can't be borrowed", lambda: failed("surface", r) == ["cant-leave"], 10)
        assert asking("surface"); hands("pc", "key", "esc"); until(f"{k}: answered at the pc, the tab is as before", lambda: not asking("surface") and not any("asking" in (t or "") for t in tabs("surface")))
    call("surface", "GiveBack", session("surface")); root("pc", "systemctl --user -M tester@ stop rig-ask 2>/dev/null; true")


def revoke():
    w = next(x for x in rows("pc") if x["title"] == "One")
    if not shown("One"): borrow(w); until("shown", lambda: shown("One"))
    call("pc", "Revoke", device("pc")); until("revoked: gone from the surface at once", lambda: not shown("One"), 6)
    r = borrow(w); until("the password is asked for again", lambda: "need-password" in failed("surface", r))


STEPS = [first, typing, menu, dialog, second_window, touch, second_session, resize, line, lock, lost_compositor, back, show_on, ends, web, questions, revoke]
if __name__ == "__main__":
    os.makedirs(f"{VM}/out", exist_ok=True)
    names, SHELLS = sys.argv[1:], shells()
    for s in STEPS:
        if not names or s.__name__ in names: s(); others(s.__name__)
    print("done")
