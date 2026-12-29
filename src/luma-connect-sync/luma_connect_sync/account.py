# SPDX-License-Identifier: Apache-2.0
"""The key hierarchy on a device (ADR-054 §1): register, turn on, join by
code or recovery key, approve or deny, revoke and replace the account key.

Nothing the Hub says about membership is trusted on its own (security review
C1, C2, H1, H2):

* **Who is a member** comes from the signed account key bundle of the epoch
  and from signed membership statements: an approval is signed by a member
  of the epoch, a recovery join by the recovery key. A device the Hub lists
  as a member without a valid statement gets no key.
* **Joining by code.** The new device commits to its half (n_d) and asks to
  join. The first member online posts the approvers' half n_a, derived from
  the account key, so every member shows the same code and can check the
  posted value. The new device fixes the first n_a it sees, never accepts
  another, and reveals n_d once. The approver checks that n_d opens the
  commitment. Both show six digits over the whole transcript (account, join
  id, device, its keys, commitment, n_a, n_d). A Hub that substitutes keys
  must commit before it learns n_a and can't grind afterwards.
* **Accepting an approval.** The new device opens the envelope and checks
  that the bundle derives the n_a it fixed, that the wrapper is a member of
  that bundle other than itself, and that the wrapper's signature verifies.
* **Replacing the account key.** A new bundle is chained to the previous ASK,
  signed by a member of the previous epoch, never lists a removed device and
  only lists devices that were members or were approved during that epoch.
  New zone key generations are chosen by the device that makes the key, and
  every device refuses to write with a generation older than the floor it
  recorded when the epoch changed.
"""
from __future__ import annotations

import hashlib
import json
import logging
import secrets
import time
from dataclasses import dataclass, field

from . import crypto
from .crypto import Bundle, CryptoError, DeviceKeys, b64, unb64
from .hub import Hub, HubError, Offline, whole_writes
from .keystore import KeystoreError

log = logging.getLogger("luma-connect-sync")
STEPS = "account-key-steps"          # the zone that keeps each account key for the members that were away
MAX_MISSING_KEYS = 1000              # zone keys made at once for a zone that counts from 1 again (as Engine's)
MAX_CHECKS, MAX_COMPARED = 2000, 50_000      # of the steps a device takes after it was away


def step_name(bundle: Bundle, device: str) -> str:
    """Names this very key: nobody who left before it was made can take the name first."""
    return crypto.record_name(bundle.names, bundle.zone_id(STEPS),
                              f"{bundle.epoch}:{device}:{hashlib.sha256(bundle.to_bytes()).hexdigest()}")


UNOPENED_S = 30         # what is only shown doesn't ask again so soon for keys that couldn't be opened


