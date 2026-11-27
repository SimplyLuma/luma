# luma-cast-dlna

The DLNA fallback backend for Luma Cast ([ADR-034](../../../../docs/decisions/034-luma-cast.md)).
It implements `org.projectluma.Cast1.Backend` as documented in
[luma-cast-backends.md](../../../../docs/architecture/luma-cast-backends.md).

License: MPL-2.0. No third-party code. `gmrender-resurrect` (GPL-2.0) is used
only as a separate test receiver in CI and is never linked or shipped.

## What it does

| | |
| --- | --- |
| Discovery | SSDP `M-SEARCH` for `MediaRenderer:1` and `AVTransport:1` while a person has the menu open, plus `NOTIFY` alive/byebye. Endpoints expire after the renderer's `max-age` plus 60 s |
| Endpoint | `protocol` `dlna`, `unique-id` the UDN, `high-latency` true and `latency-class` `high`, `wifi-direct` false. Renderers that list no MPEG-TS video get `sources` `["media"]` only |
| Screen | The core's H.264 (and AAC or PCM) frames arrive over the `fd` transport and are muxed to MPEG-TS, served on `http://<local address>:<random port>/luma-cast/<random token>.ts`. The renderer is told to play it with `SetAVTransportURI` and `Play`. Several seconds of delay are normal for DLNA; the core ranks DLNA below every other protocol |
| Media | `LoadMedia` maps to `SetAVTransportURI`/`Play`/`Seek`; `MediaControl` to `Play`, `Pause`, `Stop`, `Seek` and `RenderingControl.SetVolume`; `MediaStatus` comes from polling `GetTransportInfo` and `GetPositionInfo` once a second |
| Pairing | None. `SubmitAuth` is refused |

## End codes

| Situation | Code |
| --- | --- |
| Description unreachable when connecting, or Play accepted but the stream never fetched within 25 s | `no-answer` |
| UPnP errors 714, 715, 716 (format not supported), or a renderer without MPEG-TS video asked for a screen | `unsupported-source` |
| Three status queries in a row fail, or the renderer stops fetching for 15 s | `lost-connection` |
| The renderer stops on its own (transport `STOPPED` after `PLAYING`) | clean end |

## Guards

Everything a renderer sends is untrusted:

- The description `LOCATION` must be on the address that answered SSDP;
  control URLs must be plain `http` on the same host; redirects are not followed.
- Documents are capped at 512 KiB and XML with a DTD is refused.
- The stream URL carries a 144-bit random token and only the renderer's address
  may fetch it; everything else gets 403 or 404.

## Environment (tests and diagnostics)

| Variable | Meaning |
| --- | --- |
| `LUMA_CAST_DEBUG=1` | Debug logs (SOAP timings, HTTP requests) |
| `LUMA_CAST_DLNA_STATIC_LOCATIONS` | `;`-separated description URLs to add without SSDP |
| `LUMA_CAST_DLNA_NO_SSDP=1` | Do not send or listen for SSDP |
| `LUMA_CAST_DLNA_NO_IDLE_EXIT=1` | Do not exit after 30 s without discovery or sessions |
| `LUMA_CAST_BACKEND_ALLOW_ANY_CALLER=1` | Accept calls from any bus client (tests only) |

`/usr/libexec/luma-cast/luma-cast-dlna --list` prints the renderers on the
network as JSON lines and exits; it never connects to one.

## Tests

- `tests/test_dlna.py`: unit tests (SSDP parsing, description parsing and URL
  guards, SOAP envelopes and faults, time and DIDL-Lite formatting).
- `tests/drive.py`: a stand-in for the core that runs `list`, `stream` and
  `media` scenarios against a real renderer; used with gmrender-resurrect in an
  isolated network namespace (see `docs/os/luma-cast-miracast-test-plan.md`).
