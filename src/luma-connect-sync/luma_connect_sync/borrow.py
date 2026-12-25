# SPDX-License-Identifier: Apache-2.0
"""Borrow (docs/borrow): where the account's computers show their windows to each other.

The ``borrow`` zone holds ``offer.<device>`` records as the hop zone does (hop.py: LAN addresses, then USB links),
under its own domain: the port and the transport key of luma-borrowd. It takes a connection only from a key in a
verified, unexpired offer of a current member, and asks for the password once for each pair of devices. Lifetime ten
minutes; luma-borrowd renews it while it runs.

Only luma-borrowd may use these methods (callers.is_borrowd).
"""
from __future__ import annotations

from . import hop

ZONE = "borrow"


class Borrow(hop.Hop):
    ZONE = ZONE
    DOMAIN = "luma-borrow"
