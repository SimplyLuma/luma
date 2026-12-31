#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""What this start took and what the idle computer costs, as JSON. Runs in the guest as root, from standard input.

    guest.py start          times of this start, in seconds of the monotonic clock, and the CPU time spent since
    guest.py idle SECONDS   memory, and what every process did in between
    guest.py caches         Python files that every start translates again, because their cache is missing or refused
    guest.py signin         sign out and in again: files forced to the drive and programs started until the desktop is there
    guest.py apps SECONDS   what each of Luma's apps does while it is open and nobody touches it
"""
import importlib.util
import json
import os
import pwd
import re
import struct
import subprocess
import sys
import time
from pathlib import Path

MARKS = {"login": r"Started gdm\.service", "session": r"session opened for user \S+\(uid=\d{4,}\)",
         "desktop": r"systemd\[\d{2,}\]: Started org\.gnome\.Shell@", "finished": r"systemd\[1\]: Startup finished in"}


def read(path):
    try:
        with open(path) as file:
            return file.read()
    except OSError:
        return ""


def number(text, name):
    found = re.search(rf"^{name}:?\s+(\d+)", text, re.M)
    return int(found[1]) if found else 0


def start():
    journal = subprocess.run(["journalctl", "-b", "-o", "short-monotonic", "--no-pager"], capture_output=True, text=True).stdout
    found = {}
    for name, mark in MARKS.items():
        match = re.search(rf"^\[\s*([\d.]+)\] .*{mark}", journal, re.M)
        found[name] = float(match[1]) if match else None
    found["start_cpu"] = round(sum(number(read(f"/sys/fs/cgroup/{part}.slice/cpu.stat"), "usage_usec") for part in ("system", "user")) / 1e6, 1)
    return found


#: Where the system's Python and the apps that come with it keep their code.
PYTHON_CODE = ("/usr/lib/python3*/site-packages", "/usr/lib64/python3*/site-packages", "/usr/share/luma*", "/usr/libexec/luma*",
               "/var/lib/flatpak/app/*/current/active/files/lib/python3*/site-packages",
               "/var/lib/flatpak/app/*/current/active/files/share",
               "/var/lib/flatpak/runtime/org.projectluma.Platform/*/*/active/files/lib/python3*/site-packages")


def cache_holds(source, tag=sys.implementation.cache_tag):
    """Whether Python would take the cache of this file. What it checks: importlib._bootstrap_external."""
    cache = source.parent / "__pycache__" / f"{source.stem}.{tag}.pyc"
    try:
        with open(cache, "rb") as file:
            magic, flags, stamp, size = struct.unpack("<4sIII", file.read(16))
        if magic != importlib.util.MAGIC_NUMBER:
            return False
        if flags == 0:
            now = source.stat()
            return stamp == int(now.st_mtime) & 0xFFFFFFFF and size == now.st_size & 0xFFFFFFFF
        if flags == 1:      # never checked against the source
            return True
        with open(cache, "rb") as file:
            return file.read(16)[8:] == importlib.util.source_hash(source.read_bytes())
    except (OSError, struct.error):
        return False


def caches(root="/"):
    refused = {}
    for pattern in PYTHON_CODE:
        for top in Path(root).glob(pattern.lstrip("/")):
            for source in top.rglob("*.py") if top.is_dir() else ():
                if not cache_holds(source):
                    name = str(source.relative_to(top)).split("/")[0]
                    refused[f"{top}/{name}"] = refused.get(f"{top}/{name}", 0) + 1
    return {"python_files_without_cache": sum(refused.values()), "worst": sorted(refused.items(), key=lambda row: -row[1])[:15]}


TRACE = "/sys/kernel/tracing"
EVENTS = ("syscalls/sys_enter_fsync", "syscalls/sys_enter_fdatasync", "syscalls/sys_enter_syncfs", "sched/sched_process_exec")


def trace(path, text):
    with open(f"{TRACE}/{path}", "w") as file:
        file.write(text)


def signin_counts(lines):
    who = {}
    for line in lines:
        sync = re.match(r"\s*(.+)-\d+\s+\[\d+\].*: sys_(?:fsync|fdatasync|syncfs)\(", line)
        if sync:
            who[sync[1]] = who.get(sync[1], 0) + 1
    return {"signin_syncs": sum(who.values()), "signin_programs": sum(": sched_process_exec:" in line for line in lines),
            "signin_syncs_by": sorted(who.items(), key=lambda row: -row[1])[:15]}


def desktops():
    said = subprocess.run(["journalctl", "-b", "-o", "cat", "--no-pager", "-g", r"^Started org\.gnome\.Shell@"], capture_output=True, text=True).stdout
    return len(said.splitlines())


def signin(after=30):
    """GDM signs the person in by itself again when it starts anew."""
    before = desktops()
    trace("trace", ""), trace("buffer_size_kb", "8192")
    for event in EVENTS:
        trace(f"events/{event}/enable", "1")
    try:
        began = time.monotonic()
        # GDM signs in by itself once per start of the computer, unless it finds no trace of that.
        subprocess.run(["systemctl", "stop", "gdm"], check=True)
        Path("/run/gdm/ran-once").unlink(missing_ok=True)
        subprocess.run(["systemctl", "start", "gdm"], check=True)
        # The login screen's own Shell, or straight the person's: the person's session decides.
        while desktops() == before or not subprocess.run(["loginctl", "list-sessions", "--no-legend"], capture_output=True, text=True).stdout.count(" seat0 "):
            if time.monotonic() - began > 120:
                raise SystemExit("no desktop 120 s after GDM started again")
            time.sleep(1)
        time.sleep(after)
        lines = read(f"{TRACE}/trace").splitlines()
    finally:
        for event in EVENTS:
            trace(f"events/{event}/enable", "0")
    return signin_counts(lines)


def processes():
    found = {}
    for pid in filter(str.isdigit, os.listdir("/proc")):
        stat = read(f"/proc/{pid}/stat")
        if not stat or not read(f"/proc/{pid}/cmdline"):  # gone, or the kernel's own
            continue
        fields = stat[stat.rfind(")") + 2:].split()
        try:
            threads = os.listdir(f"/proc/{pid}/task")
        except OSError:
            continue
        waits = sum(number(read(f"/proc/{pid}/task/{thread}/status"), "voluntary_ctxt_switches") for thread in threads)
        found[pid] = {"ticks": int(fields[11]) + int(fields[12]), "waits": waits, "written": number(read(f"/proc/{pid}/io"), "write_bytes")}
    return found


def idle(seconds):
    forks = number(read("/proc/stat"), "processes")
    before, began = processes(), time.monotonic()
    time.sleep(seconds)
    after, took = processes(), time.monotonic() - began
    forks = number(read("/proc/stat"), "processes") - forks
    memory, own = read("/proc/meminfo"), str(os.getpid())
    rows, zero = [], {"ticks": 0, "waits": 0, "written": 0}
    for pid, now in after.items():
        if pid == own:
            continue
        then, rollup = before.get(pid, zero), read(f"/proc/{pid}/smaps_rollup")
        try:
            program = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            program = ""
        rows.append({"command": read(f"/proc/{pid}/cmdline").replace("\0", " ").strip()[:160], "python": "/python3" in program,
                     "unit": read(f"/proc/{pid}/cgroup").strip().rsplit("/", 1)[-1], "pss_kb": number(rollup, "Pss") + number(rollup, "SwapPss"),
                     "cpu_ms": (now["ticks"] - then["ticks"]) * 1000 // os.sysconf("SC_CLK_TCK"),
                     "wakeups": round((now["waits"] - then["waits"]) / took, 2), "written_kb": (now["written"] - then["written"]) // 1024})
    rows.sort(key=lambda row: -row["pss_kb"])
    return {"seconds": round(took), "used_mb": (number(memory, "MemTotal") - number(memory, "MemAvailable")) // 1024,
            "swap_mb": (number(memory, "SwapTotal") - number(memory, "SwapFree")) // 1024,
            "pss_mb": sum(row["pss_kb"] for row in rows) // 1024, "python_mb": sum(row["pss_kb"] for row in rows if row["python"]) // 1024,
            "python_count": sum(row["python"] for row in rows), "process_count": len(rows),
            "cpu_ms_per_minute": round(sum(row["cpu_ms"] for row in rows) * 60 / took), "wakeups_per_second": round(sum(row["wakeups"] for row in rows), 1),
            "programs_started_per_minute": round(forks * 60 / took, 1), "processes": rows}


def session():
    """The person signed in: (user id, name)."""
    uid = min(int(name) for name in os.listdir("/run/user") if int(name) >= 1000)
    return uid, pwd.getpwuid(uid).pw_name


def apps(seconds, settle=25):
    """Open each of Luma's apps alone, leave it alone, close it. A still window should wake for nothing."""
    uid, person = session()
    person_runs = ["runuser", "-u", person, "--", "env", f"XDG_RUNTIME_DIR=/run/user/{uid}", "WAYLAND_DISPLAY=wayland-0",
                   f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus"]
    names = subprocess.run(["flatpak", "list", "--app", "--system", "--columns=application"], capture_output=True, text=True).stdout.split()
    found = {}
    for name in names:
        subprocess.run([*person_runs, "systemd-run", "--user", "-q", "--collect", "flatpak", "run", name], capture_output=True)
        time.sleep(settle)
        mine = lambda row: f"-{name}-" in row["unit"]   # app-flatpak-NAME-NUMBER.scope
        seen = [row for row in idle(seconds)["processes"] if mine(row)]
        subprocess.run([*person_runs, "flatpak", "kill", name], capture_output=True)
        time.sleep(2)
        if seen:
            found[name] = {"wakeups": round(sum(row["wakeups"] for row in seen), 1), "pss_mb": sum(row["pss_kb"] for row in seen) // 1024,
                           "cpu_ms_per_minute": round(sum(row["cpu_ms"] for row in seen) * 60 / seconds)}
    return {"open_app_wakeups_per_second": max((one["wakeups"] for one in found.values()), default=None), "apps": found}


if __name__ == "__main__":
    asked = sys.argv[1]
    print(json.dumps(start() if asked == "start" else caches() if asked == "caches" else signin() if asked == "signin" else
                     apps(int(sys.argv[2])) if asked == "apps" else idle(int(sys.argv[2]))))
