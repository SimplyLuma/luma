# luma-cast-roku

Roku backend for Luma Cast (ADR-060 receiver-app route). Bus name
`org.projectluma.Cast1.Backend.Roku`, protocol `roku`, contract
docs/architecture/luma-cast-backends.md.

- Discovery: SSDP `ST: roku:ecp`, then `GET :8060/query/device-info` from the
  address that answered. Endpoints carry `sources: ["receiver-app"]` (never `app`,
  which means "share one window") and `identifiers` (`mac:`, `uuid:`,
  `serial:<vendor>/<serial>`), the same values the DIAL backend reports for a Roku.
- Probe: `GET /query/apps`. The Luma receiver channel is the developer channel
  `dev` or an app named Luma/Beam (`ecp.LUMA_CHANNEL_IDS`, `ecp.LUMA_APP_NAME`).
  `modes` is `["mirror"]` only when it is installed. In ECP Limited mode the Roku
  answers 403: `ready` false, `reason` `refused`, and a message asking for
  Settings > System > Advanced system settings > Control by mobile apps > Permissive.
- Connect: `POST /launch/<channel>?sender=…&session=…` (plus `receiver-params`).
  Stop presses Home only while the Luma channel is the active app.
  The stream itself goes over Beam; `StartStream` is not supported here.

`luma-cast-roku --list [--probe]` prints the Rokus on the network as JSON lines
using GETs only. Tests: `python3 -m pytest tests/test_roku.py` (fake Roku on 127.0.0.1,
recorded answers in tests/fixtures).
