# luma-cast-dial

DIAL backend for Luma Cast (ADR-060 receiver-app route): Fire TV and other DIAL
2.x receivers. Bus name `org.projectluma.Cast1.Backend.DIAL`, protocol `dial`,
contract docs/architecture/luma-cast-backends.md.

- Discovery: SSDP `ST: urn:dial-multiscreen-org:service:dial:1`, the `LOCATION`
  description and its `Application-URL` header (both must be on the address that
  answered). Endpoints carry `sources: ["receiver-app"]` and `identifiers`
  (`mac:` from the SSDP `WAKEUP` header, `uuid:`; `serial:` only for Rokus, whose
  identifiers match the Roku backend's so the core merges the two).
- Probe: `GET <Application-URL>/LumaBeam` (`dial.LUMA_APP`) with
  `Origin: https://projectluma.org` (`dial.ORIGIN`); 404 means not installed.
  `modes` is `["mirror"]` only when the Luma receiver app is installed.
- Connect: `POST` to the app resource with the launch parameters as the body;
  stop `DELETE`s the run link the receiver returned. The stream itself goes over
  Beam; `StartStream` is not supported here.

`luma-cast-dial --list [--probe]` prints DIAL receivers as JSON lines using GETs
only. Tests: `python3 -m pytest tests/test_dial.py` (fake receiver on 127.0.0.1,
recorded answers in tests/fixtures).
