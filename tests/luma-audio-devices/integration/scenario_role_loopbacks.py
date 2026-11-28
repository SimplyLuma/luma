#!/usr/bin/python3
# SPDX-License-Identifier: MPL-2.0
"""Role loopbacks never chain into each other (luma/linking/role-loopback-target).

Starts its own pipewire and wireplumber in a private runtime with the
role-based loopbacks a phone package ships (Multimedia below Ringtone, which
corks lower roles) and no device monitors, so there is no sink at first, as
on a TV whose HDMI display sleeps. Without the hook, the Multimedia loopback
plays into the Ringtone loopback, and every Multimedia stream stays corked
after a sink appears.

Prints one line per check and exits non-zero if any check failed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

ROLES = """
wireplumber.profiles = {
  main = {
    policy.linking.role-based.loopbacks = required
    monitor.alsa = disabled
    monitor.alsa-midi = disabled
    monitor.bluez = disabled
    monitor.bluez-midi = disabled
    monitor.v4l2 = disabled
    monitor.libcamera = disabled
  }
}
wireplumber.settings = {
  node.stream.default-media-role = "Multimedia"
}
wireplumber.components.rules = [
  {
    matches = [ { provides = "~loopback.sink.*" } ]
    actions = {
      merge = {
        arguments = {
          capture.props = {
            policy.role-based.target = true
            audio.position = [ FL, FR ]
            media.class = Audio/Sink
          }
          playback.props = {
            node.passive = true
            media.role = "Loopback"
          }
        }
        requires = [ support.export-core, pw.node-factory.adapter ]
      }
    }
  }
]
wireplumber.components = [
  {
    type = virtual, provides = policy.linking.role-based.loopbacks
    requires = [ loopback.sink.role.multimedia loopback.sink.role.ringtone ]
  }
  {
    name = libpipewire-module-loopback, type = pw-module
    arguments = {
      node.name = "loopback.sink.role.multimedia"
      node.description = "Multimedia"
      capture.props = {
        device.intended-roles = [ "Music", "Movie", "Game", "Multimedia" ]
        policy.role-based.priority = 10
        policy.role-based.action.same-priority = "mix"
        policy.role-based.action.lower-priority = "mix"
      }
    }
    provides = loopback.sink.role.multimedia
  }
  {
    name = libpipewire-module-loopback, type = pw-module
    arguments = {
      node.name = "loopback.sink.role.ringtone"
      node.description = "Ringtone"
      capture.props = {
        device.intended-roles = [ "Ringtone" ]
        policy.role-based.priority = 25
        policy.role-based.action.same-priority = "mix"
        policy.role-based.action.lower-priority = "cork"
      }
    }
    provides = loopback.sink.role.ringtone
  }
]
"""

RESULTS: list[bool] = []


def check(ok: bool, text: str) -> None:
    RESULTS.append(ok)
    print(("PASS " if ok else "FAIL ") + text, flush=True)


def links(env: dict) -> list[tuple[str, str]]:
    dump = json.loads(subprocess.run(["pw-dump"], env=env, capture_output=True, text=True,
                                     timeout=20).stdout or "[]")
    names = {o["id"]: o["info"]["props"].get("node.name") for o in dump
             if o.get("type", "").endswith(":Node")}
    return [(names.get(o["info"]["output-node-id"]), names.get(o["info"]["input-node-id"]))
            for o in dump if o.get("type", "").endswith(":Link")]


def wait_for(predicate, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.3)
    return predicate()


def chained(pairs) -> list[tuple[str, str]]:
    return [(a, b) for a, b in pairs
            if (a or "").startswith("output.loopback.sink.role.")
            and (b or "").startswith("input.loopback.sink.role.")]


def main() -> int:
    for tool in ("pipewire", "wireplumber", "pw-dump", "pw-cli", "pw-cat"):
        if not shutil.which(tool):
            print(f"SKIP {tool} is not installed")
            return 0
    run = Path(tempfile.mkdtemp(prefix="luma-role-loopbacks."))
    env = dict(os.environ,
               XDG_RUNTIME_DIR=str(run / "runtime"), XDG_CONFIG_HOME=str(run / "config"),
               XDG_STATE_HOME=str(run / "state"), WIREPLUMBER_DEBUG="s-luma-output-policy:4")
    env.pop("PIPEWIRE_REMOTE", None)
    for name in ("XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        Path(env[name]).mkdir(mode=0o700, parents=True)
    conf = Path(env["XDG_CONFIG_HOME"]) / "wireplumber/wireplumber.conf.d"
    conf.mkdir(parents=True)
    # Same name as the phone package's fragment, which it replaces.
    (conf / "media-role-nodes.conf").write_text(ROLES, encoding="utf-8")
    procs = []
    try:
        procs.append(subprocess.Popen(["pipewire"], env=env, stdout=subprocess.DEVNULL,
                                      stderr=open(run / "pipewire.log", "w")))
        time.sleep(1)
        procs.append(subprocess.Popen(["wireplumber"], env=env, stdout=subprocess.DEVNULL,
                                      stderr=open(run / "wireplumber.log", "w")))
        loopbacks = wait_for(lambda: {"output.loopback.sink.role.multimedia",
                                      "output.loopback.sink.role.ringtone"}
                             <= {a for a, _b in links(env)} | _nodes(env), 15)
        check(loopbacks, "the Multimedia and Ringtone loopbacks exist")
        time.sleep(2)
        check(not chained(links(env)),
              f"with no sink, no role loopback plays into another: {chained(links(env))}")
        subprocess.run(["pw-cli", "create-node", "adapter",
                        "{ factory.name=support.null-audio-sink node.name=it-speaker "
                        "media.class=Audio/Sink object.linger=true audio.position=[FL FR] "
                        "priority.session=1000 }"],
                       env=env, capture_output=True, timeout=10)
        check(wait_for(lambda: ("output.loopback.sink.role.multimedia", "it-speaker") in links(env)),
              "a sink that appears takes the Multimedia loopback")
        check(not chained(links(env)), "still no loopback into a loopback")
        raw = run / "silence.raw"
        raw.write_bytes(bytes(48000 * 4 // 2))
        try:
            played = subprocess.run(["pw-cat", "-p", "--raw", "--volume=0", "--format=s16",
                                     "--rate=48000", "--channels=2", "--media-role=Music", str(raw)],
                                    env=env, capture_output=True, timeout=10).returncode == 0
        except subprocess.TimeoutExpired:
            played = False
        check(played, "a Music stream plays through the Multimedia loopback (not corked)")
    finally:
        for proc in reversed(procs):
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(5)
            except subprocess.TimeoutExpired:
                proc.kill()
        if all(RESULTS):
            shutil.rmtree(run, ignore_errors=True)
        else:
            print(f"logs kept in {run}")
    return 0 if all(RESULTS) else 1


def _nodes(env: dict) -> set[str]:
    dump = json.loads(subprocess.run(["pw-dump"], env=env, capture_output=True, text=True,
                                     timeout=20).stdout or "[]")
    return {o["info"]["props"].get("node.name") for o in dump if o.get("type", "").endswith(":Node")}


if __name__ == "__main__":
    sys.exit(main())
