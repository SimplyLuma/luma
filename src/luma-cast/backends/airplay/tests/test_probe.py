# SPDX-License-Identifier: MPL-2.0
# SPDX-FileCopyrightText: 2026 Luma
"""End-to-end tests of tools/airplay_probe.py against the loopback fake receiver."""

import asyncio
import json
import os
import re
import socket
import stat
import sys

import pytest

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND)
sys.path.insert(0, os.path.join(BACKEND, "tools"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import airplay_probe as probe_mod  # noqa: E402
from fake_receiver import FakeReceiver  # noqa: E402
from luma_cast_airplay.rtsp import ReceiverClosed, RtspConnection  # noqa: E402
from luma_cast_airplay.statestore import PairingStore  # noqa: E402

PIN = "80417"


@pytest.fixture
def state_home(tmp_path, monkeypatch):
    home = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    return home


@pytest.fixture
def receiver():
    made = []

    def make(**kwargs):
        fake = FakeReceiver(**kwargs)
        fake.start_in_thread()
        made.append(fake)
        return fake

    yield make
    for fake in made:
        fake.stop()


def run_probe(fake, pins=(), **kwargs):
    asked = []

    def provider(attempt):
        asked.append(attempt)
        return pins[attempt - 1] if attempt - 1 < len(pins) else None

    lines = []
    probe = probe_mod.Probe("127.0.0.1", fake.port, pin_provider=provider, out=lines.append,
                            timeout=5.0, **kwargs)
    return asyncio.run(probe.run()), asked, lines


def steps(result, name):
    return [s for s in result["steps"] if s["step"] == name]


def test_pin_pairing_when_receiver_refuses_transient(state_home, receiver):
    fake = receiver(pin=PIN, allow_transient=False, mirror="close")
    result, asked, _ = run_probe(fake, pins=[PIN])

    assert asked == [1]
    assert steps(result, "pair-transient")[0]["status"] == "refused"
    assert fake.pin_starts == 1
    assert steps(result, "pair-setup")[-1]["status"] == "ok"
    assert steps(result, "pair-verify")[-1]["status"] == "ok"
    assert steps(result, "encrypted-info")[-1]["status"] == 200
    assert steps(result, "setup-base")[0]["status"] == 200
    setups = [enc for method, _, enc in fake.requests if method == "SETUP"]
    assert setups and all(setups), "every SETUP must travel on the encrypted channel"
    assert result["verdict_code"] == "MIRROR-SETUP-REFUSED-WITHOUT-FAIRPLAY"
    assert any("FairPlay" in d for d in result["diagnosis"])
    assert all("ekey" not in s and "fp" not in str(s).lower() for s in fake.setups)
    assert not any(uri == "/fp-setup" for _, uri, _ in fake.requests)

    path = PairingStore().path(FakeReceiver.DEVICE_ID)
    assert path.is_relative_to(state_home)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert PIN not in json.dumps(result)


def test_saved_pairing_is_reused_without_a_code(state_home, receiver):
    fake = receiver(pin=PIN)
    run_probe(fake, pins=[PIN])
    result, asked, _ = run_probe(fake, pins=[])
    assert asked == []
    assert fake.pin_starts == 1
    assert result["pairing"] == {"mode": "homekit-pin", "credential": "saved"}
    assert result["verdict_code"] == "MIRROR-SETUP-REFUSED-WITHOUT-FAIRPLAY"


def test_stale_saved_pairing_falls_back_to_a_new_code(state_home, receiver):
    fake = receiver(pin=PIN)
    run_probe(fake, pins=[PIN])
    fake.paired.clear()  # the TV forgot us
    result, asked, _ = run_probe(fake, pins=[PIN])
    assert steps(result, "pair-verify")[0] == {**steps(result, "pair-verify")[0], "status": "refused",
                                              "credential": "saved"}
    assert asked == [1]
    assert result["pairing"]["credential"] == "new"


def test_transient_receiver_never_asks_for_a_code(state_home, receiver):
    fake = receiver(allow_transient=True, mirror="accept")
    result, asked, _ = run_probe(fake)
    assert asked == []
    assert fake.pin_starts == 0, "transient pairing must not make the TV show a code"
    assert result["pairing"] == {"mode": "transient"}
    assert result["verdict_code"] == "MIRROR-SETUP-ACCEPTED-WITHOUT-FAIRPLAY"
    assert steps(result, "teardown")[0]["status"] == 200


def test_wrong_code_three_times_fails_cleanly(state_home, receiver):
    fake = receiver(pin=PIN)
    result, asked, _ = run_probe(fake, pins=["1111", "2222", "3333"])
    assert asked == [1, 2, 3]
    assert fake.pin_starts == 3
    assert result["verdict_code"] == "PAIRING-FAILED"
    assert not PairingStore().path(FakeReceiver.DEVICE_ID).exists()


def test_no_code_entered_is_a_cancel(state_home, receiver):
    fake = receiver(pin=PIN)
    result, _, _ = run_probe(fake, pins=[])
    assert result["verdict_code"] == "PAIRING-CANCELLED"


def test_control_key_mismatch_is_diagnosed(state_home, receiver):
    fake = receiver(allow_transient=True, corrupt_keys=True)
    result, _, _ = run_probe(fake)
    assert result["verdict_code"] == "ENCRYPTED-CHANNEL-FAILED"
    assert any("could not decrypt" in d for d in result["diagnosis"])
    assert len(steps(result, "encrypted-info")) == 2


def test_base_setup_reset_is_retried_and_explained(state_home, receiver):
    fake = receiver(allow_transient=True, base_setup="close")
    result, _, _ = run_probe(fake)
    assert [s["step"] for s in result["steps"] if s["step"].startswith("setup-base")] == \
        ["setup-base", "setup-base-retry"]
    assert result["verdict_code"] == "SETUP-REJECTED"
    assert "channel itself works" in result["verdict"]


def test_plaintext_setup_reproduces_the_old_crash_without_raising(receiver):
    """The original probe sent SETUP unencrypted; the TV answered, closed, and the
    next write died with ConnectionResetError. Now it is a ReceiverClosed with an
    explanation."""
    fake = receiver()

    async def scenario():
        conn = await RtspConnection.connect("127.0.0.1", fake.port)
        first = await conn.request("SETUP", "rtsp://probe/1", body=b"bplist00",
                                   headers={"Content-Type": "application/x-apple-binary-plist"})
        await asyncio.sleep(0.05)
        with pytest.raises(ReceiverClosed) as caught:
            await conn.request("SETUP", "rtsp://probe/1", body=b"bplist00")
        conn.close()
        return first, caught.value

    first, exc = asyncio.run(scenario())
    assert first.code == 470
    assert exc.kind in {"closed-before-send", "closed", "reset"}
    assert not exc.encrypted
    assert "encrypted control channel" in probe_mod.explain_closed(exc, "setup-mirror")


def test_unreachable_receiver(state_home):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    probe = probe_mod.Probe("127.0.0.1", port, pin_provider=lambda a: None, out=lambda t: None)
    result = asyncio.run(probe.run())
    assert result["verdict_code"] == "UNREACHABLE"


def test_main_prints_verdict_and_json_even_on_internal_error(state_home, tmp_path, capsys, monkeypatch):
    async def boom(self):
        raise RuntimeError("synthetic failure")

    monkeypatch.setattr(probe_mod.Probe, "run", boom)
    out_json = tmp_path / "result.json"
    assert probe_mod.main(["127.0.0.1", "--json", str(out_json)]) == 0
    out = capsys.readouterr().out
    assert out.strip().splitlines()[-1].startswith("VERDICT: PROBE-ERROR")
    assert json.loads(out_json.read_text())["verdict_code"] == "PROBE-ERROR"


def test_main_reports_interrupt(state_home, capsys, monkeypatch):
    async def interrupted(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(probe_mod.Probe, "run", interrupted)
    assert probe_mod.main(["127.0.0.1"]) == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("VERDICT: INTERRUPTED")


def test_verbose_log_is_timestamped_private_and_has_no_secrets(state_home, receiver, tmp_path, capsys):
    fake = receiver(pin=PIN)
    out_json = tmp_path / "probe.json"
    rc = probe_mod.main(["127.0.0.1", "--port", str(fake.port), "--json", str(out_json), "-v",
                         "--pin", PIN, "--timeout", "5"])
    assert rc == 0
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith(
        "VERDICT: MIRROR-SETUP-REFUSED-WITHOUT-FAIRPLAY")

    log = out_json.with_suffix(".log")
    assert stat.S_IMODE(log.stat().st_mode) == 0o600
    text = log.read_text()
    lines = [line for line in text.splitlines() if line]
    assert lines and all(re.match(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d ", line) for line in lines)
    assert ">> POST /pair-setup HTTP/1.1" in text
    assert "TLV8 State=3 PublicKey[" in text
    assert ">> SETUP rtsp://" in text
    assert "control channel is now encrypted" in text

    record = json.loads(PairingStore().path(FakeReceiver.DEVICE_ID).read_text())
    for secret in (record["client_ltsk"], PIN):
        assert secret not in text
    assert json.loads(out_json.read_text())["log"] == str(log)


def test_bad_command_line_still_prints_verdict(capsys):
    assert probe_mod.main(["--port", "notanumber"]) == 2
    assert capsys.readouterr().out.strip().splitlines()[-1].startswith("VERDICT: USAGE")
