# SPDX-License-Identifier: Apache-2.0
"""The step at the first start (settle.py): the stricter of the two older choices, never the looser."""
import itertools
import json
import time

import pytest

from luma_nearby_hand.hand import State
from luma_nearby_hand.settle import REACHES, read_beam, settle

NOW = 1_800_000_000


def hand(reach, previous="my-devices", reverts=0, ask=True):
    return {"reach": reach, "previous": previous, "reverts_at": reverts, "ask_first": ask}


def beam(reach, previous="contacts", reverts=0, ask=True, room=False):
    return {"reach": reach, "previous": previous, "reverts_at": reverts, "ask_first": ask, "room_mode": room}


def after(d, b, used=True, again=False):
    settle(d, b, used=used, again=again, now=NOW)
    assert d["settled"]["at"] == NOW
    return d


def rank(reach):
    return REACHES.index(reach)


def test_never_looser_whatever_the_two_were():
    running = [("everyone", back, NOW + 300) for back in REACHES[:3]] + [("everyone", back, NOW - 5) for back in REACHES[:3]]
    fixed = [(r, "my-devices", 0) for r in REACHES]
    for h, b, ask_h, ask_b, again in itertools.product(fixed + running, fixed + running, (True, False), (True, False),
                                                       (True, False)):
        def now(x):
            return x[0] if x[0] != "everyone" or not x[2] or NOW < x[2] else x[1]

        def later(x):
            return x[1] if x[0] == "everyone" and x[2] else x[0]
        d = after(hand(*h, ask=ask_h), beam(*b, ask=ask_b), again=again)
        case = (h, b, d)
        assert rank(d["reach"]) <= min(rank(now(h)), rank(now(b))), case
        assert rank(d["previous"]) <= min(rank(later(h)), rank(later(b))), case
        assert d["ask_first"] == (ask_h or ask_b), case
        if d.get("beam"):
            assert rank(d["beam"]) <= min(rank(now(b)), rank(later(h))), case
        elif not (later(h) == "my-devices" and later(b) == "contacts" and not again):
            assert rank(now(b)) <= rank(later(h)) or b[0] == d["previous"], case
        # Told exactly when something the person sees is different.
        assert bool(d.get("tell")) == (d["reach"] != now(h) or bool(d.get("beam")) or
                                       (d["ask_first"] or d["reach"] == "everyone") != (ask_h or now(h) == "everyone")), case


def test_nobody_in_settings_holds():
    d = after(hand("my-devices"), beam("nobody"))
    assert (d["reach"], d["previous"], d.get("beam")) == ("nobody", "nobody", None)
    assert d["tell"] == {"reach": "nobody", "ask": False, "beam": ""}


def test_nobody_in_quick_options_holds_for_beam():
    d = after(hand("nobody"), beam("contacts"))
    assert (d["reach"], d["beam"]) == ("nobody", "nobody")


def test_fresh_install_and_only_one_ever_used():
    d = after(hand("my-devices"), None, used=False)
    assert (d["reach"], "beam" in d, "tell" in d) == ("my-devices", False, False)
    # Only Quick Options: luma-nearbyd was never told anything, so it has no say.
    d = after(hand("contacts", ask=False), None)
    assert (d["reach"], d["ask_first"], "beam" in d, "tell" in d) == ("contacts", False, False, False)
    # Only Settings, and this service is new here: it starts at the stricter one, and nothing the person knew changed.
    d = after(hand("my-devices"), beam("nobody"), used=False)
    assert (d["reach"], "beam" in d, "tell" in d) == ("nobody", False, False)
    # Both as they come: Beam's Contacts is nobody's choice against My devices here, and stays.
    d = after(hand("my-devices"), beam("contacts"))
    assert (d["reach"], "beam" in d, "tell" in d) == ("my-devices", False, False)


