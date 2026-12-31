<!-- SPDX-License-Identifier: CC-BY-4.0 -->

> **Provenance blocker:** direct decompilation-derived source material is withheld from the current tree pending maintainer/legal review. See [`PROVENANCE-BLOCKED.md`](../PROVENANCE-BLOCKED.md). These notes are not a license grant or a buildable-source claim.

# ADSP / CDSP Firmware Extraction Guide — Realme 6 Pro (SM7125, reatoll)

> **CLASSIFICATION: Clean-room documentation.**
> This guide documents how to extract ADSP and CDSP firmware images from the
> device for binary analysis and clean-room reconstruction. It does NOT provide
> a method to load custom firmware — PAS signing prevents that.

---

## 1. Overview

| Property | ADSP (LPASS) | CDSP |
|----------|-------------|------|
| **Full name** | Low-Power Audio SubSystem | Compute DSP |
| **Core** | Hexagon 692 (QDSP6 V66) | Hexagon 692 (QDSP6 V66) |
| **PAS ID** | 1 | (TBD — uses `qcom_q6v5_pas`) |
| **Kernel driver** | `qcom_adsp_pil.c` | `qcom_q6v5_pas.c` |
| **Firmware file** | `adsp.mdt` + `adsp.b00`–`b32` | `cdsp.mdt` + `cdsp.b00`–`b08` |
| **Header size** | 9,340 bytes | 7,580 bytes |
| **Segment count** | 33 segments | 9 segments |
| **Total size** | ~16.1 MiB | ~3.2 MiB |
| **Entry point** | `0x90b00000` (phys) | `0x8ed00000` (phys) |
| **Load address** | `0x90b00000` | `0x8ed00000` |
| **Primary function** | Audio DSP + GNSS location | Sensor hub (SSC) + fastRPC compute |
| **RTOS** | QuRT | QuRT |

---

## 2. Firmware Location on Device

### 2.1 Partition layout

All DSP firmware images live on the **modem partition** (vfat, `/dev/sde4`),
mounted read-only by `msm-firmware-loader` at `/run/msm-firmware-loader/mnt/modem/`.

```
/run/msm-firmware-loader/mnt/modem/
├── image/
│   ├── modem.mdt          ← Modem header
│   ├── modem.b00...b30    ← Modem segments
│   ├── adsp.mdt           ← ADSP header
│   ├── adsp.b00...b32     ← ADSP segments
│   ├── cdsp.mdt           ← CDSP header
│   ├── cdsp.b00...b08     ← CDSP segments
│   ├── wlanmdsp.mbn       ← WLAN modem DSP (unused under Luma)
│   └── ...
└── verinfo/
    └── ...
```

### 2.2 Symlink resolution

The kernel requests firmware by name (e.g., `adsp.mdt`). The `msm-firmware-loader`
service creates symlinks in the kernel firmware search path:

```
/run/msm-firmware-loader/target/adsp.mdt  →  ../mnt/modem/image/adsp.mdt
/run/msm-firmware-loader/target/adsp.b00  →  ../mnt/modem/image/adsp.b00
...
```

---

## 3. Extraction Methods

### 3.1 Method A: Copy from mounted firmware loader (easiest, requires root)

```bash
# On the phone (requires root)
su -c 'cp /run/msm-firmware-loader/mnt/modem/image/adsp.mdt /tmp/'
su -c 'cp /run/msm-firmware-loader/mnt/modem/image/adsp.b* /tmp/'
su -c 'cp /run/msm-firmware-loader/mnt/modem/image/cdsp.mdt /tmp/'
su -c 'cp /run/msm-firmware-loader/mnt/modem/image/cdsp.b* /tmp/'

# Then pull from the phone
scp user@phone:/tmp/adsp.* .
scp user@phone:/tmp/cdsp.* .
```

### 3.2 Method B: Read directly from the modem partition (requires root)

```bash
# On the phone (requires root)
su -c 'mount -o ro /dev/sde4 /mnt/modem_extract'
su -c 'cp /mnt/modem_extract/image/adsp.* /tmp/'
su -c 'cp /mnt/modem_extract/image/cdsp.* /tmp/'
su -c 'umount /mnt/modem_extract'
```

### 3.3 Method C: Extract from stock firmware package

If you have the stock Android firmware ZIP for the Realme 6 Pro:

```bash
# Extract the firmware package
unzip realme_6_pro_stock_firmware.zip

# The DSP images are typically in:
#   - firmware-update/NON-HLOS.bin  (contains all DSP images concatenated)
#   - or as separate files in the image/ directory

# Use MBN tools to split NON-HLOS.bin:
#   https://github.com/remittor/qcom-mbn-tools
#   https://github.com/sbaresearch/mbn-mcfg-tools
python3 mbn_tools.py extract NON-HLOS.bin -o extracted/
```

### 3.4 Method D: Live capture via remoteproc (advanced)

The kernel remoteproc subsystem exposes the firmware name and can be used
to trigger a firmware reload, which causes the kernel to re-read the files:

```bash
# Check current firmware
cat /sys/class/remoteproc/remoteproc1/firmware   # cdsp: cdsp.mbn
cat /sys/class/remoteproc/remoteproc2/firmware   # adsp: adsp.mbn

# The actual segment files are loaded via request_firmware() from the
# firmware search path. To capture them, you can use a kernel module
# or eBPF to intercept request_firmware() calls, or simply copy the
# files from the mounted partition as described above.
```

---

## 4. Expected Format

### 4.1 MDT (Meta Data Table) container format

Both ADSP and CDSP use the same MDT split-image format as the modem:

```
┌─────────────────────────────────────────────────────────────┐
│ adsp.mdt / cdsp.mdt (ELF32 header file)                     │
│                                                             │
│ ┌─────────────────────────────────────────────────────────┐ │
│ │ ELF32 Header (52 bytes)                                 │ │
│ │   Magic: 7f 45 4c 46 01 01 01 ...                       │ │
│ │   Class: ELF32                                          │ │
│ │   Machine: EM_HEXAGON (0xa4) — QUALCOMM DSP6            │ │
│ │   Type: EXEC                                            │ │
│ │   Entry: 0x90b00000 (adsp) / 0x8ed00000 (cdsp)         │ │
│ │   Phdrs: 34 (adsp) / 12 (cdsp)                          │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Program Header Table (34 × 32 = 1088 bytes for adsp)   │ │
│ │   [0] NULL — Hash segment (SHA hash of all segments)    │ │
│ │   [1] NULL — Signature/certificate chain (X.509)        │ │
│ │   [2..N] PT_LOAD — Code/data segments                   │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Hash Segment (at offset 0x000000)                       │ │
│ │   SHA-256 hashes of each loadable segment               │ │
│ ├─────────────────────────────────────────────────────────┤ │
│ │ Signature Segment (at offset 0x001000)                  │ │
│ │   X.509 certificate chain:                              │ │
│ │     Root CA → Attestation CA → Leaf (image signing)     │ │
│ │   PKCS#7/CMS signature over the hash segment            │ │
│ └─────────────────────────────────────────────────────────┘ │
└─────────────────────────────────────────────────────────────┘

┌─────────────────────────────────────────────────────────────┐
│ adsp.b00 ... adsp.b32 (segment files)                       │
│ cdsp.b00 ... cdsp.b08 (segment files)                       │
│                                                             │
│ Each .bNN file contains the raw binary data for the         │
│ corresponding PT_LOAD program header (index NN).            │
│                                                             │
│ The kernel's qcom_mdt_load() reads each .bNN file and       │
│ places it at (p_paddr - mem_reloc) in the carveout.         │
└─────────────────────────────────────────────────────────────┘
```

### 4.2 ELF identification

```bash
# Verify the format
readelf -h adsp.mdt
# Expected output:
#   Class:                             ELF32
#   Data:                              2's complement, little endian
#   Type:                              EXEC (Executable file)
#   Machine:                           QUALCOMM DSP6
#   Entry point address:               0x90b00000

readelf -h cdsp.mdt
# Expected output:
#   Class:                             ELF32
#   Machine:                           QUALCOMM DSP6
#   Entry point address:               0x8ed00000
```

### 4.3 Hexagon ISA

Both ADSP and CDSP firmware are **Hexagon QDSP6 V66** binaries:
- **ISA**: QDSP6 V66 (Hexagon 692)
- **Vector extensions**: HVX V66 (1024-bit vector unit)
- **Tensor accelerator**: HMX (Hexagon Matrix eXtensions)
- **Endianness**: Little-endian
- **Word size**: 32-bit

