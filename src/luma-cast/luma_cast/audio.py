# SPDX-License-Identifier: MPL-2.0
"""The session's sound output: a PipeWire sink named after the receiver.

The sink is a PipeWire null sink (`support.null-audio-sink`) created by a
`pw-cli` child of the service (:class:`CastSink`). The graph always drives it,
so the cast pipeline captures its monitor whether or not anything is playing:
a silent laptop casts silence instead of stalling the pipeline. The node
belongs to that child's PipeWire connection, and the child is killed by the
kernel when the service dies (PR_SET_PDEATHSIG), so the sink vanishes with the
service, even after SIGKILL. This module also makes it the default output while
casting and puts the person's own choice back afterwards.

The node is marked node.network=true, so Luma's output policy
(luma-audio-devices) never prompts "Use for sound?" for it, and each session
uses a new node name, so a stale remembered default can never select it.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time

from .state import atomic_write, runtime_dir

AUDIO_FILE = "audio-restore.json"


def _run(*args: str, timeout: float = 3.0) -> str:
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=timeout).stdout


def _metadata_value(output: str, key: str) -> str | None:
    match = re.search(rf"key:'{re.escape(key)}' value:'(.*?)' type:", output)
    if not match:
        return None
    value = match.group(1)
    try:
        return json.loads(value).get("name")
    except ValueError:
        return value


def configured_default_sink() -> str | None:
    if not shutil.which("pw-metadata"):
        return None
    try:
        output = _run("pw-metadata", "-n", "default", "0", "default.configured.audio.sink")
    except (subprocess.SubprocessError, OSError):
        return None
    return _metadata_value(output, "default.configured.audio.sink")


def _set_configured(name: str | None) -> None:
    if name:
        value = json.dumps({"name": name})
        _run("pw-metadata", "-n", "default", "0", "default.configured.audio.sink", value, "Spa:String:JSON")
    else:
        _run("pw-metadata", "-n", "default", "-d", "0", "default.configured.audio.sink")


def node_present(name: str) -> bool:
    try:
        output = _run("pw-cli", "ls", "Node")
    except (subprocess.SubprocessError, OSError):
        return False
    return f'node.name = "{name}"' in output


def _die_with_parent() -> None:
    """preexec_fn: the kernel sends SIGTERM to the child when luma-cast exits for any reason."""
    import ctypes
    import signal

    libc = ctypes.CDLL("libc.so.6", use_errno=True)
    libc.prctl(1, signal.SIGTERM)  # PR_SET_PDEATHSIG


def _spa_quote(text: str) -> str:
    return '"' + text.replace("\\", "").replace('"', "'") + '"'


class CastSink:
    """One null sink per session, alive while this object's pw-cli child runs."""

    def __init__(self, node_name: str, description: str) -> None:
        self.node_name = node_name
        self.description = description
        self.process: subprocess.Popen | None = None

    def start(self, wait: float = 3.0) -> bool:
        if self.process is not None and self.process.poll() is None:
            return True
        if not shutil.which("pw-cli"):
            return False
        props = ("{ factory.name=support.null-audio-sink "
                 f"node.name={_spa_quote(self.node_name)} node.description={_spa_quote(self.description)} "
                 "media.class=Audio/Sink audio.position=[ FL FR ] audio.channels=2 audio.rate=48000 "
                 "node.network=true node.virtual=false luma.cast.session=true "
                 "monitor.channel-volumes=true object.linger=false }")
        try:
            self.process = subprocess.Popen(
                ["pw-cli", "-m", "create-node", "adapter", props], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
                preexec_fn=_die_with_parent)
        except OSError:
            self.process = None
            return False
        deadline = time.monotonic() + wait
        while not node_present(self.node_name):
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.stop()
                return False
            time.sleep(0.05)
        return True

    def stop(self) -> None:
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class DefaultOutput:
    def __init__(self) -> None:
        self.previous: str | None = None
        self.active_name: str | None = None

    def switch_to(self, node_name: str, wait: float = 3.0) -> bool:
        """Make the cast sink the default. Records the previous choice for any restore path."""
        if not shutil.which("pw-metadata"):
            return False
        deadline = time.monotonic() + wait
        while not node_present(node_name):
            if time.monotonic() > deadline:
                return False
            time.sleep(0.1)
        self.previous = configured_default_sink()
        atomic_write(runtime_dir() / AUDIO_FILE, json.dumps({"previous": self.previous, "cast": node_name}))
        try:
            _set_configured(node_name)
        except (subprocess.SubprocessError, OSError):
            return False
        self.active_name = node_name
        return True

    def restore(self) -> None:
        if self.active_name is None:
            return
        restore_default_sink({"previous": self.previous, "cast": self.active_name})
        (runtime_dir() / AUDIO_FILE).unlink(missing_ok=True)
        self.active_name = None


def restore_default_sink(record: dict) -> None:
    """Put back the configured default output, unless the person picked another one meanwhile."""
    current = configured_default_sink()
    if current not in (None, record.get("cast")):
        return
    try:
        _set_configured(record.get("previous"))
    except (subprocess.SubprocessError, OSError):
        pass
