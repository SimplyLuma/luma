# SPDX-License-Identifier: Apache-2.0
"""luma-connect-syncd's records interface for tests, with several Luma accounts on one device.

``Service`` is one device's service: ``sign_in`` changes the account, ``restart`` forgets who asked, and each
``Client`` is a connection, refused until it asked GetZone since either. The records themselves come from
``FakeAccount`` (versions, conflicts and a change feed, as the Hub's), or from luma-connect-sync's own Records
code over its fake Hub (``real_accounts``) where that source is beside this one and names accounts."""
from __future__ import annotations

import importlib.util
import itertools
import json
import os
from pathlib import Path
import sys
import uuid

from prairie_apps import connect_photo_library as cpl


class FakeAccount:
    """One account's zone, shared by its devices."""

    def __init__(self, name: str = "") -> None:
        self.name = name or uuid.uuid4().hex
        self.records: dict[str, tuple[int, object, int]] = {}    # name -> (version, value or None, seq)
        self.seq = 0
        self.writes = 0

    def connect(self, _device: str = "") -> "FakeAccount":
        return self

    def status(self, _sender, zone):
        return {"zone": zone, "app": "org.projectluma.Photos", "state": "available", "account": self.name}

    def fetch_changes(self, _sender, _zone, token):
        rows = sorted((seq, name, version, value) for name, (version, value, seq) in self.records.items() if seq > token)
        return {"records": [{"name": name, "version": version, "value": value, "deleted": value is None, "writer": "d",
                             "updated": 0} for _seq, name, version, value in rows[:3]],
                "token": rows[:3][-1][0] if rows else token, "more": len(rows) > 3}

    def put(self, _sender, _zone, text):
        records = json.loads(text)
        assert len(records) <= 200
        answer = {"saved": [], "conflicts": []}
        for record in records:
            version, value, _seq = self.records.get(record["name"], (0, None, 0))
            if version != record["base"]:
                answer["conflicts"].append({"name": record["name"], "version": version, "value": value,
                                            "deleted": value is None, "writer": "d", "updated": 0})
                continue
            self.seq += 1
            self.records[record["name"]] = (version + 1, record["value"], self.seq)
            self.writes += 1
            answer["saved"].append({"name": record["name"], "version": version + 1})
        return answer

    def restarted(self):
        return self

    def everything(self) -> dict:
        return {name: (version, value) for name, (version, value, _seq) in self.records.items()}


class Service:
    """One device's luma-connect-syncd."""

    def __init__(self, account=None, device: str = "device") -> None:
        self.device = device
        self.clients: list[Client] = []
        self.told: set[str] = set()
        self.state = "available"
        self.offline = False
        self.names_accounts = True
        self.calls = 0
        self.at: dict[int, object] = {}      # call number -> what happens just before it
        self.after: dict[int, object] = {}   # call number -> what happens while it is under way
        self.side = None
        if account is not None:
            self.sign_in(account)

    def sign_in(self, account, signal: bool = True) -> None:
        self.side = account.connect(self.device).restarted()
        self.told.clear()
        if signal:
            self.signal()

    def restart(self) -> None:
        self.side = self.side.restarted()
        self.told.clear()

    def signal(self) -> None:
        for client in self.clients:
            client.moved = True

    def client(self) -> "Client":
        return Client(self)


class Client:
    """What RecordsClient is to a Zone: one connection to the service."""

    _senders = itertools.count(1)

    def __init__(self, service: Service) -> None:
        self.service = service
        self.sender = f":1.{next(self._senders)}"
        self.moved = False
        self.closed = False
        service.clients.append(self)

    def changed(self) -> bool:
        moved, self.moved = self.moved, False
        return moved

    def close(self) -> None:
        self.closed = True

    def _call(self, work, *, asks: bool = False):
        service = self.service
        service.calls += 1
        number = service.calls
        service.at.pop(number, lambda: None)()
        if service.offline:
            raise cpl.PhotoLibrarySyncError("Luma Connect Sync: The Hub can't be reached.")
        # The real Records keep this themselves, one for each sign-in.
        if not asks and isinstance(service.side, FakeAccount) and self.sender not in service.told:
            raise cpl.AccountChanged("asked nothing since the sign-in changed")
        side = service.side                     # a call under way ends for the account it began with
        service.after.pop(number, lambda: None)()
        return work(side)

    def status(self, zone):
        if self.service.state != "available":
            return {"zone": zone, "app": "", "state": self.service.state, "account": ""}

        def ask(side):
            answer = side.status(self.sender, zone)
            if side is self.service.side:
                self.service.told.add(self.sender)
            if not self.service.names_accounts:
                answer.pop("account")
            return answer
        return self._call(ask, asks=True)

    def fetch_changes(self, zone, token):
        return self._call(lambda side: side.fetch_changes(self.sender, zone, token))

    def put(self, zone, records):
        return self._call(lambda side: side.put(self.sender, zone, json.dumps(records)))


