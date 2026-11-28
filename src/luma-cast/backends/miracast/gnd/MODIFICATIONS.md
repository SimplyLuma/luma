# Modifications to the vendored GNOME Network Displays sources

Base: GNOME Network Displays `8c6a4de2e0944db414bc7a54a35785773622f36d`
(`0.98.0-4-g8c6a4de`). License of every file: GPL-3.0-or-later, unchanged.
Each change is marked with a `Luma:` comment in the source. Modified by the
Project Luma contributors, 2026-09-15.

Files taken unchanged: `nd-provider.{c,h}`, `nd-wfd-mice-provider.h`,
`nd-wfd-p2p-provider.{c,h}`, `wfd/wfd-audio-codec.{c,h}`, `wfd/wfd-media.{c,h}`,
`wfd/wfd-params.{c,h}`, `wfd/wfd-resolution.{c,h}`, `wfd/wfd-server.{c,h}`,
`wfd/wfd-session-pool.{c,h}`, `wfd/wfd-video-codec.h`, `COPYING`.

## Build and dependencies

- `meson.build` is Luma's own: it builds only these sources into a static
  library for `luma-cast-miracast` (no GTK application, daemon or portal).
- **GTK removed.** `nd-sink`, `nd-dummy-wfd-sink`, `nd-wfd-mice-sink` and
  `nd-wfd-p2p-sink` exposed the `missing-video-codec` and
  `missing-audio-codec` properties as `GtkStringList`; they are now `GStrv`
  (`G_TYPE_STRV`) with the same names and meaning.
- `nd-uri-helpers`: `nd_uri_helpers_uri_to_sink()` removed. It referenced the
  Chromecast sinks, which are not vendored, and the backend never recreates
  sinks from URIs.
- `data/P2P-WiFi-Display.xml` renamed to `data/Luma-WiFi-Display.xml` (zone
  `Luma-WiFi-Display`, with Luma's description), so the package can be
  installed next to GNOME Network Displays.

## Behaviour

- `nd-firewalld`: D-Bus calls no longer request interactive polkit
  authorization (backends never show UI). `nd-wfd-p2p-sink` continues without
  the firewall zone instead of failing when firewalld refuses or is absent.
- `nd-wfd-mice-provider`: keeps every mDNS TXT record (for example
  `container_id`) and the host name on the sink for device merging; resolver
  callbacks use `g_signal_connect_object()` because a resolver may outlive the
  provider; the upstream stub listener on TCP 7250 (which only read and logged
  one buffer) is removed.
- `nd-wfd-mice-sink`:
  - new `friendly-name` property: the sender name sent in `SOURCE_READY`
    (defaults to the host name as upstream);
  - new `error` property with the reason for the last error state;
  - `SOURCE_READY` is sent with an asynchronous connect and write with a
    10-second timeout; upstream connected and wrote synchronously on the main
    thread and could not report failures;
  - `nd_wfd_mice_sink_set_details()`, `_get_hostname()`,
    `_get_txt_records()` and `_get_server()` accessors;
  - the construct-only `signalling-client` property no longer replaces the
    client created in `init` with NULL (a NULL dereference when starting a
    stream), and a client is created on demand.
- `nd-wfd-p2p-sink`:
  - new `wps-method` property (NetworkManager `NMSettingWirelessSecurityWpsMethod`
    flags) and `wps-pin` property (PIN-display pairing, NetworkManager 1.60+),
    applied to the P2P connection when libnm supports them;
  - new `error` property; accessors for the NetworkManager device, the peer
    and the RTSP server once activation has started.
- `nd-dummy-wfd-sink`: `nd_dummy_wfd_sink_get_server()` accessor (used by the
  backend's direct RTSP test endpoint).
- `wfd/wfd-client`:
  - `wfd_client_set_wait_for_start()`: after the M3 capability exchange the
    client emits the new `sink-params` signal and waits for
    `wfd_client_start_stream()` with the format the core will send, then sends
    M4 and triggers SETUP;
  - `wfd_client_update_stream()`: M4 renegotiation while streaming, answered
    by the new `stream-updated` signal;
  - new `idr-request` signal when the sink sends `wfd_idr_request`;
  - a chosen resolution and audio codec are kept instead of being re-derived;
  - `wfd_client_get_last_response_time()` for the keep-alive watchdog and
    `wfd_client_is_wfd()`.
- `wfd/wfd-media-factory`:
  - encoded input: a source element marked with the object data key declared
    in `wfd-media-factory.h` already produces H.264 access units (or AAC-LC)
    from the luma-cast core, so the factory only parses and muxes it, with no
    scaler or encoder;
  - AAC encoder chosen by availability; encoder lookup split into
    `wfd_media_factory_have_h264_encoder()`;
  - a failed SETUP returns an error instead of aborting the process, and an
    unexpected encoder selection is a warning instead of an assertion.
- `wfd/wfd-video-codec.c`: corrected the WFD resolution tables (CEA bit 5
  width 1280 not 1290, bit 16 1080p24, VESA bit 25 60 Hz, VESA bit 29
  1920x1200p60) and widened a 16-bit field that dropped the CEA 4K modes.

Changes that are not specific to Luma (the MS-MICE NULL client, the resolution
tables, the asynchronous `SOURCE_READY`, the resolver lifetime) are candidates
for upstream merge requests.
