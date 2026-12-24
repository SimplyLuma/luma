#!/usr/bin/python3
# SPDX-License-Identifier: Apache-2.0
"""Rest a modem whose line the network refuses.

A refused modem keeps searching and draws 100 to 300 mW for nothing; only the
low power state stops that. After a refusal this service puts it there and
tries again after 1, 5, 15 and then every 30 minutes, and at once when the SIM
changes, mobile is switched on or off, or Phone asks (Wake).

Wake never waits for a pause, and an emergency also overrules mobile being off.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

LOG = logging.getLogger("luma-modem-rest")

PAUSES = (60, 300, 900, 1800)
TRY = 75            # seconds a woken modem gets to find a network
SETTLED = 60        # registered this long: the next refusal starts at the first pause
HOLD = {"call": 300, "emergency": 900, "dialer": 120, "sim": 0, "toggle": 0}

DENIED, EMERGENCY_ONLY = 3, 8
REGISTERED = {1, 5, 6, 7, 9, 10}
POWER_LOW, POWER_ON = 2, 3


@dataclass(frozen=True)
class Modem:
    registration: int = 0
    calls: bool = False
    sim: str = ""


class Policy:
    """When to rest and when to wake. No clock and no bus of its own."""

    def __init__(self, now: float) -> None:
        self.resting = False
        self.mobile = True
        self.step = 0
        self.refused = False
        self.woken = now
        self.due = 0.0
        self.hold = 0.0
        self.registered_since: float | None = None
        self.sim: str | None = None

    def _fresh_try(self, now: float) -> str:
        self.step, self.refused, self.registered_since, self.woken = 0, False, None, now
        was, self.resting = self.resting, False
        return "wake" if was else ""

    def wake(self, reason: str, now: float) -> str:
        """Somebody needs the radio. An emergency always answers "wake", rested or not."""
        self.hold = max(self.hold, now + HOLD.get(reason, 0))
        if reason == "emergency":
            self._fresh_try(now)
            return "wake"
        return self._fresh_try(now) if self.mobile else ""

    def set_mobile(self, on: bool, now: float) -> str:
        if on == self.mobile:
            return ""
        self.mobile = on
        return self._fresh_try(now) if on else ""

    def tick(self, modem: Modem, now: float) -> str:
        """"rest", "wake" or "" for the state of the modem right now."""
        if self.sim is not None and modem.sim != self.sim:
            self.sim = modem.sim
            if self.mobile:
                return self._fresh_try(now)
        self.sim = modem.sim
        if self.resting:
            if self.mobile and now >= self.due:
                self.resting, self.refused, self.woken = False, False, now
                return "wake"
            return ""
        if modem.registration in REGISTERED:
            self.registered_since = self.registered_since or now
            self.refused = False
            if now - self.registered_since >= SETTLED:
                self.step = 0
            return ""
        self.registered_since = None
        self.refused = self.refused or modem.registration in (DENIED, EMERGENCY_ONLY)
        if (not self.refused or not self.mobile or modem.calls or now < self.hold
                or now - self.woken < TRY):
            return ""
        self.resting = True
        self.due = now + PAUSES[min(self.step, len(PAUSES) - 1)]
        self.step += 1
        return "rest"


MM = "org.freedesktop.ModemManager1"
MM_ROOT = "/org/freedesktop/ModemManager1"
NM = "org.freedesktop.NetworkManager"
NM_ROOT = "/org/freedesktop/NetworkManager"
PROPS = "org.freedesktop.DBus.Properties"
NAME = "org.projectluma.ModemRest1"
PATH = "/org/projectluma/ModemRest1"
XML = f"""<node><interface name="{NAME}">
<method name="Wake"><arg type="s" name="reason" direction="in"/><arg type="b" name="ok" direction="out"/></method>
<property name="Resting" type="b" access="read"/></interface></node>"""


class Service:
    def __init__(self, loop) -> None:
        from gi.repository import Gio, GLib
        self.Gio, self.GLib, self.loop = Gio, GLib, loop
        self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        self.policies: dict[str, Policy] = {}
        self.mobile = self._mobile()
        node = Gio.DBusNodeInfo.new_for_xml(XML)
        self.object = self.bus.register_object(PATH, node.interfaces[0], self._method,
                                               lambda *_: GLib.Variant("b", any(p.resting for p in self.policies.values())), None)
        self.bus.signal_subscribe(NM, PROPS, "PropertiesChanged", NM_ROOT, None, 0, lambda *_: self.tick())
        self.bus.signal_subscribe(MM, None, None, None, None, 0, lambda *_: self.tick())
        Gio.bus_own_name_on_connection(self.bus, NAME, Gio.BusNameOwnerFlags.NONE, None, None)
        GLib.timeout_add_seconds(15, self.tick)
        self._ticking = False
        self.tick()

    @staticmethod
    def now() -> float:
        import time
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def call(self, name, path, interface, method, parameters=None, timeout=20_000):
        return self.bus.call_sync(name, path, interface, method, parameters, None,
                                  self.Gio.DBusCallFlags.NO_AUTO_START, timeout, None).unpack()

    def _mobile(self) -> bool:
        try:
            return self.call(NM, NM_ROOT, PROPS, "Get",
                             self.GLib.Variant("(ss)", (NM, "WwanEnabled")))[0]
        except self.GLib.Error:
            return True

    def modems(self) -> dict[str, Modem]:
        try:
            objects = self.call(MM, MM_ROOT, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")[0]
        except self.GLib.Error:
            return {}
        found = {}
        for path, interfaces in objects.items():
            modem = interfaces.get(MM + ".Modem")
            registration = interfaces.get(MM + ".Modem.Modem3gpp")
            if modem is None:
                continue
            found[path] = Modem((registration or {}).get("RegistrationState", 0),
                                bool(interfaces.get(MM + ".Modem.Voice", {}).get("Calls")),
                                f"{modem.get('PrimarySimSlot', 0)} {modem.get('Sim', '')}")
        return found

    def power(self, path: str, on: bool) -> bool:
        """Low needs a disabled modem; on is sent first and does not depend on anything before it."""
        steps = ((("SetPowerState", "(u)", POWER_ON), ("Enable", "(b)", True)) if on else
                 (("Enable", "(b)", False), ("SetPowerState", "(u)", POWER_LOW)))
        ok = True
        for method, signature, value in steps:
            try:
                self.call(MM, path, MM + ".Modem", method, self.GLib.Variant(signature, (value,)), 45_000)
            except self.GLib.Error as error:
                LOG.warning("%s %s: %s", method, value, error.message)
                ok = False
                if not on:
                    break
        LOG.info("%s: %s%s", path, "awake" if on else "resting", "" if ok else " (failed)")
        return ok

    def _apply(self, path: str, action: str) -> bool:
        if action == "wake":
            return self.power(path, True)
        if action == "rest" and not self.power(path, False):
            # Half way down is no rest: leave the modem usable and try again later.
            self.power(path, True)
            self.policies[path].resting = False
            self.policies[path].woken = self.now()
        return True

    def tick(self) -> bool:
        if self._ticking:
            return True
        self._ticking = True
        try:
            now, mobile, modems = self.now(), self._mobile(), self.modems()
            for gone in set(self.policies) - set(modems):
                del self.policies[gone]
            for path, modem in modems.items():
                policy = self.policies.get(path)
                if policy is None:
                    policy = self.policies[path] = Policy(now)
                    policy.mobile = mobile
                action = policy.set_mobile(mobile, now) or policy.tick(modem, now)
                if action:
                    self._apply(path, action)
        finally:
            self._ticking = False
        return True

    def wake(self, reason: str) -> bool:
        """True if a modem was powered up."""
        now, ok = self.now(), False
        for path in self.modems():
            policy = self.policies.setdefault(path, Policy(now))
            action = policy.wake(reason, now)
            ok = (bool(action) and self._apply(path, action)) or ok
        return ok

    def _method(self, _bus, _sender, _path, _interface, _method, parameters, invocation) -> None:
        reason = parameters.unpack()[0]
        LOG.info("wake: %s", reason if reason in HOLD else "other")
        invocation.return_value(self.GLib.Variant("(b)", (self.wake(reason),)))

    def stop(self) -> bool:
        """Never leave a modem resting with nobody to wake it."""
        for path, policy in self.policies.items():
            if policy.resting:
                self.power(path, True)
        self.loop.quit()
        return False


def main() -> int:
    import signal
    from gi.repository import GLib
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    loop = GLib.MainLoop()
    service = Service(loop)
    for number in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, number, service.stop)
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