def test_everyone_for_ten_minutes_running():
    # Settings said Nobody: it ends now.
    d = after(hand("everyone", "contacts", NOW + 300), beam("nobody"))
    assert (d["reach"], d["reverts_at"], d["previous"], d["tell"]["reach"]) == ("nobody", 0, "nobody", "nobody")
    # Both open: it runs out as promised, and goes back to the stricter one; Beam, which wouldn't, is closed.
    d = after(hand("everyone", "contacts", NOW + 300), beam("everyone", "my-devices"))
    assert (d["reach"], d["reverts_at"], d["previous"], d["beam"]) == ("everyone", NOW + 300, "contacts", "contacts")
    # It ran out while the computer was off.
    d = after(hand("everyone", "contacts", NOW - 5), beam("contacts"))
    assert (d["reach"], d["reverts_at"], "tell" in d) == ("contacts", 0, False)


def test_room_mode_is_beams_own():
    d = after(hand("nobody"), beam("everyone", room=True))
    assert (d["reach"], "beam" in d) == ("nobody", False)


def test_a_choice_left_waiting_for_beam():
    def left(d, waiting):
        return {**d, "beam": waiting, "tell": {"reach": waiting, "ask": False, "beam": waiting}}
    # Nobody was chosen for Beam since: the old Contacts is never sent.
    d = after(left(hand("contacts"), "contacts"), beam("nobody"), again=True)
    assert (d["reach"], "beam" in d, d["tell"]["reach"]) == ("nobody", False, "nobody")
    d = after(left(hand("nobody"), "contacts"), beam("nobody"), again=True)
    assert ("beam" in d, "tell" in d) == (False, False)
    d = after(left(hand("nobody"), "contacts"), None, again=True)
    assert "beam" not in d
    # Still the choice, and Beam doesn't know of it yet.
    assert after(left(hand("nobody"), "nobody"), None, again=True)["beam"] == "nobody"
    assert after(left(hand("nobody"), "nobody"), beam("contacts"), again=True)["beam"] == "nobody"
    assert after(left(hand("nobody"), "nobody"), beam("everyone", room=True), again=True)["beam"] == "nobody"


def older_version_saves(path, **changes):
    """As State.save did before settle.py: every key it found, no newline at the end."""
    d = json.loads(path.read_text())
    d.update(changes)
    path.write_text(json.dumps(d, indent=1))


def test_done_once_and_again_after_a_downgrade(tmp_path):
    path = tmp_path / "hand.json"
    path.write_text(json.dumps(hand("contacts"), indent=1))
    s = State(tmp_path)
    assert s.used and "settled" not in s.d
    settle(s.d, beam("nobody"), used=s.used, again="settled" in s.d)
    s.save()
    assert State(tmp_path).d["settled"] and State(tmp_path).reach == "nobody"
    # Chosen since, in either place: nothing asks the older choice again.
    s = State(tmp_path)
    s.set_reach("contacts")
    assert State(tmp_path).d["settled"] and State(tmp_path).reach == "contacts"
    # An older version ran in between: Settings and Quick Options may have parted again.
    older_version_saves(path)
    s = State(tmp_path)
    assert s.d["settled"] == {}
    # Something else of ours that opens the file in between doesn't lose that.
    s.save()
    assert State(tmp_path).d["settled"] == {}


def test_what_luma_nearbyd_wrote(tmp_path):
    path = tmp_path / "settings.json"
    assert read_beam(path) is None
    # serde's kebab-case, as its settings.rs writes it.
    path.write_text(json.dumps({"reach": "everyone", "previous_reach": "my-devices", "reach_reverts_at": 5, "ask_first": False,
                                "name": "x", "receiver_enabled": True, "room_mode": False, "room_code_required": False,
                                "room_code": ""}))
    assert read_beam(path) == {"reach": "everyone", "previous": "my-devices", "reverts_at": 5, "ask_first": False,
                               "room_mode": False}
    for text in ("{", "[]", '{"reach": "planet"}'):
        path.write_text(text)
        with pytest.raises(ValueError):
            read_beam(path)


def test_ask_first_shows_what_holds(tmp_path):
    s = State(tmp_path)
    s.d["ask_first"] = False
    assert s.ask_first is False
    s.set_reach("everyone")
    assert s.ask_first is True and s.d["reverts_at"] > time.time()
    s.set_reach("contacts")
    assert s.ask_first is False
