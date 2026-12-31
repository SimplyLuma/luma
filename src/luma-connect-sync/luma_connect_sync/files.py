# SPDX-License-Identifier: Apache-2.0
"""My devices (org.projectluma.Files1): where the account's devices show their files to each other.

The ``files`` zone holds ``offer.<device>`` records as the hop zone does (hop.py: LAN addresses, then USB links), under
its own domain: the port and the transport key of luma-device-files, and ``shares``, one byte: 1 while "Open this
computer's files from my other devices" is on, 0 for a device that only opens others and has to be known to them by its
key. A connection is taken only from a key in a verified, unexpired offer of a current member, and the first one asks for
the password. Lifetime ten minutes; luma-device-files renews it while it runs.

Only luma-device-files may use these methods (callers.is_borrowd with its group).
"""
from __future__ import annotations

from . import hop

ZONE = "files"
GROUP = "luma-device-files"


class Files(hop.Hop):
    ZONE = ZONE
    DOMAIN = "luma-files"
    EXTRA = {"shares": 1}
