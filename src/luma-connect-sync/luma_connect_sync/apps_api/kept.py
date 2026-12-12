# SPDX-License-Identifier: Apache-2.0
"""What the service keeps over its own restart: which app connections subscribed to which zones.

The list is a sealed memory file in the unit's descriptor store (FileDescriptorStoreMax= in
luma-connect-syncd.service). The user manager takes it only from the service's main process and hands it only to the
next start of the same unit, so no file or bus call exists through which anything else could add a subscription. It is
gone with the session. What it says is still only a claim: AppsPortal.restore checks every subscriber again.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import socket

log = logging.getLogger("luma-connect-sync")

NAME = "apps-subscriptions-"
MAX_SIZE = 4 * 1024 * 1024
SEALS = fcntl.F_SEAL_SEAL | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_GROW | fcntl.F_SEAL_WRITE
FIRST_FD = 3                              # sd_listen_fds(3)


def handed_over(environ=os.environ) -> list[tuple[str, int]]:
    """The descriptors the user manager kept for this process, by name; asked once, children never see them."""
    pid, count, names = (environ.pop(key, "") for key in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"))
    environ.pop("LISTEN_PIDFDID", None)
    if pid != str(os.getpid()) or not count.isdigit():
        return []
    out = list(zip(names.split(":"), range(FIRST_FD, FIRST_FD + int(count))))
    for _name, fd in out:
        os.set_inheritable(fd, False)
    return out


class Kept:
    """One value over restarts. Without a service manager (a test, a run by hand) nothing is kept."""

    def __init__(self, fds: list[tuple[str, int]] | None = None, notify: str | None = None) -> None:
        self.notify = os.environ.get("NOTIFY_SOCKET", "") if notify is None else notify
        self.names: list[str] = []
        self.number = 0
        self.value: dict | None = None
        for name, fd in handed_over() if fds is None else fds:
            number = name.removeprefix(NAME)
            if name == number or not number.isdigit():
                continue
            # Each list is complete and sealed before it is stored: after a crash in between two, the newest counts.
            self.names.append(name)
            value = self._read(fd)
            if value is not None and int(number) > self.number:
                self.value = value
            self.number = max(self.number, int(number))

    @staticmethod
    def _read(fd: int) -> dict | None:
        try:
            if fcntl.fcntl(fd, fcntl.F_GET_SEALS) & SEALS != SEALS or os.fstat(fd).st_size > MAX_SIZE:
                return None
            value = json.loads(os.pread(fd, MAX_SIZE, 0))
            return value if isinstance(value, dict) else None
        except (OSError, ValueError):
            return None
        finally:
            os.close(fd)

    def save(self, value: dict) -> None:
        if not self.notify:
            return
        data = json.dumps(value, separators=(",", ":")).encode()
        self.number += 1
        name = f"{NAME}{self.number}"
        try:
            fd = os.memfd_create(name, os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(fd, view):]
                fcntl.fcntl(fd, fcntl.F_ADD_SEALS, SEALS)
                self._tell(f"FDSTORE=1\nFDNAME={name}\nFDPOLL=0", [fd])
            finally:
                os.close(fd)
            for old in self.names:
                self._tell(f"FDSTOREREMOVE=1\nFDNAME={old}")
            self.names = [name]
        except OSError as error:
            log.warning("Subscriptions won't outlive a restart of this service: %s", error)

    def _tell(self, message: str, fds: list[int] = []) -> None:  # noqa: B006 - never changed
        address = "\0" + self.notify[1:] if self.notify.startswith("@") else self.notify
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
            sock.settimeout(2)
            sock.connect(address)
            socket.send_fds(sock, [message.encode()], fds)
