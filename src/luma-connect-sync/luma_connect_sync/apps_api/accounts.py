# SPDX-License-Identifier: Apache-2.0
"""Whose data an app's store holds (ADR-057 §1.8).

Every account used on this device has its own folder of app stores, so nothing an app has under one account can be
read or sent under another. A folder is named by a *scope*:

- ``a…``: a Luma account (a hash of its id);
- ``d…``: a sign-in whose account this device doesn't know yet (it hasn't joined Sync). It becomes the account's when
  that sign-in joins. One that ends without joining keeps its unsent writes: nobody can tell whose the next one is;
- ``local``: before the first sign-in ever. An app's store there goes to the first sign-in the app is used under, or to
  the first account that joins Sync, whichever comes first;
- ``unclaimed``: stores of the version before, which kept one store per app, when the device can't tell whose they are.
  They go to an account only when every device that wrote in them is one of that account's.

Signed out, the last scope goes on: what an app writes then waits for the account that was signed in, not for the next.

A ``Binding`` is one sign-in: the Hub, the account, the device and the scope belong together. A call or a cycle keeps
the one it began with until it ends, whoever signs in meanwhile. Two places change whose data apps work with, both under
``lock``: ``_bind`` (another sign-in, or none) and ``settle_account`` (the sign-in's account came to be known). A scope
that becomes another one takes every binding along, and a store is only looked up under the lock (``AppsApi.store``), so
no call can make a store again in a folder that has moved.

The person's answer to "may this app sync?" counts for one account too (``answer``). The permission store has one row
per app; this service writes whose answer it is beside it, and remembers the other accounts' answers.
"""
from __future__ import annotations

import hashlib
import logging
import os
import secrets
import shutil
import threading
import weakref
from collections import Counter
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

from .. import crypto
from .limits import ApiError
from .store import HELD, AppStore, app_key

log = logging.getLogger("luma-connect-sync")
OLD, UNCLAIMED, LOCAL = "", "unclaimed", "local"
OTHER_ACCOUNT_MS = 30 * 86_400_000  # how long another account's synced copies stay after it was last used here
MAX_TOLD = 1024
MAX_READS = 10
CHANGED = "Another Luma account is signed in on this device now. Ask for the status, then fetch from the start."


# What changes something and has no options to name an account in.
UNNAMED = {"delete_zone", "remove_asset", "resolve_siblings", "lease", "release", "pin_asset", "evict_asset"}


def scope_of(kind: str, name: str) -> str:
    return kind[0] + hashlib.sha256(crypto.lp("luma-sync-app-scope-v1", kind, name)).hexdigest()[:32]


def owned(scope: str) -> bool:
    """A sign-in or an account has this scope."""
    return scope not in (OLD, UNCLAIMED, LOCAL)


class Binding:
    FIELDS = ("engine", "account", "device", "device_name", "device_class", "settings", "hub_refuses", "devices", "directory")

    def __init__(self, **fields) -> None:
        self.scope = ""
        self.account_id = ""
        self.purged: set[tuple[str, str]] = set()
        for name in self.FIELDS:
            setattr(self, name, fields[name])


def in_account(method):
    """An app's call: it runs on the sign-in its context was made for, and only if the app knew of that one when it called."""
    @wraps(method)
    def call(self, ctx, *args, **kwargs):
        with self.pinned(ctx.binding):
            if ctx.store is not None and (method.__name__ in UNNAMED or not ctx.knows):
                self.check_told(ctx, method.__name__)
            return method(self, ctx, *args, **kwargs)
    return call