# ── luma-connect-sync's own code ───────────────────────────────────────────

def sync_source() -> Path | None:
    """The luma-connect-sync source whose records name accounts (LUMA_CONNECT_SYNC_SOURCE, else beside this one)."""
    folder = Path(os.environ.get("LUMA_CONNECT_SYNC_SOURCE") or Path(__file__).resolve().parents[2] / "luma-connect-sync")
    try:
        named = "account_changed" in (folder / "luma_connect_sync/records.py").read_text()
    except OSError:
        return None
    return folder if named and importlib.util.find_spec("cryptography") else None


class RealAccounts:
    """Accounts on luma-connect-sync's fake Hub; every device holds its own keys and speaks HTTP to it."""

    def __init__(self, root: Path) -> None:
        source = sync_source()
        for folder in (source / "tests", source):
            if str(folder) not in sys.path:
                sys.path.insert(0, str(folder))
        from fake_hub import FakeHub, serve
        self.root = root
        self.fake = FakeHub()
        self.server = serve(self.fake)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def account(self, name: str) -> "RealAccount":
        return RealAccount(self, f"acct-{name}-{uuid.uuid4().hex[:8]}")

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class RealAccount:
    def __init__(self, hub: RealAccounts, name: str) -> None:
        self.hub, self.name = hub, name
        self.devices: list = []
        self.sides: dict[str, RealSide] = {}

    def connect(self, device: str) -> "RealSide":
        """This account's sign-in on ``device``; its keys stay there when another account signs in."""
        if device not in self.sides:
            from harness import enrol_fake, make_device
            identity, token = enrol_fake(self.hub.url, self.name, device)
            made = make_device(device, self.hub.url, identity, token, self.hub.root / f"syncd-{self.name}-{device}")
            if not self.devices:
                pending = made.account.begin_setup()
                made.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
            else:
                first = self.devices[0]
                made.account.request_join()
                first.account.join_requests()
                code = made.account.join_view().code
                first.account.approve(first.account.join_requests()[0]["id"], code)
                assert made.account.confirm_join(True).state == "approved"
            self.devices.append(made)
            self.sides[device] = RealSide(made)
        return self.sides[device]

    def everything(self) -> dict:
        side = self.connect("inspector")
        side.status(":0", cpl.ZONE)
        out, token = {}, 0
        while True:
            page = side.fetch_changes(":0", cpl.ZONE, token)
            out.update({row["name"]: (row["version"], row["value"]) for row in page["records"]})
            token = page["token"]
            if not page["more"]:
                return out


class RealSide:
    """Records for one sign-in, with the errors RecordsClient makes of the service's."""

    def __init__(self, device) -> None:
        from luma_connect_sync.records import Records
        from luma_connect_sync.sync import Sync
        self.device = device
        sync = Sync.__new__(Sync)
        sync.registration = device.hub.registration
        sync.hub, sync.local, sync.account, sync.engine = device.hub, device.local, device.account, device.engine
        sync.device_class, sync.events, sync.last, sync.apps_api, sync.apps_cycle, sync._watcher = "computer", [], {}, None, None, None
        self.records = Records(sync, lambda: {cpl.ZONE: "org.projectluma.Photos"})

    def restarted(self) -> "RealSide":
        return RealSide(self.device)

    def _call(self, name, *args):
        from luma_connect_sync.account import SyncStateError
        try:
            return getattr(self.records, name)(*args)
        except SyncStateError as error:
            if error.code == "account_changed":
                raise cpl.AccountChanged(str(error)) from None
            raise cpl.PhotoLibrarySyncError(str(error)) from None

    def status(self, sender, zone):
        return self._call("status", sender, zone)

    def fetch_changes(self, sender, zone, token):
        return self._call("fetch_changes", sender, zone, token)

    def put(self, sender, zone, text):
        return self._call("put", sender, zone, text)
