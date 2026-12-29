# SPDX-License-Identifier: Apache-2.0
"""luma-sync: Sync from a terminal, for tests and support. (The Connect app sync is prairie-core's luma-connect-sync.)

  status | devices | apps | restore | offers | conflicts   what Sync knows, as JSON
  setup [--words-file PATH]                        turn Sync on; shows the recovery key once
  join [--wait SECONDS]                            ask to join; prints the code to compare
  join-confirm yes|no                              on the joining device: the other device showed the same code
  requests                                         other devices asking to join, with codes
  approve JOIN --code NNNNNN | deny JOIN           answer a request
  recover [--words-file PATH]                      join with the recovery key (stdin otherwise)
  revoke DEVICE [--new-recovery-key FILE]          remove a device and replace the keys (and the recovery key)
  recovery-key [--words-file PATH]                 show (or write) a recovery key that was replaced, and clear the notice
  recovery-key --replace [--words-file PATH]       make a new recovery key, keep every device; the old words stop working
  app on|off APP | app delete APP                  per-app switch; delete its synced data
  sync [--app APP]                                 one cycle now
  daemon                                           run the service (luma-connect-syncd)

Key material is never printed, except the recovery words by ``setup`` when
no --words-file is given, which is the one time a person sees them.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import appdata, crypto, device_data
from .account import SyncStateError
from .hub import OFFLINE, HubError, Offline
from .keystore import KeystoreError


def _print(value) -> None:
    print(json.dumps(value, indent=1, sort_keys=True))


def _private_write(path: Path, text: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        stream.write(text)


class _WordsFile:
    """A new recovery key's file, claimed before the step that makes the key.

    Turning Sync on and replacing the key can't be undone, and their words are shown once: if the file can't be
    created (it exists, the folder is wrong), nothing happens. If the step fails, the empty file goes again. If writing
    fails after the step, the words are printed rather than lost.
    """

    def __init__(self, path: str | None) -> None:
        self.path = Path(path) if path else None
        self.stream = None

    def __enter__(self) -> "_WordsFile":
        if self.path is not None:
            self.stream = os.fdopen(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w")
        return self

    def __exit__(self, kind, _value, _trace) -> bool:
        if self.stream is not None and kind is not None:
            self.stream.close()
            self.path.unlink(missing_ok=True)
        elif self.stream is not None:
            self.stream.close()
        return False

    def write(self, words: list[str]) -> bool:
        """True when the words are in the file; otherwise they were printed."""
        try:
            self.stream.write(" ".join(words) + "\n")
            self.stream.flush()
            os.fsync(self.stream.fileno())
            return True
        except OSError as error:
            print(f"The recovery key couldn't be written to {self.path} ({error.strerror}). Here it is; keep it somewhere safe:")
            _print_words(words)
            return False


def _print_words(words: list[str]) -> None:
    for index in range(0, 24, 4):
        print("  " + "  ".join(f"{index + i + 1:2d} {words[index + i]:<9}" for i in range(4)))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="luma-sync")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("status", "devices", "apps", "restore", "offers", "conflicts", "requests", "daemon"):
        commands.add_parser(name)
    claim = commands.add_parser("claim", help="data on this device whose account isn't known belongs to the one signed in now")
    claim.add_argument("type", nargs="?", default="", help="one data type, as status names it under other_account "
                       "(default: all but passwords, wifi and sign_ins, which have to be named)")
    overview = commands.add_parser("overview", help="the account at a glance, as Luma Connect reads it (JSON)")
    overview.add_argument("what", choices=("devices", "categories", "storage", "progress"))
    setup = commands.add_parser("setup")
    setup.add_argument("--words-file")
    join = commands.add_parser("join")
    join.add_argument("--wait", type=int, default=600)
    join.add_argument("--code-file", help="also write the code here when it appears (for scripted tests)")
    confirm = commands.add_parser("join-confirm")
    confirm.add_argument("answer", choices=["yes", "no"])
    shown_key = commands.add_parser("recovery-key")
    shown_key.add_argument("--words-file")
    shown_key.add_argument("--replace", action="store_true",
                           help="make a new recovery key (every device keeps syncing; the old words stop working)")
    shown_key.add_argument("--dry-run", action="store_true", help="with --replace: list the devices kept and left out; change nothing")
    shown_key.add_argument("--in-settings", action="store_true",
                           help="with --replace: never print or write the words; Settings shows them (Show new key…)")
    approve = commands.add_parser("approve")
    approve.add_argument("join")
    approve.add_argument("--code", required=True)
    deny = commands.add_parser("deny")
    deny.add_argument("join")
    recover = commands.add_parser("recover")
    recover.add_argument("--words-file")
    revoke = commands.add_parser("revoke")
    revoke.add_argument("device")
    revoke.add_argument("--new-recovery-key", metavar="WORDS_FILE",
                        help="also replace the recovery key (when the removed device held it); the new words go to this file")
    app = commands.add_parser("app")
    app.add_argument("action", choices=["on", "off", "delete"])
    app.add_argument("app")
    earlier = commands.add_parser("earlier", help="earlier states of an app that the account still has; fetch one as a version on this device")
    earlier.add_argument("app")
    earlier.add_argument("state", nargs="?", help="as the list names it; the app's data stays as it is until that version is used in Settings")
    commands.add_parser("forget", help="delete the Sync keys of earlier sign-ins from this computer (they are kept for the same account to come back)")
    wipe = commands.add_parser("delete-account", help="delete everything synced, from the Hub (needs the recovery key)")
    wipe.add_argument("--words-file")
    once = commands.add_parser("sync")
    once.add_argument("--app")
    commands.add_parser("photos-check", help="fetch every encrypted photo of the account, open it and compare it with its fingerprint; changes nothing")
    network = commands.add_parser("wifi", help="this device's Wi-Fi networks; mark one to stay on this device")
    network.add_argument("action", choices=["list", "this-device-only", "follow"])
    network.add_argument("network", nargs="?", help="its name or UUID")
    choice = commands.add_parser("settings", help="settings from other devices: the join choice, undo, keys kept here")
    choice.add_argument("action", choices=["join-choice", "undo", "keep-here", "device-only", "follow"])
    choice.add_argument("value", nargs="?", help="account|device for join-choice; schema/key for device-only and follow")
    arguments = parser.parse_args(argv)

    if arguments.command == "wifi":
        from .wifi import BackendError, Wifi
        networks = Wifi(None, None, "")
        try:
            if arguments.action == "list":
                _print(networks.list())
            elif not arguments.network:
                parser.error("name the network")
            else:
                name = networks.set_device_only(arguments.network, arguments.action == "this-device-only")
                print(f"{name} stays on this device." if arguments.action == "this-device-only" else f"{name} follows your devices.")
        except BackendError as error:
            print(f"luma-sync: {error}", file=sys.stderr)
            return 2
        return 0

    if arguments.command == "daemon":
        from .service import main as service_main
        return service_main()

    if arguments.command == "forget":           # also, and mostly, when signed out
        from .hub import load_registration
        from .keystore import forget_earlier, open_keystore
        now = load_registration()
        gone = forget_earlier(open_keystore(), now.device if now is not None else "")
        print(f"Deleted the Sync keys of {gone} earlier sign-in{'' if gone == 1 else 's'}." if gone else "There are none.")
        return 0

    from .sync import Sync
    try:
        sync = Sync(apps=(None, None))      # apps' stores have one owner, the service: it moves them when an account comes to be known
        if arguments.command == "status":
            try:
                hub = sync.account.state()
            except Offline:
                # A poor or missing connection: what this device knows, and that the server can't be reached.
                _print({**sync.state(), "state": "paused", "detail": OFFLINE, "account": {"standing": "unknown"}})
                return 0
            except HubError as error:
                if error.status != 401:
                    raise
                # This device's Connect credential was revoked: it no longer syncs; everything on it stays.
                _print({"state": "attention", "attention": {"reason": "revoked", "detail": "This device no longer syncs. Everything on it stays."},
                        "account": {"standing": "revoked"}})
                return 0
            mine = sync.account.me(hub) or {}
            bundle = sync.account.bundle()
            _print({**sync.state(), "account": {"epoch": hub["epoch"], "rekey": hub["rekey"], "standing": mine.get("state", "new"),
                                                "local_epoch": bundle.epoch if bundle else None}})
        elif arguments.command == "settings":
            if arguments.action == "join-choice":
                sync.set_join_choice(arguments.value or "")
            elif arguments.action in {"undo", "keep-here"}:
                shown = sync.state().get("settings_pass")
                if not shown:
                    print("Nothing to undo.")
                    return 0
                sync.undo_settings(shown["id"], keep_here=arguments.action == "keep-here")
            elif arguments.value:
                sync.set_setting_device_only(arguments.value, arguments.action == "device-only")
            _print({"kept_here": sync.device_only_settings(), "join": sync.state().get("settings_join"),
                    "last": sync.state().get("settings_pass")})
        elif arguments.command == "overview":
            from .overview import Overview
            _print(getattr(Overview(sync), arguments.what)())
        elif arguments.command == "devices":
            _print(sync.devices())
        elif arguments.command == "apps":
            _print(sync.app_list())
        elif arguments.command == "restore":
            _print(sync.restore())
        elif arguments.command == "photos-check":
            from .files import Files
            whole, bad = Files(sync).check("photos-files", lambda done, of: print(f"{done:,} of {of:,}", flush=True))
            print(f"{whole:,} of {whole + len(bad):,} photos and videos on the server open and are what they were.")
            for sha in bad:
                print(f"not whole: {sha}")
            return 1 if bad or not whole else 0
        elif arguments.command == "offers":
            _print(sync.offers())
        elif arguments.command == "conflicts":
            _print(sync.local.get("conflicts", []))
        elif arguments.command == "claim":
            with sync.exclusive():
                _print({"claimed": sync.claim_device_data(arguments.type), "other_account": sync.owners.status()})
                left = [kind for kind in device_data.SECRETS if sync.owners.reason(kind) == device_data.OWNER_UNKNOWN]
                if left and not arguments.type:
                    print("Not given to this account, name each one to do that: " + ", ".join(f"luma-sync claim {kind}" for kind in left),
                          file=sys.stderr)
        elif arguments.command == "requests":
            _print(sync.account.join_requests())
        elif arguments.command == "setup":
            with _WordsFile(arguments.words_file) as words_file:
                with sync.exclusive():
                    pending = sync.account.begin_setup()
                    sync.account.finish_setup(pending, {i: pending.words[i - 1] for i in pending.check})
                if words_file.stream is not None:
                    if words_file.write(pending.words):
                        print("Sync is on. The recovery key was written to the file you named.")
                else:
                    print("Sync is on. Your recovery key (shown once; keep it somewhere safe):")
                    _print_words(pending.words)
        elif arguments.command == "join":
            with sync.exclusive():
                view = sync.account.request_join()
            deadline = time.monotonic() + arguments.wait
            shown = ""
            while time.monotonic() < deadline:
                with sync.exclusive():
                    view = sync.account.join_view()
                if view.state == "code" and view.code != shown:
                    shown = view.code
                    print(f"Code: {view.code[:3]} {view.code[3:]}  (approve on: {', '.join(a['name'] for a in view.approvers)}; "
                          f"this device's key: {view.fingerprint})", flush=True)
                    print("When the other device shows the same code, run: luma-sync join-confirm yes", flush=True)
                    if arguments.code_file:
                        Path(arguments.code_file).write_text(f"{view.join} {view.code}\n")
                if view.state == "none" and sync.account.bundle() is not None:
                    view.state = "approved"     # confirmed from another command, which took the approval
                if view.state in {"approved", "denied", "expired", "tampered"}:
                    print({"approved": "Approved. This device now syncs.", "denied": "Not approved",
                           "expired": "The request lapsed. Ask again.",
                           "tampered": "Someone changed this request on the way. Don't approve it; ask again."}[view.state])
                    return 0 if view.state == "approved" else 1
                time.sleep(2)
            print("No device answered yet; the request stays open. Run join again to keep waiting.")
            return 1
        elif arguments.command == "join-confirm":
            with sync.exclusive():
                view = sync.account.confirm_join(arguments.answer == "yes")
            print("Confirmed; this device joins once it is approved." if view.state in {"confirmed", "approved"}
                  else "Stopped. Ask again from the start.")
            return 0 if arguments.answer == "yes" else 1
        elif arguments.command == "recovery-key" and arguments.replace and arguments.dry_run:
            kept, left_out = sync.account.replace_recovery_preview()
            names = {d["device"]: d.get("name") or d["device"] for d in sync.account.state().get("devices", [])}
            print("Kept: " + ", ".join(names.get(d, d) for d in kept))
            print("Left out: " + (", ".join(names.get(d, d) for d in left_out) or "none"))
        elif arguments.command == "recovery-key" and arguments.replace and arguments.in_settings:
            with sync.exclusive():
                epoch, _words, left_out = sync.account.replace_recovery()
            # The words stay in this device's keystore; the "new recovery key" notice stays until Settings shows them.
            print(f"The recovery key was replaced (epoch {epoch}); the old words open nothing now. "
                  "Open Settings › Luma account › Sync › Show new key… to see the new words.")
            if left_out:
                print(f"Left out: {len(left_out)} device(s) that joined while the old key was valid and this device never saw.")
        elif arguments.command == "recovery-key" and arguments.replace:
            with _WordsFile(arguments.words_file) as words_file:
                with sync.exclusive():
                    epoch, words, left_out = sync.account.replace_recovery()
                print(f"The recovery key was replaced (epoch {epoch}). The old words open nothing now; your devices keep syncing.")
                if left_out:
                    names = {d["device"]: d.get("name") or d["device"] for d in sync.account.state().get("devices", [])}
                    print("Left out, because they joined while the old key was valid and this device never saw them: "
                          + ", ".join(names.get(d, d) for d in left_out))
                if words_file.stream is not None and words_file.write(words):
                    print("The new recovery key was written to the file you named.")
                else:
                    print("Your new recovery key (shown once):")
                    _print_words(words)
                sync.local.delete("recovery_replaced")          # the person has them now (file or screen)
                sync.local.put("recovery_saved_at", int(time.time()))
        elif arguments.command == "recovery-key":
            words = sync.account.recovery_words()
            if arguments.words_file:
                _private_write(Path(arguments.words_file), " ".join(words) + "\n")
                print("The recovery key was written to the file you named.")
            else:
                for index in range(0, 24, 4):
                    print("  " + "  ".join(f"{index + i + 1:2d} {words[index + i]:<9}" for i in range(4)))
            sync.local.delete("recovery_replaced")
        elif arguments.command == "approve":
            with sync.exclusive():
                sync.account.approve(arguments.join, arguments.code)
            print("Approved.")
        elif arguments.command == "deny":
            sync.account.deny(arguments.join)
            print("Not approved.")
        elif arguments.command == "recover":
            text = Path(arguments.words_file).read_text() if arguments.words_file else sys.stdin.read()
            with sync.exclusive():
                sync.account.join_with_recovery(crypto.normalise_words(text))
            print("Joined with the recovery key. This device now syncs.")
        elif arguments.command == "revoke":
            with _WordsFile(arguments.new_recovery_key) as words_file:
                with sync.exclusive():
                    epoch, words = sync.account.revoke(arguments.device, new_recovery=bool(arguments.new_recovery_key))
                print(f"Removed. Your other devices have new keys (epoch {epoch}).")
                if words and words_file.stream is not None:
                    if words_file.write(words):
                        print("The recovery key was replaced; the new one was written to the file you named.")
                elif words:
                    print("That device held the recovery key, so it was replaced. Your new recovery key (shown once):")
                    _print_words(words)
                if words:
                    sync.local.delete("recovery_replaced")      # the person has them now (file or screen)
                elif words_file.stream is not None:
                    words_file.stream.close()
                    words_file.path.unlink(missing_ok=True)     # no new key was made: no empty file left behind
                    words_file.stream = None
                if not words and (sync.account.recovery_due() or {}).get("why") == "removed":
                    print("That device knew your recovery key. The key still works; luma-sync recovery-key --replace makes a new one.")
        elif arguments.command == "app":
            if arguments.action == "delete":
                target = appdata.targets(sync.hub.device).get(arguments.app)
                if target is None:
                    raise SyncStateError("unknown_app", "That app isn't on this device.")
                with sync.exclusive():
                    sync.appdata.delete_synced(target)
            else:
                sync.appdata.set_info(arguments.app, enabled=arguments.action == "on")
            print("Done.")
        elif arguments.command == "earlier":
            from .earlier import Earlier
            target = appdata.targets(sync.hub.device).get(arguments.app)
            if target is None:
                raise SyncStateError("unknown_app", "That app isn't on this device.")
            names = {row["device"]: row["name"] for row in sync.devices()}
            with sync.exclusive():
                account = Earlier(sync.appdata, target)
                try:
                    if arguments.state:
                        print(f"Kept on this device: {account.keep(arguments.state, names)}\n"
                              f"To use it, close the app and run: gnome-control-center users sync versions {target.app}")
                    else:
                        _print({"states": account.rows(names), "too_large_to_list": account.unread})
                except appdata.SnapshotAborted as error:
                    raise SyncStateError("no_state", str(error)) from None
        elif arguments.command == "delete-account":
            text = Path(arguments.words_file).read_text() if arguments.words_file else sys.stdin.read()
            with sync.exclusive():
                sync.account.delete_everything(crypto.normalise_words(text))
            print("Everything synced was deleted from the Hub. This device keeps its files.")
        elif arguments.command == "sync":
            _print(sync.cycle(only_app=arguments.app))
    except (SyncStateError, HubError, KeystoreError, crypto.CryptoError) as error:
        print(f"luma-sync: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
