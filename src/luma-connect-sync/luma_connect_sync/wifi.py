# SPDX-License-Identifier: Apache-2.0
"""Wi-Fi networks and their passwords (ADR-054 §3), through NetworkManager.

Every class of device shares one zone, ``wifi``: a network joined on the Dell
is known to the phone and the TV. One record per network, named by its SSID
and kind of security (``wifi:<ssid hex>:<psk|sae…>``; the Hub only ever sees
a keyed hash of the name, and the record is sealed). Records are
last-writer-wins by hybrid logical clock; a deleted network is a record with
``gone`` and a clock, so a delete and an edit made apart are ordered.

A record carries what describes the network, never what describes this
device's hardware or this device's choices about it:

* carried: SSID, the security settings, the password or key, hidden,
  autoconnect and its priority, metered, the name shown, and the IP method
  when it isn't per device (auto, disabled, link-local);
* never carried: ``connection.permissions``, ``interface-name``, the MAC
  address and cloned MAC address, seen BSSIDs, static addresses, and any
  802.1X certificate or key file.

Networks that stay on their device (``device_only``), on the sending and the
receiving side, whatever the other device's version says:

* marked "this device only": NetworkManager user data
  ``org.projectluma.sync=device-only`` (``luma-sync wifi this-device-only``,
  or ``nmcli connection modify NAME user.data org.projectluma.sync=device-only``);
* hotspots and ad-hoc networks; profiles NetworkManager made itself or keeps
  in memory only; profiles of another user;
* 802.1X networks that use certificate or key files: copying one without its
  files would connect without checking the server.

VPN connections are not Wi-Fi and never sync, by design: a WireGuard private
key is the device's own identity to the server (two devices with one key
knock each other off), OpenVPN and IPsec profiles point at certificate and key
files on this device, and a corporate VPN is usually enrolled per device.
Each device sets up its own (as iCloud, Chrome and Windows sync do too).

A receiver changes a profile only when the account's record differs from it,
with NetworkManager's "don't reapply", so the network in use stays up. Its
own MAC, interface, static addresses and key management (WPA2/WPA3, which
depends on its Wi-Fi card) are left as they are. A network deleted here is
deleted elsewhere only if it was synced; on another device, a profile that
was there before Sync started there is kept (it stops following the account).
A profile in use is deleted once it is no longer in use.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import pwd
import time
import uuid as uuidlib

from . import clock, device_data, store_mark

log = logging.getLogger("luma-connect-sync")

ZONE = "wifi"
MARK = "org.projectluma.sync"            # NetworkManager user data: "device-only"
ORIGIN = "org.projectluma.sync.origin"   # NetworkManager user data: "account" on a profile Sync added
DEVICE_ONLY = "device-only"

# NetworkManager settings-connection flags (NMSettingsConnectionFlags).
FLAG_UNSAVED, FLAG_GENERATED, FLAG_VOLATILE, FLAG_EXTERNAL = 0x1, 0x2, 0x4, 0x8
# Secret flags (NMSettingSecretFlags).
AGENT_OWNED, NOT_SAVED, NOT_REQUIRED = 0x1, 0x2, 0x4
UPDATE_TO_DISK, UPDATE_NO_REAPPLY = 0x1, 0x40

WIRELESS, SECURITY, EAP = "802-11-wireless", "802-11-wireless-security", "802-1x"

# What a record carries, and the defaults NetworkManager leaves out of GetSettings.
CARRY: dict[str, dict[str, object]] = {
    "connection": {"id": None, "autoconnect": True, "autoconnect-priority": 0, "metered": 0},
    WIRELESS: {"hidden": False},
    SECURITY: {"key-mgmt": None, "auth-alg": None, "proto": [], "pairwise": [], "group": [], "pmf": 0,
               "wep-key-type": 0, "wep-tx-keyidx": 0, "leap-username": None},
    EAP: {"eap": [], "identity": None, "anonymous-identity": None, "phase2-auth": None, "phase2-autheap": None,
          "domain-suffix-match": None, "domain-match": None, "system-ca-certs": False, "phase1-peapver": None,
          "phase1-auth-flags": 0},
}
SECRETS = {(SECURITY, "psk"): "psk-flags", (SECURITY, "wep-key0"): "wep-key-flags", (SECURITY, "wep-key1"): "wep-key-flags",
           (SECURITY, "wep-key2"): "wep-key-flags", (SECURITY, "wep-key3"): "wep-key-flags",
           (SECURITY, "leap-password"): "leap-password-flags", (EAP, "password"): "password-flags"}
# Files: an 802.1X network that names one stays on its device.
CERT_KEYS = ("ca-cert", "ca-path", "client-cert", "private-key", "phase2-ca-cert", "phase2-ca-path", "phase2-client-cert",
             "phase2-private-key", "pac-file")
IP_CARRIED = {"auto", "disabled", "link-local", "ignore"}       # "manual" and "shared" are this device's
# Kept as the receiver has it when it already has the network: WPA2 or WPA3 depends on its Wi-Fi card.
RECEIVER_KEEPS = {(SECURITY, "key-mgmt")}

# GVariant types of every key Sync writes.
TYPES = {("connection", "id"): "s", ("connection", "uuid"): "s", ("connection", "type"): "s",
         ("connection", "autoconnect"): "b", ("connection", "autoconnect-priority"): "i", ("connection", "metered"): "i",
         ("connection", "permissions"): "as", ("connection", "interface-name"): "s", (WIRELESS, "ssid"): "ay", (WIRELESS, "mode"): "s", (WIRELESS, "hidden"): "b",
         (SECURITY, "key-mgmt"): "s", (SECURITY, "auth-alg"): "s", (SECURITY, "proto"): "as", (SECURITY, "pairwise"): "as",
         (SECURITY, "group"): "as", (SECURITY, "pmf"): "i", (SECURITY, "wep-key-type"): "u", (SECURITY, "wep-tx-keyidx"): "u",
         (SECURITY, "leap-username"): "s", (SECURITY, "psk"): "s", (SECURITY, "psk-flags"): "u",
         (SECURITY, "wep-key0"): "s", (SECURITY, "wep-key1"): "s", (SECURITY, "wep-key2"): "s", (SECURITY, "wep-key3"): "s",
         (SECURITY, "wep-key-flags"): "u", (SECURITY, "leap-password"): "s", (SECURITY, "leap-password-flags"): "u",
         (EAP, "eap"): "as", (EAP, "identity"): "s", (EAP, "anonymous-identity"): "s", (EAP, "phase2-auth"): "s",
         (EAP, "phase2-autheap"): "s", (EAP, "domain-suffix-match"): "s", (EAP, "domain-match"): "s",
         (EAP, "system-ca-certs"): "b", (EAP, "phase1-peapver"): "s", (EAP, "phase1-auth-flags"): "u",
         (EAP, "password"): "s", (EAP, "password-flags"): "u",
         ("ipv4", "method"): "s", ("ipv6", "method"): "s", ("user", "data"): "a{ss}"}


class BackendError(Exception):
    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code            # "permission" when NetworkManager refused this user


# ---------------------------------------------------------------- what a profile says

def family(settings: dict) -> str:
    """The kind of security, as one network is known across devices: open, owe, wep, psk (WPA2 and WPA3), eap."""
    security = settings.get(SECURITY)
    if security is None:
        return "eap" if EAP in settings else "open"
    mgmt = str(security.get("key-mgmt") or "")
    if mgmt in {"wpa-psk", "sae"}:
        return "psk"
    if mgmt in {"wpa-eap", "wpa-eap-suite-b-192", "ieee8021x"}:
        return "eap"
    if mgmt == "none":
        return "wep"
    return mgmt or "open"


def ssid_of(settings: dict) -> bytes:
    value = settings.get(WIRELESS, {}).get("ssid") or b""
    return bytes(value)


def name_of(settings: dict) -> str:
    return f"wifi:{ssid_of(settings).hex()}:{family(settings)}"


def user_data(settings: dict) -> dict:
    data = settings.get("user", {}).get("data") or {}
    return dict(data) if isinstance(data, dict) else {}


def stays_here(settings: dict, flags: int = 0, user: str | None = None) -> str | None:
    """Why this profile never leaves this device and never takes another device's version, or None."""
    if user_data(settings).get(MARK) == DEVICE_ONLY:
        return "marked this device only"
    if settings.get("connection", {}).get("type") != WIRELESS or not ssid_of(settings):
        return "not a Wi-Fi network"
    if (settings.get(WIRELESS, {}).get("mode") or "infrastructure") != "infrastructure":
        return "a hotspot or ad-hoc network"
    if flags & (FLAG_UNSAVED | FLAG_GENERATED | FLAG_VOLATILE | FLAG_EXTERNAL):
        return "not a saved network"
    permissions = list(settings.get("connection", {}).get("permissions") or [])
    if permissions and user and not any(p.split(":")[1:2] == [user] for p in permissions if p.startswith("user:")):
        return "another user's network"
    eap = settings.get(EAP)
    if eap is not None:
        if any(eap.get(key) for key in CERT_KEYS) or "tls" in (eap.get("eap") or []):
            return "uses certificate files"
    return None


