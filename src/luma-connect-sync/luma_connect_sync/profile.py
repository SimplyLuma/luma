# SPDX-License-Identifier: Apache-2.0
"""What each device says about itself, for Luma Connect's device list.

Every member writes one record, named by its device id, to the ``device-profiles`` zone: its hardware (vendor, model,
CPU, architecture, form), its OS release and, per category, whether it syncs here and how that went. Other devices
read it to show "Surface Pro 12 · ARM" and one mark per device on every category. A record is only trusted when the
device it names wrote it.

The record holds no clock that moves on every cycle: it is written only when something in it changed (or once a day),
so one device's write never makes the others write back (sync-hazards review, class 7).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

from . import device_data

ZONE = "device-profiles"
VERSION = 1
REFRESH = 86400

# DMI chassis types (SMBIOS 3.x, 7.4.1) as the form the device list shows.
_DESKTOP = {"3", "4", "5", "6", "7", "13", "15", "16", "24", "35", "36"}
_LAPTOP = {"8", "9", "10", "14", "31", "32"}       # convertibles and detachables work as laptops
FORMS = ("desktop", "laptop", "tablet", "phone", "tv", "handheld")


def _read(path: str) -> str:
    try:
        return Path(path).read_text(errors="replace").replace("\0", "").strip()
    except OSError:
        return ""


def _machine_info() -> dict[str, str]:
    out = {}
    for line in _read("/etc/machine-info").splitlines():
        key, _, value = line.partition("=")
        out[key.strip()] = value.strip().strip('"')
    return out


def os_release() -> dict[str, str]:
    out = {}
    for line in _read("/etc/os-release").splitlines():
        key, _, value = line.partition("=")
        if key:
            out[key.strip()] = value.strip().strip('"')
    return {"name": out.get("NAME", ""), "version": out.get("VERSION", ""), "build": out.get("IMAGE_VERSION") or out.get("BUILD_ID", "")}


def cpu() -> str:
    """The processor as the system names it: /proc/cpuinfo's model name, else the SoC (ARM boards and phones)."""
    for line in _read("/proc/cpuinfo").splitlines():
        key, _, value = line.partition(":")
        if key.strip() in {"model name", "Model name"} and value.strip():
            return " ".join(value.split())
    family, machine = _read("/sys/devices/soc0/family"), _read("/sys/devices/soc0/machine")
    if machine:
        return f"{family} {machine}".strip() if family and family.lower() not in machine.lower() else machine
    compatible = _read("/sys/firmware/devicetree/base/compatible").split("\0")[0] if Path("/sys/firmware/devicetree/base/compatible").exists() else ""
    return compatible


def hardware() -> dict[str, str]:
    vendor, model = _read("/sys/class/dmi/id/sys_vendor"), _read("/sys/class/dmi/id/product_name")
    if not model:
        model = _read("/sys/firmware/devicetree/base/model")
    return {"vendor": vendor, "model": model}


def form() -> str:
    """desktop | laptop | tablet | phone | tv | handheld: finer than the sync class (computer | handheld | tv)."""
    configured = os.environ.get("LUMA_DEVICE_FORM", "")
    if configured in FORMS:
        return configured
    chassis = _machine_info().get("CHASSIS", "")
    if chassis:
        return {"handset": "phone", "tablet": "tablet", "tv": "tv", "desktop": "desktop", "laptop": "laptop",
                "convertible": "laptop", "server": "desktop", "vm": "desktop", "embedded": "handheld"}.get(chassis, "desktop")
    dmi = _read("/sys/class/dmi/id/chassis_type")
    if dmi:
        return "tablet" if dmi == "30" else "laptop" if dmi in _LAPTOP else "desktop" if dmi in _DESKTOP else "desktop"
    tree = _read("/sys/firmware/devicetree/base/chassis-type")
    return {"handset": "phone", "tablet": "tablet", "tv": "tv", "watch": "handheld", "laptop": "laptop"}.get(tree, "desktop")


