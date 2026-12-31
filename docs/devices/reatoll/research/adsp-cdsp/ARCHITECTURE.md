<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# ADSP/CDSP Architecture — Realme 6 Pro (SM7125, reatoll)

> **Classification:** Clean-room documentation derived from binary analysis
> and GPL-2.0 kernel source. Not Qualcomm confidential material.

---

## 1. System Overview

The SM7125 SoC contains multiple Hexagon DSP subsystems, each running its own
firmware image authenticated by TrustZone via PAS (Peripheral Authentication
Service):

```
┌─────────────────────────────────────────────────────────────────────────┐
│                          SM7125 SoC                                      │
│                                                                          │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────┐  ┌─────────────┐ │
│  │   APSS       │  │   ADSP       │  │   CDSP       │  │   Modem     │ │
│  │ (App Proc)   │◄─┤ (LPASS)      │◄─┤ (Turing)     │◄─┤ (MSS)       │ │
│  │              │  │ PAS ID: 1    │  │ PAS ID: 18   │  │ PAS ID: 4   │ │
│  │ Linux kernel │  │ QMI inst: 74 │  │ QMI inst: 76 │  │ MBA/PBL     │ │
│  │              │  │ Entry:       │  │ Entry:       │  │             │ │
│  │              │  │ 0x90b00000   │  │ 0x8ed00000   │  │             │ │
│  └──────────────┘  └──────────────┘  └──────────────┘  └─────────────┘ │
│         │                  │                  │                  │      │
│         └──────────────────┴──────────────────┴──────────────────┘      │
│                                    │                                     │
│                            ┌───────▼───────┐                             │
│                            │  TrustZone    │                             │
│                            │  (QSEE)       │                             │
│                            │  PAS Auth     │                             │
│                            └───────────────┘                             │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## 2. ADSP (Audio DSP / LPASS) Architecture

### 2.1 Hardware

| Property | Value |
|----------|-------|
| Core | Hexagon 692 (QDSP6 V66) |
| Entry point | 0x90b00000 (physical) |
| Firmware size | ~16.1 MiB (33 segments) |
| PAS ID | 1 |
| QMI instance | 74 |
| RTOS | QuRT |
| Node name (DT) | qcom,lpass@62400000 |

### 2.2 Protection Domains

The ADSP firmware runs three separate protection domains (PDs), each with its
own service registry entry:

```
┌─────────────────────────────────────────┐
│           ADSP (PAS ID 1)               │
│                                         │
│  ┌───────────────────────────────────┐  │
│  │  root_pd (adspr.jsn)              │  │
│  │  QMI instance: 74                 │  │
│  │  Services: tms/servreg            │  │
│  │  → Core QuRT services, ADSPPM     │  │
│  └───────────────────────────────────┘  │
│                                         │
│  ┌───────────────────────────────────┐  │
│  │  sensor_pd (adsps.jsn)            │  │
│  │  QMI instance: 74                 │  │
│  │  Services: tms/servreg            │  │
│  │  → Sensor-related ADSP tasks      │  │
│  └───────────────────────────────────┘  │
│                                         │
│  ┌───────────────────────────────────┐  │
│  │  audio_pd (adspua.jsn)            │  │
│  │  QMI instance: 74                 │  │
│  │  Services: tms/servreg, avs/audio │  │
│  │  → Audio/voice services (APR)     │  │
│  └───────────────────────────────────┘  │
└─────────────────────────────────────────┘
```

### 2.3 APR Service Architecture

The Audio Process Request (APR) protocol is the primary communication
mechanism between the AP and ADSP audio services. APR packets are transported
over GLINK (GLink) channels.

```
┌──────────────────────────────────────────────────────────────────┐
│                         AP (Linux)                                │
│                                                                   │
│  ┌─────────┐ ┌─────────┐ ┌─────────┐ ┌─────────┐ ┌───────────┐  │
│  │ q6core  │ │  q6afe  │ │  q6asm  │ │  q6adm  │ │  q6voice  │  │
│  │ .c      │ │  .c     │ │  .c     │ │  .c     │ │  .c       │  │
│  └────┬────┘ └────┬────┘ └────┬────┘ └────┬────┘ └─────┬─────┘  │
│       │           │           │           │             │         │
│  ┌────▼───────────▼───────────▼───────────▼─────────────▼─────┐  │
│  │                    APR (apr.c)                              │  │
│  │  Packet routing, service registration, port management      │  │
│  └──────────────────────────┬──────────────────────────────────┘  │
│                             │                                     │
│  ┌──────────────────────────▼──────────────────────────────────┐  │
│  │                    GLINK / SMD                              │  │
│  │  (IPC transport to ADSP)                                    │  │
│  └──────────────────────────┬──────────────────────────────────┘  │
└─────────────────────────────┼─────────────────────────────────────┘
                              │
