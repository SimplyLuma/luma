#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""What this start took and what the idle computer costs, as JSON. Runs in the guest as root, from standard input.

    guest.py start          times of this start, in seconds of the monotonic clock
    guest.py idle SECONDS   memory, and what every process did in between
"""
import json
import os
import re
import subprocess
import sys
import time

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
    return found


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


if __name__ == "__main__":
    print(json.dumps(start() if sys.argv[1] == "start" else idle(int(sys.argv[2]))))
