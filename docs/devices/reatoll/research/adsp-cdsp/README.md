<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# ADSP/CDSP Firmware Analysis — Realme 6 Pro (SM7125, reatoll)

> **CLASSIFICATION: Clean-room documentation.**
> All content in this directory is derived from binary analysis of firmware
> extracted from the device owner's own phone, combined with public GPL-2.0
> kernel source. This is NOT Qualcomm confidential material.
> PAS signing prevents loading custom firmware — this documentation is for
> review and understanding only.

---

## Directory Structure

```
adsp-cdsp-analysis/
├── README.md                    ← This file
├── firmware/
│   ├── adsp/                    ← ADSP firmware (adsp.mdt + adsp.b00..b32)
│   └── cdsp/                    ← CDSP firmware (cdsp.mdt + cdsp.b00..b10)
├── src/
│   ├── adsp_qmi.h              ← Clean-room ADSP QMI/APR service definitions
│   ├── cdsp_qmi.h              ← Clean-room CDSP QMI/fastRPC definitions
│   └── audio_cal.h             ← Clean-room audio calibration UAPI structures
├── docs/
│   ├── SHA256SUMS.txt          ← SHA-256 hashes of all extracted files
│   ├── FIRMWARE_ANALYSIS.md    ← ELF/MDT header analysis and segment layout
│   ├── KERNEL_INTERFACE.md     ← Kernel-side loading mechanism analysis
│   └── ARCHITECTURE.md         ← Overall DSP architecture documentation
└── scripts/                     ← Analysis scripts (reserved)
```

---

## Quick Facts

| Property | ADSP (LPASS) | CDSP (Turing) |
|----------|-------------|---------------|
| **PAS ID** | 1 | **18** (confirmed from atoll.dtsi) |
| **QMI Instance** | 74 | 76 |
| **SMEM ID** | 423 | 601 |
| **SSCTL Instance** | 0x14 | 0x17 |
| **Entry Point** | 0x90b00000 | 0x8ed00000 |
| **Header Size** | 9,340 bytes | 7,580 bytes |
| **Program Headers** | 34 | 12 |
| **Segment Files** | 33 (b00–b32) | 9 (b00–b10, some BSS-only) |
| **Total Size** | ~16.1 MiB | ~3.2 MiB |
| **Core** | Hexagon 692 (QDSP6 V66) | Hexagon 692 (QDSP6 V66) |
| **RTOS** | QuRT | QuRT |
| **Kernel Driver** | `qcom_adsp_pil.c` | `cdsp-loader.c` + `pil-tz-generic` |
| **Primary Function** | Audio DSP + GNSS LOC | Sensor hub (SSC) + fastRPC compute |

---

## Firmware Extraction

Firmware was extracted on 2026-12-24 from the phone's modem partition:

```
Source: /run/msm-firmware-loader/mnt/modem/image/ (on device)
Method: SSH → <internal-host> → phone, tar+scp transfer
Files:  adsp.mdt, adsp.b00–adsp.b32 (34 files)
        cdsp.mdt, cdsp.b00–cdsp.b10 (10 files, b07/b09 missing = BSS-only)
```

See `docs/SHA256SUMS.txt` for file hashes.

---

## Key Findings

### PAS IDs (confirmed from atoll.dtsi)

| Subsystem | PAS ID | Node Name | Firmware |
|-----------|--------|-----------|----------|
| Modem | 4 | — | modem.mdt |
| **ADSP** | **1** | qcom,lpass@62400000 | adsp.mdt |
| **CDSP** | **18** | qcom,turing@8300000 | cdsp.mdt |
| NPU | 23 | qcom,npu@9800000 | npu.mdt |
| Venus | 9 | qcom,venus@aae0000 | venus.mdt |
| IPA_FWS | 15 | — | ipa_fws.mdt |

### ADSP Services (from binary strings + kernel headers)

| Service | APR ID | Description |
|---------|--------|-------------|
| ADSP_CORE | 0x03 | Version, licenses, topology registration, shared memory |
| AFE | 0x04 | Audio Front End — ports, DAIs, clocks, AANC, sidetone |
| ASM | 0x07 | Audio Stream Manager — sessions, streams, codecs |
| ADM | 0x08 | Audio Device Manager — routing, COPP, volume |
| CVS | 0x0A | Core Voice Stream — voice call TX/RX streams |
| CVP | 0x0B | Core Voice Processor — vocproc, volume, dev config |
| LSM | 0x0D | Listen Sound Model — always-on keyword detection |
| USM | 0x0C | Ultrasound Stream Manager |

### ADSP Protection Domains (from .jsn files)

| Domain | File | QMI Instance | Services |
|--------|------|-------------|----------|
| root_pd | adspr.jsn | 74 | tms/servreg |
| sensor_pd | adsps.jsn | 74 | tms/servreg |
| audio_pd | adspua.jsn | 74 | tms/servreg, **avs/audio** |

### CDSP Services (from binary strings)

| Service | Interface | Description |
|---------|-----------|-------------|
| fastRPC | /dev/fastrpc-cdsp | Compute offload (HVX vector unit) |
| SSC | QMI/protobuf | Snapdragon Sensors Core — sensor hub |
| ADSPPM | Internal | Power/clock/bandwidth management |
| QuRT | Internal | RTOS kernel services |
| SSR | GLINK | Subsystem restart notifications |

### CDSP Protection Domain (from cdspr.jsn)

| Domain | File | QMI Instance | Services |
|--------|------|-------------|----------|
| root_pd | cdspr.jsn | 76 | tms/servreg |

---

## Documents

| Document | Description |
|----------|-------------|
| [FIRMWARE_ANALYSIS.md](docs/FIRMWARE_ANALYSIS.md) | ELF/MDT header parsing, segment layout, memory maps |
| [KERNEL_INTERFACE.md](docs/KERNEL_INTERFACE.md) | Kernel loading mechanism (qcom_adsp_pil.c, mdt_loader.c, cdsp-loader.c) |
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Overall DSP architecture, audio call path, service interactions |
| [SHA256SUMS.txt](docs/SHA256SUMS.txt) | SHA-256 hashes of all extracted firmware files |

## Header Files

| Header | Description |
|--------|-------------|
| [adsp_qmi.h](src/adsp_qmi.h) | ADSP QMI/APR service IDs, opcodes, structures |
| [cdsp_qmi.h](src/cdsp_qmi.h) | CDSP QMI/fastRPC definitions, memory map |
| [audio_cal.h](src/audio_cal.h) | Audio calibration UAPI structures and ioctls |

---

*Document generated 2026-12-24. Part of the Luma phone project
ADSP/CDSP firmware documentation effort.*

## Limitations

QMI service interfaces are partially documented. The full ADSP/CDSP
firmware images have not been completely reverse-engineered. Header
definitions are clean-room reconstructions from binary analysis.