Tools for analysis:
| Tool | Purpose | Link |
|------|---------|------|
| IDA Pro + Hexagon plugin | Disassembly/decompilation | `gsmk/hexagon`, `n-o-o-n/idp_hexagon` |
| Ghidra + Sleigh plugin | Disassembly (WIP) | `CUB3D/ghidra-hexagon-sleigh` |
| hexag00n | Python QDSP6 disassembler | `programa-stic/hexag00n` |
| r2hexagon | Radare2 plugin | `radareorg/r2hexagon` |
| LLVM Hexagon backend | Disassembler via `llvm-objdump` | Upstream LLVM |
| FirmWire | Full-system emulation | `FirmWire/FirmWire` |

---

## 5. PAS IDs and Loading Mechanism

### 5.1 PAS ID reference

| Subsystem | PAS ID | Driver | SCM path |
|-----------|--------|--------|----------|
| **Modem (MPSs)** | MBA/PBL (not standard PAS) | `qcom_q6v5_pil.c` | RMB registers → MBA auth |
| **ADSP (LPASS)** | **1** | `qcom_adsp_pil.c` | `qcom_scm_pas_auth_and_reset(1)` |
| **SLPI (sensors)** | **12** | `qcom_adsp_pil.c` | `qcom_scm_pas_auth_and_reset(12)` |
| **CDSP** | (TBD, likely 17 or 18) | `qcom_q6v5_pas.c` | `qcom_scm_pas_auth_and_reset()` |
| **WCNSS (WLAN/BT)** | **6** | `qcom_wcnss.c` | `qcom_scm_pas_auth_and_reset(6)` |

### 5.2 Loading sequence (ADSP/CDSP — standard PAS path)

```
┌─────────────────────────────────────────────────────────────┐
│ 1. Kernel: qcom_adsp_pil.c — adsp_load()                    │
│    - request_firmware("adsp.mdt")                           │
│    - qcom_mdt_get_size() → compute memory needed            │
│    - Allocate carveout at phys 0x90b00000 (adsp)            │
│                  or 0x8ed00000 (cdsp)                       │
├─────────────────────────────────────────────────────────────┤
│ 2. qcom_mdt_load() — mdt_loader.c                           │
│    - qcom_scm_pas_init_image(pas_id, mdt_data, mdt_size)    │
│      SCM call: SVC_PIL(0x2), INIT_IMAGE(0x1)                │
│      → TrustZone receives MDT header (hash + signature)     │
│    - For each PT_LOAD phdr:                                 │
│      request_firmware_into_buf("adsp.bNN", ...)             │
│      → Load segment to mem_region + (p_paddr - mem_reloc)   │
├─────────────────────────────────────────────────────────────┤
│ 3. qcom_scm_pas_mem_setup(pas_id, mem_phys, mem_size)       │
│    SCM call: SVC_PIL(0x2), MEM_SETUP(0x2)                   │
│    → TrustZone configures XPU/MPU protection                │
├─────────────────────────────────────────────────────────────┤
│ 4. qcom_scm_pas_auth_and_reset(pas_id)                      │
│    SCM call: SVC_PIL(0x2), AUTH_AND_RESET(0x5)              │
│    → TrustZone (QSEE):                                      │
│      a. Verify hash segment against loaded segments         │
│      b. Verify X.509 chain against fused root key hash      │
│      c. If valid: release DSP core from reset               │
│      d. If invalid: auth fails, DSP stays off               │
├─────────────────────────────────────────────────────────────┤
│ 5. DSP boots at entry point                                 │
│    - ADSP: 0x90b00000 → QuRT kernel init                    │
│    - CDSP: 0x8ed00000 → QuRT kernel init                    │
│    - APR services register (ADSP)                           │
│    - SSC services register (CDSP)                           │
│    - fastRPC endpoints open (CDSP)                          │
│    - "adsp is now up" / "cdsp is now up"                    │
└─────────────────────────────────────────────────────────────┘
```

### 5.3 SCM command reference

| SCM Service | ID | Command | ID | Used by |
|-------------|-----|---------|-----|---------|
| `QCOM_SCM_SVC_PIL` | 0x2 | `PAS_INIT_IMAGE` | 0x1 | All PAS peripherals |
| | | `PAS_MEM_SETUP` | 0x2 | All PAS peripherals |
| | | `PAS_AUTH_AND_RESET` | 0x5 | All PAS peripherals |
| | | `PAS_SHUTDOWN` | 0x6 | All PAS peripherals |
| | | `PAS_IS_SUPPORTED` | 0x7 | All PAS peripherals |
| | | `PAS_MSS_RESET` | 0xa | Modem only |

---

## 6. ADSP Subsystem Detail

