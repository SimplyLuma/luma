# SPDX-License-Identifier: Apache-2.0
"""Hop (docs/hop): which of the account's devices may view and control this one.

The ``hop`` zone holds ``offer.<device>`` records shaped and sealed exactly as the glide zone's (glide.py), under
their own domain: the device's Hop port, LAN addresses, its Hop transport key (Ed25519, the TLS 1.3 raw public key
luma-hop presents), class and name. luma-hop accepts a tunnel only from a key in a verified, unexpired offer of a
current member, and dials only the key offered for the device it wants. Lifetime ten minutes; luma-hop renews it
while it serves and withdraws it when "Allow my devices to Hop in" goes off.
"""
from __future__ import annotations

from . import glide

ZONE = "hop"


class Hop(glide.Glide):
    ZONE = ZONE
    DOMAIN = "luma-hop"