def _plain(value):
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if isinstance(value, bool) or value is None or isinstance(value, (int, str)):
        return value
    return str(value)


def describe(settings: dict, secrets: dict[str, str], kinds: dict[str, str]) -> dict:
    """The record body for a profile (no clock): only carried keys, defaults left out.

    ``secrets`` maps "setting/key" to the saved value; ``kinds`` maps "setting/key" to "agent" or "ask"."""
    body: dict = {"ssid": ssid_of(settings).hex(), "sec": family(settings), "s": {}, "ip": {}, "secret": {}, "agent": [], "ask": []}
    for setting, keys in CARRY.items():
        values = settings.get(setting)
        if values is None:
            continue
        out = {}
        for key, default in keys.items():
            value = _plain(values.get(key, default))
            if value != default and value not in (None, ""):
                out[key] = value
        if out or setting in {SECURITY, EAP}:
            body["s"][setting] = out
    for family_name in ("ipv4", "ipv6"):
        method = str(settings.get(family_name, {}).get("method") or "auto")
        if method in IP_CARRIED:
            body["ip"][family_name] = method
    body["secret"] = dict(sorted(secrets.items()))
    body["agent"] = sorted(k for k, v in kinds.items() if v == "agent")
    body["ask"] = sorted(k for k, v in kinds.items() if v == "ask")
    return body


