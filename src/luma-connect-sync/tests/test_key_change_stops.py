# SPDX-License-Identifier: Apache-2.0
"""Account key changes: a stop at every write, and zones whose keys count differently here and on the Hub."""
from __future__ import annotations

import secrets
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_sync  # noqa: E402
from harness import make_device  # noqa: E402
from luma_connect_sync import account as account_module, crypto  # noqa: E402
from luma_connect_sync.account import Account, SyncStateError  # noqa: E402
from luma_connect_sync.crypto import b64  # noqa: E402
from luma_connect_sync.hub import HubError, Offline  # noqa: E402


class Stop(BaseException):
    pass


class KeyChangeTests(test_sync.Base):
    def setUp(self) -> None:
        super().setUp()
        self.start()

    def start(self) -> None:
        self.a, self.b, self.away = self.device("Desktop"), self.device("Laptop"), self.device("Away")
        self.a.account.setup(self.a.account.begin_setup().entropy)
        self.joined(self.a, self.b)
        self.joined(self.a, self.away)
        self.a.engine.save("apps", "flatpak:org.example.Zero", {"kind": "flatpak", "id": "org.example.Zero"})
        for device in (self.a, self.b, self.away):
            device.account.refresh()
            device.engine.refresh_zones()
        self.zone = self.a.engine.zone_id("apps")

    def restarted(self, device):
        device.local.db.close()
        return make_device(device.name, self.url, device.hub.device, device.hub.registration.token, device.root)

    def newest(self) -> int:
        return self.fake.accounts[self.account]["zones"][self.zone]["generation"]

    def stopping(self, device, at: int, after: bool):
        """Stops at write number ``at`` of the local state, the keystore and the Hub, before or just after it."""
        count, where = [0], []

        def wrap(kind, call):
            def run(*args, **kwargs):
                count[0] += 1
                here = count[0] == at
                if here:
                    where.append(f"{kind} {next((str(x) for x in args if x != device.hub.device), '')}")
                    if not after:
                        raise Stop
                answer = call(*args, **kwargs)
                if here:
                    raise Stop
                return answer
            return run
        patches = [mock.patch.object(owner, name, wrap(f"{label}.{name}", getattr(owner, name)))
                   for owner, label, names in ((device.local, "local", ("put", "delete")), (device.account.keystore, "keystore", ("put", "delete")),
                                               (device.hub, "hub", ("post",))) for name in names]
        return patches, where

    def sweep(self, role: str, second: str, known: bool) -> list[str]:
        found = []
        for after in (False, True):
            for at in range(1, 80):
                self.account = "acct-" + secrets.token_hex(6)
                self.root = self.root.parent / (self.root.name.split("_")[0] + "_" + secrets.token_hex(3))
                self.start()
                if known:                                       # one whole change first: zone_floor_exact is set
                    self.a.account.replace_recovery()
                    for device in (self.b, self.away, self.a):
                        device.account.refresh()
                        device.engine.refresh_zones()
                device = self.a if role == "maker" else self.away
                if role == "taker":
                    self.a.account.replace_recovery()
                patches, where = self.stopping(device, at, after)
                for patch in patches:
                    patch.start()
                try:
                    device.account.replace_recovery() if role == "maker" else device.account.refresh()
                    ended = True
                except Stop:
                    ended = False
                finally:
                    for patch in patches:
                        patch.stop()
                if ended:
                    break
                device = self.restarted(device)
                if role == "maker":
                    self.a = device
                else:
                    self.away = device
                tag = f"{role}, then {second}: stopped {'after' if after else 'before'} {where[0]}"
                try:
                    if second == "other":
                        self.b.account.refresh()
                        self.b.account.replace_recovery()
                    elif second == "same":
                        for _ in range(2):
                            try:
                                self.a.account.replace_recovery()
                                break
                            except SyncStateError as error:
                                self.assertEqual(error.code, "busy")
                    device.account.refresh()
                except Exception as error:  # noqa: BLE001
                    found.append(f"{tag}: {type(error).__name__} {error}")
                    continue
                floor, newest = device.account.zone_floor().get(self.zone, 0), self.newest()
                if device.account.bundle().epoch != self.fake.accounts[self.account]["epoch"]:
                    found.append(f"{tag}: not the newest key")
                if newest > 1 and floor != newest:
                    found.append(f"{tag}: floor {floor}, newest generation {newest}")
                if device is self.a and second != "other":
                    words = crypto.recovery_keys(crypto.recovery_entropy(device.account.recovery_words()), device.account.account)
                    if b64(words.auth_pub) != b64(device.account.bundle().recovery_auth_pub):
                        found.append(f"{tag}: dead recovery words")
                device.local.db.close()
            else:
                found.append("sweep never ended")
        return found

    def test_stop_at_every_write(self) -> None:
        for role, second, known in (("maker", "same", False), ("maker", "other", True), ("taker", "same", False)):
            with self.subTest(role=role, second=second, known=known):
                found = self.sweep(role, second, known)
                self.assertEqual(found, [], "\n" + "\n".join(found))

    # ---- what an earlier version left behind
    def earlier_version_listed(self, device) -> None:
        """Versions before this counted every generation listed, opened or not: the long-poll's listing on its wake."""
        info = {zone["zone"]: zone["generation"] for zone in device.hub.get("zones")["zones"]}
        device.local.put("zone_generations", info)

    def test_updated_while_away(self) -> None:
        """The device this change is for: an earlier version listed, refused the second change, then was updated."""
        for _ in range(2):
            self.a.account.replace_recovery()
            self.a.engine.refresh_zones()
        self.earlier_version_listed(self.away)
        self.assertEqual(self.away.account.refresh(), "member")
        blocked = []
        for _ in range(4):
            self.away.engine.refresh_zones()
            try:
                self.away.engine.current(self.zone)
            except HubError as error:
                blocked.append((self.away.account.bundle().epoch, self.away.account.zone_floor()[self.zone], self.newest(), error.code))
            self.a.account.replace_recovery()
            self.a.engine.refresh_zones()
            self.away.account.refresh()
        self.assertEqual(blocked, [], "(epoch, floor, newest generation)")

    def test_zone_deleted_and_made_again(self) -> None:
        """Deleted everywhere and made again at generation 1 (an app's data, an app's own zone)."""
        for _ in range(2):
            self.a.account.replace_recovery()
            for device in (self.a, self.away):
                device.account.refresh()
                device.engine.refresh_zones()
        self.a.engine.delete_zone("apps")
        new = self.device("New")
        self.joined(self.a, new)
        new.engine.save("apps", "flatpak:org.example.Zero", {"kind": "flatpak", "id": "org.example.Zero"})
        blocked = []
        for _ in range(6):
            new.account.refresh()
            new.engine.refresh_zones()
            new.account.replace_recovery()
            self.away.account.refresh()
            self.away.engine.refresh_zones()
            try:
                self.away.engine.current(self.zone)
                blocked.append(False)
            except HubError:
                blocked.append(True)
        self.assertFalse(blocked[-1], f"still refused after each of {len(blocked)} changes: {blocked}")

    def test_key_change_by_a_device_that_knew_the_zone_before(self) -> None:
        """The Hub takes zone keys only in order: the maker sends those in between."""
        for _ in range(3):
            self.a.account.replace_recovery()
            self.a.engine.refresh_zones()
        self.b.account.refresh()
        self.b.engine.delete_zone("apps")
        new = self.device("New")
        self.joined(self.a, new)
        new.engine.save("apps", "flatpak:org.example.Zero", {"kind": "flatpak", "id": "org.example.Zero"})
        self.assertEqual(self.newest(), 1)
        self.a.account.revoke(self.b.hub.device)
        self.a.engine.refresh_zones()
        generation, _key = self.a.engine.current(self.zone)
        self.assertEqual(generation, self.newest())
        self.a.engine.save("apps", "flatpak:org.example.One", {"kind": "flatpak", "id": "org.example.One"})
        new.account.refresh()
        new.engine.fetch("apps")
        self.assertTrue(new.engine.get("apps", "flatpak:org.example.One")[1])

    # ---- the words
    def test_words_when_the_first_request_lands_late(self) -> None:
        """The first POST times out here and reaches the Hub during the second try."""
        post, held = self.a.hub.post, []

        def first(path, data=None, **kwargs):
            if path == "keys/epoch":
                held.append(data)
                raise Offline("timed out")
            return post(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "post", first), self.assertRaises(Offline):
            self.a.account.replace_recovery()

        def second(path, data=None, **kwargs):
            if path == "keys/epoch" and held:
                post(path, held.pop())
            return post(path, data, **kwargs)
        with mock.patch.object(self.a.hub, "post", second):
            try:
                self.a.account.replace_recovery()
            except SyncStateError:
                pass
        self.a.account.refresh()
        words = crypto.recovery_keys(crypto.recovery_entropy(self.a.account.recovery_words()), self.a.account.account)
        self.assertEqual(b64(words.auth_pub), b64(self.a.account.bundle().recovery_auth_pub), "the live key's words are gone")

    def test_words_replaced_by_another_device(self) -> None:
        self.b.account.replace_recovery()
        self.a.account.refresh()
        try:
            words = self.a.account.recovery_words()
        except SyncStateError:
            return
        keys = crypto.recovery_keys(crypto.recovery_entropy(words), self.a.account.account)
        self.assertEqual(b64(keys.auth_pub), b64(self.a.account.bundle().recovery_auth_pub), "shows words that open nothing")


if __name__ == "__main__":
    unittest.main()
