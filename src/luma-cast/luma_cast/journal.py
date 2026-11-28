# SPDX-License-Identifier: MPL-2.0
"""One journal line per session start and end: device and protocol, never content.

`journalctl --user -t luma-cast` shows them. Fields are documented in
docs/developer/platform/cast.md ("Privacy and safety").
"""
from __future__ import annotations

import sys
import time


def _send(message: str, priority: int = 6, **fields) -> None:
    try:
        from systemd import journal as systemd_journal
        systemd_journal.send(message, SYSLOG_IDENTIFIER="luma-cast", PRIORITY=priority,
                             **{k: str(v) for k, v in fields.items()})
    except ImportError:
        extra = " ".join(f"{k}={v}" for k, v in fields.items())
        print(f"<{priority}>{message} {extra}", file=sys.stderr, flush=True)


def _fields(session) -> dict:
    return {
        "LUMA_CAST_SESSION": session.token,
        "LUMA_CAST_DEVICE": session.device_name,
        "LUMA_CAST_PROTOCOL": session.endpoint.protocol if session.endpoint else "",
        "LUMA_CAST_SOURCE": session.options.get("source", ""),
    }


def session_started(session) -> None:
    encoder = session.encoder.element if session.encoder else ""
    _send(f"Casting to {session.device_name} started ({session.options.get('source', '')}, "
          f"{session.width}x{session.height}@{session.fps}, {encoder})",
          LUMA_CAST_RESULT="started", LUMA_CAST_ENCODER=encoder, **_fields(session))


def encoder_chosen(session, choice: dict) -> None:
    """Which video encoder a cast uses and why (hardware VA-API or a software fallback)."""
    from . import encoders

    tried = ",".join(f"{t['element']}={'ok' if t['works'] else 'no'}" for t in choice.get("tried", []))
    _send(f"Video encoder for {session.device_name}: {encoders.describe_choice(choice)}",
          priority=6 if choice.get("hardware") or not choice.get("hardware-allowed") else 5,
          LUMA_CAST_ENCODER=choice.get("chosen", ""), LUMA_CAST_HARDWARE="1" if choice.get("hardware") else "0",
          LUMA_CAST_ENCODER_REASON=choice.get("reason", ""), LUMA_CAST_ENCODERS_TRIED=tried,
          LUMA_CAST_RECEIVER_CODECS=",".join(choice.get("receiver-codecs", [])), **_fields(session))


def session_ended(session) -> None:
    duration = time.monotonic() - session.started_monotonic if session.started_monotonic else 0.0
    result = session.error_code or "stopped"
    _send(f"Casting to {session.device_name} ended: {result} after {duration:.0f} s",
          priority=4 if session.error_code else 6,
          LUMA_CAST_RESULT=result, LUMA_CAST_DURATION_S=f"{duration:.1f}", **_fields(session))


def curtain(session, active: bool, reason: str) -> None:
    _send(f"Privacy curtain {'raised' if active else 'lowered'} for {session.device_name}",
          LUMA_CAST_CURTAIN="1" if active else "0", LUMA_CAST_CURTAIN_REASON=reason, **_fields(session))
