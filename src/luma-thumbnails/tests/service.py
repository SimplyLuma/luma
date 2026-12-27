# SPDX-License-Identifier: Apache-2.0
"""The service with stand-in thumbnailers, in gnome-desktop's real sandbox."""
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

if subprocess.run(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "--proc", "/proc", "true"],
                  capture_output=True).returncode:
    print("SKIP: no sandbox can be made here, so no thumbnailer would run")
    sys.exit(77)

HOME = Path(tempfile.mkdtemp(prefix="luma-thumbnails-test-", dir="/var/tmp"))
os.environ.update(HOME=str(HOME), XDG_CACHE_HOME=str(HOME / "cache"), XDG_DATA_HOME=str(HOME / "data"),
                  GSETTINGS_BACKEND="memory")
KINDS = {
    "good": "/usr/bin/cp %i %o",
    "bad": "/usr/bin/false %i %o",
    "slow": "/usr/bin/sh -c 'sleep 60; : %i %o'",
    "crash": "/usr/bin/sh -c 'kill -SEGV $$; : %i %o'",
    "curious": "/usr/bin/sh -c 'ls /home /root /etc/passwd /var >%o 2>&1 && exit 0; exit 1; : %i'",
}
(HOME / "data/thumbnailers").mkdir(parents=True)
for kind, command in KINDS.items():
    (HOME / f"data/thumbnailers/{kind}.thumbnailer").write_text(
        f"[Thumbnailer Entry]\nExec={command}\nMimeType=application/x-test-{kind};\n")

from gi.repository import Gio, GLib  # noqa: E402  (after the environment)

NAME = "org.projectluma.Thumbnails1"


def png(side):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    row = b"\0" + b"\x20\x80\xe0" * side
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(row * side)) + chunk(b"IEND", b""))


def a_file(name, age=100):
    path = HOME / name
    path.write_bytes(png(64))
    when = int(time.time()) - age
    os.utime(path, (when, when))
    return path.as_uri(), when


def entry(uri, where):
    return HOME / "cache/thumbnails" / where / (hashlib.md5(uri.encode()).hexdigest() + ".png")


bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
service = subprocess.Popen([sys.argv[1], "--limit", "2", "--idle", "2", "--at-once", "2"])
end = time.monotonic() + 10
while not bus.call_sync("org.freedesktop.DBus", "/", "org.freedesktop.DBus", "NameHasOwner",
                        GLib.Variant("(s)", (NAME,)), None, 0, -1, None).unpack()[0]:
    assert time.monotonic() < end, "the service did not come up"
    time.sleep(.02)
context = GLib.MainContext.default()


def ask(uri, kind, modified, pixels=192):
    """A dict that fills when the answer comes."""
    result = {}

    def done(source, answer):
        try:
            source.call_finish(answer)
            result["said"] = "made"
        except GLib.Error as error:
            result["said"] = (Gio.DBusError.get_remote_error(error) or error.message).rsplit(".", 1)[-1]
    bus.call(NAME, "/org/projectluma/Thumbnails1", NAME, "Create",
             GLib.Variant("(ssxu)", (uri, f"application/x-test-{kind}", modified, pixels)), None, 0, 30000, None, done)
    return result


def wait(*results, seconds=10):
    limit = time.monotonic() + seconds
    while not all(results):
        assert time.monotonic() < limit, results
        context.iteration(False) or time.sleep(.005)
    return [result["said"] for result in results]


try:
    # Two callers want one picture: it is made once, both are told.
    uri, when = a_file("good.x")
    assert wait(ask(uri, "good", when), ask(uri, "good", when)) == ["made", "made"]
    assert b"Thumb::MTime\0" + str(when).encode() in entry(uri, "large").read_bytes()
    big, when = a_file("big.x")
    assert wait(ask(big, "good", when, 400)) == ["made"] and entry(big, "x-large").exists()

    # What can't be shown is noted, so nobody tries it again until it changes.
    for kind in ("bad", "crash", "curious"):
        uri, when = a_file(kind + ".x")
        assert wait(ask(uri, kind, when)) == ["Failed"], kind
        assert entry(uri, "fail/gnome-thumbnail-factory").exists(), kind

    # A picture that never ends is ended, and doesn't hold the others up.
    slow, when = a_file("slow.x")
    fine, fine_when = a_file("fine.x")
    begun = time.monotonic()
    first, second = ask(slow, "slow", when), ask(fine, "good", fine_when)
    assert wait(second) == ["made"] and time.monotonic() - begun < 1.9
    assert wait(first) == ["Failed"] and 1.8 < time.monotonic() - begun < 5
    assert entry(slow, "fail/gnome-thumbnail-factory").exists()
    time.sleep(.2)
    left = subprocess.run(["pgrep", "-f", "sleep 60"], capture_output=True, text=True).stdout
    assert not left, "the slow thumbnailer lives on: " + left

    # Still being written; no thumbnailer; a file that has gone; nonsense.
    fresh, when = a_file("fresh.x", age=0)
    assert wait(ask(fresh, "good", when)) == ["Busy"]
    other, when = a_file("other.x")
    assert wait(ask(other, "unknown", when)) == ["NotSupported"]
    assert wait(ask((HOME / "gone.x").as_uri(), "good", 1)) == ["Failed"]
    assert wait(ask("no address", "good", 1)) == ["InvalidArgs"]

    # Nothing is left behind, and with nothing to do it leaves.
    assert not list(Path("/tmp").glob("luma-thumbnails-??????"))
    assert service.wait(6) == 0
    print("luma-thumbnails: ok")
finally:
    service.kill()
    shutil.rmtree(HOME, ignore_errors=True)
