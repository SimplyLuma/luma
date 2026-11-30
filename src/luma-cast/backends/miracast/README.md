# luma-cast-miracast

The Miracast backend for Luma Cast ([ADR-034](../../../../docs/decisions/034-luma-cast.md)):
Wi-Fi Display over **Wi-Fi Direct** (protocol `miracast`) and **Miracast over
Infrastructure**, MS-MICE (protocol `ms-mice`). It implements
`org.projectluma.Cast1.Backend` as documented in
[luma-cast-backends.md](../../../../docs/architecture/luma-cast-backends.md).

License: **GPL-3.0-or-later**. It is built on the Wi-Fi Display stack of
[GNOME Network Displays](https://gitlab.gnome.org/GNOME/gnome-network-displays),
vendored in [`gnd/`](gnd/README.md) with the changes listed in
[`gnd/MODIFICATIONS.md`](gnd/MODIFICATIONS.md). It is a separate executable
and a separate RPM; the MPL-2.0 core talks to it only over D-Bus and the LCF1
frame socket and never links it.

## How it works

| | |
| --- | --- |
| Wi-Fi Direct discovery | NetworkManager's Wi-Fi P2P device (`p2p-dev-*`) `StartFind`; a peer is an endpoint only when its WFD IE says it is a display sink. Id `p2p:<device address>` |
| MS-MICE discovery | Avahi `_display._tcp`. Id `mice:<name>` |
| Endpoint | `wifi-direct` true for P2P (the core shows **Connects directly**), `busy` from the WFD IE, `signal` in dBm, `mac-addresses` including the WFD alternative MAC so a TV seen over Cast or AirPlay merges into one device. Miracast is real-time mirroring, so `latency-class` stays `realtime` |
| Connect (P2P) | NetworkManager activates a Wi-Fi P2P connection with push-button pairing (WPS PIN needs NetworkManager 1.60; the BE200 laptops run 1.56 today). After 2.5 s without a link the backend emits a `confirm` prompt ("accept on the TV"). The receiver opens RTSP to TCP 7236 |
| Connect (MS-MICE) | TCP 7250 `SOURCE_READY` carrying the sender name, then the receiver opens RTSP |
| Capabilities | After M3 the receiver's formats go to the core as `Connected` (H.264 profiles and level, CEA/VESA/HH modes, AAC or LPCM); `StartStream` sends M4 with the format the core encodes |
| Stream | `fd` transport: the core's H.264 access units (and AAC, or PCM encoded to AAC here) are muxed into MPEG-TS over RTP. `pipewire` transport: the stack encodes itself. `wfd_idr_request` becomes `KeyframeRequested`; M16 keep-alives feed a 70-second watchdog; RTCP receiver reports feed `Stats` |
| Wi-Fi Direct availability | `Capabilities` carries `wifi-direct-available` and `wifi-direct-reason` (`no-p2p-device`, `wifi-disabled`, `wifi-direct-busy` for a running hotspot, `no-networkmanager`), updated live |

The `allow-wifi-direct` GSetting is applied by the core: it passes
`wifi-direct: false` to `StartDiscovery`, and the backend then reports no P2P
endpoints.

## Beam routes

The backend answers only the luma-cast core, so luma-nearbyd reaches it through
the core: the package installs the routes `miracast` and `ms-mice`
(`data/*.route`), each served by `luma_cast_backend.coreroute` from
luma-cast-backend-common (docs/architecture/luma-cast-backends.md section 2b).

## End codes

| NetworkManager, MS-MICE or RTSP event | Code |
| --- | --- |
| Wi-Fi off, no P2P device, P2P device removed or unmanaged, NetworkManager not running | `wifi-direct-disabled` |
| Hotspot active, another P2P connection active, supplicant could not form a group | `wifi-direct-busy` |
| Peer not found, pairing timed out, no DHCP lease on the group, TCP 7250 refused or timed out, no RTSP from the receiver in 30 s (MS-MICE) or 90 s (P2P), no PLAY within 20 s | `no-answer` |
| A PIN was entered and pairing failed | `code-rejected` |
| The receiver ended pairing or tore down before playing | `declined` |
| Link, RTSP or keep-alive lost while streaming | `lost-connection` |
| Receiver `TEARDOWN` (including M8 to the stream URL, which gst-rtsp-server answers with 460) | clean end |
| A media URL was requested | `unsupported-source` |

## Environment (tests and diagnostics)

| Variable | Meaning |
| --- | --- |
| `LUMA_CAST_DEBUG=1` | Debug logs for this backend, the GND stack, RTSP and the muxer |
| `LUMA_CAST_MIRACAST_STATIC_MICE="Name=IP;…"` | Add MS-MICE endpoints without mDNS |
| `LUMA_CAST_MIRACAST_DIRECT_ENDPOINT=1` | Add `direct:rtsp`, a plain RTSP endpoint a test sink connects to |
| `LUMA_CAST_MIRACAST_NO_AVAHI=1` | No mDNS |
| `LUMA_CAST_MIRACAST_NO_IDLE_EXIT=1` | Do not exit after 30 s idle |
| `LUMA_CAST_MIRACAST_ALLOW_ANY_CALLER=1` | Accept calls from any bus client (tests only) |

`luma-cast-miracast --list` prints receivers as JSON lines and exits.

## Tests

- `tests/wfd_test_sink.py`: a Wi-Fi Display sink (M1–M8, M16, IDR request,
  MS-MICE `SOURCE_READY` receiver) that decodes the stream and checks every
  frame against the shared test pattern for latency and pixel correctness.
- `tests/fake_core.py`: a stand-in for the core that drives discovery,
  `Connect`, `StartStream` and `Stop`.
- The owner and CI procedures, including Wi-Fi Direct between two
  `mac80211_hwsim` radios, are in
  [`docs/os/luma-cast-miracast-test-plan.md`](../../../../docs/os/luma-cast-miracast-test-plan.md).
