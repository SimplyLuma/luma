# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Murat Angin
"""Exercise the lock guard and the opt-in T3 spacing fallback without real user input."""

import os
from unittest.mock import Mock, patch

from gi.repository import GLib

import session
from t3_context import prefix

assert prefix("") == 2
assert prefix("\n") == 2
assert prefix("o") == 1
assert prefix(". ") == 2
assert prefix("o ") == 0
assert prefix("@") == 0
assert prefix("?") == 3

seat = Mock()
seat.get_cached_property.return_value = GLib.Variant("(so)", ("7", "/session/7"))
values = {
    "User": GLib.Variant("(uo)", (os.getuid(), "/user")),
    "Active": GLib.Variant("b", True),
    "LockedHint": GLib.Variant("b", False),
}
current = Mock()
current.get_cached_property.side_effect = values.get
stop = Mock()
with patch.object(session, "proxy", side_effect=[seat, current]):
    assert session.watch(stop) is current
callback = current.connect.call_args_list[0].args[1]
callback()
stop.assert_not_called()
for key, other in [
    ("LockedHint", GLib.Variant("b", True)),
    ("LockedHint", None),
    ("Active", GLib.Variant("b", False)),
    ("User", None),
    ("User", GLib.Variant("(uo)", (os.getuid() + 1, "/another"))),
]:
    with patch.dict(values, {key: other}):
        callback()
        stop.assert_called_once()
        stop.reset_mock()
current.get_name_owner.return_value = None
callback()
stop.assert_called_once()
print("Lock, inactive seat, missing state, user change, owner loss and T3 spacing OK")