def local(device_class: str) -> dict:
    """This device's own facts (no account data)."""
    return {"v": VERSION, "class": device_class, "form": form(), **hardware(), "cpu": cpu(), "arch": os.uname().machine,
            "os": os_release()}


def category_states(sync) -> dict[str, str]:
    """Per category on this device: ok | held (another account's, or nobody knows whose) | wait | bad | own (turned off here: it keeps its own) | paused | soon | new.
    Only states, no times: see the module docstring."""
    from .sync import CATEGORIES, PHASE_ONE
    settings = sync.settings()
    last = sync.local.get("last", {})
    paused = not settings["enabled"] or last.get("state") in {"paused", "revoked"}
    infos = [sync.appdata.info(app) for app in _local_apps(sync)]
    conflicts = sync.recent_conflicts() if hasattr(sync, "recent_conflicts") else \
        [c for c in sync.local.get("conflicts", []) if time.time() - c.get("at", 0) < 86400]
    installs = sync._kv_prefix("install:")
    settings_last = sync.local.get("settings_last")
    out = {}
    for name in CATEGORIES:
        if name not in PHASE_ONE:
            out[name] = "soon"
        elif not settings["categories"].get(name):
            out[name] = "own"
        elif paused:
            out[name] = "paused"
        elif getattr(sync, "owners", None) is not None and sync.owners.reason(name if name in device_data.TYPES else "settings"):
            out[name] = "held"
        elif name == "app_data":
            out[name] = "bad" if conflicts else "wait" if any(i.get("state") in {"waiting", "waiting_update", "restoring"} for i in infos) else \
                "ok" if any(i.get("last_synced") for i in infos) or not infos else "new"
        elif name == "apps":
            states = {entry.get("state") for entry in installs.values()}
            out[name] = "bad" if "failed" in states else "wait" if states & {"installing", "restoring"} else \
                "ok" if last.get("last_sync") else "new"
        elif name in {"wifi", "passwords"}:
            out[name] = "ok" if sync.local.get(f"{name}_last") else "new"
        else:
            out[name] = "ok" if settings_last else "new"
    return out


def _local_apps(sync) -> list[str]:
    with sync.local.lock:
        rows = sync.local.db.execute("SELECT key FROM kv WHERE key LIKE 'app:%'").fetchall()
    return [key[len("app:"):] for (key,) in rows]


def record(sync) -> dict:
    # Apps follow me (on | ask | off): another device's Depot ticks this one's "Also on" chip only when it is on.
    value = {**local(sync.device_class), "categories": category_states(sync), "apps_follow": sync.settings().get("apps_follow", "on")}
    # Which recovery key was made here and which one the person has kept here (sync.recovery_owed).
    recovery = {k: v for k, v in {"made": sync.local.get("recovery_made"), "kept": sync.local.get("recovery_kept")}.items() if v}
    return {**value, "recovery": recovery} if recovery else value


def _digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def publish(sync) -> bool:
    """Write this device's record when it changed, or once a day. True when written."""
    value = record(sync)
    digest = _digest(value)
    sent = sync.local.get("profile_sent", {})
    if sent.get("digest") == digest and time.time() - sent.get("at", 0) < REFRESH:
        return False
    saved, _current = sync.engine.save(ZONE, sync.hub.device, {**value, "at": int(time.time())})
    if not saved:     # an older copy of our own record: the next cycle writes on top of the version now mirrored
        return False
    sync.local.put("profile_sent", {"digest": digest, "at": int(time.time())})
    return True


def read_all(sync, fetch: bool = True) -> dict[str, dict]:
    """Every device's record, by device id; a record written by any other device than the one it names is dropped."""
    if fetch:
        sync.engine.fetch(ZONE)
    out = {}
    for name, (_version, value, writer) in sync.engine.all(ZONE).items():
        if isinstance(value, dict) and writer == name:
            out[name] = value
    return out
