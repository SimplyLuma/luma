# ADR-061: Continuity Camera

- **Status:** Accepted
- **Date:** 2026-11-27
- **Owner:** Project Luma
- **Review basis:** ADR-054 (Connect Sync: keys, zones, transport), ADR-055 §5 (per-device records sealed to members), ADR-021 (`luma-media/1`), `src/luma-continuity/luma_continuity/companion_media.py`, PipeWire `pipewiresink` (`mode=provide`, `stream-properties`), the xdg camera portal, v4l2loopback 0.13
- **Revisit trigger:** the ADR-054 §6a peer lane (`luma-sync-net`) shipping; v4l2loopback entering the Luma kernel; a browser or call app that reads only V4L2 becoming common on Luma
- **Extends:** ADR-054, ADR-055

## User problem

A phone or tablet has a better camera than most laptops, and the computer next to it has none, a poor one, or one facing the wrong way. The person wants to pick "Surface Camera" in a video call, in the browser or in Snapshot, the way they pick a webcam, without pairing anything: both devices are already theirs.

## Decision

1. **A camera zone in Connect Sync.** `luma-connect-sync` keeps a `camera` zone (`camera.py`) with two kinds of record. Each is sealed under a fresh content key HPKE-wrapped to its readers' X25519 keys from the signed member list (as Continue's sessions are), and signed with the writer's identity key.
   - `offer.<device>`: the device's cameras (PipeWire node, name, facing), its LAN addresses and its TLS certificate. Readers: every other Computer and Handheld member, never a TV. Thirty-minute lifetime, renewed while the device offers. Handhelds offer by default; any other device offers when the person turns it on (`SetCameraOffer`).
   - `ask.<computer>.<device>`: a computer asks that device for one camera: a session ID, the computer's addresses and port, and a certificate made for this one session. Readers: the device and the computer. It must be answered within 60 seconds. The stream runs while the record exists; deleting it stops the stream.
   A record is read only when its name is its writer's, the writer is a current member, the signature holds and it has not expired.
2. **Waking, not polling.** Writing the ask moves the account's change sequence, and the device's Hub long-poll wakes its cycle. The Hub sees that an opaque zone changed and nothing else: no camera, address, certificate or who asked whom.
3. **Media: `luma-media/1` over mutual pinned TLS 1.3.** The computer listens for one connection. The handheld dials it. Each side trusts exactly the certificate the other put in its sealed record, so no CA or hostname is involved, and a certificate never leaves the E2EE records. The wire format is ADR-021's (JSON header frame, then `type/pts_us/length` packets). `camera_media.py` keeps a small copy of it, so Sync doesn't depend on the Android companion daemon. pts_us is the capture time on the sender's clock, which also measures the delay.
4. **Sender.** `pipewiresrc` (the libcamera node) → at most 1280x720 at 30 fps → H.264. Encoders in order: `v4l2h264enc` (hardware: Qualcomm Iris, Rockchip, Raspberry Pi), `openh264enc`, `x264enc`. No B-frames, one IDR a second, SPS/PPS in-band before every IDR, 4 Mbit/s. While it streams, the handheld shows a notification that its camera is in use.
5. **Receiver: a PipeWire camera node.** `appsrc` → `h264parse` → `vah264dec`/`openh264dec`/`avdec_h264` → `pipewiresink mode=provide` with `media.class=Video/Source`, `media.role=Camera`, `node.description="<device> Camera"`. PipeWire is how Luma's apps reach a camera: the camera portal (so every Flatpak), Firefox and Chromium with PipeWire camera support, Snapshot, OBS and GStreamer apps all list it without anything installed.
6. **V4L2-only apps: v4l2loopback in the image, not a per-user install.** An app that opens `/dev/video*` directly needs a kernel module. Building it into the image means `v4l2loopback` from the Luma kernel build (signed with the kernel), one device made at boot by `modules-load.d` and `modprobe.d` (`exclusive_caps=1 card_label="Continuity Camera"`), owned by a small system unit. That unit links the active session's camera node to the device with `pipewiresrc ! v4l2sink`, only while a stream runs. A per-user DKMS or akmod build would break Secure Boot and every kernel update, so Luma doesn't use one. Until the module ships, the PipeWire node is the whole feature, and V4L2-only apps don't list the camera.
7. **Process model.** Media never runs inside `luma-connect-syncd`. The service starts `python3 -m luma_connect_sync.camera_media receive|send` per stream and ends it when the ask goes away. Service shutdown ends every stream.
8. **API.** `org.projectluma.ConnectSync1` gains `ListCameras`, `UseCamera(device, camera)`, `StopCamera(device)`, `SetCameraOffer(on)` and the `CamerasChanged` signal. Only the Shell and Settings may call them (TRUSTED_ONLY). Quick Settings ("Use Surface as camera") and Settings › Connect › Cameras are the UI. Until they land, `python3 -m luma_connect_sync.camera list|use|offer` drives the same code.

## Alternatives rejected

- **Reuse `luma-continuity` media sessions directly.** Its pairing is Android-only, and its daemon doesn't run on Luma handhelds. Sync already holds the account's devices and keys.
- **Wait for the peer lane (iroh, ADR-054 §6a).** The records already give both ends each other's pinned certificate and addresses. When the peer lane ships, the media moves onto it, and the zone and API stay as they are.
- **The handheld listens.** The computer is where the person acts, so it opens a short-lived, single-use listener only while it waits.

## Tradeoffs

- LAN only until the peer lane brings NAT traversal and relay.
- H.264 only. The Fedora base ships no H.264 decoder, so a computer without OpenH264 or VA-API H.264 can't decode it and gets `camera_unavailable`. Luma turns OpenH264 on by default.
- No audio. The computer's own microphone stays the call's microphone.
