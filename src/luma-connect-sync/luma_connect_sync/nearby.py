# SPDX-License-Identifier: Apache-2.0
"""Nearby (ADR-059/060): which of the account's devices luma-nearbyd treats as "my devices".

The ``nearby`` zone holds glide.py's record shape under its own zone and domain labels (a Glide offer never
opens here):

    offer.<device>    the device runs luma-nearbyd: its QUIC port, LAN addresses, its Ed25519 transport public key
                      (``key``) and the 32-byte key its rotating "my devices" discovery tokens are made with
                      (``token``), its class and display name. Readers: every other member. Lifetime ten minutes;
                      luma-nearbyd renews it every five while it runs and withdraws it when it stops.

luma-nearbyd marks exactly the transport keys in verified, unexpired offers as trust "mine" (TrustStore::replace_mine),
so a device removed from the account stops being one of my devices within ten minutes. The Hub sees an opaque zone.
"""
from __future__ import annotations

from .glide import Glide

ZONE = "nearby"


class Nearby(Glide):
    ZONE = ZONE
    DOMAIN = "luma-nearby"
    EXTRA = {"token": 32}
