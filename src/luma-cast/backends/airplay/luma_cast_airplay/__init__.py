# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""luma-cast-airplay: the AirPlay sender backend for Luma Cast (ADR-034).

A separate process behind the core ``luma-cast`` service's backend API. It
discovers AirPlay receivers, pairs (transient / HomeKit), and presents the
screen through the clean, no-FairPlay ``/play`` low-latency-HLS path, plus
AirPlay 2 audio. Full type-110 mirroring is gated behind a build flag pending
counsel (see :mod:`luma_cast_airplay.mirror`).
"""

__version__ = "0.1.0"

from .features import Capabilities, PairingKind, capabilities_from_txt  # noqa: F401
