<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
---
title: Luma Cast backends — AirPlay
summary: How the AirPlay sender backend plugs into the luma-cast core, what it offers, and the capability flags it reports.
section: Architecture
---

# Luma Cast AirPlay backend

This is the AirPlay-specific companion to
[`luma-cast-backends.md`](luma-cast-backends.md) (owned by the core, ADR-034
workstream 1). If that file and this one disagree about the internal backend
interface, the core file wins; this backend adopts the core's published
signatures verbatim.

## Process and interface

`luma-cast-airplay` is a **separate process** (`luma-background.slice`, started
by the core on demand), so a crash never takes down the desktop or the device
list. It exposes the provisional interface
`org.projectluma.Cast1.Backend1` (bus name
`org.projectluma.Cast1.Backend.AirPlay`, object
`/org/projectluma/Cast1/backends/airplay`,
XML `src/luma-cast/backends/airplay/data/…AirPlay.xml`). The core:

1. calls `StartDiscovery`, receives `DeviceFound(id, props)` / `DeviceLost(id)`
   and merges these AirPlay devices into the one list;
2. calls `Cast(device_id, options)` to begin a session;
3. handles `PromptRequested(session, id, kind, details)` by showing its own PIN
   dialog and calling `SubmitPrompt(id, value)` — **PIN entry never happens in
   this backend**;
4. calls `Stop(session)`.

The core owns capture (Mutter ScreenCast → PipeWire node) and passes the node
id (screen/extend) or a media URI; this backend owns pairing, the LL-HLS origin
(fed from the node), the `/play` control channel and audio.

## Capabilities reported per device

`props` in `DeviceFound` carries: `name`, `host`, `port`, `model`, `protocol`
(`"airplay"`), **`mirror-class`**, `audio` (b), `hls` (b), `pairing`
(`transient`/`hap`/`legacy`/`none`), `needs-pin` (b), `needs-password` (b).

`mirror-class` is the honest latency contract the UI uses:

| `mirror-class` | Meaning | Path | Latency |
| --- | --- | --- | --- |
| `buffered` | Screen presented via LL-HLS `/play` | `session.py` + `hls.py` | ~1-2 s (a slight delay) |
| `mirror` | True type-110 mirroring | `mirror.py` | ~100-250 ms |

The backend reports `buffered` for every device **unless** it was built with
`LUMA_CAST_AIRPLAY_MIRROR` **and** that path is cleared by counsel. So today the
UI shows AirPlay screens as low-latency-*buffered*, and the core ranks AirPlay
mirroring below Google Cast Streaming, exactly as ADR-034's protocol table says.

## Ranking and merge

The core merges a physical TV that speaks both Google Cast and AirPlay into one
device (by name/MAC/IP) and picks the best protocol. For **screen mirroring**
this backend's `buffered` class sits below Cast Streaming and Miracast; for
**audio-only** and **media `/play`** (Reel/Tide "Cast this") AirPlay is a
first-class target.

## Pairing and secrets

- Transient pairing needs nothing persisted.
- HomeKit (password / access-controlled) pairing stores a `Credentials` blob in
  the Secret Service keyring (`org.projectluma.cast.airplay`, keyed by device
  id). `devices.json` (owned by the core) holds only names/merge ids/choices,
  never secrets — matching the core API doc.

## The gated mirror path

`mirror.py` implements the type-110 framing and the AES-128-CTR stream cipher
(key derived exactly as the receiver derives it), but **cannot run**: delivering
the stream key needs a FairPlay `ekey`, and no clean sender-side FairPlay
exists. It is behind `LUMA_CAST_AIRPLAY_MIRROR` and additionally refuses at
runtime pending counsel. See
[`docs/research/airplay-sender.md`](../research/airplay-sender.md) and the owner
probe `tools/airplay_probe.py`.
