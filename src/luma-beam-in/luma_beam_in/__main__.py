# SPDX-License-Identifier: MPL-2.0
"""luma-beam-in: run a cast-in bridge under Beam's receiver settings.

    luma-beam-in allow BRIDGE    exit 0 when BRIDGE may run, 1 otherwise (ExecCondition)
    luma-beam-in exec BRIDGE     run BRIDGE in the foreground (ExecStart)
    luma-beam-in status          settings and the decision for every bridge
    luma-beam-in notify          turn new bridge events into notifications
    luma-beam-in reconcile       restart the bridges when a decision changed
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys

from . import bridges, policy, settings, state


def cmd_allow(bridge: str) -> int:
    decision = policy.decide(bridge, settings.load())
    print(f"{bridge}: {'run' if decision.run else 'off'} ({decision})", file=sys.stderr)
    if not decision.run:
        state.set_state(bridge, state="off", reason=decision.reason)
    return 0 if decision.run else 1


def cmd_exec(bridge: str) -> int:
    s = settings.load()
    decision = policy.decide(bridge, s)
    if not decision.run:
        state.set_state(bridge, state="off", reason=decision.reason)
        print(f"{bridge}: off ({decision})", file=sys.stderr)
        return 0
    module = bridges.load(bridge)
    sdir = state.state_dir(bridge)
    argv = module.command(s, decision, sdir)
    env = dict(os.environ)
    # Bridges get no session bus: no Secret Service, no keys (ADR-059 section 6).
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    env.update(getattr(module, "environment", lambda *a: {})(s, decision, sdir))
    watch = getattr(module, "watch", None)
    print(f"{bridge}: {decision}: {' '.join(argv)}", file=sys.stderr, flush=True)
    child = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def forward(signum, _frame):
        if child.poll() is None:
            child.send_signal(signum)

    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(signum, forward)
    state.set_state(bridge, state="advertising", name=s.display_name, open_lan=decision.open_lan,
                    admission=policy.ADMISSION[bridge], reason=decision.reason)
    assert child.stdout is not None
    for raw in child.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\n")
        sys.stderr.write(line + "\n")
        sys.stderr.flush()
        if watch:
            event = watch(line)
            if event:
                kind = event.pop("kind")
                state.emit(bridge, kind, **event)
                if kind in ("session", "idle"):
                    state.set_state(bridge, state="playing" if kind == "session" else "advertising",
                                    name=s.display_name, **event)
    code = child.wait()
    state.set_state(bridge, state="stopped", exit=code)
    return code if code >= 0 else 128 - code


def decisions(s) -> dict:
    return {b: [d.run, d.open_lan, d.code] for b in policy.ADMISSION for d in [policy.decide(b, s)]}


def cmd_reconcile() -> int:
    s = settings.load()
    current = json.dumps([decisions(s), s.display_name], sort_keys=True)
    marker = state.runtime_dir() / "decisions"
    try:
        previous = marker.read_text()
    except OSError:
        previous = None
    marker.write_text(current)
    if previous is not None and previous != current:
        subprocess.run(["systemctl", "--user", "restart", "luma-beam-in.target"], check=False)
    return 0


def cmd_status() -> int:
    s = settings.load()
    out = {"reach": s.reach, "ask_first": s.ask_first, "room_mode": s.room_mode,
           "room_code": bool(s.room_code), "name": s.display_name, "bridges": {}}
    for bridge in policy.ADMISSION:
        d = policy.decide(bridge, s)
        out["bridges"][bridge] = {"run": d.run, "reason": d.reason, "open_lan": d.open_lan,
                                  "code": "room" if d.code and d.code != "random" else d.code}
    print(json.dumps(out, indent=2))
    return 0


NOTIFY_TITLES = {
    "code": "Enter this code on the other device",
    "session": "Beam: receiving",
}


def cmd_notify() -> int:
    offset_file = state.runtime_dir() / "notify.offset"
    try:
        since = int(offset_file.read_text())
    except (OSError, ValueError):
        since = 0
    events, offset = state.read_events(since)
    offset_file.write_text(str(offset))
    for event in events:
        title = NOTIFY_TITLES.get(event.get("kind", ""))
        if not title:
            continue
        body = event.get("code") or event.get("sender") or event.get("bridge", "")
        if event.get("kind") == "code":
            body = f"{event['code']}  ({event.get('label', event.get('bridge', ''))})"
        subprocess.run(["gdbus", "call", "--session", "--dest", "org.freedesktop.Notifications",
                        "--object-path", "/org/freedesktop/Notifications",
                        "--method", "org.freedesktop.Notifications.Notify", "Beam", "0",
                        "cast", title, body, "[]", "{}", "30000"],
                       check=False, stdout=subprocess.DEVNULL)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["allow"] and len(args) == 2:
        return cmd_allow(args[1])
    if args[:1] == ["exec"] and len(args) == 2:
        return cmd_exec(args[1])
    if args == ["status"]:
        return cmd_status()
    if args == ["notify"]:
        return cmd_notify()
    if args == ["reconcile"]:
        return cmd_reconcile()
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
