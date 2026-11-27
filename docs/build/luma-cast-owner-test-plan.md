<!-- SPDX-License-Identifier: CC-BY-SA-4.0 -->
# Luma Cast: owner test plan (Google Cast first)

For a hands-on test on the ThinkPad, with a real Chromecast or Google TV. About 15 minutes.
Decision: [ADR-034](../decisions/034-luma-cast.md). API: [luma-cast-api](../os/luma-cast-api.md).

This build was never connected to a real TV. Everything below has
only run against Open Screen's reference receiver (`cast_receiver`) in a build
container. These steps are the first time it meets a real device.

## What you need

- Packages from the `luma-cast-core-<date>` drop (on **HOLD**; install them only
  for this test, as a local override):
  - `luma-cast-0.1.0-1.luma.4.fc44.noarch.rpm`
  - `luma-cast-googlecast-0.1.0-1.luma.2.fc44.x86_64.rpm`
  - `luma-cast-backend-common-0.1.0-1.luma.1.fc44.noarch.rpm` (the shared backend helper, from the
    `luma-cast-miracast-20260915` drop)
- A Google Cast screen on the same Wi-Fi as the ThinkPad. Passive mDNS saw
  three in the office on 2026-09-15:
  - Chromecast "Buzz Room TV" (192.168.11.113)
  - VIZIO D32f-G1 "MUA" (192.168.10.239)
  - VIZIO D70-F3 "VIZIOCastDisplay6663" (192.168.11.195)

  Start with the Chromecast. The two VIZIOs also advertise AirPlay, so they
  also check that one TV shows up as one device.
- A terminal. There is no Quick Settings UI yet; `luma-cast` is the command line.

## 1. Install (one rpm-ostree transaction, then reboot when convenient)

```sh
rpm-ostree override replace ./luma-cast-0.1.0-1.luma.4.fc44.noarch.rpm   # if luma-cast is already in the image
rpm-ostree install ./luma-cast-googlecast-0.1.0-1.luma.2.fc44.x86_64.rpm \
  ./luma-cast-backend-common-0.1.0-1.luma.1.fc44.noarch.rpm             # otherwise add luma-cast too
rpm-ostree db list $(rpm-ostree status --json | jq -r '.deployments[0].checksum') luma-cast luma-cast-googlecast luma-cast-backend-common
```

After rebooting:

```sh
systemctl --user daemon-reload
gdbus introspect --session -d org.projectluma.Cast1 -o /org/projectluma/Cast1 | head -3   # starts the service
```

## 2. Google Cast: find, mirror, change, stop

| # | Do | Expect |
| --- | --- | --- |
| 1 | `luma-cast list --wait 6` | Every Chromecast/Google TV in the room, by the name the room gives it. No speaker groups, no audio-only speakers. The VIZIO TVs appear **once each**, not once per protocol |
| 2 | `luma-cast start "Buzz Room TV" --mode screen --audio receiver --wait` | Within about 3 s the TV shows the ThinkPad's screen, letterboxed to the TV's shape. No code prompt (Google Cast never asks). The terminal shows `streaming` |
| 3 | Move a window and type in a text editor while watching the TV | Motion is smooth. Typing appears on the TV well under half a second later |
| 4 | Play a YouTube video in the browser | The sound comes from the TV, not the laptop. In the sound menu, the output is named after the TV |
| 5 | In a second terminal: `luma-cast status`, then `journalctl --user -t luma-cast -b \| grep "Video encoder"` | `status` shows `Codec h264` and `HardwareEncoding true` (VA-API on Lunar Lake), the frame rate, and the round trip in `Stats`. The journal line names the encoder and why, e.g. `Video encoder for Buzz Room TV: vah264lpenc (hardware): hardware H264 encoder works…`. If it says `software fallback`, the `Skipped:` part gives the reason for each VA-API encoder (for example `element not installed (VA-API plugin or driver missing)` or `trial encode failed …`). Copy that line into your report |
| 6 | `luma-cast change --mode app --app-id org.gnome.TextEditor` | The TV switches to only Text Editor on the wallpaper **without** the Cast screen reappearing (no reconnect) |
| 7 | `luma-cast change --mode extend` | The TV becomes a second screen to the right of the laptop, and windows can be dragged onto it |
| 8 | Lock the laptop (Super+L) | The cast ends and the TV returns to its idle screen. `journalctl --user -t luma-cast -n 5` shows `ended: locked` |
| 9 | Start again, `--optimize receiver` | The laptop display changes to the TV's shape. `luma-cast stop` puts it back exactly as before |
| 10 | Start again, then run `pkill -KILL -f '^/usr/bin/python3 /usr/libexec/luma-cast-service'` | The laptop display returns to normal within a few seconds (crash guard). The TV stops within about 15 s |
| 11 | Start again, then turn the TV off at the wall | Within about 15 s the cast ends with "The connection to Buzz Room TV was lost." |

Repeat steps 1–3 with a VIZIO TV (Google Cast built in).

## 3. What to send back

```sh
journalctl --user -t luma-cast -t luma-cast-googlecast --since "-30 min" > ~/luma-cast-owner-$(date +%F).txt
luma-cast status >> ~/luma-cast-owner-$(date +%F).txt 2>&1
```

Also report, in a sentence each: the delay you noticed at step 3, whether the
sound stayed in sync at step 4, and any step that did not match its expectation.

## Known limits of this build

- **Device authentication** is checked against Google's Cast root and CRL, as
  Chrome does. Before this test, the real device path has never run. A
  receiver whose certificate chain is refused ends with "Casting to … stopped
  unexpectedly." The journal then says `device authentication` and the reason.
- **Receiver limits:** the backend reports 1920×1080 at 30 fps and 0.3–10 Mbit/s
  before the ANSWER arrives. A 4K Google TV is still sent 1080p30.
- **Media casting** (`CastMedia`, apps casting a video URL) is not built for
  Google Cast yet. The TV is listed for screen casting only.
- **Sender binary provenance:** `luma-cast-googlecast-sender` is compiled from
  Open Screen a904f5b8 and the source revisions its DEPS pins, with Fedora's
  clang, lld and compiler-rt (gn built from Open Screen's pinned revision), on
  x86_64 and aarch64. No prebuilt compiler or sysroot is downloaded. The
  sources are still fetched at build time rather than vendored in a tarball.
- **AirPlay** is a separate package held for counsel. It is not part of this test.

## Uninstall

```sh
rpm-ostree override reset luma-cast        # if replaced
rpm-ostree uninstall luma-cast-googlecast
```
