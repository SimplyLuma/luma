# SPDX-License-Identifier: Apache-2.0
"""Whose data an app's store holds (ADR-057 §1.8).

Every account used on this device has its own folder of app stores, so nothing an app has under one account can be
read or sent under another. A folder is named by a *scope*:

- ``a…``: a Luma account (a hash of its id);
- ``d…``: a sign-in whose account this device doesn't know yet (it hasn't joined Sync). It becomes the account's when
  that sign-in joins. One that ends without joining keeps its unsent writes: nobody can tell whose the next one is;
- ``local``: before the first sign-in ever. An app's store there goes to the first sign-in the app is used under, or to
  the first account that joins Sync, whichever comes first;
- ``nobody``: signed out on an upgraded device that can't tell who was signed in last;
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
OLD, UNCLAIMED, LOCAL, NOBODY = "", "unclaimed", "local", "nobody"
OTHER_ACCOUNT_MS = 30 * 86_400_000  # how long another account's synced copies stay after it was last used here
MAX_TOLD = 1024
CHANGED = "Another Luma account is signed in on this device now. Ask for the status, then fetch from the start."


def scope_of(kind: str, name: str) -> str:
    return kind[0] + hashlib.sha256(crypto.lp("luma-sync-app-scope-v1", kind, name)).hexdigest()[:32]


def owned(scope: str) -> bool:
    """A sign-in or an account has this scope."""
    return scope not in (OLD, UNCLAIMED, LOCAL, NOBODY)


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
            if method.__name__ != "fetch_changes" and ctx.store is not None and not ctx.knows:
                raise ApiError("failed", CHANGED)
            return method(self, ctx, *args, **kwargs)
    return call


class Accounts:
    """The part of AppsApi that knows whose stores are whose."""

    def _start_accounts(self, binding: Binding, accounts_here) -> None:
        self.binding = binding
        self._bindings = weakref.WeakSet([binding])     # every one a call or a cycle may still work for
        self._pins = threading.local()
        self.accounts_here = accounts_here or dict
        self.told: dict[str, list[str]] = {}            # app connection -> [app, the scope it was last told about]
        self.told_changed = False
        self.restarted: dict[str, str] = {}             # connections told to start over, and in which scope
        moving = self.local.get("apps_moving")
        if moving:
            self._move_all(*moving)                     # a crash in the middle of it
        if self.local.get("apps_index"):
            self._take_over_old()
        if not self.local.get("apps_answers"):          # rows of the version before: the one account's, or nobody's
            owner = self.local.get("apps_scope") or self._one_sign_in()
            self.local.put("apps_rows_of", UNCLAIMED if owner == NOBODY else owner)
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
        with self.lock:
            self._bindings.add(binding)
            with self.pinned(self.binding):
                self.settle_account()           # its account may have come to be known since anyone asked
            with self.pinned(binding):
                self.settle_account()
            self.binding = binding
        return binding

    def settle_account(self) -> str:
        """The scope of this thread's sign-in, found (and its stores brought to it) once its account is known."""
        binding = self.now
        account = ""
        if binding.account is not None:
            try:
                bundle = binding.account.bundle()
                account = bundle.account if bundle is not None else ""
            except Exception:  # noqa: BLE001 - a locked keyring: the device is remembered below
                account = ""
        if binding.scope and account in ("", binding.account_id):
            return binding.scope
        with self.lock:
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
                try:
                    self._own_rows(last)                # rows without an account were written while ``last`` was here
                except Exception as error:  # noqa: BLE001 - not reachable now: until it is, no app has an answer
                    log.info("The permission store doesn't answer: %s", error)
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
                    handles.setdefault(scope, handles.pop(before))
                    self.local.put("apps_handles", handles)
                self._move_all(before, scope)
            if binding.device and before != scope:      # last: after a crash above, the next start does it all again
                self.local.put("apps_devices", {**devices, binding.device: scope})
            binding.scope, binding.account_id = scope, account
            if account and self._index(UNCLAIMED):
                self._claim(binding)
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
        with self.lock:
            scope = self.now.scope
            try:
                row = self._own_rows(self.binding.scope).get(app)
            except Exception:  # noqa: BLE001 - no permission store: as if nobody was asked
                return None
            answers = self.local.get("apps_answers", {})
            if row is None:                             # taken back, or the app was removed: for this account
                if answers.get(scope, {}).pop(app, None):
                    self.local.put("apps_answers", answers)
                return None
            return row[0] if row[1] == scope else answers.get(scope, {}).get(app)

    def set_answer(self, app: str, value: str) -> None:
        with self.lock:
            scope = self.now.scope
            answers = self.local.get("apps_answers", {})
            answers.setdefault(scope, {})[app] = value
            self.local.put("apps_answers", answers)
            if scope == self.binding.scope:             # an answer for an account that has left is only remembered
                self.permissions.set(app, value, scope)

    def _own_rows(self, scope: str) -> dict[str, tuple[str, str]]:
        """The permission store's rows, each with an account. One without is an answer for the account signed in when it
        was written: ``scope``, or the one before while a change is still owed to the store (``apps_rows_of``)."""
        owed = self.local.get("apps_rows_of")
        rows = self.permissions.rows()
        fresh = {app: value for app, (value, whose) in rows.items() if not whose}
        if fresh:
            answers = self.local.get("apps_answers", {})
            answers.setdefault(owed or scope, {}).update(fresh)
            self.local.put("apps_answers", answers)
            for app, value in fresh.items():
                self.permissions.set(app, value, owed or scope)
                rows[app] = (value, owed or scope)
        if owed is not None:
            self.local.delete("apps_rows_of")
        return rows

    def _move_answers(self, source: str, target: str) -> None:
        answers = self.local.get("apps_answers", {})
        moving = answers.pop(source, None)
        if not moving:
            return
        answers[target] = {**moving, **answers.get(target, {})}
        self.local.put("apps_answers", answers)
        try:
            for app, (_value, whose) in self.permissions.rows().items():
                if whose == source and app in answers[target]:
                    self.permissions.set(app, answers[target][app], target)
        except Exception as error:  # noqa: BLE001 - the remembered answers count without it
            log.info("The permission store doesn't answer: %s", error)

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
        return crypto.mac(bytes.fromhex(handles[scope]), "luma-sync-app-account-v1", ctx.owner, ctx.app)[:16].hex()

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
            if self.told.get(ctx.caller.sender) != [ctx.app, ctx.binding.scope]:
                self.told[ctx.caller.sender] = [ctx.app, ctx.binding.scope]
                self.told_changed = True
            self.restarted.pop(ctx.caller.sender, None)
            if len(self.told) > MAX_TOLD:               # the oldest of the app with the most: no app makes another's forgotten
                count = Counter(app for app, _scope in self.told.values())
                most = max(count, key=count.__getitem__)
                self.told.pop(next(sender for sender, known in self.told.items() if known[0] == most))

    def _starts_over(self, ctx, token: str) -> bool:
        """FetchChanges from a connection that hasn't heard of the change: it is told to start over, and knows once it does."""
        if ctx.knows:
            return False
        with self.lock:
            if not token and self.restarted.get(ctx.caller.sender) == ctx.binding.scope:
                self.tell(ctx)
                return False
            self.restarted[ctx.caller.sender] = ctx.binding.scope
            return True

    def knows(self, sender: str) -> bool:
        with self.lock:
            return self.told.get(sender, ["", self.binding.scope])[1] == self.binding.scope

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
            self._put_index(target, {**self._index(target), key: {"owner": owner, "app": app}})
            if merge:
                store = store or AppStore(self._root(source), owner, app)
                self._merge(store, self.store(owner, app, target))
            elif old.is_dir():
                new.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if store is not None:
                    store.move(self._root(target), self.store_key(target, owner, app))
                    self.stores[store.key] = store
                else:
                    os.rename(old, new)
            if not merge:
                for known in self.told.values():        # the same store: nothing changed for the app
                    if known == [app, source]:
                        known[1] = target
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
    def _merge(source: AppStore, target: AppStore) -> None:
        """``source``'s unsent writes, with the files they name, and every file that is only on this device go into
        ``target`` beside what it has; then ``source`` goes. Doing it twice changes nothing."""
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
            source.destroy()

    # ------------------------------------------------------------ stores of the version before, one per app for everyone
    def _one_sign_in(self) -> str:
        """The scope of the only account ever used here, ``local`` before the first, ``unclaimed`` when it can't be told."""
        here = self.accounts_here()
        accounts = set(here.values())
        if not here:
            return LOCAL
        if len(accounts) == 1 and None not in accounts:
            return scope_of("account", accounts.pop())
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
            self.local.put("apps_scope", NOBODY if target == UNCLAIMED else target)
        self._move_all(OLD, target)

    def _claim(self, binding: Binding) -> None:
        """The unclaimed stores that only this account's devices wrote in."""
        here = self.accounts_here()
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
