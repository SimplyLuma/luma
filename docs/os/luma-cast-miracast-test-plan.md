# Luma Cast: Miracast owner test plan

For a hands-on test on the ThinkPad X1 2-in-1 Gen 10 (Intel BE200), with real Miracast
receivers. About 15 minutes. Agents never connect to real receivers; this is
the part only a person can do.

## What the laptop can do (checked read-only, 2026-09-15)

- `iw list`: the BE200 supports **P2P-client, P2P-GO and P2P-device**, and
  `#{ managed } <= 2, #{ P2P-client, P2P-GO } <= 1, #channels <= 2`. So it can
  stay on the office Wi-Fi **and** run a Wi-Fi Direct link at the same time,
  even on a different channel.
- NetworkManager 1.56.1 created `p2p-dev-wlp0s20f3`. Wi-Fi Direct pairing is
  **push-button only** until NetworkManager 1.60 (receivers that insist on a
  PIN will fail with a clear journal message).
- A hotspot on the laptop blocks Wi-Fi Direct (the adapter allows AP or P2P,
  not both).

## Before you start

1. Install the held RPMs (from `pipeline/incoming/luma-cast-miracast-<date>`)
   with the luma-cast core: `luma-cast`, `luma-cast-miracast`,
   `luma-cast-dlna`, `luma-cast-backend-common`.
2. In one terminal, follow the logs:
   `journalctl --user -f -u luma-cast.service -u luma-cast-backend-miracast.service`
   (add `LUMA_CAST_DEBUG=1` to the units with `systemctl --user edit` for RTSP
   detail).
3. On the TV: open its **Screen Mirroring / Miracast** input so it is visible.

## Tests

| # | Do | Expect |
| --- | --- | --- |
| 1 | `luma-cast list` with the TV's mirroring screen open | The TV appears once, marked **Connects directly** (`direct: true`); `higher-delay` false. A TV that also does AirPlay or Google Cast is still one entry |
| 2 | `luma-cast start "<TV name>" --mode screen` | Within about 10 s the TV may ask to accept: accept it. The laptop screen appears on the TV; the office Wi-Fi stays connected (`nmcli device` shows `wlp0s20f3` still connected) |
| 3 | Move a window around, play a video | Motion is smooth; delay about 0.1–0.3 s; sound plays on the TV |
| 4 | `luma-cast stop` | The TV returns to its mirroring screen within 2 s; `p2p-dev-wlp0s20f3` goes back to disconnected |
| 5 | Start again, then press the TV remote's back/disconnect | The cast ends **without** an error message (journal: "the receiver sent TEARDOWN", ended cleanly) |
| 6 | Start again, then decline on the TV (or ignore the prompt) | Luma says the TV didn't answer (`no-answer`) after at most 90 s |
| 7 | Settings: turn off **Allow casting to devices that need Wi-Fi Direct** (`gsettings set org.projectluma.cast allow-wifi-direct false`), then `luma-cast list` | Wi-Fi Direct-only receivers disappear; `WifiDirectAvailable` is false. Turn it back on |
| 8 | Quick Settings: turn Wi-Fi off, `luma-cast start "<TV name>"` | Ends with the Wi-Fi Direct is off message (`wifi-direct-disabled`). Turn Wi-Fi on |
| 9 | If a Windows PC or Surface Hub on the office network offers **Project to this PC** / Miracast over infrastructure: `luma-cast list` | It appears without `direct` (MS-MICE); casting to it works without Wi-Fi Direct |
| 10 | While casting over Wi-Fi Direct, run `ping -c 20 1.1.1.1` | Internet keeps working (a few slower replies while the radio shares channels are normal) |

## If something fails

Save `journalctl --user -b -u 'luma-cast*' > ~/luma-cast-miracast-$(date +%H%M).txt`
and `nmcli -f all device show p2p-dev-wlp0s20f3` and send both. The end code
and the NetworkManager reason in the backend's "ended with …" line say where
it stopped (pairing, DHCP, RTSP capability exchange, or streaming).

## What was verified without real receivers

- Wi-Fi Direct end to end between two `mac80211_hwsim` radios in a Fedora 44
  VM: NetworkManager push-button GO negotiation, group formation, DHCP, RTSP
  M1–M7, H.264 decoded by a WFD test sink (median 125 ms glass-to-decode on
  the test pattern, every checked frame correct), receiver TEARDOWN as a clean
  end, and pairing timeout reported as `no-answer`.
- MS-MICE (TCP 7250 `SOURCE_READY` with the sender name, then RTSP) and plain
  RTSP against the same test sink: 1080p and 720p, median 110–120 ms, IDR
  request answered, clean stop, refused connection reported as `no-answer`.
- Not verified: real TVs and dongles (vendor RTSP quirks, HDCP requests, PIN
  pairing), sound on a real receiver, the BE200's channel sharing.
