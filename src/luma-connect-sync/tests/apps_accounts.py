# SPDX-License-Identifier: Apache-2.0
"""Another Luma account signs in on a test device (ADR-057 §1.8): what Sync.__init__ does, with the fake Hub."""
from __future__ import annotations

import itertools
import uuid
from types import SimpleNamespace

from apps_harness import APP, AppsBase, Device
from harness import enrol_fake, make_device
from luma_connect_sync.apps_api.api import AppsApi
from luma_connect_sync.apps_api.cycle import AppsCycle
from luma_connect_sync.engine import LocalState

_numbers = itertools.count(1)


class AccountsBase(AppsBase):
    def enrol(self, device: Device, account: str, via=None, *, attach_first: bool = True, setup: bool = True,
              allow: bool = True):
        """``device`` signs in to ``account`` with a new device id; ``via``: a member that approves it."""
        name = f"{device.name} {next(_numbers)}"
        device_id, token = enrol_fake(self.url, account, name)
        dev = make_device(name, self.url, device_id, token, self.root / name.replace(" ", "-"))
        if attach_first:
            self.attach(device, dev)
        if setup:
            self.join(dev, via)
        if not attach_first:
            self.attach(device, dev)
        if allow:
            device.api.set_answer(APP, "on")        # the person is asked again for every account
        return dev

    def next_process(self, device: Device) -> None:
        """The service's next process: the same files, and what kept.py hands over."""
        old = device.api
        for store in old.stores.values():
            store.close()
        device.api = AppsApi(engine=None, account=None, local=LocalState(old.local.path), device="", device_name=device.name,
                             device_class="computer", folder=old.folder, registry=old.registry, metrics=old.metrics,
                             permissions=old.permissions, wall=old.wall)
        device.api.told = dict(old.told)
        device.cycle = AppsCycle(device.api, installed=lambda: device.installed, metered=lambda: device.metered)
        self.attach(device, device.dev)

    def join(self, dev, via=None) -> None:
        if via is not None:
            dev.account.request_join()
            via.account.join_requests()
            code = dev.account.join_view().code
            via.account.approve(next(row["id"] for row in via.account.join_requests() if row["device"] == dev.hub.device), code)     # an earlier sign-in's may be open
            self.assertEqual(dev.account.confirm_join(True).state, "approved")
            dev.account.join_view()
            via.account.refresh()
            dev.account.refresh()
        else:
            pending = dev.account.begin_setup()
            dev.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})

    def attach(self, device: Device, dev) -> None:
        device.dev = dev
        device.api.attach(SimpleNamespace(
            engine=dev.engine, account=dev.account, registration=SimpleNamespace(device=dev.hub.device, name=device.name),
            device_class="computer", settings=lambda: device.settings, hub_refuses=lambda: False,
            device_map=lambda: {dev.hub.device: {"name": device.name, "class": "computer", "last_seen": 0}}))

    @staticmethod
    def new_account() -> str:
        return "acct-" + uuid.uuid4().hex[:12]