class SyncStateError(Exception):
    """A plain-words reason Sync can't go on, with a code the UI acts on."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class PendingSetup:
    entropy: bytes
    words: list[str]
    check: list[int]


@dataclass
class JoinView:
    state: str                         # none | waiting | code | confirmed | approved | denied | expired | tampered
    # "code": shown, waiting for the person to say on this device that both codes matched (review B3);
    # "confirmed": they did; the approval is taken when it arrives.
    code: str = ""
    join: str = ""
    approvers: list[dict[str, str]] = field(default_factory=list)
    fingerprint: str = ""
    approved: bool = False             # "code": the other device already approved; only the answer here is missing


class Account:
    def __init__(self, hub: Hub, keystore, local, device_class: str = "computer") -> None:
        self.hub = hub
        hub.signer = lambda message: self.keys().sign.sign(message)
        self.keystore = keystore
        self.local = local              # engine.LocalState: small non-secret values
        self.device = hub.device
        self.device_class = device_class
        self._keys: DeviceKeys | None = None
        self._bundle: Bundle | None = None
        self._unopened: tuple[float, str] | None = None     # (monotonic time, why) of the last try that failed
        self._state: dict | None = None
        self._state_at = 0.0            # monotonic time of the last account fetch
        self._log: tuple[object, list[dict]] | None = None   # (the membership it was fetched for, the log)

    # ------------------------------------------------------------ local keys
    def keys(self) -> DeviceKeys:
        if self._keys is None:
            raw = self.keystore.get(self.device, "device-keys")
            if raw is None:
                keys = DeviceKeys.generate()
                self.keystore.put(self.device, "device-keys", keys.to_bytes())
                raw = self.keystore.get(self.device, "device-keys")
                if raw is None:
                    raise KeystoreError("The keystore did not keep this device's keys.")
            self._keys = DeviceKeys.from_bytes(raw)
        return self._keys

    def bundle(self) -> Bundle | None:
        if self._bundle is None:
            try:
                raw = self.keystore.get(self.device, "bundle")
            except KeystoreError as error:
                self._unopened = (time.monotonic(), str(error))
                raise
            self._unopened = None
            self._bundle = Bundle.from_bytes(raw) if raw else None
        return self._bundle

    def bundle_to_show(self) -> Bundle | None:
        """bundle() for what is only said or shown (GetState, the overview). A failure can take the credential service
        16 s and one answer asks for every data type, so the last one counts for UNOPENED_S. A cycle, a sign-in and
        everything else that acts asks anew with bundle(), and ends this when the keys open."""
        failed = self._unopened
        if self._bundle is None and failed is not None and time.monotonic() - failed[0] < UNOPENED_S:
            raise KeystoreError(failed[1])
        return self.bundle()

    def _keep(self, bundle: Bundle) -> None:
        previous = self.bundle()
        if previous is not None and bundle.epoch > previous.epoch:
            # New writes only with zone keys made for this epoch (review H2.4). Each change adds one generation to every
            # zone, counted from the newest this device saw opened or already asked for. Noted before the key is stored:
            # a stop in between leaves neither the new key without its floor nor a floor without the key.
            # Too high, after an earlier version's count or a zone made again, costs a key or two (Engine.current).
            floor, before = dict(self.local.get("zone_generations", {})), self.zone_floor()
            if self.local.get("zone_floor_exact"):          # one from an earlier version isn't worth that
                for zone, generation in before.items():
                    floor[zone] = max(generation, floor.get(zone, 0))
            self.local.put("zone_floor_next", {"epoch": bundle.epoch, "floor": {
                zone: generation + bundle.epoch - previous.epoch for zone, generation in floor.items()}})
        self.keystore.put(self.device, "bundle", bundle.to_bytes())
        self._bundle, self._unopened = bundle, None
        removed = set(self.local.get("removed", [])) | set(bundle.removed)
        self.local.put("removed", sorted(removed))
        self.zone_floor()
        self._settle_recovery(decided=True)

    def zone_floor(self) -> dict[str, int]:
        """{zone: the oldest generation new writes may use}."""
        coming, bundle = self.local.get("zone_floor_next"), self.bundle()
        if coming and bundle is not None and bundle.epoch >= coming["epoch"]:
            self.local.put("zone_floor", coming["floor"])
            self.local.put("zone_floor_exact", True)
            self.local.delete("zone_floor_next")
        return self.local.get("zone_floor", {})

    def _settle_recovery(self, decided: bool = False) -> None:
        """New recovery words are kept aside until the account key that uses them is here: the Hub's answer may be lost,
        or this device stopped. ``decided``: a newer account key was just taken, so words it doesn't use never count."""
        coming, bundle = self.local.get("recovery_next"), self.bundle()
        if not coming or bundle is None:
            return
        tried = (self.keystore.get(self.device, "recovery-next") or b"").decode().splitlines()
        found = next((words for words in tried if self._opens(words, bundle)), None)
        if found:
            self.keystore.put(self.device, "recovery", found.encode())
            # Never silent (review S1): the person is asked to write the new words down until they have seen them.
            self.local.put("recovery_replaced", {"epoch": bundle.epoch, "at": int(time.time()), "why": coming["why"]})
        elif tried and not decided:
            return
        self.local.delete("recovery_next")
        self.keystore.delete(self.device, "recovery-next")

    @staticmethod
    def _opens(words: str, bundle: Bundle) -> bool:
        return crypto.recovery_keys(crypto.recovery_entropy(words.split()), bundle.account).auth_pub == bundle.recovery_auth_pub

    def forget(self) -> None:
        """This device was removed: its copy of the account key goes; local data stays."""
        self.keystore.delete(self.device, "bundle")
        self._bundle = self._unopened = None

    # ------------------------------------------------------------ the Hub's view
    def state(self, fresh: bool = True, max_age: float | None = None) -> dict:
        """The Hub's account view. ``max_age``: the copy from a fetch at most this many seconds ago will do."""
        stale = max_age is None or time.monotonic() - self._state_at > max_age
        if (fresh and stale) or self._state is None:
            self._state = self.hub.get("account")
            self._state_at = time.monotonic()
        return self._state

    def known_state(self) -> dict | None:
        """The account as last fetched, without asking the Hub (None before the first fetch)."""
        return self._state

    def _members_moved(self) -> None:
        """This device just changed who is in the account: the next read that would take a recent copy asks again."""
        self._state_at = 0.0

    @property
    def account(self) -> str:
        return str(self.state(fresh=False)["account"])

    def me(self, state: dict | None = None) -> dict | None:
        state = state or self.state(fresh=False)
        return next((d for d in state["devices"] if d["device"] == self.device), None)

    def register(self) -> dict:
        keys = self.keys()
        state = self.state()
        mine = self.me(state)
        if mine and mine["state"] != "revoked" and unb64(mine["sign_pub"]) == keys.sign_pub and mine.get("class") == self.device_class:
            return mine
        try:
            self._put_self(keys, state["account"])
        except HubError as error:
            if error.code != "old_keys":
                raise
            # This device was removed; its old keys are never used again. New keys, and a join that needs approval.
            self.forget()
            keys = DeviceKeys.generate()
            self.keystore.put(self.device, "device-keys", keys.to_bytes())
            self._keys = keys
            self._put_self(keys, state["account"])
        return self.me(self.state())  # type: ignore[return-value]

    # ------------------------------------------------------------ who is a member (signed, never the Hub's list)
    def membership_log(self, cached: bool = False) -> list[dict]:
        """The signed membership statements. ``cached``: the log fetched for the same epoch and the same devices and
        states as the account view now known will do (a join adds a device, a removal starts an epoch)."""
        known = self._membership_key()
        if cached and self._log is not None and known is not None and self._log[0] == known:
            return self._log[1]
        try:
            log = self.hub.get("membership")["statements"]
        except HubError as error:
            if error.status == 404:
                log = []
            elif cached and self._log is not None and error.status != 401:
                return self._log[1]     # offline or paused: the log as last read
            else:
                raise
        self._log = (known, log)
        return log

    def _membership_key(self) -> object:
        state = self._state
        if not state:
            return None
        return (state.get("epoch"), tuple(sorted((str(d.get("device")), str(d.get("state"))) for d in state.get("devices", []))))

    def members(self, bundle: Bundle | None = None, log: list[dict] | None = None, keep_removed: bool = False,
                cached: bool = False) -> dict[str, dict[str, str]]:
        """The members of the bundle's epoch: the bundle's own list, plus devices added during it by a signed statement.
        ``cached``: for readers asked often (Continue, clipboard, Glide, Hop, Nearby, cameras): see membership_log."""
        bundle = bundle or self.bundle()
        if bundle is None:
            return {}
        members = {device: dict(keys) for device, keys in bundle.members.items()}
        removed = set(bundle.removed) | set(self.local.get("removed", []))
        current = self._bundle is not None and self._bundle.epoch == bundle.epoch and self._bundle.ask == bundle.ask
        seen = self.local.get("known_members", {})
        # Devices this device already counted as members of the epoch stay members even when their approver is
        # removed later; a statement a removed device signs after that is ignored.
        known = set(seen.get("members", [])) if current and seen.get("epoch") == bundle.epoch else set()
        for row in log if log is not None else self.membership_log(cached=cached):
            try:
                statement = json.loads(unb64(row["statement"]))
            except (ValueError, KeyError):
                continue
            if (statement.get("kind") != "add" or statement.get("account") != bundle.account or statement.get("epoch") != bundle.epoch
                    or (not keep_removed and crypto.is_removed(removed, str(statement.get("device")), str(statement.get("sign_pub"))))
                    or statement.get("device") in members):
                continue
            signer = statement.get("signer")
            if signer == "recovery":
                key = bundle.recovery_auth_pub
            elif signer in members and (not crypto.is_removed(removed, signer, members[signer]["sign"]) or statement.get("device") in known):
                key = unb64(members[signer]["sign"])
            else:
                continue
            if crypto.verify(key, unb64(row["signature"]), crypto.statement_bytes(statement)):
                members[str(statement["device"])] = {"sign": str(statement["sign_pub"]), "box": str(statement["box_pub"]),
                                                     **({"via": "recovery"} if signer == "recovery" else {})}
        if keep_removed:
            return members
        members = {d: k for d, k in members.items() if not crypto.is_removed(removed, d, k["sign"])}
        if current:
            self.local.put("known_members", {"epoch": bundle.epoch, "members": sorted(set(members) | known)})
        return members

    # ------------------------------------------------------------ turning Sync on
    def begin_setup(self) -> PendingSetup:
        entropy = crypto.new_recovery_entropy()
        words = crypto.recovery_words(entropy)
        check = sorted(secrets.SystemRandom().sample(range(1, 25), 3))
        return PendingSetup(entropy, words, check)

    def finish_setup(self, pending: PendingSetup, answers: dict[int, str]) -> None:
        if sorted(answers) != pending.check or any(pending.words[i - 1] != answers[i].strip().lower() for i in pending.check):
            raise SyncStateError("check_failed", "Those words don't match your recovery key.")
        self.setup(pending.entropy)

    def activate(self) -> None:
        """The person turned Sync on here (set it up, asked to join, or used the recovery key). Until then this device
        never talks to the Hub about Sync: shipping the service is inert."""
        self.local.put("activated", True)

    def activated(self) -> bool:
        if self.local.get("activated"):
            return True
        # A device that used Sync before this flag existed (looked up once per process; all local).
        if not getattr(self, "_looked_for_old_use", False):
            self._looked_for_old_use = True
            try:
                used = bool(self.local.get("join") or self.keystore.get(self.device, "bundle"))
            except KeystoreError:
                used = False
            if used:
                self.activate()
                return True
        return False

    def setup(self, entropy: bytes) -> None:
        self.activate()
        state = self.state()
        if state["epoch"]:
            raise SyncStateError("already_set_up", "Sync is already on for this account. Join it from another device instead.")
        self.register()
        keys = self.keys()
        recovery = crypto.recovery_keys(entropy, state["account"])
        bundle = Bundle.first(state["account"], recovery, self.device, keys)
        envelope = crypto.wrap(bundle, self.device, keys.box_pub)
        self.hub.post("keys/epoch", {
            "epoch": 1,
            "envelopes": [{"device": self.device, "ciphertext": b64(envelope),
                           "signature": b64(keys.sign.sign(crypto.envelope_message(bundle.account, self.device, 1, envelope)))}],
            "recovery": b64(crypto.wrap_recovery(bundle)), "recovery_auth_pub": b64(recovery.auth_pub),
            "certs": {self.device: b64(bundle.cert(self.device, keys.sign_pub, keys.box_pub))},
        })
        self._members_moved()
        self._keep(bundle)
        # Only the device that made the key keeps the words (review H3, M6), sealed to this user.
        self.keystore.put(self.device, "recovery", " ".join(crypto.recovery_words(entropy)).encode())

    def recovery_words(self) -> list[str]:
        self._settle_recovery()
        raw = self.keystore.get(self.device, "recovery")
        if not raw:
            raise SyncStateError("no_recovery", "This device doesn't hold the recovery key. Show it on the device that turned Sync on, "
                                                "or make a new one with Replace.")
        bundle = self.bundle()
        if bundle is not None and not self._opens(raw.decode(), bundle):
            raise SyncStateError("no_recovery", "The recovery key was replaced on another device. Show it there.")
        return raw.decode().split()

    # ------------------------------------------------------------ keeping up with the account key
    def refresh(self) -> str:
        """Bring the local account key up to date. Returns member | pending | new | revoked."""
        state = self.state()
        mine = self.me(state)
        if not state["epoch"]:
            return "new"
        if mine is None or mine["state"] == "pending":
            if self.waiting_join() in {"waiting", "code", "confirmed"}:
                self._finish_join()             # with Settings closed: a refusal or an end without an answer is heard here
            return "pending"
        if mine["state"] == "revoked":
            return "revoked"
        bundle = self.bundle()
        if bundle is None and self.local.get("join"):
            # Approved on another device while nothing here asked for the join's progress (Settings closed, or this
            # service restarted in between): the join this device asked for finishes from its saved record, or waits
            # for the person to compare the code here. Never "join again" while that record is in hand.
            if not self._finish_join():
                return "pending"
            bundle = self.bundle()
        if bundle is None or bundle.epoch < state["epoch"]:
            self._take_envelope(bundle)
        if crypto.is_removed(self.local.get("removed", []), self.device, b64(self.keys().sign_pub)):
            return "revoked"
        lost = self.local.get("recovery_lost")
        if lost:                                # the person said so, and the new words didn't get through then
            self.lost(lost["device"])
        elif state.get("rekey"):
            # "lost": said on the account's page, which can't make a key. A computer asks for it (recovery_due).
            self.rekey(why="removed" if any(d.get("lost") and d["state"] == "revoked" for d in state["devices"]) else "left")
        self._settle_recovery()
        self._leave_step(self.bundle())  # type: ignore[arg-type]
        self._publish_class(mine)
        return "member"

    def _publish_class(self, mine: dict) -> None:
        """This device became another class (TV Mode turned on after it joined): say so as the join did, through
        ``devices/self`` with the proof of the same keys. The Hub then tells the other devices. Never new keys here."""
        keys = self.keys()
        if mine.get("class") == self.device_class or mine.get("sign_pub") != b64(keys.sign_pub) \
                or mine.get("box_pub") != b64(keys.box_pub):
            return
        try:
            self._put_self(keys, self.account)
            self.state()
        except HubError as error:
            if isinstance(error, Offline) or error.status in (401, 429):
                raise
            log.warning("The Hub didn't take this device's class: %s", error)       # the next full cycle asks again

    def _put_self(self, keys: DeviceKeys, account: str) -> None:
        self.hub.put("devices/self", {"sign_pub": b64(keys.sign_pub), "box_pub": b64(keys.box_pub),
                                      "proof": b64(keys.proof(account, self.device)), "class": self.device_class})

    def _finish_join(self) -> bool:
        """True once this device holds the account key its saved join was approved for."""
        pending = self.local.get("join") or {}
        if pending.get("tampered"):
            return False
        try:
            self.join_view()                # confirmed by the person here: takes the key (_accept_approval)
        except HubError as error:
            if error.status == 429:
                raise
            log.info("Joining: %s", error)
        return self.bundle() is not None

    def _check_step(self, previous: Bundle, bundle: Bundle, log: list[dict]) -> str:
        """The next account key after ``previous``, or SyncStateError. Returns its signer's key."""
        approved = self.members(previous, log)
        gone = set(self.local.get("removed", []))
        # A key made by, or for, a device this one removed is never taken, whatever the Hub serves (review H2).
        signer = str((previous.members.get(bundle.signer) or approved.get(bundle.signer) or {}).get("sign") or "")
        if not bundle.follows(previous, approved) or crypto.is_removed(gone, bundle.signer, signer) \
                or any(crypto.is_removed(gone, d, k["sign"]) for d, k in bundle.members.items()):
            raise SyncStateError("join_again", "A new account key arrived that your devices didn't make. It was refused.")
        return signer

    # The Hub keeps only the newest account key's envelopes. A device that was away for more than one change needs those
    # in between: every member leaves each new key, wrapped to each other member, as records of a zone of its own. The
    # zone's key plays no part: a device that needs a step can't have it yet. Each step opens only for its device, as
    # the envelope of that change did.
    def _steps(self, bundle: Bundle) -> dict[str, bytes]:
        """{record name: wrapped key} of the steps left on the Hub."""
        zone, after, found = bundle.zone_id(STEPS), 0, {}
        while True:
            try:
                page = self.hub.get(f"zones/{zone}/changes?after={after}&limit=500")
            except HubError as error:
                if error.status == 404:
                    return found
                raise
            rows, upto = whole_writes(page)
            found.update({row["name"]: unb64(row["ciphertext"]) for row in rows if not row.get("deleted")})
            if not page.get("more"):
                return found
            after = upto

    def _missed_steps(self, previous: Bundle, newest: Bundle, statements: list[dict]) -> list[Bundle]:
        """The keys after ``previous`` up to ``newest``, oldest first, each checked as a single change (_check_step).

        Records that fit the chain are found from the newest back. Another member of the time could leave a second one
        that fits, so every way through them is tried."""
        sealed, box, layers = list(self._steps(previous).values()), self.keys().box, [[newest]]
        compared = 0
        for epoch in range(newest.epoch - 1, previous.epoch, -1):
            fitting: dict[bytes, Bundle] = {}
            for ciphertext in sealed:
                try:
                    bundle = crypto.unwrap(ciphertext, box, self.account, self.device, epoch)
                except CryptoError:
                    continue
                compared += len(layers[-1])
                if compared > MAX_COMPARED:
                    break
                if any(after.chained(bundle) for after in layers[-1]):
                    fitting[bundle.to_bytes()] = bundle
            if not fitting:
                raise SyncStateError("join_again", "This device was away while your account's key changed more than once, and the "
                                     "steps in between are missing. Join again with a code or the recovery key.")
            layers.append(list(fitting.values()))
        layers.reverse()
        refused, checks, ways = None, 0, [(previous, iter(layers[0]))]
        while ways:
            before, left = ways[-1]
            step = next(left, None)
            if step is None:
                ways.pop()
                continue
            checks += 1
            if checks > MAX_CHECKS:
                break
            try:
                self._check_step(before, step, statements)
            except SyncStateError as error:
                refused = refused or error
                continue
            if step is newest:
                return [way for way, _left in ways[1:]] + [newest]
            ways.append((step, iter(layers[len(ways)])))
        raise refused or SyncStateError("join_again", "A new account key arrived that your devices didn't make. It was refused.")

    def _leave_step(self, bundle: Bundle) -> None:
        """Leave ``bundle`` for the members that may be away now. Any member does, once: the first one's stay."""
        zone = bundle.zone_id(STEPS)
        done = self.local.get("steps_left", {}).get(zone, [])      # by zone: another account's epochs are its own
        if bundle.epoch < 2 or bundle.epoch in done:
            return
        current = self.bundle() or bundle
        gone = set(current.removed) | set(self.local.get("removed", []))
        records = [{"name": step_name(bundle, device), "base": 0, "generation": 1,
                    "ciphertext": b64(crypto.wrap(bundle, device, unb64(keys["box"])))}
                   for device, keys in sorted(bundle.members.items())
                   if device != self.device and not crypto.is_removed(gone, device, keys["sign"])]
        try:
            for start in range(0, len(records), 200):
                try:
                    self.hub.post(f"zones/{zone}/records", {"records": records[start:start + 200]})
                except HubError as error:
                    if error.status != 404:
                        raise
                    self._make_steps_zone(current, zone)
                    self.hub.post(f"zones/{zone}/records", {"records": records[start:start + 200]})
        except HubError as error:
            log.info("The account key's step %d couldn't be left yet: %s", bundle.epoch, error)      # the next cycle tries again
            return
        self.local.put("steps_left", {zone: sorted({*done, bundle.epoch})})

    def _make_steps_zone(self, bundle: Bundle, zone: str) -> None:
        try:
            self.hub.put(f"zones/{zone}", {"generation": 1, "epoch": bundle.epoch,
                                           "envelope": b64(bundle.wrap_zone_key(zone, 1, secrets.token_bytes(32)))})
        except HubError as error:
            if error.code != "zone_exists":
                raise

    def _take_envelope(self, previous: Bundle | None) -> None:
        envelope = self.hub.get("keys/envelope")
        ciphertext = unb64(envelope["ciphertext"])
        bundle = crypto.unwrap(ciphertext, self.keys().box, self.account, self.device, int(envelope["epoch"]))
        if previous is None:
            raise SyncStateError("join_again", "This device's copy of the account key is missing. Join again with a code or the recovery key.")
        if bundle.epoch == previous.epoch:
            return
        # Key changes this device missed come first, one by one, each under the same checks as if it had been there.
        statements = self.membership_log()
        previous = [previous, *self._missed_steps(previous, bundle, statements)][-2]
        signer = self._check_step(previous, bundle, statements)
        if envelope.get("wrapper") != bundle.signer or not signer or not crypto.verify(
                unb64(signer), unb64(envelope["signature"]), crypto.envelope_message(bundle.account, self.device, bundle.epoch, ciphertext)):
            raise SyncStateError("join_again", "A new account key arrived that no device of yours signed. It was refused.")
        if crypto.is_removed(bundle.removed, self.device, b64(self.keys().sign_pub)):
            self.local.put("removed", sorted(set(self.local.get("removed", [])) | set(bundle.removed)))
            return
        self._keep(bundle)

    def rekey(self, exclude: set[str] | None = None, new_recovery: bytes | None = None,
              why: str = "removed") -> tuple[int, list[str] | None]:
        """Remove devices: a new account key for the members that remain, new zone key generations for new writes.

        Members come from the signed bundle and statements, never from the Hub's list (review H2). The recovery key
        stays, also when a removed device held the words: the person may have no other way back than those they wrote
        down. That device is noted instead (_key_was_on), and the person makes a new key when they want one. Only
        ``new_recovery`` replaces it; the new words are returned.
        """
        bundle = self.bundle()
        if bundle is None:
            raise SyncStateError("join_again", "This device has no account key.")
        state = self.state()
        if state["epoch"] != bundle.epoch:
            self._take_envelope(bundle)
            bundle = self.bundle()  # type: ignore[assignment]
            state = self.state()
            if not state.get("rekey") and not exclude:
                return bundle.epoch, None  # type: ignore[union-attr]
        keys = self.keys()
        hub_revoked = {d["device"] for d in state["devices"] if d["state"] == "revoked"}
        # The devices being removed first, so nothing they signed for a device this one never counted gets in (S4).
        first = self.members(bundle, keep_removed=True)
        leaving = {crypto.removal(d, k["sign"]) for d, k in first.items() if d in (exclude or set()) or d in hub_revoked}
        if leaving:
            self.local.put("removed", sorted(set(self.local.get("removed", [])) | leaving))
        members = self.members(bundle, keep_removed=True)
        gone = set(self.local.get("removed", []))
        removed = {d for d, k in members.items()
                   if d in (exclude or set()) or d in hub_revoked or crypto.is_removed(gone, d, k["sign"])}
        if self.device in removed:
            raise SyncStateError("self", "This device can't remove itself.")
        if self.device not in members:
            raise SyncStateError("join_again", "This device isn't a member any more.")
        entries = {crypto.removal(d, members[d]["sign"]) for d in removed}
        held = set(bundle.holds_recovery) | {d for d, k in members.items() if k.get("via") == "recovery"}  # type: ignore[union-attr]
        if new_recovery is None and self.holds_recovery():
            held.add(self.device)
        holders = sorted(held - removed)
        words = None
        recovery = crypto.recovery_keys(new_recovery, bundle.account) if new_recovery is not None else None  # type: ignore[union-attr]
        if recovery is not None:
            holders = [self.device]
            words = crypto.recovery_words(new_recovery)  # type: ignore[arg-type]
        if recovery is not None or held & removed - set(self.local.get("earlier_here", [])):
            # The words are being retired, or were on a device that goes: no device added during this epoch that this
            # device hadn't counted before the removal goes into the new one, whoever let it in: one that came in with
            # those words, and any it then approved (review S2 and its chain).
            seen = self.local.get("known_members", {})
            known = set(seen.get("members", [])) if seen.get("epoch") == bundle.epoch else set()  # type: ignore[union-attr]
            late = {d for d in members if d not in bundle.members and d not in known and d != self.device}  # type: ignore[union-attr]
            removed |= late
            entries |= {crypto.removal(d, members[d]["sign"]) for d in late}
        if recovery is None:
            self._key_was_on(held & removed, why, bundle)       # type: ignore[arg-type]
        remaining = {d: {"sign": k["sign"], "box": k["box"]} for d, k in members.items() if d not in removed}
        # Remembered before anything is sent, so a key the removed device makes in the meantime is refused below.
        self.local.put("removed", sorted(set(self.local.get("removed", [])) | entries))
        new = bundle.successor(remaining, sorted(entries), self.device, keys, holders, recovery)  # type: ignore[union-attr]
        envelopes, certs = [], {}
        for device, entry in remaining.items():
            envelope = crypto.wrap(new, device, unb64(entry["box"]))
            envelopes.append({"device": device, "ciphertext": b64(envelope),
                              "signature": b64(keys.sign.sign(crypto.envelope_message(new.account, device, new.epoch, envelope)))})
            certs[device] = b64(new.cert(device, unb64(entry["sign"]), unb64(entry["box"])))
        zone_keys, fresh_generations, floor = [], {}, self.zone_floor()
        for zone in self.hub.get("zones")["zones"]:
            for key in zone["keys"]:
                plain = bundle.unwrap_zone_key(zone["zone"], key["generation"], unb64(key["envelope"]))  # type: ignore[union-attr]
                zone_keys.append({"zone": zone["zone"], "generation": key["generation"],
                                  "envelope": b64(new.wrap_zone_key(zone["zone"], key["generation"], plain))})
            # One more than the newest this device knows of. A zone that was deleted and made again counts from 1 on the
            # Hub, which takes the keys only in order: those in between go along.
            fresh = max(zone["generation"], self.local.get("zone_generations", {}).get(zone["zone"], 0), floor.get(zone["zone"], 0)) + 1
            fresh = min(fresh, zone["generation"] + MAX_MISSING_KEYS)
            fresh_generations[zone["zone"]] = fresh
            zone_keys += [{"zone": zone["zone"], "generation": generation,
                           "envelope": b64(new.wrap_zone_key(zone["zone"], generation, secrets.token_bytes(32)))}
                          for generation in range(zone["generation"] + 1, fresh + 1)]
        body = {"epoch": new.epoch, "envelopes": envelopes, "recovery": b64(crypto.wrap_recovery(new)), "certs": certs, "zone_keys": zone_keys}
        if recovery is not None:
            body["recovery_auth_pub"] = b64(recovery.auth_pub)
        if words:
            # After a lost answer, the words of the try before may still be the ones that count.
            before = (self.keystore.get(self.device, "recovery-next") or b"").decode().splitlines() if self.local.get("recovery_next") else []
            self.keystore.put(self.device, "recovery-next", "\n".join([*before, " ".join(words)]).encode())
            self.local.put("recovery_next", {"why": why})
        try:
            self.hub.post("keys/epoch", body)
            self._members_moved()
        except HubError as error:
            if error.code == "epoch_conflict":   # another device replaced it first; adopt it only if it passes every check
                self._take_envelope(bundle)
                return self.bundle().epoch, None  # type: ignore[union-attr]
            if words and not isinstance(error, Offline) and error.status < 500:         # refused: these words never count
                if before:
                    self.keystore.put(self.device, "recovery-next", "\n".join(before).encode())
                else:
                    self.local.delete("recovery_next")
                    self.keystore.delete(self.device, "recovery-next")
            raise
        self._keep(new)
        self.local.put("zone_floor", {**self.zone_floor(), **fresh_generations})
        self._leave_step(bundle)        # type: ignore[arg-type]  # two changes in a row: the one before may not be there yet
        self._leave_step(new)
        return new.epoch, words

    # ------------------------------------------------------------ whose computer knows the recovery key
    def holds_recovery(self) -> bool:
        """This device keeps the words that open the account now."""
        raw, bundle = self.keystore.get(self.device, "recovery"), self.bundle()
        return bool(raw and bundle is not None and self._opens(raw.decode(), bundle))

    def _key_was_on(self, devices: set[str], why: str, bundle: Bundle) -> None:
        """Devices that left knew the recovery key. The words still work; ``recovery_due`` lets the person decide.
        ``why``: "removed" by the person on this device, or "left": signed out, or removed elsewhere. A sign-in this
        same computer had before is neither."""
        due = self.recovery_due(bundle) or {}
        if devices - set(self.local.get("earlier_here", [])) and (not due or why == "removed"):
            self.local.put("recovery_due", {"at": int(time.time()), "why": why, "key": b64(bundle.recovery_auth_pub),
                                            "counted": sorted(set(self.members(bundle)) - devices)})

    def recovery_due(self, bundle: Bundle | None = None) -> dict | None:
        """A device that left knew the recovery key that still counts, or None. A new key ends it, whoever made it."""
        due = self.local.get("recovery_due")
        if not due:
            return None
        try:
            bundle = bundle or self.bundle_to_show()
        except KeystoreError:
            return None
        return due if bundle is not None and due["key"] == b64(bundle.recovery_auth_pub) else None

    def _left_out(self, bundle, members: dict) -> set[str]:
        """Devices a new recovery key leaves out (review S2): joined during this epoch, never counted by this one."""
        seen = self.local.get("known_members", {})
        known = set(seen.get("members", [])) if seen.get("epoch") == bundle.epoch else set()
        return {d for d in members if d not in bundle.members and d not in known and d != self.device}

    def _by_the_words(self) -> set[str]:
        """Devices that came in with the words, or through one that did, in the hour since the person removed a device
        that knew them: the removed device may be how. Later ones were announced on every device, and stay."""
        due = self.recovery_due()
        if not due or due["why"] != "removed" or not 0 <= time.time() - due["at"] < 3600:
            return set()
        came: set[str] = set()
        for row in self.membership_log():
            try:
                said = json.loads(unb64(row["statement"]))
            except (ValueError, KeyError):
                continue
            if said.get("device") not in {*due.get("counted", []), self.device} and ("recovery" == said.get("signer") or said.get("signer") in came):
                came.add(str(said["device"]))
        return came

    def replace_recovery_preview(self) -> tuple[list[str], list[str]]:
        """(kept, left out) if the recovery key were replaced now; nothing changes."""
        bundle = self.bundle()
        if bundle is None:
            raise SyncStateError("join_again", "This device has no account key.")
        current = self.members(bundle)          # first, as replace_recovery: this records who this device counts
        late = self._left_out(bundle, self.members(bundle, keep_removed=True)) | self._by_the_words() & set(current)
        return sorted(d for d in current if d not in late), sorted(late)

    def replace_recovery(self, entropy: bytes | None = None, why: str = "asked") -> tuple[int, list[str], list[str]]:
        """A new recovery key, every device kept: a new account key epoch made with new recovery entropy, so the old
        words open nothing from then on (a key that was seen, photographed or written somewhere unsafe).

        Devices that joined during this epoch and that this device never counted are left out, as whenever the
        words are retired (review S2): the old words may be how they got in. ``entropy``: of words the person has
        already seen. Returns (epoch, the new words, the devices left out)."""
        bundle = self.bundle()
        if bundle is None:
            raise SyncStateError("join_again", "This device has no account key.")
        before = set(self.members(bundle))
        # The Hub takes a replacement only when every member gets the new key: those to leave out (S2) are removed
        # first, through the same route as any removal.
        members = self.members(bundle, keep_removed=True)
        late = self._left_out(bundle, members) | self._by_the_words() & before
        for device in sorted(late):
            self.local.put("removed", sorted(set(self.local.get("removed", [])) | {crypto.removal(device, members[device]["sign"])}))
            self.hub.revoke(device)
        epoch, words = self.rekey(late, entropy or crypto.new_recovery_entropy(), why=why)
        if not words:
            raise SyncStateError("busy", "Another device changed the keys at the same moment. Try again.")
        return epoch, words, sorted(before - set(self.members(self.bundle())))

    def revoke(self, device: str, new_recovery: bool = False) -> tuple[int, list[str] | None]:
        """Remove a device. Returns (epoch, new recovery words when asked for). The recovery key stays otherwise; when
        the device knew it, recovery_due() says so."""
        if device == self.device:
            raise SyncStateError("self", "Remove this device from another one, or turn Sync off here.")
        # Kept here first: from now on no key made by or for it is taken, whatever the Hub serves (review H2).
        bundle = self.bundle()
        keys = self.members(bundle).get(device) if bundle else None
        if keys:
            if device in bundle.holds_recovery or keys.get("via") == "recovery":        # type: ignore[union-attr]
                self._key_was_on({device}, "removed", bundle)       # type: ignore[arg-type]
            self.local.put("removed", sorted(set(self.local.get("removed", [])) | {crypto.removal(device, keys["sign"])}))
        self.hub.revoke(device)
        return self.rekey({device}, crypto.new_recovery_entropy() if new_recovery else None)

    def lost(self, device: str) -> list[str]:
        """A lost or stolen device: removed, and whatever it or a paper beside it says of the recovery key ends now. The
        new words are returned, and shown until the person has them (recovery_replaced). Noted first, so a stop or a
        failure in between is made up for by the next refresh()."""
        if device == self.device:
            raise SyncStateError("self", "Remove this device from another one, or turn Sync off here.")
        self.local.put("recovery_lost", {"device": device})
        try:
            _epoch, words = self.revoke(device, new_recovery=True)
        except HubError as error:
            if error.status != 404 or isinstance(error, Offline):
                raise
            _epoch, words = self.rekey({device}, crypto.new_recovery_entropy())       # gone from the Hub already
        if not words:                           # another device made a key at the same moment, with the old words
            _epoch, words, _late = self.replace_recovery(why="removed")
        self.local.delete("recovery_lost")
        return words

    # ------------------------------------------------------------ joining (the new device)
    def request_join(self) -> JoinView:
        self.activate()
        if self.waiting_join():
            view = self.join_view()        # asked again (Settings was closed in between): the same request and code go on
            if view.state in {"waiting", "code", "confirmed", "approved"}:
                return view
        mine = self.me(self.state())
        if mine and mine["state"] == "member" and self.bundle() is None:
            raise SyncStateError("already_member", "This device was approved with a code that didn’t match. Remove it on your other device, "
                                 "then turn on Sync here again.")
        self.register()
        nonce = secrets.token_bytes(32)
        commitment = crypto.join_commitment(nonce)
        answer = self.hub.post("joins", {"commitment": b64(commitment)})
        self.local.put("join", {"id": answer["id"], "nonce": b64(nonce), "commitment": b64(commitment),
                                "approver_nonce": None, "revealed": False, "code": ""})
        return self.join_view()

    def waiting_join(self) -> str:
        """How far this device's own request to join is, "" without one: waiting | code | compare (approved there, the
        code isn't compared here yet) | confirmed | denied | expired | tampered."""
        pending = self.local.get("join") or {}
        return "tampered" if pending.get("tampered") else pending.get("seen", "waiting") if pending else ""

    def join_view(self) -> JoinView:
        view = self._join_view()
        pending, seen = self.local.get("join"), "compare" if view.approved else view.state
        if pending and pending.get("seen") != seen:
            self.local.put("join", {**pending, "seen": seen})
        return view

    def _join_view(self) -> JoinView:
        pending = self.local.get("join")
        if not pending:
            return JoinView("none")
        if pending.get("tampered"):
            return JoinView("tampered", join=pending["id"])
        state = self.state()
        keys = self.keys()
        approvers = [{"device": d["device"], "name": d["name"], "class": d.get("class", "computer")}
                     for d in state["devices"] if d["state"] == "member" and d["device"] != self.device]
        mine = self.me(state)
        if mine and mine["state"] == "member" and pending.get("revealed"):
            if not pending.get("confirmed"):
                # Only after the person said on this device that the codes matched (review B3): the Hub chose the
                # approvers' half this device fixed, so nothing else here can tell a real approval from a Hub-made account.
                return JoinView("code", code=pending["code"], join=pending["id"], approvers=approvers, approved=True,
                                fingerprint=crypto.fingerprint(keys.sign_pub, keys.box_pub))
            self._accept_approval(pending)
            return JoinView("approved", join=pending["id"], approvers=approvers)
        row = next((j for j in self.hub.get("joins")["joins"] if j["id"] == pending["id"]), None)
        if row is None:
            return JoinView("expired", join=pending["id"], approvers=approvers)
        if row.get("answer") == "denied":
            return JoinView("denied", join=row["id"], approvers=approvers)
        if row.get("commitment") != pending["commitment"]:
            return self._tampered(pending)
        if not row.get("approver_nonce"):
            return JoinView("waiting", join=row["id"], approvers=approvers)
        # The first approvers' half this device sees is the one; another one later means someone is in the middle.
        if pending.get("approver_nonce") is None:
            pending["approver_nonce"] = row["approver_nonce"]
            self.local.put("join", pending)
        elif pending["approver_nonce"] != row["approver_nonce"]:
            return self._tampered(pending)
        if not pending.get("revealed"):
            pending["code"] = crypto.join_code(self.account, pending["id"], self.device, keys.sign_pub, keys.box_pub,
                                               unb64(pending["commitment"]), unb64(pending["approver_nonce"]), unb64(pending["nonce"]))
            pending["revealed"] = True
            self.local.put("join", pending)
            self.hub.post(f"joins/{row['id']}/reveal", {"nonce": pending["nonce"]})
        return JoinView("confirmed" if pending.get("confirmed") else "code", code=pending["code"], join=row["id"],
                        approvers=approvers, fingerprint=crypto.fingerprint(keys.sign_pub, keys.box_pub))

    def confirm_join(self, matched: bool) -> JoinView:
        """The person's answer on this device: the code on the other device was the same (and they approved it there),
        or it wasn't. A mismatch ends the join as tampered."""
        pending = self.local.get("join")
        if not pending or not pending.get("revealed"):
            raise SyncStateError("join_incomplete", "There is no code to compare yet.")
        if not matched:
            view = self._tampered(pending)
            try:
                self.hub.delete(f"joins/{pending['id']}")
            except HubError:
                pass
            return view
        pending["confirmed"] = True
        self.local.put("join", pending)
        return self.join_view()

    def _tampered(self, pending: dict) -> JoinView:
        pending["tampered"] = True
        self.local.put("join", pending)
        return JoinView("tampered", join=pending["id"])

    def _accept_approval(self, pending: dict) -> None:
        """Only an approval that comes from a member and matches the code this device showed (review H1)."""
        envelope = self.hub.get("keys/envelope")
        ciphertext = unb64(envelope["ciphertext"])
        bundle = crypto.unwrap(ciphertext, self.keys().box, self.account, self.device, int(envelope["epoch"]))
        # The key it has already. Not the epoch alone: an account set up anew (everything deleted, or a server that lost it)
        # begins at 1 again, with another key.
        if self.bundle() is not None and self.bundle().to_bytes() == bundle.to_bytes():  # type: ignore[union-attr]
            self.local.delete("join")
            return
        wrapper = envelope.get("wrapper")
        members = self.members(bundle)
        refused = SyncStateError("not_approved", "The approval didn't come from one of your devices. It was refused.")
        if wrapper == self.device or wrapper not in members or not pending.get("approver_nonce"):
            raise refused
        if bundle.join_nonce(pending["id"], self.device, unb64(pending["commitment"])) != unb64(pending["approver_nonce"]):
            raise refused
        if not crypto.verify(unb64(members[wrapper]["sign"]), unb64(envelope["signature"]),
                             crypto.envelope_message(bundle.account, self.device, bundle.epoch, ciphertext)):
            raise refused
        self._keep(bundle)
        # Which join this was, and this device's half of its code: whoever approved it signs what it knows to that
        # half (files.py), so what this device is shown can be told from an older state.
        self.local.put("joined", {"join": pending["id"], "by": wrapper, "nonce": pending["nonce"]})
        self.local.delete("join")
        try:
            self.members()          # counted now: the device that let this one in may be the next to go
        except HubError as error:
            log.info("The members are read with the next cycle: %s", error)

    def cancel_join(self) -> None:
        pending = self.local.get("join")
        if pending:
            try:
                self.hub.delete(f"joins/{pending['id']}")
            except HubError:
                pass
            if (self.me(self.state()) or {}).get("state") == "member" and self.bundle() is None:
                return                          # approved in the meantime: the code is still to be compared here
            self.local.delete("join")

    def join_with_recovery(self, words: list[str], activate: bool = True) -> None:
        if activate:
            self.activate()
        try:
            entropy = crypto.recovery_entropy(words)
        except CryptoError as error:
            raise SyncStateError("bad_key", str(error)) from None
        self.register()
        envelope = self.hub.get("keys/recovery")
        recovery = crypto.recovery_keys(entropy, self.account)
        try:
            bundle = crypto.unwrap(unb64(envelope["ciphertext"]), recovery.box, self.account, "recovery", int(envelope["epoch"]))
        except CryptoError:
            raise SyncStateError("wrong_key", "That key doesn't match this account") from None
        if bundle.recovery_pub != recovery.box_pub or bundle.recovery_auth_pub != recovery.auth_pub:
            raise SyncStateError("wrong_key", "That key doesn't match this account")
        self._let_in(bundle, "recovery", "recovery", recovery.auth)
        self.keystore.put(self.device, "recovery", " ".join(crypto.recovery_words(entropy)).encode())

    def _let_in(self, bundle: Bundle, via: str, signer: str, sign) -> None:
        """This device joins with the account key it opened by itself, on a statement signed by ``signer``."""
        keys = self.keys()
        if crypto.is_removed(bundle.removed, self.device, b64(keys.sign_pub)):
            raise SyncStateError("approval_required", "This device was removed from Sync before. Approve it on one of your devices instead.")
        mine = crypto.wrap(bundle, self.device, keys.box_pub)
        cert = bundle.cert(self.device, keys.sign_pub, keys.box_pub)
        statement = crypto.add_statement(bundle.account, bundle.epoch, self.device, keys.sign_pub, keys.box_pub, via, signer, mine, cert)
        try:
            self.hub.post("keys/envelope", {
                "device": self.device, "epoch": bundle.epoch, "ciphertext": b64(mine), "cert": b64(cert),
                "signature": b64(keys.sign.sign(crypto.envelope_message(bundle.account, self.device, bundle.epoch, mine))),
                "statement": b64(crypto.canonical(statement)),
                "statement_signature": b64(sign.sign(crypto.statement_bytes(statement)))})
            self._members_moved()
        except HubError as error:
            if error.code == "approval_required":
                raise SyncStateError("approval_required", "This device was removed from Sync before. Approve it on one of your devices instead.") from None
            raise
        self._keep(bundle)
        self.local.delete("joined")
        self.local.put("joined_recovery", True)     # nobody could say what is newest (files.py)
        self.local.delete("join")     # the words are not kept here (review H3, M6)

    def come_back(self, before) -> bool:
        """The same account signed in again on this computer: Sync goes on without asking for anything.

        Only when this computer's last sign-in to the account ended with a sign-out here, by the Hub's word
        (``signed_out``): a computer that somebody removed, or that was removed on the web, asks to join. Its sealed keys stayed here. While nobody made a new
        account key since, no other device is left (one that is makes it within minutes), and the old sign-in's own
        signature lets the new one in. Otherwise the words do, when this computer kept them. Without either this
        device asks to join like any new one. ``before``: the local state of an earlier device id, or None. False: it
        doesn't come back; asked once for a sign-in."""
        earlier = [device for device in self.keystore.devices() if device != self.device]
        if not earlier or self.local.get("looked_back"):
            return False
        state = self.state()
        mine = self.me(state)
        if state["epoch"] and (mine is None or mine["state"] != "revoked"):
            left = {str(d.get("device")) for d in state["devices"] if d.get("signed_out") is True}
            for device in earlier:
                try:
                    bundle = Bundle.from_bytes(self.keystore.get(device, "bundle") or b"")
                except (CryptoError, KeystoreError) as error:
                    log.info("An earlier sign-in's keys can't be read: %s", error)
                    continue
                if bundle.account != state["account"]:
                    continue
                local = before(device)          # the last sign-in here to this account decides, no older one
                if device not in left or local is None or local.get("last", {}).get("state") == "revoked":
                    break
                if self._come_back_as(device, bundle, state):
                    self.local.put("earlier_here", sorted({device, *local.get("earlier_here", [])}))
                    if "settings" in local:                 # what syncs on this computer is the person's choice here
                        self.local.put("settings", local["settings"])
                    self.local.put("looked_back", True)
                    self.activate()
                    return True
                break
        self.local.put("looked_back", True)
        return False

    def _come_back_as(self, device: str, bundle: Bundle, state: dict) -> bool:
        words = self.keystore.get(device, "recovery")
        raw = self.keystore.get(device, "device-keys")
        self.register()
        if raw and bundle.epoch == state["epoch"]:
            try:
                self._let_in(bundle, "return", device, DeviceKeys.from_bytes(raw).sign)
            except (HubError, SyncStateError) as error:
                if isinstance(error, Offline) or getattr(error, "status", 0) in (401, 429) or getattr(error, "status", 0) >= 500:
                    raise
                log.info("Coming back with the last sign-in's keys: %s", error)
            else:
                if words and self._opens(words.decode(), bundle):
                    self.keystore.put(self.device, "recovery", words)
                self.members()          # counted before the old id is noted as removed: its word is the one that let this one in
                return True
        if words:
            try:
                self.join_with_recovery(words.decode().split(), activate=False)
                return True
            except SyncStateError as error:
                log.info("Coming back with the recovery key kept here: %s", error)
            except HubError as error:
                if error.code != "approval_required":
                    raise                   # not reached, or a new account key is on its way: the next cycle asks again
        return False

    # ------------------------------------------------------------ approving (an existing device)
    JOIN_ANSWERS_PER_DAY = 3

    def join_requests(self) -> list[dict]:
        """Open requests, each with its code once both halves are in and check out.

        The approvers' half is posted for at most one open request per device and a few new requests a day (review B2):
        every half posted fixes one code a Hub could later match, so each answered request becomes a card the person
        sees. Requests beyond that are listed as held, without a code.
        """
        bundle = self.bundle()
        if bundle is None:
            return []
        rows = self.hub.get("joins")["joins"]
        out = []
        answered = self.local.get("join_answers", {})          # join id -> when this device posted its half
        now = time.time()
        answered = {k: v for k, v in answered.items() if now - v < 7 * 86400}
        today = sum(1 for v in answered.values() if now - v < 86400)
        newest: dict[str, dict] = {}
        for row in rows:
            if row.get("answer") or row["device"] == self.device:
                continue
            if row["device"] not in newest or row.get("created_at", 0) > newest[row["device"]].get("created_at", 0):
                newest[row["device"]] = row
        held = 0
        for row in rows:
            if row.get("answer") or row["device"] == self.device:
                continue
            if newest[row["device"]] is not row:
                held += 1
                continue
            expected = bundle.join_nonce(row["id"], row["device"], unb64(row["commitment"]))
            if not row.get("approver_nonce") and row["id"] not in answered:
                if today >= self.JOIN_ANSWERS_PER_DAY:
                    held += 1
                    out.append(self._card(bundle, row, expected, held=True))
                    continue
                try:
                    self.hub.post(f"joins/{row['id']}/nonce", {"nonce": b64(expected)})
                except HubError as error:
                    if error.code != "join_mismatch":
                        raise
                answered[row["id"]] = now
                today += 1
                row = next((j for j in self.hub.get("joins")["joins"] if j["id"] == row["id"]), row)
            out.append(self._card(bundle, row, expected))
        self.local.put("join_answers", answered)
        self.local.put("join_requests_held", held)
        return out

    @staticmethod
    def _card(bundle: Bundle, row: dict, expected: bytes, held: bool = False) -> dict:
        """What the person sees for one request, computed from that one row only: its keys, its halves, its code."""
        commitment = unb64(row["commitment"])
        sign_pub, box_pub = unb64(row["sign_pub"]), unb64(row["box_pub"])
        view = {"id": row["id"], "device": row["device"], "name": row["name"], "class": row.get("class", "computer"),
                "created_at": row["created_at"], "code": "", "tampered": False, "held": held,
                "sign_pub": row["sign_pub"], "box_pub": row["box_pub"],
                "fingerprint": crypto.fingerprint(sign_pub, box_pub)}
        if held:
            return view
        if row.get("approver_nonce") and unb64(row["approver_nonce"]) != expected:
            view["tampered"] = True
        elif row.get("device_nonce"):
            device_nonce = unb64(row["device_nonce"])
            # The revealed half must open the commitment made before n_a existed (review C1).
            if crypto.join_commitment(device_nonce) != commitment:
                view["tampered"] = True
            else:
                view["code"] = crypto.join_code(bundle.account, row["id"], row["device"], sign_pub, box_pub,
                                                commitment, expected, device_nonce)
        return view

    def approve(self, join_id: str, code: str) -> None:
        bundle = self.bundle()
        if bundle is None:
            raise SyncStateError("not_member", "This device hasn't joined Sync.")
        if self.device not in self.members(bundle):
            raise SyncStateError("not_member", "This device isn't a member any more.")
        # One fetch: the code is checked on, and the key wrapped to, the same row (review B1).
        row = next((j for j in self.hub.get("joins")["joins"] if j["id"] == join_id and not j.get("answer")), None)
        if row is None:
            raise SyncStateError("join_unknown", "That request was answered on another device or withdrawn.")
        if row["device"] == self.device:
            raise SyncStateError("join_unknown", "That request is this device's own.")
        view = self._card(bundle, row, bundle.join_nonce(row["id"], row["device"], unb64(row["commitment"])))
        if view["tampered"] or not view["code"]:
            raise SyncStateError("join_incomplete" if not view["tampered"] else "tampered",
                                 "The code isn't ready yet." if not view["tampered"] else "This request was tampered with. Don't approve it.")
        if crypto.is_removed(set(bundle.removed) | set(self.local.get("removed", [])), row["device"], row["sign_pub"]):
            raise SyncStateError("removed", "That device was removed from Sync with these keys. They can't come back.")
        if not secrets.compare_digest(view["code"], "".join(ch for ch in code if ch.isdigit())):
            raise SyncStateError("code_mismatch", "The codes don't match. Don't approve this device.")
        keys = self.keys()
        box_pub, sign_pub = unb64(view["box_pub"]), unb64(view["sign_pub"])
        envelope = crypto.wrap(bundle, row["device"], box_pub)
        cert = bundle.cert(row["device"], sign_pub, box_pub)
        statement = crypto.add_statement(bundle.account, bundle.epoch, row["device"], sign_pub, box_pub, "approval", self.device, envelope, cert)
        self.hub.post("keys/envelope", {
            "device": row["device"], "epoch": bundle.epoch, "ciphertext": b64(envelope), "join": join_id, "cert": b64(cert),
            "signature": b64(keys.sign.sign(crypto.envelope_message(bundle.account, row["device"], bundle.epoch, envelope))),
            "statement": b64(crypto.canonical(statement)),
            "statement_signature": b64(keys.sign.sign(crypto.statement_bytes(statement)))})
        self.local.put("approved", [*self.local.get("approved", []), {"join": join_id, "device": row["device"], "nonce": row["device_nonce"]}][-20:])
        self._members_moved()

    def deny(self, join_id: str) -> None:
        self.hub.post(f"joins/{join_id}/deny", {})
        self._members_moved()

    def delete_everything(self, words: list[str]) -> None:
        """Delete synced data for the whole account: the Hub wants the recovery key for this (review C2.4)."""
        try:
            entropy = crypto.recovery_entropy(words)
        except CryptoError as error:
            raise SyncStateError("bad_key", str(error)) from None
        recovery = crypto.recovery_keys(entropy, self.account)
        at = int(time.time())
        self.hub.call("DELETE", "account", {"at": at, "proof": b64(recovery.auth.sign(crypto.recovery_delete_message(self.account, at)))})


def dumps(value: object) -> str:
    return json.dumps(value, sort_keys=True)
