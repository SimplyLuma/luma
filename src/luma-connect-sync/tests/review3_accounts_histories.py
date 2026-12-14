# SPDX-License-Identifier: Apache-2.0
"""Random sign-ins of two accounts on one device with 9723d6d8 and this tree in turn. python review3_accounts_histories.py FROM TO
Every value names the account it was made under. Judged after every sign-in's cycles: nothing made under one is in the other's
account (old place, new place, versions) or offered there; what the account's server had isn't gone; at the end work under A goes out."""
import collections, contextlib, io, random, sys, traceback, unittest
import test_review3_accounts as t
from review3_rig import TREES
from app_state_files import package
from luma_connect_sync import appdata

for _tree in (TREES["97"], ""):         # more sign-ins in one history than a device answers in a day
    package(_tree).account.Account.JOIN_ANSWERS_PER_DAY = 10_000


def held(u, account) -> str:
    """All app data the account's server holds, in both places, as text."""
    member, out = u.new.members.get(account), []
    if member is None:
        return ""
    member.account.refresh(); member.engine.refresh_zones()
    for label in (member.target(t.APP).zone, member.target(t.APP).old_zone):
        if member.engine.zone(label, create=False) is None:
            continue
        zone = member.engine.zone_id(label)
        for name, value, *_ in member.engine.changes(zone, 0):
            if value and (name == "head" or name.startswith("version:")):
                manifest = member.appdata.remote_manifest(member.target(t.APP), {"owner": t.new_tests.OWNER, **value}, label)
                out += [f"{name}:{rel}={u.new._content(member, zone, e)}" for rel, e in manifest["files"].items() if e["t"] == "f"]
    return " ".join(out)


def trial(seed: int, mend: bool = True) -> str:
    rng, u, log = random.Random(seed), t.Update("setUp"), []
    with contextlib.redirect_stderr(io.StringIO()):
        u.setUp()
    try:
        after = set()           # made once the data had an owner
        who, n, updated, owner, last = None, 0, rng.randrange(0, 7), None, None
        for step in range(8):
            # mend: the other Luma comes only while the account whose data this is was the last signed in (finding 5)
            if (step >= updated and u.case is u.old or step > updated and rng.random() < .1) and (not mend or owner == last):
                u.to(u.old if u.case is u.new else u.new); log.append("other Luma")
                who = None
                if mend and owner:      # and that account's app syncs once before the other one signs in
                    u.case.sign_in(u.A if owner == "A" else u.B); u.cycle(2); who = last = owner; log.append("own cycle")
            if who is None or rng.random() < .6:
                who = rng.choice("AB"); u.case.sign_in(u.A if who == "A" else u.B); log.append(f"sign in {who}")
            for _ in range(rng.randrange(0, 3)):
                n += 1; after.update({n} if owner else ()); name = rng.choice(("f1", "f2")); u.case.file(name, f"{who}{n}"); log.append(f"{name}={who}{n}")
            if rng.random() < .85:
                u.cycle(2); owner = owner or who; last = who; log.append(f"cycles -> {u.row()}")
            for account, other in ((u.A, "B"), (u.B, "A")):
                if any(f"={other}{k}" in held(u, account) for k in after):
                    return f"leak of {other} at step {step}: {log} {held(u, account)}"
        if owner and owner != last and mend:
            u.case.sign_in(u.A if owner == 'A' else u.B); u.cycle(3); log.append('back')
        if u.case is u.old:
            u.to(u.new); log.append("other Luma")
        mine = u.A if (owner or "A") == "A" else u.B
        u.case.sign_in(mine); u.cycle(3); u.case.file("f1", "A999"); u.cycle(3)
        if n and not held(u, mine) and u.row()["state"] == "local_only" and u.case.file("f1") == "A999":
            # Nothing of the app was there when the owner last synced here: whose the folder is can't be told, so it stays
            # as it is and isn't sent (_set_aside). As in 9723d6d8.
            return ""
        if u.row()["state"] != "synced" or "head:data/f1=A999" not in held(u, mine):
            return f"the owner doesn't sync at the end at step: {u.row()} {log}"
        return ""
    except Exception as error:
        if "isn't ready yet" in str(error):
            return "harness: a second join request was still open"
        return f"{type(error).__name__} {error} {log} {traceback.format_exc()[-400:]}"
    finally:
        with contextlib.redirect_stderr(io.StringIO()):
            u.doCleanups()


if __name__ == "__main__":
    kinds, first = collections.Counter(), {}
    for seed in range(int(sys.argv[1]), int(sys.argv[2])):
        kind = (text := trial(seed, len(sys.argv) < 4)).split(" at step")[0].split(":")[0][:60] if True else ""
        kinds[kind or "ok"] += 1
        first.setdefault(kind, f"{seed}: {text}")
    print(dict(kinds), flush=True); [print(v[:900]) for k, v in first.items() if k]