def fingerprint(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def valid(record) -> bool:
    if not isinstance(record, dict) or not clock.valid(record.get("c")):
        return False
    if record.get("gone") is True:
        return True
    try:
        bytes.fromhex(record.get("ssid", ""))
    except (TypeError, ValueError):
        return False
    return (bool(record.get("ssid")) and isinstance(record.get("sec"), str) and isinstance(record.get("s"), dict)
            and all(isinstance(v, dict) for v in record["s"].values()) and isinstance(record.get("ip", {}), dict)
            and isinstance(record.get("secret", {}), dict) and all(isinstance(v, str) for v in record.get("secret", {}).values()))


def content(record: dict) -> dict:
    """A record without its clock: what is compared with a profile's description."""
    return {key: record.get(key, default) for key, default in
            (("ssid", ""), ("sec", ""), ("s", {}), ("ip", {}), ("secret", {}), ("agent", []), ("ask", []))}


def _agent_owned(settings: dict) -> bool:
    return any(int(settings.get(setting, {}).get(flag, 0) or 0) & AGENT_OWNED for (setting, _key), flag in SECRETS.items())


def this_user() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return ""


# ---------------------------------------------------------------- the category

class Wifi:
    def __init__(self, engine, local, device: str, backend=None, keyring=None) -> None:
        self.engine, self.local, self.device = engine, local, device
        self._backend, self._keyring = backend, keyring
        self.user = this_user()
        self._lost: set[str] = set()

    @property
    def backend(self):
        if self._backend is None:
            self._backend = NetworkManager()
        return self._backend

    @property
    def keyring(self):
        if self._keyring is None:
            from .passwords import Keyring
            self._keyring = Keyring()
        return self._keyring

    def marks(self, agent: bool) -> list[store_mark.Mark]:
        """NetworkManager's, and the keyring's when it keeps passwords of these networks."""
        had = self.had()
        marks = [store_mark.Mark(self.engine, self.local, self.device, "wifi", self.backend.mark, self.backend.put_mark, had)]
        if agent:
            marks.append(store_mark.Mark(self.engine, self.local, self.device, "wifi:keyring", lambda: self.keyring.mark("wifi"),
                                         lambda said: self.keyring.put_mark("wifi", said), had))
        return marks

    def had(self) -> store_mark.Had:
        return store_mark.Had(self.engine, self.local, "wifi")

    def use(self) -> None:
        if self.backend.available():
            self.marks(False)[0].use()
            self.marks(True)[1].use()

    def unmark(self) -> None:
        """Wi-Fi doesn't sync here any more: neither store says anything about it."""
        if self.backend.available():
            self.marks(False)[0].clear()
            self.marks(True)[1].clear()

    # -- reading this device
    def _secrets(self, profile: dict) -> tuple[dict[str, str], dict[str, str]] | None:
        """(saved secrets, kinds) of a profile, or None when they can't be read right now."""
        settings = profile["settings"]
        secrets: dict[str, str] = {}
        kinds: dict[str, str] = {}
        fetched: dict[str, dict] = {}
        for (setting, key), flag_key in SECRETS.items():
            if setting not in settings:
                continue
            if setting == SECURITY and key != "psk" and family(settings) == "psk":
                continue
            if setting == SECURITY and key == "psk" and family(settings) != "psk":
                continue
            flags = int(settings[setting].get(flag_key, 0) or 0)
            label = f"{setting}/{key}"
            if flags & NOT_SAVED:
                kinds[label] = "ask"
                continue
            if flags & NOT_REQUIRED:
                continue
            if flags & AGENT_OWNED:
                try:
                    value = self.keyring.nm_secret(profile["uuid"], setting, key)
                except Exception:  # noqa: BLE001 - a locked or missing keyring: not readable now
                    return None
                if value:
                    secrets[label], kinds[label] = value, "agent"
                else:
                    self._lost.add(profile["uuid"])     # the keyring hasn't got it (any more)
                continue
            if setting not in fetched:
                try:
                    fetched[setting] = self.backend.secrets(profile["path"], setting)
                except BackendError:
                    return None
            value = fetched[setting].get(key)
            if value:
                secrets[label] = str(value)
        return secrets, kinds

    def _profiles(self) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        for profile in self.backend.connections():
            if profile["settings"].get("connection", {}).get("type") == WIRELESS and ssid_of(profile["settings"]):
                out.setdefault(name_of(profile["settings"]), []).append(profile)
        for profiles in out.values():
            # Two profiles for one network: the one Sync follows stays the same, else the one used last.
            profiles.sort(key=lambda p: -int(p["settings"].get("connection", {}).get("timestamp", 0) or 0))
        return out

    def fingerprint(self) -> str:
        """Cheap, no secrets read and no Hub request: what NetworkManager says about every Wi-Fi profile."""
        return self.backend.fingerprint()

    def list(self) -> list[dict]:
        """This device's Wi-Fi networks and whether each syncs (no secrets): for ``luma-sync wifi list``."""
        rows = []
        for name, profiles in sorted(self._profiles().items()):
            for profile in profiles:
                settings = profile["settings"]
                reason = stays_here(settings, profile.get("flags", 0), self.user)
                state = (self.local.get(f"wifi:{name}") if self.local is not None else None) or {}
                rows.append({"name": settings.get("connection", {}).get("id", ""), "uuid": profile["uuid"],
                             "syncs": reason is None and profile is profiles[0], "stays_here": reason or "",
                             "synced": bool(state.get("synced"))})
        return rows

    def count(self) -> int | None:
        """How many networks here could sync; None while NetworkManager can't say."""
        profiles = self._profiles() if self.backend.available() else None
        if profiles is None or not getattr(self.backend, "whole", True):
            return None
        return sum(stays_here(rows[0]["settings"], rows[0].get("flags", 0), self.user) is None for rows in profiles.values())

    # -- one pass
    def run(self) -> dict[str, int]:
        counts = {"sent": 0, "applied": 0, "added": 0, "removed": 0, "kept": 0, "skipped": 0}
        if not self.backend.available():
            return counts
        self._lost = set()
        try:
            said = self.backend.mark()
        except Exception:  # noqa: BLE001 - it can't say now: asked again below
            said = None
        profiles = self._profiles()
        states = {name: self.local.get(f"wifi:{name}") for name in self._state_names()}
        states = {name: value for name, value in states.items() if isinstance(value, dict)}
        synced_here = [name for name, st in states.items() if st.get("synced") and not st.get("gone")]
        whole = getattr(self.backend, "whole", True)        # False: a network is there and couldn't be read now
        if device_data.unanswered(self.local, "wifi", not profiles, whole):
            return counts
        if len(synced_here) > 1 and not profiles:
            # Every synced network gone at once is NetworkManager not answering properly (still starting), or a device
            # that started over: never deletes. Seen again 5 minutes later, this device takes the account's again.
            first_seen = self.local.get("wifi_empty_since") or time.time()
            self.local.put("wifi_empty_since", first_seen)
            if time.time() - first_seen < 300:
                log.info("Wi-Fi: no networks could be read; nothing is changed this time")
                return counts
            for name in synced_here:
                self._put_state(name, None)
                states.pop(name, None)
        self.local.delete("wifi_empty_since")
        if self.local.get("wifi_before") is None:
            # Networks on this device when Wi-Fi sync started here: a delete from elsewhere never removes them.
            self.local.put("wifi_before", sorted(profiles))
        before = set(self.local.get("wifi_before", []))
        if before - set(profiles):
            before &= set(profiles)             # deleted here since: made again later, it is a new network
            self.local.put("wifi_before", sorted(before))
        if self.engine.zone(ZONE, create=False) is not None:
            self.engine.fetch(ZONE)
        remote = {name: value for name, (_v, value, _w) in self.engine.all(ZONE).items() if valid(value)}
        agent = {name for name, rows in profiles.items() if _agent_owned(rows[0]["settings"])}
        marks, had, self._here = self.marks(bool(agent)), self.had(), {}
        waits: set[str] = set()
        try:
            found = [marks[0].compare()]
        except Exception:  # noqa: BLE001 - it can't say now: nothing is taken as changed or deleted
            return counts
        if marks[0].seen not in (store_mark.UNSEEN, said):
            return counts                       # put back while the networks were read
        try:
            found += [mark.compare() for mark in marks[1:]]
        except Exception:  # noqa: BLE001 - a locked or missing keyring: the networks whose passwords it has wait
            marks, waits = marks[:1], agent
        unsure = bool(waits) and found[0] != store_mark.SAME
        if store_mark.OTHER in found and self.engine.owners is not None:
            self.engine.owners.put_back("wifi")
            states = {name: state for name in self._state_names() if isinstance(state := self.local.get(f"wifi:{name}"), dict)}
        elif store_mark.OLDER in found:
            log.info("Wi-Fi: these networks aren't the ones synced last; the account's count")
            for name in {**states, **profiles} if found[0] == store_mark.OLDER else sorted(agent):
                rows = profiles.get(name, [])
                if name in waits:
                    continue
                stays = bool(rows) and stays_here(rows[0]["settings"], rows[0].get("flags", 0), self.user) is not None
                read = self._secrets(rows[0]) if rows and not stays else None
                if stays or (rows and read is None) or not (rows or whole):
                    unsure = unsure or not stays
                    continue
                here = fingerprint(describe(rows[0]["settings"], *read)) if rows else None
                # A network whose password isn't in the keyring says nothing by itself: the profile's mark alone counts.
                whose = had.whose(name, here, marks if name in agent else marks[:1]) if rows else store_mark.OLD
                if states.get(name) is None and (not rows or whose != store_mark.OLD):
                    continue                    # new here
                state = store_mark.corrected(states.get(name) or {}, here, remote.get(name), whose,
                                             str(rows[0]["settings"]["connection"].get("id") or "A Wi-Fi network") if rows else "")
                if state != states.get(name):
                    self._put_state(name, state)
                    states[name] = state
            states = {name: state for name, state in states.items() if state is not None}
        active = self.backend.active_uuids()
        back, unread = device_data.returning(self.local, "wifi"), False
        outgoing: dict[str, dict] = {}
        for name in sorted(set(profiles) | set(remote) | set(states)):
            state = states.get(name)
            if name in waits:
                counts["skipped"] += 1
                continue
            if not whole and not profiles.get(name) and (profiles or (state or {}).get("foreign")):
                continue                        # it may be the one that couldn't be read: neither deleted nor added
            if (state or {}).get("foreign") or (back and state is None) or self.local.get(f"apart:wifi:{name}"):
                state = self._kept_apart(name, profiles.get(name, []), remote.get(name), state, back)
                unread = unread or state == {}
                if state is not None and (not state or state.get("foreign")):
                    counts["kept"] += 1
                    continue
            try:
                result = self._one(name, profiles.get(name, []), remote.get(name), state, before, active, outgoing)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                log.info("Wi-Fi: a network isn't used: %s", type(error).__name__)       # its record makes no sense
                result = "skipped"
            if result:
                counts[result] += 1
        if outgoing:
            answers = self.engine.save_many(ZONE, {name: value for name, (value, _state) in outgoing.items()})
            for name, (value, state) in outgoing.items():
                saved, _now = answers.get(name, (False, None))
                if saved:
                    self._put_state(name, {**state, "c": value["c"], "synced": True})
                    counts["sent"] += 1
                else:
                    counts["skipped"] += 1              # another device wrote it meanwhile: settled next cycle
        if back and not unread and whole and (profiles or not self.local.get("empty:wifi")):
            device_data.returned(self.local, "wifi")
        if whole and not unsure and not device_data.returning(self.local, "wifi"):
            for name, here in self._here.items():
                had.saw(name, here)
            for mark, said in zip(marks, found):        # one not compared isn't marked either
                mark.renew(said != store_mark.SAME)
        return counts

    def _kept_apart(self, name, profiles, record, state, back: bool) -> dict | None:
        """As for passwords: a network added or changed here while another account was signed in stays as it is and isn't
        sent. {} when its secrets can't be read now, so nobody can tell yet."""
        if not profiles:
            if state and state.get("foreign"):
                self._put_state(name, None)
                return None
            return state
        if stays_here(profiles[0]["settings"], profiles[0].get("flags", 0), self.user) is not None:
            return state if not (state or {}).get("foreign") else None
        read = self._secrets(profiles[0])
        if read is None:
            return state if state and state.get("foreign") else {}
        body = describe(profiles[0]["settings"], *read)
        theirs = bool(record and not record.get("gone") and not record.get("device_only") and content(record) == body)
        here = self._here[name] = fingerprint(body)
        return device_data.apart(self.local, f"wifi:{name}", here, state, record, theirs, back)

    def _state_names(self) -> list[str]:
        with self.local.lock:
            rows = self.local.db.execute("SELECT key FROM kv WHERE key LIKE 'wifi:%'").fetchall()
        return [key[len("wifi:"):] for (key,) in rows]

    def _put_state(self, name: str, state: dict | None) -> None:
        for mark in self.marks(True):
            mark.due()
        if state is None:
            self.local.delete(f"wifi:{name}")
        else:
            if state.get("fp"):
                self.had().saw(name, state["fp"])
            self.local.put(f"wifi:{name}", state)

    def _one(self, name, profiles, record, state, before, active, outgoing) -> str | None:
        profile = profiles[0] if profiles else None
        if profile is not None:
            reason = stays_here(profile["settings"], profile.get("flags", 0), self.user)
            if reason is not None:
                # It stays here: not sent, never changed or removed by another device. Not synced from now on, so
                # removing it later here isn't a delete for the others either.
                if state is None or not state.get("local_only"):
                    self._put_state(name, {"local_only": True, "c": (record or {}).get("c")})
                return "kept"
            if state and state.get("local_only"):
                state = None                    # marked "this device only" before, not now: it follows again
        if record is not None and record.get("device_only") is True:
            return "kept"                       # a newer sender said it stays on its device
        if profile is None:
            return self._absent(name, record, state)
        read = self._secrets(profile)
        if read is None:
            return "skipped"                    # secrets not readable now: neither sent nor replaced
        body = describe(profile["settings"], *read)
        here = self._here[name] = fingerprint(body)
        if profile["uuid"] in self._lost and state and not state.get("detached") and record and set(record.get("agent", [])) - set(body["agent"]):
            state = {**state, "fp": here, "c": None}        # a keyring without the password: the account's is stored again
        local_changed = state is None or state.get("fp") != here
        # Only its deletion was ever here: this one was made here since.
        made_here = state is None and (record or {}).get("gone") and name not in before and not self.had().listed(name, here) and \
            user_data(profile["settings"]).get(ORIGIN) != "account"
        remote_newer = record is not None and not made_here and (state is None or clock.newer(record["c"], state.get("c")))
        if record is not None and remote_newer and (state is None or not local_changed or state.get("detached")):
            if record.get("gone"):
                return self._remove(name, profile, record, state, here, before, active)
            return self._apply(name, profile, body, record, here)
        if state and state.get("detached") and not local_changed:
            return None                         # deleted elsewhere, kept here: it doesn't come back by itself
        if not local_changed and record is not None:
            return None
        value = {"c": clock.tick(self.local, "wifi_clock", self.device, (record or {}).get("c")), **body}
        if record is not None and not record.get("gone") and content(record) == body:
            self._put_state(name, {"fp": here, "c": record["c"], "uuid": profile["uuid"], "synced": True})
            return None                         # the same network, made on both devices
        outgoing[name] = (value, {"fp": here, "uuid": profile["uuid"]})
        return None

    def _absent(self, name, record, state) -> str | None:
        if state and state.get("local_only"):
            return None                         # a "this device only" network deleted here: the account's isn't taken
        if record is None:
            if state is not None:
                self._put_state(name, None)
            return None
        if record.get("gone"):
            if state and state.get("synced") and not state.get("gone"):
                self._put_state(name, {"gone": True, "c": record["c"], "synced": True})
            return None
        if state and state.get("synced") and not state.get("gone") and not state.get("detached"):
            if clock.newer(record["c"], state.get("c")):
                return self._add(name, record)  # changed elsewhere after this device last saw it: the edit wins
            # Deleted here, and it was synced: deleted on the other devices too.
            value = {"c": clock.tick(self.local, "wifi_clock", self.device, record["c"]), "gone": True}
            saved, _now = self.engine.save(ZONE, name, value)
            if saved:
                self._put_state(name, {"gone": True, "c": value["c"], "synced": True})
                return "sent"
            return "skipped"
        if state and (state.get("gone") or state.get("detached")) and not clock.newer(record["c"], state.get("c")):
            return None
        return self._add(name, record)

    def _add(self, name: str, record: dict) -> str | None:
        ssid = bytes.fromhex(record["ssid"])
        settings: dict = {"connection": {"id": ssid.decode("utf-8", "replace"), "uuid": str(uuidlib.uuid4()), "type": WIRELESS},
                          WIRELESS: {"ssid": ssid, "mode": "infrastructure"},
                          "user": {"data": {ORIGIN: "account"}}}
        for setting, values in record["s"].items():
            if setting not in CARRY:
                continue
            for key, value in values.items():
                if key in CARRY[setting]:
                    settings.setdefault(setting, {})[key] = value
        for family_name, method in record.get("ip", {}).items():
            if family_name in {"ipv4", "ipv6"} and method in IP_CARRIED:
                settings.setdefault(family_name, {})["method"] = method
        agent: dict[tuple[str, str], str] = {}
        for label, value in record.get("secret", {}).items():
            setting, _, key = label.partition("/")
            if (setting, key) not in SECRETS or setting not in settings:
                continue
            if label in record.get("agent", []):
                settings[setting][SECRETS[(setting, key)]] = AGENT_OWNED
                agent[(setting, key)] = value
            else:
                settings[setting][key] = value
        for label in record.get("ask", []):
            setting, _, key = label.partition("/")
            if (setting, key) in SECRETS and setting in settings:
                settings[setting][SECRETS[(setting, key)]] = NOT_SAVED
        try:
            try:
                self.backend.add(settings)
            except BackendError as error:
                if error.code != "permission" or not self.user:
                    raise
                # Not allowed to add networks for everyone: added for this person only.
                settings["connection"]["permissions"] = [f"user:{self.user}"]
                self.backend.add(settings)
            for (setting, key), value in agent.items():
                self.keyring.store_nm_secret(settings["connection"]["uuid"], settings["connection"]["id"], setting, key, value)
        except BackendError as error:
            log.warning("Wi-Fi: a network from another device wasn't added: %s", error)
            return "skipped"
        self._settle(name, settings["connection"]["uuid"], record)
        return "added"

    def _apply(self, name: str, profile: dict, body: dict, record: dict, here: str) -> str | None:
        settings = profile["settings"]
        changes: dict[str, dict[str, object]] = {}
        for setting, keys in CARRY.items():
            if setting not in settings and setting not in record["s"]:
                continue
            want, have = record["s"].get(setting, {}), body["s"].get(setting, {})
            for key in keys:
                if (setting, key) in RECEIVER_KEEPS and have.get(key):
                    continue
                if want.get(key) != have.get(key):
                    changes.setdefault(setting, {})[key] = want.get(key)
        for family_name in ("ipv4", "ipv6"):
            mine = str(settings.get(family_name, {}).get("method") or "auto")
            theirs = record.get("ip", {}).get(family_name)
            if mine in IP_CARRIED and theirs in IP_CARRIED and theirs != mine:
                changes.setdefault(family_name, {})["method"] = theirs
        secrets: dict[str, dict[str, str]] = {}
        agent: dict[tuple[str, str], str] = {}
        for label, value in record.get("secret", {}).items():
            setting, _, key = label.partition("/")
            if (setting, key) not in SECRETS or setting not in settings or body["secret"].get(label) == value:
                continue
            # A secret is stored the way this device stores it; a record without one never clears it here.
            flags = int(settings[setting].get(SECRETS[(setting, key)], 0) or 0)
            if flags & NOT_SAVED:
                continue                        # this device asks for it every time: that choice is its own
            if flags & AGENT_OWNED:
                agent[(setting, key)] = value
            else:
                secrets.setdefault(setting, {})[key] = value
        if not changes and not secrets and not agent:
            self._put_state(name, {"fp": here, "c": record["c"], "uuid": profile["uuid"], "synced": True})
            return None                         # nothing would change: nothing is written
        try:
            if changes or secrets:
                self.backend.update(profile["path"], changes, secrets)
            for (setting, key), value in agent.items():
                self.keyring.store_nm_secret(profile["uuid"], str(settings.get("connection", {}).get("id", "")), setting, key, value)
        except BackendError as error:
            log.info("Wi-Fi: a change from another device wasn't applied: %s", error)
            self._put_state(name, {"fp": here, "c": record["c"], "uuid": profile["uuid"], "synced": True})
            return "skipped"
        self._settle(name, profile["uuid"], record)
        return "applied"

    def _settle(self, name: str, uuid: str, record: dict) -> None:
        """Remember the profile as it is now, so the next pass sees no change here and sends nothing back."""
        fp = None
        for profile in self._profiles().get(name, []):
            if profile["uuid"] == uuid:
                read = self._secrets(profile)
                if read is not None:
                    fp = fingerprint(describe(profile["settings"], *read))
        self._put_state(name, {"fp": fp or fingerprint(content(record)), "c": record["c"], "uuid": uuid, "synced": True})

    def _remove(self, name, profile, record, state, here, before, active) -> str | None:
        settings = profile["settings"]
        made_by_sync = user_data(settings).get(ORIGIN) == "account"
        if name in before and not made_by_sync:
            # It was here before Sync started here: kept, and it no longer follows the account.
            self._put_state(name, {"fp": here, "c": record["c"], "uuid": profile["uuid"], "detached": True})
            return "kept"
        if profile["uuid"] in active:
            return "kept"                       # in use: removed once it isn't (the record waits)
        try:
            self.backend.delete(profile["path"])
        except BackendError as error:
            log.info("Wi-Fi: a network deleted elsewhere wasn't removed here: %s", error)
            return "skipped"
        self._put_state(name, {"gone": True, "c": record["c"], "synced": True})
        return "removed"

    # -- "this device only"
    def set_device_only(self, which: str, on: bool) -> str:
        """Mark a network (by name or UUID) as staying on this device, or let it follow again. Returns its name."""
        matches = [p for profiles in self._profiles().values() for p in profiles
                   if which in {p["uuid"], p["settings"].get("connection", {}).get("id")}]
        if not matches:
            raise BackendError(f"There is no Wi-Fi network called {which} on this device.")
        for profile in matches:
            data = user_data(profile["settings"])
            if on:
                data[MARK] = DEVICE_ONLY
            else:
                data.pop(MARK, None)
            self.backend.update(profile["path"], {"user": {"data": data}}, {})
        return str(matches[0]["settings"].get("connection", {}).get("id", which))


# ---------------------------------------------------------------- NetworkManager over D-Bus

class NetworkManager:
    """The system's NetworkManager, from the person's session. Calls never ask for a password: without the
    right to change a network for everyone, a call is refused, not prompted."""

    NAME = "org.freedesktop.NetworkManager"
    ROOT = "/org/freedesktop/NetworkManager"
    SETTINGS = "/org/freedesktop/NetworkManager/Settings"
    TIMEOUT_MS = 20_000

    def __init__(self) -> None:
        if os.environ.get("LUMA_SYNC_NETWORKMANAGER") == "off":
            self.bus = None
            return
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
        except GLib.Error:
            self.bus = None

    def _call(self, path: str, interface: str, method: str, args=None, reply: str | None = None):
        try:
            return self.bus.call_sync(self.NAME, path, interface, method, args,
                                      self.GLib.VariantType.new(reply) if reply else None,
                                      self.Gio.DBusCallFlags.NONE, self.TIMEOUT_MS, None)
        except self.GLib.Error as error:
            message = error.message or ""
            code = "permission" if "PermissionDenied" in message or "Insufficient privileges" in message or \
                "NotAuthorized" in message else ""
            raise BackendError(message.split(": ", 1)[-1][:200], code) from None

    def _property(self, path: str, interface: str, name: str):
        return self._call(path, "org.freedesktop.DBus.Properties", "Get", self.GLib.Variant("(ss)", (interface, name)),
                          "(v)").unpack()[0]

    def available(self) -> bool:
        if self.bus is None:
            return False
        try:
            answer = self.bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                                        self.GLib.Variant("(s)", (self.NAME,)), self.GLib.VariantType.new("(b)"),
                                        self.Gio.DBusCallFlags.NONE, 5000, None)
            return bool(answer.unpack()[0])
        except self.GLib.Error:
            return False

    @staticmethod
    def _raw(variant) -> dict:
        """a{sa{sv}} as {setting: {key: GLib.Variant}}: untouched keys go back exactly as they came."""
        out: dict = {}
        for i in range(variant.n_children()):
            entry = variant.get_child_value(i)
            setting = entry.get_child_value(0).get_string()
            inner = entry.get_child_value(1)
            values = {}
            for j in range(inner.n_children()):
                pair = inner.get_child_value(j)
                values[pair.get_child_value(0).get_string()] = pair.get_child_value(1).get_variant()
            out[setting] = values
        return out

    @staticmethod
    def _python(raw: dict) -> dict:
        out = {}
        for setting, values in raw.items():
            out[setting] = {}
            for key, value in values.items():
                plain = value.unpack()
                if value.get_type_string() == "ay" and not isinstance(plain, bytes):
                    plain = bytes(plain)
                out[setting][key] = plain
        return out

    def _settings_raw(self, path: str) -> dict:
        return self._raw(self._call(path, "org.freedesktop.NetworkManager.Settings.Connection", "GetSettings", None,
                                    "(a{sa{sv}})").get_child_value(0))

    def connections(self) -> list[dict]:
        out = []
        paths = self._call(self.SETTINGS, "org.freedesktop.NetworkManager.Settings", "ListConnections", None, "(ao)").unpack()[0]
        self.whole = bool(paths)                # it always has at least its loopback: none is NetworkManager starting
        for path in paths:
            try:
                settings = self._python(self._settings_raw(path))
                if settings.get("connection", {}).get("type") != WIRELESS:
                    continue
                flags = int(self._property(path, "org.freedesktop.NetworkManager.Settings.Connection", "Flags"))
                filename = str(self._property(path, "org.freedesktop.NetworkManager.Settings.Connection", "Filename"))
            except BackendError as error:
                self.whole = self.whole and error.code == "permission"
                continue                        # removed meanwhile, or not ours to read
            out.append({"path": path, "uuid": settings.get("connection", {}).get("uuid", ""), "settings": settings,
                        "flags": flags, "filename": filename})
        return out

    def secrets(self, path: str, setting: str) -> dict:
        answer = self._call(path, "org.freedesktop.NetworkManager.Settings.Connection", "GetSecrets",
                            self.GLib.Variant("(s)", (setting,)), "(a{sa{sv}})")
        return self._python(self._raw(answer.get_child_value(0))).get(setting, {})

    def active_uuids(self) -> set[str]:
        out = set()
        try:
            for path in self._property(self.ROOT, self.NAME, "ActiveConnections"):
                try:
                    out.add(str(self._property(path, "org.freedesktop.NetworkManager.Connection.Active", "Uuid")))
                except BackendError:
                    continue
        except BackendError:
            pass
        return out

    def _variant(self, setting: str, key: str, value):
        kind = TYPES.get((setting, key))
        if kind is None:
            raise BackendError(f"{setting}.{key} has no known type")
        if kind == "ay":
            value = bytes(value)
        return self.GLib.Variant(kind, value)

    def _pack(self, raw: dict):
        return self.GLib.Variant("a{sa{sv}}", raw)

    def add(self, settings: dict) -> None:
        raw = {setting: {key: self._variant(setting, key, value) for key, value in values.items()} for setting, values in settings.items()}
        self._call(self.SETTINGS, "org.freedesktop.NetworkManager.Settings", "AddConnection2",
                   self.GLib.Variant("(a{sa{sv}}ua{sv})", (raw, UPDATE_TO_DISK, {})), "(oa{sv})")

    def update(self, path: str, changes: dict, secrets: dict) -> None:
        raw = self._settings_raw(path)
        raw["connection"] = {k: v for k, v in raw.get("connection", {}).items() if k != "timestamp"}   # NetworkManager's own
        # Every saved secret goes back with the change: an update that carries some secrets replaces them all.
        for setting in (SECURITY, EAP):
            if setting in raw:
                try:
                    answer = self._call(path, "org.freedesktop.NetworkManager.Settings.Connection", "GetSecrets",
                                        self.GLib.Variant("(s)", (setting,)), "(a{sa{sv}})")
                    raw[setting].update(self._raw(answer.get_child_value(0)).get(setting, {}))
                except BackendError:
                    pass
        for setting, values in changes.items():
            target = raw.setdefault(setting, {})
            for key, value in values.items():
                if value is None:
                    target.pop(key, None)
                else:
                    target[key] = self._variant(setting, key, value)
        for setting, values in secrets.items():
            for key, value in values.items():
                raw.setdefault(setting, {})[key] = self._variant(setting, key, value)
        self._call(path, "org.freedesktop.NetworkManager.Settings.Connection", "Update2",
                   self.GLib.Variant("(a{sa{sv}}ua{sv})", (raw, UPDATE_TO_DISK | UPDATE_NO_REAPPLY, {})), "(a{sv})")

    # The mark (store_mark.py): user data of a profile that is never connected. It is of NetworkManager's "generic"
    # kind: no device is made for it, and no list of networks or connections has that kind (a "dummy" one is wired to KDE).
    def _mark_uuid(self) -> str:
        return str(uuidlib.uuid5(uuidlib.NAMESPACE_DNS, f"mark.{MARK}.{os.getuid()}"))

    def _mark_path(self) -> str | None:
        try:
            return self._call(self.SETTINGS, "org.freedesktop.NetworkManager.Settings", "GetConnectionByUuid",
                              self.GLib.Variant("(s)", (self._mark_uuid(),)), "(o)").unpack()[0]
        except BackendError as error:
            paths = self._call(self.SETTINGS, "org.freedesktop.NetworkManager.Settings", "ListConnections", None, "(ao)").unpack()[0]
            if not paths or "No connection" not in str(error):
                raise                           # it is starting, or didn't answer: nobody can tell yet
            return None

    def mark(self) -> dict | None:
        path = self._mark_path()
        data = user_data(self._python(self._settings_raw(path))) if path else {}
        return {"id": data[f"{MARK}.id"], "used": data.get(f"{MARK}.used", "").split()} if data.get(f"{MARK}.id") else None

    def put_mark(self, said: dict | None) -> None:
        path = self._mark_path()
        if said is None:
            if path:
                self.delete(path)
            return
        data = {f"{MARK}.id": said["id"], f"{MARK}.used": " ".join(said["used"])}
        if path:
            self.update(path, {"user": {"data": data}}, {})
        else:
            self.add({"connection": {"id": "Luma Connect Sync", "uuid": self._mark_uuid(), "type": "generic", "autoconnect": False,
                                     "permissions": [f"user:{this_user()}"]}, "generic": {},
                      "ipv4": {"method": "disabled"}, "ipv6": {"method": "disabled"}, "user": {"data": data}})

    def delete(self, path: str) -> None:
        self._call(path, "org.freedesktop.NetworkManager.Settings.Connection", "Delete", None, None)

    def fingerprint(self) -> str:
        if not self.available():
            return ""
        parts = []
        try:
            for profile in self.connections():
                settings = {s: {k: v for k, v in values.items() if k != "timestamp"} for s, values in profile["settings"].items()}
                try:
                    mtime = os.stat(profile["filename"]).st_mtime_ns if profile["filename"] else 0
                except OSError:
                    mtime = 0
                parts.append(json.dumps([profile["uuid"], _plain_tree(settings), profile["flags"], mtime], sort_keys=True))
        except BackendError:
            return ""
        try:
            from .passwords import Keyring
            parts.append(json.dumps(Keyring().stamps({"xdg:schema": "org.freedesktop.NetworkManager.Connection"})))
        except Exception:  # noqa: BLE001 - no keyring: agent-owned secrets aren't compared
            pass
        return hashlib.sha256("\n".join(sorted(parts)).encode()).hexdigest()


def _plain_tree(value):
    if isinstance(value, dict):
        return {str(k): _plain_tree(v) for k, v in value.items()}
    return _plain(value)