┌─────────────────────────────┼─────────────────────────────────────┐
│                             ▼                                      │
│  ┌──────────────────────────────────────────────────────────────┐  │
│  │                    ADSP Firmware                              │  │
│  │                                                               │  │
│  │  ┌──────────┐ ┌───────┐ ┌───────┐ ┌───────┐ ┌───────┐        │  │
│  │  │  CORE    │ │  AFE  │ │  ASM  │ │  ADM  │ │  CVS/ │        │  │
│  │  │  (0x03)  │ │ (0x04)│ │ (0x07)│ │ (0x08)│ │  CVP  │        │  │
│  │  │          │ │       │ │       │ │       │ │(0x0A/B)│       │  │
│  │  │ Version  │ │ Ports │ │Stream │ │Routing│ │ Voice │        │  │
│  │  │ License  │ │ Clocks│ │Session│ │ COPP  │ │ Call  │        │  │
│  │  │ Topology │ │ AANC  │ │Codec  │ │Volume │ │       │        │  │
│  │  │ SharedMem│ │Side-  │ │Buffer │ │Cal    │ │Vocproc│        │  │
│  │  │          │ │tone   │ │Mgmt   │ │       │ │       │        │  │
│  │  └──────────┘ └───┬───┘ └───┬───┘ └───┬───┘ └───┬───┘        │  │
│  │                   │         │         │         │             │  │
│  │  ┌────────────────▼─────────▼─────────▼─────────▼───────────┐ │  │
│  │  │              QuRT RTOS Kernel                            │ │  │
│  │  │  Thread mgmt, memory mgmt, IPC, timer, interrupt         │ │  │
│  │  └────────────────────────┬─────────────────────────────────┘ │  │
│  │                           │                                    │  │
│  │  ┌────────────────────────▼─────────────────────────────────┐ │  │
│  │  │              ADSPPM (Power Manager)                       │ │  │
│  │  │  Clock voting, DDR bandwidth, DCVS                        │ │  │
│  │  └────────────────────────┬─────────────────────────────────┘ │  │
│  │                           │                                    │  │
│  │  ┌────────────────────────▼─────────────────────────────────┐ │  │
│  │  │              AMDB (Audio Module Database)                 │ │  │
│  │  │  Dynamic module loading, ACDB calibration data            │ │  │
│  │  └────────────────────────┬─────────────────────────────────┘ │  │
│  │                           │                                    │  │
│  │  ┌────────────────────────▼─────────────────────────────────┐ │  │
│  │  │              Hexagon 692 (QDSP6 V66)                      │ │  │
│  │  │  HVX vector unit, HMX tensor accelerator                  │ │  │
│  │  └───────────────────────────────────────────────────────────┘ │  │
│  └──────────────────────────────────────────────────────────────┘  │
│                         ADSP (LPASS)                                │
└─────────────────────────────────────────────────────────────────────┘
```

### 2.4 APR Service IDs

| Service | ID | Kernel Driver | Description |
|---------|-----|--------------|-------------|
| ADSP_CORE | 0x03 | `q6core.c` | Version, licenses, topologies, shared memory |
| AFE | 0x04 | `q6afe.c` | Audio Front End — ports, DAIs, clocks, AANC |
| VSM | 0x05 | (modem) | Voice Stream Manager |
| VPM | 0x06 | (modem) | Voice Process Manager |
| ASM | 0x07 | `q6asm.c` | Audio Stream Manager — sessions, streams, codecs |
| ADM | 0x08 | `q6adm.c` | Audio Device Manager — routing, COPP, volume |
| ADSP_MVM | 0x09 | — | Multimedia Voice Manager |
| ADSP_CVS | 0x0A | `q6voice.c` | Core Voice Stream — voice call streams |
| ADSP_CVP | 0x0B | `q6voice.c` | Core Voice Processor — vocproc, volume |
| USM | 0x0C | `q6usm.c` | Ultrasound Stream Manager |
| LSM | 0x0D | `q6lsm.c` | Listen Sound Model — keyword detection |
| VIDC | 0x16 | — | Video Core |

### 2.5 Audio Call Path (Voice Call)

```
┌──────────────────────────────────────────────────────────────────┐
│                      Voice Call Audio Path                        │
│                                                                   │
│  AP (Linux)                                                      │
│  ┌─────────────┐                                                 │
│  │ q6voiced    │  (userspace daemon — not in kernel tree)        │
│  │ (userspace) │                                                 │
│  └──────┬──────┘                                                 │
│         │ ioctl /dev/snd/...                                     │
│  ┌──────▼──────┐                                                 │
│  │  q6voice.c  │  Kernel voice driver                            │
│  │  (kernel)   │                                                 │
│  └──────┬──────┘                                                 │
│         │ APR packets                                            │
│         ▼                                                        │
│  ┌─────────────────────────────────────────────────────────┐    │
│  │                    ADSP Firmware                         │    │
│  │                                                          │    │
│  │  ┌──────────┐    ┌──────────┐    ┌──────────┐           │    │
│  │  │   CVS    │◄──►│   CVP    │◄──►│   AFE    │           │    │
│  │  │  (0x0A)  │    │  (0x0B)  │    │  (0x04)  │           │    │
│  │  │          │    │          │    │          │           │    │
│  │  │ Voice    │    │ Vocproc  │    │ Audio    │           │    │
│  │  │ Stream   │    │ TX/RX    │    │ Front    │           │    │
│  │  │ (modem   │    │ processing│   │ End      │           │    │
│  │  │  link)   │    │ EQ/NS    │    │ (codec)  │           │    │
│  │  └────┬─────┘    └──────────┘    └────┬─────┘           │    │
│  │       │                               │                  │    │
│  └───────┼───────────────────────────────┼──────────────────┘    │
│          │                               │                        │
│          ▼                               ▼                        │
│  ┌───────────────┐              ┌───────────────┐                │
│  │  Modem (MSS)  │              │  Audio Codec  │                │
│  │  (via APR     │              │  (WCD937x)    │                │
│  │   modem       │              │  ↓            │                │
│  │   services)   │              │  Speaker/Mic  │                │
│  │       │       │              └───────────────┘                │
│  │       ▼       │                                               │
│  │  ┌─────────┐  │                                               │
│  │  │  Network│  │                                               │
│  │  │  (RF)   │  │                                               │
│  │  └─────────┘  │                                               │
│  └───────────────┘                                               │
└──────────────────────────────────────────────────────────────────┘

