# SPDX-License-Identifier: MPL-2.0
"""Spotify Connect receiver: librespot, run as a separate process.

Admission is the person's own Spotify account:

- room mode without a room code: zeroconf discovery, so anyone on the LAN can
  pick this screen in their Spotify app. Their credentials are never written to
  disk (--disable-credential-cache);
- otherwise: no discovery. librespot signs in with the credentials the person's
  own account cached in <state>/account (spotify-sign-in) and appears only on
  that account's devices. With nothing cached the bridge records "idle" in its
  state and exits without starting librespot.

librespot never gets the session bus, the bridge's or the sign-in helper's.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

from .. import state

LIBRESPOT = "/usr/bin/librespot"
# avahi-daemon's socket: present while the system mDNS responder runs. librespot
# then publishes through it over the system bus instead of answering mDNS itself.
AVAHI_SOCKET = Path("/run/avahi-daemon/socket")
NO_ACCOUNT = "no Spotify account signed in"
CREDENTIALS = "credentials.json"

# Set by command() for watch(): this process runs one bridge.
_account_dir: Path | None = None
_playing = False


def account_dir(state_dir: Path) -> Path:
    return Path(state_dir) / "account"


def has_account(state_dir: Path) -> bool:
    return (account_dir(state_dir) / CREDENTIALS).is_file()


def zeroconf_backend(s) -> str:
    chosen = s.option("spotify", "zeroconf-backend")
    if chosen:
        return chosen
    return "avahi" if AVAHI_SOCKET.exists() else "libmdns"


def base_args(s) -> list[str]:
    return [LIBRESPOT, "--name", s.display_name,
            "--device-type", s.option("spotify", "device-type") or ("tv" if s.room_mode else "computer"),
            "--backend", "pulseaudio",
            "--bitrate", s.option("spotify", "bitrate") or "320",
            "--disable-audio-cache"]


def command(s, decision, state_dir):
    global _account_dir, _playing
    _playing = False
    state_dir = Path(state_dir)
    argv = base_args(s)
    if decision.open_lan:
        lan = state_dir / "lan"
        lan.mkdir(mode=0o700, parents=True, exist_ok=True)
        argv += ["--cache", str(lan), "--disable-credential-cache",
                 "--zeroconf-backend", zeroconf_backend(s)]
        if s.option("spotify", "zeroconf-port"):
            argv += ["--zeroconf-port", s.option("spotify", "zeroconf-port")]
        _account_dir = None
    else:
        if not has_account(state_dir):
            state.set_state("spotify", state="idle", reason=NO_ACCOUNT, admission="account",
                            name=s.display_name, open_lan=False)
            print(f"spotify: idle ({NO_ACCOUNT}; run spotify-sign-in)", file=sys.stderr)
            raise SystemExit(0)
        _account_dir = account_dir(state_dir)
        argv += ["--cache", str(_account_dir), "--disable-discovery"]
    argv += shlex.split(s.option("spotify", "extra-args"))
    return argv


def environment(s, decision, state_dir):
    return {"PULSE_PROP": "media.role=music application.name=Spotify"}


_AUTH = re.compile(r"Authenticated as '([^']*)'")
_LOAD = re.compile(r"Loading <(.*)> with Spotify URI")
_STOP = re.compile(r"device became inactive|No active track, stopping|Gracefully shutting down")
_REJECTED = re.compile(r"Bad credentials|BadCredentials")


def watch(line):
    global _playing
    if (m := _AUTH.search(line)):
        return {"kind": "connect", "sender": m.group(1)}
    if _LOAD.search(line):
        if _playing:
            return None
        _playing = True
        return {"kind": "session", "mode": "audio"}
    if _STOP.search(line):
        if not _playing:
            return None
        _playing = False
        return {"kind": "idle"}
    if _REJECTED.search(line) and _account_dir is not None:
        # Revoked or expired: drop it, so the restart goes idle instead of looping.
        cached = _account_dir / CREDENTIALS
        if cached.exists():
            os.replace(cached, cached.with_suffix(".rejected"))
        return {"kind": "account", "reason": "Spotify rejected the saved sign-in"}
    return None


_BROWSE = re.compile(r"Browse to:\s*(\S+)")


def sign_in(state_dir: Path, name: str, opener=("gio", "open")) -> int:
    """Sign the person's own account in with Spotify's OAuth page in their browser.

    librespot runs without discovery and without audio, gets reusable
    credentials, and caches them; they move to <state>/account only after
    librespot authenticated with them.
    """
    work = Path(state_dir) / "sign-in"
    work.mkdir(mode=0o700, parents=True, exist_ok=True)
    (work / CREDENTIALS).unlink(missing_ok=True)
    env = dict(os.environ)
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    # librespot would run xdg-open itself; with no PATH it only prints the page and the
    # helper, which has the session, opens it.
    env["PATH"] = "/nonexistent"
    child = subprocess.Popen([LIBRESPOT, "--name", name, "--enable-oauth", "--disable-discovery",
                              "--cache", str(work), "--disable-audio-cache",
                              "--backend", "pipe", "--device", os.devnull],
                             env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
    ok = False
    assert child.stdout is not None
    for line in child.stdout:
        sys.stderr.write(line)
        if (m := _BROWSE.search(line)):
            print(f"Sign in to Spotify: {m.group(1)}", flush=True)
            subprocess.run([*opener, m.group(1)], check=False)
        elif _AUTH.search(line) and (work / CREDENTIALS).is_file():
            ok = True
            break
    child.terminate()
    child.wait()
    if not ok:
        print("spotify: sign-in did not complete", file=sys.stderr)
        return 1
    dest = account_dir(state_dir)
    dest.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.replace(work / CREDENTIALS, dest / CREDENTIALS)
    return 0


def sign_out(state_dir: Path) -> int:
    (account_dir(state_dir) / CREDENTIALS).unlink(missing_ok=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    """spotify-sign-in [--sign-out]: the person's own account for the Spotify bridge."""
    from .. import settings

    args = list(sys.argv[1:] if argv is None else argv)
    sdir = state.state_dir("spotify")
    if args == ["--sign-out"]:
        code = sign_out(sdir)
    elif not args:
        code = sign_in(sdir, settings.load().display_name)
    else:
        print(main.__doc__, file=sys.stderr)
        return 2
    if code == 0:
        subprocess.run(["systemctl", "--user", "restart", "luma-beam-in@spotify.service"], check=False)
    return code
