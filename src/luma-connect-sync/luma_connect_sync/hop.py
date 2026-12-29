# SPDX-License-Identifier: Apache-2.0
"""Hop (docs/hop): which of the account's devices may view and control this one.

The ``hop`` zone holds ``offer.<device>`` records shaped and sealed exactly as the glide zone's (glide.py), under
their own domain: the device's Hop port, LAN addresses, its Hop transport key (Ed25519, the TLS 1.3 raw public key
luma-hop presents), class and name. luma-hop accepts a tunnel only from a key in a verified, unexpired offer of a
current member, and dials only the key offered for the device it wants. Lifetime ten minutes; luma-hop renews it
while it serves and withdraws it when "Allow my devices to Hop in" goes off.

A device that lets nobody in still has to be known where it Hops to: while it does, it publishes its key with port 0
and no address ("this is me", nothing to connect to).

Unlike Camera and Glide, a Hop offer also lists the device's USB networking address (a phone's usb0 or rndis0)
after its LAN addresses. That link reaches only the one computer at its other end, which then keeps a route when
Wi-Fi drops; luma-hop races every offered address, and TLS pins the device key, so whatever else answers on that
address elsewhere is refused.
"""
from __future__ import annotations

import ipaddress
import json
import subprocess

from . import camera, glide

ZONE = "hop"
LINK_INTERFACES = ("usb", "rndis")


def networks(rows: list | None = None) -> list[ipaddress.IPv4Interface | ipaddress.IPv6Interface]:
    """camera.local_networks, then the global IPv4 addresses of USB networking links."""
    if rows is None:
        try:
            rows = json.loads(subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, timeout=5).stdout or "[]")
        except (OSError, ValueError, subprocess.TimeoutExpired):
            rows = []
    links = []
    for link in rows:
        if not link.get("ifname", "").startswith(LINK_INTERFACES) or "UP" not in link.get("flags", []):
            continue
        for info in link.get("addr_info", []):
            if info.get("family") == "inet" and info.get("scope") == "global" and info.get("local"):
                try:
                    links.append(ipaddress.ip_interface(f"{info['local']}/{info.get('prefixlen', 32)}"))
                except ValueError:
                    continue
    lan = camera.local_networks(rows)
    return lan[:glide.MAX_ADDRESSES - min(len(links), 1)] + links


class Hop(glide.Glide):
    ZONE = ZONE
    DOMAIN = "luma-hop"
    MIN_PORT = 0

    def __init__(self, *args, **kwargs) -> None:
        kwargs.setdefault("networks", networks)
        super().__init__(*args, **kwargs)