Call flow:
  1. q6voiced (userspace) opens voice session via ioctl
  2. q6voice.c (kernel) sends APR commands to CVS (0x0A) and CVP (0x0B)
  3. CVS negotiates with modem (MVS/CVS on modem side) for call setup
  4. CVP configures vocproc (TX/RX processing: EQ, noise suppression)
  5. AFE configures audio ports (I2S/SLIMbus) to codec (WCD937x)
  6. Audio flows: Mic → Codec → AFE → CVP (TX) → CVS → Modem → Network
  7. Audio flows: Network → Modem → CVS → CVP (RX) → AFE → Codec → Speaker
```

### 2.6 Audio Playback Path (Music/Media)

```
  AP userspace (TinyALSA/PulseAudio)
       │
       ▼
  ALSA framework (snd-soc-*
       │
       ▼
  q6asm.c (ASM service, APR 0x07)
       │  - Open stream session
       │  - Configure format (PCM/MP3/AAC/FLAC...)
       │  - Map buffers (shared memory)
       ▼
  ADSP ASM service
       │  - Decode/compress audio
       │  - Apply audio effects (via AMDB modules)
       ▼
  q6adm.c (ADM service, APR 0x08)
       │  - Open COPP (Connectivity Port Proxy)
       │  - Configure routing matrix
       │  - Apply volume
       ▼
  ADSP ADM service
       │
       ▼
  q6afe.c (AFE service, APR 0x04)
       │  - Configure port (I2S/SLIMbus/PDM)
       │  - Set sample rate, channels
       │  - Apply AFE calibration (sidetone, ANC)
       ▼
  ADSP AFE service
       │
       ▼
  Audio codec (WCD937x) → Speaker/Headphone
```

---

## 3. CDSP (Compute DSP / Turing) Architecture

### 3.1 Hardware

| Property | Value |
|----------|-------|
| Core | Hexagon 692 (QDSP6 V66) |
| Entry point | 0x8ed00000 (physical) |
| Firmware size | ~3.2 MiB (9 segment files + 3 BSS-only) |
| PAS ID | 18 |
| QMI instance | 76 |
| RTOS | QuRT |
| Node name (DT) | qcom,turing@8300000 |
| SMEM ID | 601 |
| SSCTL instance | 0x17 |

### 3.2 Protection Domain

```
┌─────────────────────────────────────────┐
│           CDSP (PAS ID 18)              │
│                                         │
│  ┌───────────────────────────────────┐  │
│  │  root_pd (cdspr.jsn)              │  │
│  │  QMI instance: 76                 │  │
│  │  Services: tms/servreg            │  │
│  │  → All CDSP services run in root  │  │
│  └───────────────────────────────────┘  │
└─────────────────────────────────────────┘
```

Unlike ADSP (which has 3 PDs), CDSP has only one protection domain.

### 3.3 CDSP Service Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                         AP (Linux)                                │
│                                                                   │
│  ┌──────────────┐  ┌──────────────┐  ┌──────────────────────┐   │
│  │  adsprpc.c   │  │  libssc      │  │  iio-sensor-proxy    │   │
│  │  (fastrpc    │  │  (userspace) │  │  + oplus sensor      │   │
│  │   driver)    │  │              │  │  devinfo shim        │   │
│  └──────┬───────┘  └──────┬───────┘  └──────────┬───────────┘   │
│         │                 │                      │               │
│  ┌──────▼─────────────────▼──────────────────────▼───────────┐   │
│  │              /dev/fastrpc-cdsp                             │   │
│  │              (fastRPC character device)                    │   │
│  └──────┬─────────────────────────────────────────────────────┘   │
│         │                                                         │
│  ┌──────▼─────────────────────────────────────────────────────┐   │
│  │              GLINK / QRTR                                  │   │
│  │              (IPC transport to CDSP)                       │   │
│  └──────┬─────────────────────────────────────────────────────┘   │
└─────────┼─────────────────────────────────────────────────────────┘
          │
┌─────────┼─────────────────────────────────────────────────────────┐
│         ▼                                                          │
│  ┌──────────────────────────────────────────────────────────────┐  │
│  │                    CDSP Firmware                              │  │
│  │                                                               │  │
│  │  ┌──────────────────┐  ┌──────────────────┐                  │  │
│  │  │  fastRPC Server  │  │  SSC (Sensors)   │                  │  │
│  │  │                  │  │                  │                  │  │
│  │  │  - Invoke handlr │  │  - MEMS drivers  │                  │  │
│  │  │  - mmap/munmap   │  │  - Sensor fusion │                  │  │
│  │  │  - Process group │  │  - Batching/FIFO │                  │  │
│  │  │    management    │  │  - Low-power     │                  │  │
│  │  │  - File serving  │  │    polling       │                  │  │
│  │  │    (hexagonrpcd) │  │                  │                  │  │
│  │  └────────┬─────────┘  └────────┬─────────┘                  │  │
│  │           │                     │                             │  │
│  │  ┌────────▼─────────────────────▼─────────┐                  │  │
│  │  │           QuRT RTOS Kernel             │                  │  │
│  │  │  Thread mgmt, memory mgmt, IPC, DAL    │                  │  │
│  │  └────────────────┬───────────────────────┘                  │  │
│  │                   │                                          │  │
│  │  ┌────────────────▼───────────────────────┐                  │  │
│  │  │       ADSPPM (Power Manager)           │                  │  │
│  │  │  AdspClkMgr_* — clock voting           │                  │  │
│  │  │  BusMgr_* — DDR bandwidth              │                  │  │
│  │  │  CDSP_BWMON_* — bandwidth monitoring   │                  │  │
│  │  └────────────────┬───────────────────────┘                  │  │
│  │                   │                                          │  │
│  │  ┌────────────────▼───────────────────────┐                  │  │
│  │  │       Hexagon 692 (QDSP6 V66)          │                  │  │
│  │  │  HVX vector unit (1024-bit)            │                  │  │
│  │  │  HMX tensor accelerator                │                  │  │
│  │  │  8× compute context banks (CB1-CB8)    │                  │  │
│  │  └────────────────────────────────────────┘                  │  │
│  └──────────────────────────────────────────────────────────────┘  │
│                         CDSP (Turing)                               │
└─────────────────────────────────────────────────────────────────────┘
```

### 3.4 fastRPC Compute Contexts

The CDSP exposes 8 compute context banks for offloading compute tasks:

| Context Bank | DT Node | IOMMU Group | Purpose |
|-------------|---------|-------------|---------|
| CB1 | compute-cb@1 | 15 | General compute |
| CB2 | compute-cb@2 | 16 | General compute |
| CB3 | compute-cb@3 | 17 | General compute |
| CB4 | compute-cb@4 | 18 | General compute |
| CB5 | compute-cb@5 | 19 | General compute |
| CB6 | compute-cb@6 | 20 | General compute |
| CB7 | compute-cb@7 | 21 | General compute |
| CB8 | compute-cb@8 | 22 | General compute |

Each context bank has its own IOMMU group for memory isolation.

### 3.5 CDSP Memory Map (Virtual Address Windows)

| VA Window | Segment(s) | Purpose |
|-----------|-----------|---------|
| 0xfe000000 | b02, b03 | QuRT kernel code |
| 0xc00c7000 | b04, b05, b06, b07, b09 | Shared memory / IPC / main data |
| 0x01000000 | b08 | User PD / fastRPC compute |
| 0x74000000 | b10, b11 | HVX/vector unit memory |

---

## 4. Inter-DSP Communication

```
┌─────────┐     APR/GLINK      ┌─────────┐
│   AP    │◄──────────────────►│   ADSP  │
│ (Linux) │                    │ (LPASS) │
└────┬────┘                    └────┬────┘
     │                              │
     │ fastRPC/GLINK                │ APR (modem services)
     │                              │ (VSM/VPM/CVS/CVP)
     ▼                              ▼
┌─────────┐                    ┌─────────┐
│   CDSP  │                    │  Modem  │
│(Turing) │                    │  (MSS)  │
└─────────┘                    └─────────┘
```

- **AP ↔ ADSP**: APR over GLINK (audio), QRTR (GNSS LOC), fastRPC (file serving)
- **AP ↔ CDSP**: fastRPC over GLINK (compute), QMI (sensors/SSC)
- **ADSP ↔ Modem**: APR for voice call services (VSM, VPM, CVS, CVP on modem side)
- **AP ↔ Modem**: QMI over GLINK/BAM (network, SIM, SMS, etc.)

---

## 5. Firmware Loading Comparison

| Aspect | Modem (MSS) | ADSP (LPASS) | CDSP (Turing) |
|--------|-------------|--------------|---------------|
| Driver | `qcom_q6v5_pil.c` | `qcom_adsp_pil.c` | `cdsp-loader.c` + `pil-tz-generic` |
| Auth method | MBA/PBL (RMB registers) | PAS (SCM calls) | PAS (SCM calls) |
| PAS ID | 4 | 1 | 18 |
| Boot chain | PBL → MBA → MPSS | TrustZone → QuRT | TrustZone → QuRT |
| Segment loading | RMB mailbox writes | `request_firmware_into_buf()` | `request_firmware_into_buf()` |
| Relocation | Supported (MBA handles) | Supported (SCM mem_setup) | Supported (SCM mem_setup) |

---

## 6. Userspace Components Required

From `kernel-pack/firmware/MANIFEST.md`:

| Component | Purpose | Required For |
|-----------|---------|--------------|
| `hexagonrpcd` | fastRPC file serving daemon | ADSP (ACDB, modules), CDSP (compute) |
| `rmtfs` | Remote filesystem for modem | Modem (EFS, calibration) |
| `msm-firmware-loader` | Firmware symlink manager | All DSPs (loads from vendor partition) |
| `pd-mapper` | Protection domain mapper | ADSP, CDSP (QRTR service discovery) |
| `tqrm`/`tqrmps` | Qualcomm resource manager | Power management |
| `iio-sensor-proxy` | Sensor data to userspace | CDSP (SSC sensors) |
| `oplus sensor devinfo shim` | Sensor devinfo compatibility | CDSP (SSC sensors on Luma) |

---

*Architecture document generated 2026-12-24 from binary analysis and
GPL-2.0 kernel source. Part of the Luma phone project.*
