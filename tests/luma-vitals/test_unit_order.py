# SPDX-License-Identifier: MPL-2.0
"""The vitals system units against the Fedora units they are ordered with:
no ordering cycle at boot.

systemd breaks a cycle by deleting a start job, so a unit caught in one simply
does not run on that boot. luma-vitals-power-guard was: After=
power-profiles-daemon.service, which is After=multi-user.target, while
WantedBy=multi-user.target puts the target After the guard.
"""
import json
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The package's %check has tests/ beside the component folders; the repository keeps them in src/.
ROOT = next((p for p in (HERE.parent, HERE.parents[1] / "src" / "luma-vitals")
             if (p / "power-guard").is_dir()), HERE.parent)
UPSTREAM = HERE / "fixtures" / "upstream-unit-order.json"
LISTS = ("After", "Before", "Wants", "Requires", "WantedBy", "RequiredBy")


def parse_unit(path):
    unit = {key: [] for key in LISTS}
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")) or "=" not in line:
            continue
        key, value = (part.strip() for part in line.split("=", 1))
        if key in LISTS:
            unit[key] += value.split()
        elif key == "DefaultDependencies":
            unit[key] = value.lower() not in ("no", "false", "0", "off")
    return unit


def system_units():
    units = {}
    for path in sorted(ROOT.glob("*/*.service")) + sorted(ROOT.glob("*/*.target")):
        unit = parse_unit(path)
        # System units only: user units are ordered in the user manager.
        if any(t.startswith("graphical-session") for t in unit["WantedBy"] + unit["After"]):
            continue
        units[path.name] = unit
    return units


def load_all(vitals):
    units = {}
    for name, spec in json.loads(UPSTREAM.read_text())["units"].items():
        unit = {key: list(spec.get(key, [])) for key in LISTS}
        unit["DefaultDependencies"] = spec.get("DefaultDependencies", True)
        units[name] = unit
    units.update(vitals)
    return units


def after_edges(units):
    """name -> set of units it starts after, with systemd's implicit ordering."""
    after = {name: set() for name in units}

    def add(a, b):
        after.setdefault(a, set()).add(b)
        after.setdefault(b, set())

    for name, unit in units.items():
        for other in unit["After"]:
            add(name, other)
        for other in unit["Before"]:
            add(other, name)
        wanted_by = unit["WantedBy"] + unit["RequiredBy"]
        for target in wanted_by:
            units.setdefault(target, {key: [] for key in LISTS} | {"DefaultDependencies": True})
        default = unit.get("DefaultDependencies", True)
        if name.endswith(".service") and default:
            add(name, "sysinit.target")
            add(name, "basic.target")
            add("shutdown.target", name)
    # A target with default dependencies starts after every unit it wants.
    for name, unit in list(units.items()):
        for target in unit["WantedBy"] + unit["RequiredBy"]:
            if units[target].get("DefaultDependencies", True):
                add(target, name)
        if name.endswith(".target") and unit.get("DefaultDependencies", True):
            for wanted in unit["Wants"] + unit["Requires"]:
                add(name, wanted)
    return after


def find_cycle(after):
    state, stack = {}, []

    def visit(node):
        state[node] = 1
        stack.append(node)
        for nxt in sorted(after.get(node, ())):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if nxt not in state:
                found = visit(nxt)
                if found:
                    return found
        state[node] = 2
        stack.pop()
        return None

    for node in sorted(after):
        if node not in state:
            found = visit(node)
            if found:
                return found
    return None


class UnitOrderTest(unittest.TestCase):
    def test_units_are_found(self):
        units = system_units()
        for name in ("luma-vitals-power-guard.service", "luma-vitals-lid-guard.service",
                     "luma-vitals-wifi-power.service", "luma-crash-evidence.service"):
            self.assertIn(name, units)

    def test_no_ordering_cycle_at_boot(self):
        cycle = find_cycle(after_edges(load_all(system_units())))
        self.assertIsNone(cycle, "ordering cycle: " + " after ".join(cycle or []))

    def test_the_checker_sees_the_power_guard_cycle(self):
        units = system_units()
        guard = dict(units["luma-vitals-power-guard.service"])
        guard["WantedBy"] = ["multi-user.target"]
        units["luma-vitals-power-guard.service"] = guard
        cycle = find_cycle(after_edges(load_all(units)))
        self.assertIsNotNone(cycle)
        self.assertIn("power-profiles-daemon.service", cycle)
        self.assertIn("multi-user.target", cycle)

    def test_power_guard_starts_with_the_graphical_target(self):
        guard = system_units()["luma-vitals-power-guard.service"]
        self.assertEqual(guard["WantedBy"], ["graphical.target"])


if __name__ == "__main__":
    unittest.main()
