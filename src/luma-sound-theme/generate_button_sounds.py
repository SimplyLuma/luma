#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Luma
# SPDX-License-Identifier: Apache-2.0
"""Generate Project Luma's original, deterministic button event sounds.

The output is 48 kHz, 16-bit, stereo WAV/PCM, as recommended by the
freedesktop Sound Theme Specification. No recorded or third-party audio is
used. Generator code is Apache-2.0; generated audio is CC-BY-SA-4.0.
See the adjacent .license sidecars and packaged canonical license texts.
The short filtered-noise transients are normalized to a modest peak and
shaped with attack and release ramps to avoid boundary pops.
"""

import argparse
import hashlib
import struct
import wave
from pathlib import Path

SAMPLE_RATE = 48000
CHANNELS = 2
SAMPLE_WIDTH = 2
ATTACK_SAMPLES = 48
RELEASE_SAMPLES = 96


class DeterministicNoise:
    """Small integer PRNG, independent of Python's random module version."""

    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFF

    def sample(self):
        self.state = (1664525 * self.state + 1013904223) & 0xFFFFFFFF
        return self.state / 2147483648.0 - 1.0


def render(duration_ms, seed, filter_coefficient, decay, target_peak):
    count = SAMPLE_RATE * duration_ms // 1000
    noise = DeterministicNoise(seed)
    filtered = 0.0
    envelope = 1.0
    values = []

    for index in range(count):
        white = noise.sample()
        filtered += filter_coefficient * (white - filtered)
        value = 0.65 * filtered + 0.35 * white

        if index < ATTACK_SAMPLES:
            gain = index / ATTACK_SAMPLES
        else:
            envelope *= decay
            gain = envelope

        if index >= count - RELEASE_SAMPLES:
            gain *= (count - 1 - index) / RELEASE_SAMPLES

        values.append(value * gain)

    mean = sum(values) / len(values)
    values = [value - mean for value in values]
    actual_peak = max(abs(value) for value in values)
    scale = target_peak / actual_peak

    frames = bytearray()
    for value in values:
        sample = int(round(max(-1.0, min(1.0, value * scale)) * 32767))
        frames.extend(struct.pack("<hh", sample, sample))
    return bytes(frames)


def render_pair():
    return {
        "button-pressed.wav": render(
            duration_ms=32,
            seed=0x4C554D41,
            filter_coefficient=0.22,
            decay=0.994,
            target_peak=0.32,
        ),
        "button-released.wav": render(
            duration_ms=24,
            seed=0x4C554D42,
            filter_coefficient=0.18,
            decay=0.990,
            target_peak=0.24,
        ),
    }


def write_pair(output_dir):
    output_dir.mkdir(parents=True, exist_ok=True)
    for name, frames in render_pair().items():
        path = output_dir / name
        with wave.open(str(path), "wb") as output:
            output.setnchannels(CHANNELS)
            output.setsampwidth(SAMPLE_WIDTH)
            output.setframerate(SAMPLE_RATE)
            output.writeframes(frames)
        print(f"wrote {path} ({len(frames)} bytes of PCM)")


def check_pair(output_dir):
    expected = render_pair()
    for name, expected_frames in expected.items():
        path = output_dir / name
        with wave.open(str(path), "rb") as source:
            params = (
                source.getnchannels(),
                source.getsampwidth(),
                source.getframerate(),
                source.getcomptype(),
            )
            actual_frames = source.readframes(source.getnframes())
        expected_params = (CHANNELS, SAMPLE_WIDTH, SAMPLE_RATE, "NONE")
        if params != expected_params:
            raise SystemExit(f"FAIL {name}: parameters {params}, expected {expected_params}")
        if actual_frames != expected_frames:
            raise SystemExit(f"FAIL {name}: PCM differs from the deterministic source")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        print(f"OK {name}: 48 kHz stereo PCM, deterministic, sha256={digest}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--check", action="store_true", help="validate existing WAVs without writing")
    args = parser.parse_args()
    if args.check:
        check_pair(args.output_dir)
    else:
        write_pair(args.output_dir)


if __name__ == "__main__":
    main()
