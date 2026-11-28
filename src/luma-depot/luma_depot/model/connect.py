# SPDX-License-Identifier: Apache-2.0
"""Depot's view of the person's other devices, from Luma Connect Sync (org.projectluma.ConnectSync1).

Read once per load, in the background: the account's devices with each one's kind, screen, CPU and Apps follow me
(Overview.GetDevices), and what the other devices have that this one doesn't (GetOffers). Writes are the person's
own choices: Install's chips (SetAppTargets) and one tap on an offer (InstallOffer). Without Luma Connect (signed
out, Sync off, an older version) Depot is a one-device store, exactly as before.
"""
from __future__ import annotations

import json
import threading
from dataclasses import dataclass
from typing import Callable

NAME = "org.projectluma.ConnectSync1"
PATH = "/org/projectluma/ConnectSync1"
OVERVIEW = "org.projectluma.ConnectSync1.Overview"
TIMEOUT_MS = 8000

#: Luma Connect's screen (profile.form) as one of Depot's five forms.
FORM = {"desktop": "desktop", "laptop": "desktop", "tablet": "tablet", "phone": "phone", "handheld": "phone",
        "tv": "tv", "home": "home"}
ARCH = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}


@dataclass(frozen=True)
class Account:
    """What Luma Connect says: devices (this one included) and the offers for this one."""

    devices: tuple[dict, ...] = ()
    offers: tuple[dict, ...] = ()
    here: str = ""
    error: str = ""
    follow: str = "on"


def _call(bus, method: str, interface: str = NAME, args=None, signature: str | None = None) -> object:
    from gi.repository import GLib
    reply = bus.call_sync(NAME, PATH, interface, method,
                          GLib.Variant(signature, args) if signature else None, GLib.VariantType("(s)"),
                          0, TIMEOUT_MS, None)
    return json.loads(reply.unpack()[0])


def read() -> Account:
    """The account as Luma Connect sees it now (blocking: call it off the main thread)."""
    try:
        from gi.repository import Gio
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        try:
            devices = _call(bus, "GetDevices", OVERVIEW)
        except Exception:  # noqa: BLE001 - an older Luma Connect: the plain list, without screens or CPUs
            devices = _call(bus, "ListDevices")
        state = _call(bus, "GetState")
        try:
            offers = _call(bus, "GetOffers")
        except Exception:  # noqa: BLE001 - a version without apps follow you
            offers = []
    except Exception as error:  # noqa: BLE001 - no Luma Connect: one device
        return Account(error=str(error)[:200])
    if not isinstance(devices, list):
        devices = []
    here = next((str(d.get("device")) for d in devices if isinstance(d, dict) and d.get("this_device")), "")
    return Account(devices=tuple(d for d in devices if isinstance(d, dict) and d.get("state", "member") == "member"),
                   offers=tuple(o for o in offers if isinstance(o, dict)) if isinstance(offers, list) else (),
                   here=here, follow=str((state or {}).get("apps_follow") or "on"))


def read_async(callback: Callable[[Account], None]) -> None:
    from gi.repository import GLib

    def work() -> None:
        account = read()
        GLib.idle_add(lambda: (callback(account), False)[1])

    threading.Thread(target=work, daemon=True).start()


def _send(method: str, args, signature: str, reply: str | None = "(s)",
          callback: Callable[[object], None] | None = None) -> None:
    """One call on the session bus, async; the callback gets the decoded reply or an Exception."""
    try:
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    except Exception as error:  # noqa: BLE001
        if callback:
            callback(error)
        return

    def finished(source, result) -> None:
        try:
            value = source.call_finish(result)
            out = json.loads(value.unpack()[0]) if reply else None
        except Exception as error:  # noqa: BLE001 - Luma Connect said no, or isn't there
            out = error
        if callback:
            callback(out)

    bus.call(NAME, PATH, NAME, method, GLib.Variant(signature, args),
             GLib.VariantType(reply) if reply else None, 0, TIMEOUT_MS, None, finished)


def set_targets(app_id: str, choices: dict[str, bool]) -> None:
    """Install's chips as the person left them: Luma Connect sends the app to the ticked devices and keeps it off
    the unticked ones (a device of the same kind would otherwise take it on its own)."""
    if choices:
        _send("SetAppTargets", (app_id, json.dumps(choices)), "(ss)", reply=None)


def install_offer(app_id: str, callback: Callable[[object], None]) -> None:
    _send("InstallOffer", (app_id,), "(s)", callback=callback)


def device_rows(account: Account) -> list[dict]:
    """Devices in Depot's terms: {id, name, form, cls, arch, follow, here}; this device first."""
    rows = []
    for d in account.devices:
        rows.append({"id": str(d.get("device")), "name": str(d.get("name") or "Device"),
                     "form": FORM.get(str(d.get("form") or ""), "desktop" if d.get("class") == "computer" else
                                      "tv" if d.get("class") == "tv" else "phone"),
                     "cls": str(d.get("class") or ""), "arch": ARCH.get(str(d.get("arch") or "").lower(), ""),
                     "follow": str(d.get("apps_follow") or ("on" if not d.get("this_device") else account.follow)),
                     "here": bool(d.get("this_device"))})
    rows.sort(key=lambda r: not r["here"])
    return rows
