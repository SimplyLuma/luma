# SPDX-License-Identifier: Apache-2.0
"""Hop lockout and pause rules (docs/hop/security.md L-1).

Pure state: the caller passes the clock and persists ``State.to_json()``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

DEVICE_FAILURES = 5          # consecutive failures before a device is locked out
DEVICE_LOCKOUT = 15 * 60     # first lockout, doubled on each further one
DEVICE_LOCKOUT_MAX = 24 * 3600
TARGET_FAILURES = 20         # failures from all devices ...
TARGET_WINDOW = 24 * 3600    # ... in this window pause Hop
APPROVALS = 3                # approval prompts per device ...
APPROVAL_WINDOW = 10 * 60    # ... in this window


@dataclass
class Device:
    failures: int = 0
    lockouts: int = 0
    locked_until: float = 0.0
    approvals: list[float] = field(default_factory=list)


@dataclass
class State:
    devices: dict[str, Device] = field(default_factory=dict)
    target_failures: list[float] = field(default_factory=list)
    paused: bool = False
    paused_at: float = 0.0

    # -- decisions -----------------------------------------------------
    def check(self, device: str, now: float) -> tuple[str, int]:
        """("ok", 0), ("paused", 0) or ("locked-out", seconds left)."""
        if self.paused:
            return "paused", 0
        entry = self.devices.get(device)
        if entry is not None and entry.locked_until > now:
            return "locked-out", int(entry.locked_until - now + 0.999)
        return "ok", 0

    def record_failure(self, device: str, now: float) -> tuple[str, int]:
        """Count a wrong password; returns what the device now gets."""
        entry = self.devices.setdefault(device, Device())
        entry.failures += 1
        self.target_failures = [t for t in self.target_failures if now - t < TARGET_WINDOW]
        self.target_failures.append(now)
        if len(self.target_failures) >= TARGET_FAILURES:
            self.paused = True
            self.paused_at = now
            return "paused", 0
        if entry.failures >= DEVICE_FAILURES:
            span = min(DEVICE_LOCKOUT * (2 ** entry.lockouts), DEVICE_LOCKOUT_MAX)
            entry.lockouts += 1
            entry.failures = 0
            entry.locked_until = now + span
            return "locked-out", int(span)
        return "wrong", 0

    def record_success(self, device: str) -> None:
        entry = self.devices.get(device)
        if entry is None:
            return
        entry.failures = 0
        entry.lockouts = 0
        entry.locked_until = 0.0

    def allow_approval(self, device: str, now: float) -> bool:
        entry = self.devices.setdefault(device, Device())
        entry.approvals = [t for t in entry.approvals if now - t < APPROVAL_WINDOW]
        if len(entry.approvals) >= APPROVALS:
            return False
        entry.approvals.append(now)
        return True

    def resume(self) -> None:
        self.paused = False
        self.paused_at = 0.0
        self.target_failures = []

    def prune(self, now: float) -> None:
        self.target_failures = [t for t in self.target_failures if now - t < TARGET_WINDOW]
        for name in list(self.devices):
            entry = self.devices[name]
            entry.approvals = [t for t in entry.approvals if now - t < APPROVAL_WINDOW]
            idle = entry.locked_until <= now and not entry.approvals
            if idle and entry.failures == 0 and entry.lockouts == 0:
                del self.devices[name]

    # -- persistence ---------------------------------------------------
    def to_json(self) -> str:
        return json.dumps({
            "devices": {k: vars(v) for k, v in self.devices.items()},
            "target_failures": self.target_failures,
            "paused": self.paused,
            "paused_at": self.paused_at,
        }, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> "State":
        raw = json.loads(text)
        state = cls()
        for name, entry in raw.get("devices", {}).items():
            state.devices[str(name)] = Device(
                failures=int(entry.get("failures", 0)),
                lockouts=int(entry.get("lockouts", 0)),
                locked_until=float(entry.get("locked_until", 0.0)),
                approvals=[float(t) for t in entry.get("approvals", [])],
            )
        state.target_failures = [float(t) for t in raw.get("target_failures", [])]
        state.paused = bool(raw.get("paused", False))
        state.paused_at = float(raw.get("paused_at", 0.0))
        return state
