# Provenance review: AirDrop bridge (experimental)

Reviewed 2026-11-29 for ADR-059 §6. Verdict: **passes for an experimental package that is not in any image**.
It needs AWDL-capable Wi-Fi, which no reachable Luma device has today (below), so it is untested end to end.

## Upstream

| Component | Origin | Revision | Licence |
|---|---|---|---|
| OpenDrop | github.com/seemoo-lab/opendrop (TU Darmstadt SEEMOO) | 11fe7ba7861093b302bc0637e8cb10adf2d29337 (2026-08-17) | GPL-3.0 |
| OWL (Open Wireless Link, AWDL) | github.com/seemoo-lab/owl | 0ee3263f944ea721c355f826aa90d636d012a512 (2026-10-12) | GPL-3.0 (COPYING) |

Both come out of published academic work (Stute et al., USENIX Security 2019 / MobiCom 2018) that reverse
engineered AWDL and AirDrop from observation. Neither contains Apple source code.

## Apple certificates and keys

- OpenDrop ships Apple's **public** root CA certificate (`apple_root_ca.pem`), used to check the sender record a
  peer presents. That is public material, distributed by Apple for verification.
- Contact verification needs a sender record signed by Apple for an Apple ID. Linux cannot obtain one without
  Apple's private keys and an Apple account flow, so Luma never sends one and never replays one taken from an Apple
  device. Consequence: the bridge works in **Everyone mode only**; Apple devices see Luma as an unverified sender,
  and every incoming AirDrop offer is unverified (the host asks first, as for every bridge).
- No Apple private keys, device identities or confidential material are used or shipped. The bridge generates its
  own self-signed TLS identity per install.

## Licence consequence

GPL-3.0 code in a separate process behind bridge/1, as for Quick Share. The OWL helper needs CAP_NET_ADMIN and
`AF_NETLINK AF_PACKET`, granted only to its own unit (docs/nearby/bridges.md).

## Hardware gate

OWL needs a Wi-Fi interface in **active monitor mode with frame injection** on channel 6/44/149 while the host keeps
its normal link. Checked 2026-11-29:

| Device | Wi-Fi | Driver | Monitor | Active monitor (`ACTIVE_MONITOR`) | AWDL |
|---|---|---|---|---|---|
| Raspberry Pi 5 | BCM43455 SDIO | brcmfmac | no | no | no (needs the unmerged brcmfmac AWDL series) |
| Dell XPS 14 | Intel CNVi Wi-Fi (Panther Lake) | iwlwifi | yes | no | no |
| luma-build | Intel AX210 | iwlwifi | yes | no | no |
| Surface Pro 12" | Qualcomm (Snapdragon X) | not checked: unreachable on 2026-11-29 | | | unknown |

No reachable Luma device can run OWL. A known-good path is a USB adapter with mt76 active monitor (e.g. MT7612U)
or the MT7925 named in the ADR, once verified.