### 6.1 What the ADSP firmware does

| Subsystem | Protocol | AP-side driver | Description |
|-----------|----------|---------------|-------------|
| **APR** | APR over GLINK | `q6apr.c` | Audio Process Request — transport layer |
| **ADM** | APR service | `q6adm.c` | Audio Device Manager — routing, COPP |
| **ASM** | APR service | `q6asm.c` | Audio Stream Manager — sessions, streams |
| **AFE** | APR service | `q6afe.c` | Audio Front End — DAIs, ports, clocks |
| **CORE** | APR service | `q6core.c` | Version/status queries |
| **LSM** | APR service | `q6lsm.c` | Listen Sound Model — always-on keyword |
| **VOICE** | APR service | `q6voice.c` | Voice call audio (driven by q6voiced) |
| **LOC** | QRTR service 16 | `gnssmon` | GNSS location engine (NMEA output) |
| **fastRPC** | fastRPC | `hexagonrpcd` | File serving (ACDB, calibration data) |

### 6.2 ADSP memory map (from feasibility report)

```
Physical: 0x90b00000 … (16.1 MiB total)
Hexagon VA windows: 0xf0000000 / 0xb2100000 (observed)
Entry point: 0x90b00000
34 program headers, 33 segment files
```

---

## 7. CDSP Subsystem Detail

### 7.1 What the CDSP firmware does

| Subsystem | Protocol | AP-side driver | Description |
|-----------|----------|---------------|-------------|
| **SSC** | QMI/protobuf over fastRPC | `libssc` | Snapdragon Sensors Core — sensor hub |
| **fastRPC** | fastRPC | `fastrpc.c` | Compute offload (CV/ML on HVX) |
| **Sensor drivers** | Internal | N/A | MEMS sensor drivers (accel, gyro, etc.) |

### 7.2 CDSP memory map (from feasibility report)

```
Physical: 0x8ed00000 … (3.2 MiB total)
Hexagon VA windows: 0xfe000000 / 0x74000000 (observed)
Entry point: 0x8ed00000
12 program headers, 9 segment files
Smallest of the three DSP images — best target for initial RE
```

### 7.3 fastRPC compute contexts

The CDSP exposes 8 compute context banks (`compute-cb@1` through `compute-cb@8`),
each in its own IOMMU group (15-22). These allow the AP to offload compute
tasks to the CDSP's HVX vector unit.

---

## 8. Extraction Checklist

When extracting ADSP/CDSP firmware for analysis:

- [ ] Copy `adsp.mdt` and all `adsp.b00`–`adsp.b32` files
- [ ] Copy `cdsp.mdt` and all `cdsp.b00`–`cdsp.b08` files
- [ ] Record SHA-256 hashes of all files
- [ ] Record file sizes and acquisition timestamp
- [ ] Run `readelf -h` and `readelf -l` on each `.mdt` header
- [ ] Map `.bNN` files to program header indices
- [ ] Identify the Hexagon ISA version (V66 for SM7125)
- [ ] Load the largest code segment into Ghidra/IDA for analysis
- [ ] Cross-reference string tables with known QMI/APR service names
- [ ] Document findings in the clean-room reconstruction format

---

## 9. References

### Tools
- MBN/MDT tools: `remittor/qcom-mbn-tools`, `sbaresearch/mbn-mcfg-tools`
- Coreboot MBN tools: `coreboot/coreboot/util/qualcomm/mbn_tools.py`
- Librephone MDT tools: `librephone.fsf.org/site/mdt/`
- EDL tools: `bkerler/edl`

### Hexagon RE
- IDA Hexagon: `gsmk/hexagon`, `n-o-o-n/idp_hexagon`
- Ghidra Hexagon: `CUB3D/ghidra-hexagon-sleigh`
- hexag00n: `programa-stic/hexag00n`
- FirmWire: `FirmWire/FirmWire`
- Hexagon-Fuzz: SRLabs

### Kernel source (local)
- `drivers/remoteproc/qcom_adsp_pil.c` — ADSP/SLPI PIL loader
- `drivers/remoteproc/qcom_q6v5_pas.c` — Generic PAS loader (CDSP)
- `drivers/soc/qcom/mdt_loader.c` — MDT segment loader
- `drivers/firmware/qcom_scm-64.c` — SCM PAS implementation

---

*Document generated 2026-12-24. Part of the Luma phone project
modem/ADSP/CDSP firmware documentation effort.*