class Accounts:
    """The part of AppsApi that knows whose stores are whose."""

    def _start_accounts(self, binding: Binding, accounts_here) -> None:
        self.binding = binding
        self._bindings = weakref.WeakSet([binding])     # every one a call or a cycle may still work for
        self._pins = threading.local()
        self.accounts_here = accounts_here or dict
        self.answering = threading.RLock()              # one write to the permission store at a time; taken before ``lock``
        self.turn = 0                                   # grows with every sign-in and answer: what was read before is old
        self.setting: dict[str, tuple[str, str]] = {}   # app -> the row being written
        self.watched = False                            # a sign-in was here since this process began
        # App connection -> [app, the scope it asked about]; "": it heard of another one and hasn't asked since. A third
        # item for one that names the account in its calls: the scope it named last, "" once that was another account.
        self.told: dict[str, list[str]] = {}
        self.told_changed = False
        self.restarted: dict[str, str] = {}             # connections told to start over, and in which scope
        moving = self.local.get("apps_moving")
        if moving:
            self._move_all(*moving)                     # a crash in the middle of it
        if self.local.get("apps_index"):
            self._take_over_old()
        if not self.local.get("apps_answers"):          # rows of the version before: the one account's, or nobody's
            owner = self.local.get("apps_scope") or LOCAL
            self.local.put("apps_rows_of", self._one_sign_in() if owner == LOCAL else owner)
            self.local.put("apps_answers", {"": {}})
        self.settle_account()

    @property
    def now(self) -> Binding:
        return getattr(self._pins, "binding", None) or self.binding

    @contextmanager
    def pinned(self, binding: Binding | None = None):
        """This thread works for one sign-in, the current one unless another is named, until the end."""
        before = getattr(self._pins, "binding", None)
        self._pins.binding = binding or before or self.binding
        try:
            yield self._pins.binding
        finally:
            self._pins.binding = before

    # ------------------------------------------------------------ folders and indexes
    def _root(self, scope: str) -> Path:
        return self.folder if scope == OLD else self.folder.parent / "accounts" / scope

    @staticmethod
    def _index_key(scope: str) -> str:
        return "apps_index" if scope == OLD else f"apps_index:{scope}"

    def _index(self, scope: str) -> dict:
        return self.local.get(self._index_key(scope), {})

    def _put_index(self, scope: str, index: dict) -> None:
        if index:
            self.local.put(self._index_key(scope), index)
        else:
            self.local.delete(self._index_key(scope))

    @staticmethod
    def store_key(scope: str, owner: str, app: str) -> str:
        return f"{app_key(owner, app)}@{scope}"

    # ------------------------------------------------------------ who is signed in
    def _bind(self, binding: Binding) -> Binding:
        """``binding`` is the sign-in from now on. Its scope is settled before any other thread can see it."""
        before = self.binding                           # its account may have come to be known since anyone asked
        accounts, here, read = [self._account_of(b) for b in (before, binding)], self.accounts_here(), self._read_rows()
        with self.lock:
            self._bindings.add(binding)
            rows = self._still(read)
            self._settle(before, accounts[0], here, rows)
            self._settle(binding, accounts[1], here, rows)
            self.binding = binding
            self.turn += 1
            self.restarted.clear()              # starting over for a sign-in that has left since says nothing about this one
        self._stamp()
        return binding

    @staticmethod
    def _account_of(binding: Binding) -> str:
        try:
            bundle = binding.account.bundle() if binding.account is not None else None
        except Exception:  # noqa: BLE001 - a locked keyring: the device is remembered (_settle)
            return ""
        return bundle.account if bundle is not None else ""

    def settle_account(self) -> str:
        """The scope of this thread's sign-in, found (and its stores brought to it) once its account is known."""
        binding = self.now
        account = self._account_of(binding)
        if binding.scope and account in ("", binding.account_id):
            return binding.scope
        here, read = self.accounts_here(), self._read_rows()
        with self.lock:
            scope = self._settle(binding, account, here, self._still(read))
        self._stamp()
        return scope

    def _settle(self, binding: Binding, account: str, here: dict, rows: dict | None) -> str:
        """Under the lock. Whatever asks the bus or the keyring was asked before it: ``account``, ``here`` and ``rows``."""
        with self.pinned(binding):
            if binding.scope and account in ("", binding.account_id):
                return binding.scope
            if binding.scope and binding is not self.binding:
                return binding.scope                    # another one signed in since: what this device keeps is about that one
            last = self.local.get("apps_scope") or LOCAL
            devices = self.local.get("apps_devices", {})
            before = devices.get(binding.device, "") if binding.device else ""
            if account:
                scope = scope_of("account", account)
            elif binding.device:
                scope = before or scope_of("device", binding.device)
            else:
                scope = binding.scope or last
                if scope.startswith("d") and self._index(LOCAL) and not self._index(scope):
                    scope = LOCAL                       # that sign-in ended before any app was used under it
            if last != scope or self.local.get("apps_rows_of"):
                self.turn += 1
                if last != scope and (rows is None or not self.watched):
                    self.local.put("apps_rows_unsure", True)
                if rows is not None:
                    self._own_rows(rows, last)          # rows without an account were written while ``last`` was here
                else:                                   # not reachable now: until it is, no app has an answer
                    self.local.put("apps_rows_of", self.local.get("apps_rows_of") or last)
            if scope != LOCAL:
                self._move_answers(LOCAL, scope)
                if account and binding.device:
                    self._move_answers(scope_of("device", binding.device), scope)
                self._rescope(LOCAL, scope)             # their stores follow when the app is used (AppsApi.store), or now
                if account and self._index(LOCAL):
                    self._move_all(LOCAL, scope)
            if before.startswith("d") and before != scope:
                handles = self.local.get("apps_handles", {})
                if before in handles:                   # the apps know this sign-in by it, unless they know the account
                    owners = self.local.get("apps_handle_owners", {})
                    if scope not in handles and before in owners:
                        self.local.put("apps_handle_owners", {**owners, scope: owners[before]})
                    handles.setdefault(scope, handles.pop(before))
                    self.local.put("apps_handles", handles)
                self._move_all(before, scope)
            if binding.device and before != scope:      # last: after a crash above, the next start does it all again
                self.local.put("apps_devices", {**devices, binding.device: scope})
            binding.scope, binding.account_id = scope, account
            self.watched = self.watched or bool(binding.device)
            if account and self._index(UNCLAIMED):
                self._claim(binding, here)
            if last != scope:
                used = self.local.get("apps_accounts", {})
                used.pop(scope, None)
                if self._index(last):
                    used[last] = self.wall()
                    self.metrics.account_changed()
                self.local.put("apps_accounts", used)
            self.local.put("apps_scope", scope)
            return scope

    # ------------------------------------------------------------ the person's answer, per account
    def answer(self, app: str) -> str | None:
        """on, off, or None: the person wasn't asked for this account. The row in the permission store is the answer when
        it was given for this account, or by someone else (Settings, ``flatpak permission-set``) while it is signed in."""
        for _ in range(MAX_READS):
            read = self._read_rows()                    # no bus call under the lock: everything waits for that one
            with self.lock:
                rows = self._still(read)
                if rows is None:
                    if read[1] is None:                 # no permission store: as if nobody was asked
                        return None
                    continue                            # another sign-in or an answer since: the rows may be the last one's
                scope = self.now.scope
                row = self._own_rows(rows, self.binding.scope).get(app)
                answers = self.local.get("apps_answers", {})
                if row is None:                         # taken back, or the app was removed: for this account
                    if answers.get(scope, {}).pop(app, None):
                        self.local.put("apps_answers", answers)
                value = (row or ("", ""))[0] if row is None or row[1] == scope else answers.get(scope, {}).get(app)
            self._stamp()
            return value or None
        return None

    def set_answer(self, app: str, value: str) -> None:
        with self.answering:                            # one after the other: the row says the last answer
            with self.lock:
                scope = self.now.scope
                answers = self.local.get("apps_answers", {})
                answers.setdefault(scope, {})[app] = value
                self.local.put("apps_answers", answers)
                if scope != self.binding.scope:         # an answer for an account that has left is only remembered
                    return
                self.setting[app] = (value, scope)      # what the row is about to say
            try:
                self.permissions.set(app, value, scope)
                with self.lock:
                    self._stamped(app)                  # whatever the row was before, this answer took its place
            finally:
                with self.lock:
                    self.setting.pop(app, None)
                    self.turn += 1

    def _read_rows(self) -> tuple[int, dict | None]:
        """The permission store's rows (None: it doesn't answer), and when they were asked for."""
        turn = self.turn
        try:
            return turn, self.permissions.rows()
        except Exception as error:  # noqa: BLE001
            log.info("The permission store doesn't answer: %s", error)
            return turn, None

    def _still(self, read: tuple[int, dict | None]) -> dict | None:
        """Under the lock: the rows, if no sign-in and no answer of this service came after they were asked for."""
        return read[1] if read[0] == self.turn else None

    def _own_rows(self, rows: dict[str, tuple[str, str]], scope: str) -> dict[str, tuple[str, str]]:
        """``rows``, each with an account. One without is an answer for the account signed in when it was written:
        ``scope``, or the one before if the store couldn't be read when that one left (``apps_rows_of``). Once found, it
        is that account's only until the row changes (``apps_rows_found``: app -> [value, account still to be written to
        the row]). Unsure who was signed in (this service didn't run, or an older one did): a no counts, a yes the
        account hasn't given before is nobody's."""
        rows = {**rows, **self.setting}                 # _bind looks at the same ones twice
        owed, before, found = self.local.get("apps_rows_of"), self.local.get("apps_rows_found", {}), {}
        answers, unsure = self.local.get("apps_answers", {}), self.local.get("apps_rows_unsure")
        for app, (value, whose) in list(rows.items()):
            if whose:
                continue
            whose = owed or scope
            if unsure and whose != LOCAL and value != "off" and answers.get(whose, {}).get(app) != value:
                whose = UNCLAIMED
            found[app] = before[app] if before.get(app, [None])[0] == value else [value, whose]
            if found[app] is not before.get(app):
                answers.setdefault(found[app][1], {})[app] = value
            rows[app] = (value, found[app][1])
        if found != before:
            self.local.put("apps_answers", answers)
            self.local.put("apps_rows_found", found)
        if owed is not None:
            self.local.delete("apps_rows_of")
        if unsure:
            self.local.delete("apps_rows_unsure")
        return rows

    def _stamp(self) -> None:
        """Writes to the rows ``_own_rows`` gave an account whose they are."""
        if not self.local.get("apps_rows_found"):
            return
        with self.answering:
            try:
                for app, row in self.local.get("apps_rows_found", {}).items():
                    if self.local.get("apps_rows_found", {}).get(app) == row:      # else answered anew
                        self.permissions.set(app, *row)
                        with self.lock:
                            self._stamped(app, row)
            except Exception as error:  # noqa: BLE001 - still to be written: the next look at the rows tries again
                log.info("The permission store doesn't answer: %s", error)
            with self.lock:
                self.turn += 1

    def _stamped(self, app: str, row: list[str] | None = None) -> None:
        """Under the lock: the row says itself whose answer it is. The next one without an account is a new answer."""
        found = self.local.get("apps_rows_found", {})
        if app in found and row in (None, found[app]):
            del found[app]
            self.local.put("apps_rows_found", found)

    def _move_answers(self, source: str, target: str) -> None:
        """The rows may go on naming ``source``: an answer for another account than the row's is the remembered one."""
        answers = self.local.get("apps_answers", {})
        moving = answers.pop(source, None)
        if moving:
            before = answers.get(target, {})            # the person's answer since signing in again is the newer one
            answers[target] = {**before, **moving} if source.startswith("d") else {**moving, **before}
            self.local.put("apps_answers", answers)

    def _account_handle(self, ctx) -> str:
        """The sign-in as this one app may know it on this device, joined to Sync or not: another for every app, so two
        apps can't tell that they run for the same person. Made from a random value of the scope, so it says nothing
        about the account. "": nobody signed in yet."""
        with self.lock:
            scope = ctx.binding.scope
            if not owned(scope):
                return ""
            handles = self.local.get("apps_handles", {})
            if scope not in handles:
                handles[scope] = secrets.token_hex(32)
                self.local.put("apps_handles", handles)
            owner = self.local.get("apps_handle_owners", {}).get(scope, {}).get(app_key(ctx.owner, ctx.app), ctx.owner)
        return crypto.mac(bytes.fromhex(handles[scope]), "luma-sync-app-account-v1", owner, ctx.app)[:16].hex()

    def _keep_handle(self, scope: str, before: str, owner: str, app: str) -> None:
        """Luma approved the app: it has been known to ``before`` (its signing key) and keeps the value it has."""
        key = app_key(owner, app)
        owners = self.local.get("apps_handle_owners", {})
        if key not in self._index(scope) and key not in owners.get(scope, {}):
            owners.setdefault(scope, {})[key] = before
            self.local.put("apps_handle_owners", owners)

    # ------------------------------------------------------------ what an app's connection was told
    def contact(self, ctx) -> bool:
        """Whether the calling connection knows whose data it works with. A new one does: it has nothing from before."""
        sender = ctx.caller.sender
        with self.lock:
            known = self.told.get(sender)
            if known is None:
                self.tell(ctx)
                return True
            return known[1] == ctx.binding.scope

    def tell(self, ctx) -> None:
        with self.lock:
            ctx.knows = True
            known = self.told.get(ctx.caller.sender, [])
            if known[:2] != [ctx.app, ctx.binding.scope]:
                self.told[ctx.caller.sender] = [ctx.app, ctx.binding.scope, *known[2:]]
                self.told_changed = True
            self.restarted.pop(ctx.caller.sender, None)
            if len(self.told) > MAX_TOLD:               # the oldest of the app with the most: no app makes another's forgotten
                count = Counter(known[0] for known in self.told.values())
                most = max(count, key=count.__getitem__)
                self.told.pop(next(sender for sender, known in self.told.items() if known[0] == most))

    def unsettle(self, sender: str, app: str, scope: str = "") -> None:
        """This connection is about to hear of ``scope``: unless that is what it knows, it knows nothing until it asks.
        Remembering what it was told before isn't enough: the first account may be back before the app has asked."""
        with self.lock:
            known = self.told.get(sender, ["", ""])
            if known[1] not in ("", scope) or not known[0]:
                self.told[sender] = [app, "", *known[2:]]
                self.told_changed = True

    def named(self, ctx, account: object) -> None:
        """The call says which account's data it is about, as GetStatus gave it. Another one than is signed in: refused.
        From the first such call on only a name lets the connection's calls without options through: an app's library asks
        for the status by itself, so that says nothing about what the app knows."""
        if not isinstance(account, str):
            raise ApiError("invalid", "account is the text GetStatus answered.")
        with self.lock:
            scope = ctx.binding.scope
            here = self._index(scope).get(app_key(ctx.owner, ctx.app), {})
            right = account == self._account_handle(ctx) or (account == "" and bool(here.get("nobodys")))
            if right:
                self.tell(ctx)
            known = self.told.get(ctx.caller.sender, [ctx.app, ""])
            now = [*known[:2], scope if right else ""]
            if known != now:
                self.told[ctx.caller.sender], self.told_changed = now, True
        if not right:
            raise ApiError("account_changed", CHANGED)

    def check_told(self, ctx, method: str) -> None:
        with self.lock:
            names = self.told.get(ctx.caller.sender, [])[2:]
            if names and method in UNNAMED and names != [ctx.binding.scope]:
                raise ApiError("account_changed", CHANGED)
        if not ctx.knows and method != "fetch_changes":
            raise ApiError("account_changed" if names else "failed", CHANGED)

    def _starts_over(self, ctx, token: str) -> bool:
        """FetchChanges from a connection that hasn't heard of the change: it is told to start over, and knows once it
        does, unless another account was signalled to it: then only GetStatus says which one the records are of."""
        if ctx.knows:
            return False
        with self.lock:
            if not token and self.restarted.get(ctx.caller.sender) == ctx.binding.scope:
                if self.told.get(ctx.caller.sender, ["", ""])[1] == "":
                    raise ApiError("failed", CHANGED)
                self.tell(ctx)
                return False
            self.restarted[ctx.caller.sender] = ctx.binding.scope
            return True

    def knows(self, sender: str) -> bool:
        with self.lock:
            return self.told.get(sender, ["", ""])[1] == self.binding.scope

    def forget_connection(self, sender: str) -> None:
        with self.lock:
            self.told.pop(sender, None)
            self.restarted.pop(sender, None)
            for store in list(self.stores.values()):
                store.given.forget(sender)

    # ------------------------------------------------------------ moving stores to the scope they belong to
    def _rescope(self, source: str, target: str) -> None:
        """A call that began while the scope was ``source`` goes on in what it has become."""
        for binding in list(self._bindings):
            if binding.scope == source:
                binding.scope = target

    def _move_all(self, source: str, target: str) -> None:
        """Every store of ``source`` to ``target``. The plan is written down first: after a crash the next start goes on."""
        with self.lock:
            self.local.put("apps_moving", [source, target])
            if source != OLD:                           # "" is also a sign-in whose scope isn't settled yet
                self._rescope(source, target)
            for item in list(self._index(source).values()):
                self._move(source, target, item["owner"], item["app"])
            self.local.delete("apps_moving")

    def _move(self, source: str, target: str, owner: str, app: str) -> None:
        """One store: the folder is renamed, nothing copied or fetched again. If the account has one for this app
        already, the unsent writes go into it and the rest is dropped (the account's Hub has it)."""
        key = app_key(owner, app)
        old, new = self._root(source) / key, self._root(target) / key
        with self.lock:
            store = self.stores.pop(self.store_key(source, owner, app), None)
            merge = old.is_dir() and new.is_dir()
            there = self._index(target)
            item = {"owner": owner, "app": app}
            if (there if merge else self._index(source)).get(key, {}).get("nobodys") or (source == LOCAL and not merge):
                item["nobodys"] = True                  # an app that named "" goes on in this store with the same data
            self._put_index(target, {**there, key: item})
            if merge:
                store = store or AppStore(self._root(source), owner, app)
                self._merge(store, self.store(owner, app, target), self.device)
            elif old.is_dir():
                new.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if store is not None:
                    store.move(self._root(target), self.store_key(target, owner, app))
                    self.stores[store.key] = store
                else:
                    os.rename(old, new)
            if not merge:
                for known in self.told.values():        # the same store: nothing changed for the app
                    if known[0] == app and source in known[1:]:
                        known[1:] = [target if scope == source else scope for scope in known[1:]]
                        self.told_changed = True
                was, now = self.store_key(source, owner, app), self.store_key(target, owner, app)
                for seen in (self.status_seen, self.limited):
                    if was in seen:
                        seen[now] = seen.pop(was)
                self.events = [(now if event[0] == was else event[0], *event[1:]) for event in self.events]
                self.events.append((now, "StatusChanged", "", {}))      # the sign-in is known, or it joined Sync
            index = self._index(source)
            index.pop(key, None)
            self._put_index(source, index)
            if not index and source != OLD:
                shutil.rmtree(self._root(source), ignore_errors=True)

    @staticmethod
    def _merge(source: AppStore, target: AppStore, device: str) -> None:
        """``source``'s unsent writes, with the files they name, every file that is only on this device and the leases
        asked for later than ``target``'s go into ``target`` beside what it has; then ``source`` goes. Doing it twice
        changes nothing. ``device``: this sign-in's ("": not known yet); a lease of one before it ended with that one."""
        def bring(asset: str) -> None:
            f = source.file(asset)
            if f:
                target.add_file(asset, f["size"], f["sha256"], f["kind"])       # first: a row without its file is no file
                src_dir, dst_dir = source.files_fd(), target.files_fd()
                try:
                    os.rename(asset, asset, src_dir_fd=src_dir, dst_dir_fd=dst_dir)
                finally:
                    os.close(src_dir)
                    os.close(dst_dir)

        with target.lock, source.lock:          # a file and the version that names it, at once; no write in between
            for asset in source.held_files():
                bring(asset)
            for label, row in source.pending():
                target.zone(label)
                op, there = dict(row["pending"]), target.row(label, row["name"])
                if op.get("op") == "put":
                    for version in op["vs"]:
                        for entry in version.get("a", {}).values():
                            bring(entry["id"])
                waits = (there or {}).get("pending")
                if waits and op.get("op") != "put":
                    continue                    # a write waits there: it stays
                if waits or AppStore.view(there):
                    have = {v["i"] for v in AppStore.view(there)}
                    if op.get("op") == "put":
                        fresh = [v for v in op["vs"] if v["i"] not in have]
                        if not fresh:
                            continue
                        if waits and waits["op"] == "delete":
                            gone = {waits["base"], *waits.get("x", [])} - {""}
                            fresh[0] = {**fresh[0], "x": sorted(gone | set(fresh[0].get("x", [])))}
                        op["vs"] = [*(waits or {}).get("vs", []), *fresh]
                        op["left"] = bool(op.get("left") or (waits or {}).get("left"))
                target.put_row(label, row["name"], pending=op, flags=row["flags"] & ~HELD,
                               size=max(row["size"], (there or {}).get("size", 0)))
            for label, lease in source.own_leases():
                there, clock = target.lease(label, lease["record"]), (lease["t"], lease["c"])
                if (not device or lease["holder"] == device) and clock > ((there["t"], there["c"]) if there else (0, 0)):
                    target.zone(label)
                    # The target may not know what the Hub has: it goes out (again), and the answer tells.
                    target.set_lease(label, lease["record"], lease["holder"], lease["until"], clock, pending=True, take_over=lease["take_over"])
            source.destroy()

    # ------------------------------------------------------------ stores of the version before, one per app for everyone
    def _one_sign_in(self) -> str:
        """The scope of the only account ever used here, ``local`` before the first, ``unclaimed`` when it can't be told."""
        here, known = self.accounts_here(), self.local.get("apps_devices", {})      # known: before a downgrade
        scopes = {scope_of("account", account) if account else known.get(device, "") for device, account in here.items()}
        if not here:
            return LOCAL
        if len(scopes) == 1 and "" not in scopes:
            return scopes.pop()
        return scope_of("device", next(iter(here))) if len(here) == 1 else UNCLAIMED

    def _take_over_old(self) -> None:
        """Nothing is open yet. One sign-in ever: the stores are its account's. None: nobody's yet. More than one
        account, or a sign-in whose account can't be told: ``unclaimed``."""
        here, target = self.accounts_here(), self._one_sign_in()
        if target == LOCAL and self.local.get("apps_scope"):
            target = UNCLAIMED
        if target == UNCLAIMED:
            log.warning("Apps' data from before can't be told apart by account; it stays here until its account is known")
        if not self.local.get("apps_scope"):
            if target not in (LOCAL, UNCLAIMED):
                self.local.put("apps_devices", {device: target for device in here})
            self.local.put("apps_scope", LOCAL if target == UNCLAIMED else target)      # what is written from now on
        self._move_all(OLD, target)

    def _claim(self, binding: Binding, here: dict) -> None:
        """The unclaimed stores that only this account's devices wrote in."""
        mine = {device for device, account in here.items() if account == binding.account_id} | {binding.device, *binding.devices()}
        everything = bool(here) and set(here.values()) == {binding.account_id}
        for item in list(self._index(UNCLAIMED).values()):
            store = self.store(item["owner"], item["app"], UNCLAIMED)
            writers = store.writers()
            if everything or (writers and writers <= mine):     # "" (written signed out) is nobody's here
                self._move(UNCLAIMED, binding.scope, item["owner"], item["app"])

    # ------------------------------------------------------------ accounts not used here any more
    def release_others(self) -> None:
        """Another account's synced copies go 30 days after it was last used here: its Hub has them. What never left
        stays, the files that are only here included, for when that account signs in again."""
        used, now = self.local.get("apps_accounts", {}), self.wall()
        for scope, since in list(used.items()):
            if now - int(since) < OTHER_ACCOUNT_MS:
                continue
            with self.lock:
                if scope in (self.now.scope, self.binding.scope):
                    continue
                for owner, app in [(v["owner"], v["app"]) for v in self._index(scope).values()]:
                    store = self.store(owner, app, scope)
                    store.keep_unsent()
                    if not store.pending() and not store.held_files():
                        self.forget_store(owner, app, scope)
                    else:
                        self.stores.pop(store.key, None)
                        store.close()
                used = self.local.get("apps_accounts", {})
                used.pop(scope, None)
                self.local.put("apps_accounts", used)
            log.info("An account's synced app copies were dropped: it wasn't used here for 30 days")


def _bound(name: str) -> property:
    return property(lambda self: getattr(self.now, name), lambda self, value: setattr(self.now, name, value))


for _name in Binding.FIELDS:
    setattr(Accounts, _name, _bound(_name))
