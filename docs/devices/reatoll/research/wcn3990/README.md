<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 WLAN DSP Firmware — Reviewable Source Documentation

> **Project**: Luma phone (Realme 6 Pro, SM7125, codename `reatoll`)
> **Target**: WCN3990 WLAN DSP firmware (`wlanmdsp.mbn`)
> **Purpose**: Reviewable source code documentation for binary firmware blobs
>
> **IMPORTANT**: This is **documentation only**. The firmware is PAS-locked
> (Production Authentication Signature) and signed with Qualcomm test keys.
> Custom builds **cannot** be loaded on production devices. This documentation
> is derived entirely from binary analysis and open-source kernel driver
> sources — no proprietary Qualcomm source code was used.

---

## Deliverables

| File | Description | Size |
|------|-------------|------|
| [`WLAN_ARCHITECTURE.md`](WLAN_ARCHITECTURE.md) | Deep architectural documentation — memory map, QuRT dependencies, QMI/WMI/HTT protocols, subsystem inventory, boot flow | ~44 KB |
| [`QMI_WLAN_SERVICE.md`](QMI_WLAN_SERVICE.md) | QMI WLAN service (WLFW) — service ID, message ID table, TLV structures, indication/response patterns | ~21 KB |
| [`symbol_map.md`](symbol_map.md) | Annotated symbol table — all 230 symbols categorized with descriptions and cross-references | ~26 KB |
| [`kernel_interface.md`](kernel_interface.md) | Kernel driver interface — ath10k_snoc communication, firmware loading sequence, board data, regulatory | ~25 KB |
| [`src/qmi_wlan.h`](src/qmi_wlan.h) | Clean-room QMI WLAN service header — message IDs, TLV structures | ~22 KB |
| [`src/wmi.h`](src/wmi.h) | Clean-room WMI command definitions — command groups, event IDs, structures | ~34 KB |
| [`src/htt.h`](src/htt.h) | Clean-room HTT transport definitions — message types, TX/RX descriptors | ~19 KB |

---

## Quick Reference

### Firmware Identity

| Property | Value |
|----------|-------|
| File | `wlanmdsp.mbn` (3,725,044 bytes) |
| Architecture | Hexagon QDSP6 (EM_QDSP6) |
| OS | QuRT RTOS (dynamically linked against `CORE_USER.so`) |
| Entry point | `0xb0000000` |
| Firmware version | `WLAN.HL.2.0-01387-QCAHLSWMTPLZ-1` |
| Image variant | `QCAHLAWPDLQ` |
| Signature | X.509 test certificates (Qualcomm SecTools) |

### Protocol Stack

```
Host (Linux kernel ath10k_snoc)                    Target (WCN3990 firmware)
┌─────────────────────────┐                        ┌─────────────────────────┐
│  QMI WLFW (QRTR)        │◄──────── QRTR ────────►│  QMI CSI server         │
│  Service ID: 0x45       │                        │  (wls_*.c)              │
│  Control: boot, config  │                        │                         │
├─────────────────────────┤                        ├─────────────────────────┤
│  WMI (HTC over CE2/CE3) │◄─────── CE pipes ─────►│  WMI service            │
│  Control plane          │                        │  (wlan_wmi.c, wmi_svc.c)│
│  Commands & events      │                        │                         │
├─────────────────────────┤                        ├─────────────────────────┤
│  HTT (HTC over CE4/5/9) │◄─────── CE pipes ─────►│  HTT target             │
│  Data plane             │                        │  (htt_tgt_*.c)          │
│  TX/RX packets          │                        │                         │
└─────────────────────────┘                        └─────────────────────────┘
```

### CE Pipe Map

| CE | Direction | Purpose |
|----|-----------|---------|
| CE0 | host→target | HTC control |
| CE1 | target→host | HTT + HTC control |
| CE2 | target→host | **WMI events** |
| CE3 | host→target | **WMI commands** |
| CE4 | host→target | **HTT TX** (polled) |
| CE5 | target→host | HTT RX |
| CE7 | bidirectional | CE diagnostic window |
| CE9 | target→host | HTT RX |
| CE10 | target→host | HTT RX |
| CE11 | target→host | **Packet log** |

### QMI WLFW Boot Sequence

```
Host                                    Firmware
  │                                        │
  │── IND_REGISTER_REQ (0x20) ────────────>│
  │── HOST_CAP_REQ (0x34) ────────────────>│
  │── MSA_INFO_REQ (0x2D) ────────────────>│
  │── MSA_READY_REQ (0x2E) ───────────────>│
  │── CAP_REQ (0x24) ─────────────────────>│
  │<── MSA_READY_IND (0x2B) ───────────────│
  │── BDF_DOWNLOAD_REQ (0x25) ────────────>│  (board-2.bin, 6144-byte segments)
  │── CAL_REPORT_REQ (0x26) ──────────────>│
  │<── FW_READY_IND (0x21) ────────────────│  ★ Firmware ready!
  │── WLAN_CFG_REQ (0x23) ────────────────>│  (CE pipe configuration)
  │── WLAN_MODE_REQ (0x22) ───────────────>│  (mission mode)
  │                                        │
  │     (WMI/HTT communication begins)     │
```

---

## Source Data

| Source | Path |
|--------|------|
| Prior analysis report | `<workspace>/wcn3990-firmware-work/reports/WCN3990_FIRMWARE_ANALYSIS_REPORT.md` |
| Firmware blob | `<workspace>/wcn3990-firmware-work/blobs/wlanmdsp.mbn` |
| Symbol extraction tool | `<workspace>/wcn3990-firmware-work/tools/extract_symbols.py` |
| Kernel driver source | `<workspace>/repos/realme-6-pro-linux/src/kernel_realme_sm7125/drivers/net/wireless/ath/ath10k/` |

---

*All documentation is derived from binary analysis of `wlanmdsp.mbn` and the
open-source Linux kernel `ath10k` driver. No proprietary Qualcomm source code
was used. This documentation is for review purposes only and does not
constitute a loadable firmware replacement.*

## Limitations

- The generators are format reconstructions, not universal reproducibility or
  deployability claims. Every `crnv21.bin` payload is zeroed by default;
  capture-specific comparison requires complete local JSON and a local
  reference, not only a BD_ADDR override. `board-2.bin` requires local JSON.
- A skipped comparison is not a byte-identity proof; every attempted mismatch
  exits nonzero. Tag IDs, lengths, headers, and protocol notes may be incomplete.
- Raw donor payloads and direct decompilation-derived source are covered by
  [PROVENANCE-BLOCKED.md](../PROVENANCE-BLOCKED.md). No redistribution or
  hardware-qualification claim is made.
