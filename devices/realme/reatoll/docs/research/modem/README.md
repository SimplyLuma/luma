# Modem/ADSP/CDSP Firmware — Reviewable Source Documentation

> **Luma Phone Project** — Realme 6 Pro (SM7125, codename `reatoll`)
>
> **CLASSIFICATION: Clean-room documentation and reconstruction from binary analysis.**
> None of the material in this directory is original Qualcomm source code.
> All reconstructions are derived from binary analysis of PAS-locked firmware
> and cross-referenced with open-source host-side implementations.
> **Custom firmware CANNOT be loaded** on this device due to PAS/TrustZone
> signing requirements. This documentation exists for review, audit, and
> understanding of what the firmware does.

---

## Contents

| File | Description |
|------|-------------|
| [`MODEM_ARCHITECTURE.md`](MODEM_ARCHITECTURE.md) | Modem firmware architecture — memory map, segment layout, boot flow, subsystems, PAS authentication chain |
| [`PROTOCOL_HANDLERS.md`](PROTOCOL_HANDLERS.md) | QMI/DIAG protocol handler documentation — services, command sets, NV item structure, cross-references |
| [`ADSP_CDSP_EXTRACTION.md`](ADSP_CDSP_EXTRACTION.md) | Guide for extracting ADSP/CDSP firmware from the device — formats, PAS IDs, loading mechanism |
| [`src/nv_read.c`](src/nv_read.c) | Clean-room reconstruction of NV item read function (VA 0xc0590d9c) |
| [`src/nv_write.c`](src/nv_write.c) | Clean-room reconstruction of NV item write function (VA 0xc0592474) |
| [`src/qmi_dispatch.c`](src/qmi_dispatch.c) | Clean-room reconstruction of QMI dispatch function (VA 0xc0595a0c) |
| [`reference/`](reference/) | Original decompiled functions and open-source protocol reference files |

---

## Quick Start

### 1. Read the architecture document
Start with [`MODEM_ARCHITECTURE.md`](MODEM_ARCHITECTURE.md) for the big picture:
memory map, boot flow, subsystem overview, and the PAS authentication chain.

### 2. Understand the protocols
Read [`PROTOCOL_HANDLERS.md`](PROTOCOL_HANDLERS.md) for details on:
- QMI services (DMS, NAS, WDS, WMS, UIM, RMTFS)
- DIAG command set (logging, events, subsystem dispatch)
- NV item structure and the BCD-encoded device identifier

### 3. Review the clean-room reconstructions
The three C files in [`src/`](src/) are human-readable reconstructions of
decompiled modem firmware functions. Each file:
- Is clearly labeled as clean-room reconstruction
- Documents the original binary address and decompilation source
- Uses descriptive function/variable names inferred from behavior
- Includes detailed comments explaining reconstruction decisions
- Cross-references the original decompiled output in [`reference/`](reference/)

### 4. Extract ADSP/CDSP firmware
Follow [`ADSP_CDSP_EXTRACTION.md`](ADSP_CDSP_EXTRACTION.md) to extract the
ADSP and CDSP firmware images from the device for further analysis.

---

## Background: Why This Exists

The modem, ADSP, and CDSP firmware on the Realme 6 Pro are **PAS-locked**:
Qualcomm's private key signs the firmware, and TrustZone (QSEE) verifies
the signature against a root key hash fused in eFuses. **Custom firmware
cannot be loaded** — this is a hardware security constraint.

However, the goal of the Luma phone project is **reviewable source code**
that documents what the firmware does. This follows the methodology proven
by the prior `reatoll-firmware-reconstruction-r1` project for GPU/touch/
fingerprint firmware.

### What this documentation provides

1. **Architecture documentation** — Memory maps, segment layouts, boot flows,
   and subsystem identification derived from ELF program headers and
   binary analysis.

2. **Protocol documentation** — QMI services, DIAG commands, and NV item
   structures cross-referenced between decompiled firmware functions and
   open-source host-side implementations (diag-router, rmtfs, libqmi).

3. **Clean-room reconstructions** — Human-readable C code that documents
   the behavior of specific modem firmware functions, derived from Ghidra
   decompilation but rewritten with descriptive names and structure.

### What this documentation is NOT

- **NOT** original Qualcomm source code
- **NOT** loadable firmware (PAS signing prevents this)
- **NOT** a complete reconstruction (only 3 small functions covered so far)
- **NOT** guaranteed to be byte-equivalent to the original binary

---

## Reference Material

### Binary reference (on calimero: 192.168.178.125)

| Path | Description |
|------|-------------|
| `.../d1-home/modemfw/modem.mdt` | Modem MDT header (9,100 bytes, 31 phdrs) |
| `.../d1-home/modemfw/modem-code.elf` | Reconstructed modem ELF (15.7 MB) |
| `.../d1-home/modemfw/modem.b09-b25` | Modem segment files |
| `.../d1-extras/decomp_c0590d9c.c` | Decompiled NV read function |
| `.../d1-extras/decomp_c0592474.c` | Decompiled NV write function |
| `.../d1-extras/decomp_c0595a0c.c` | Decompiled QMI dispatch function |
| `.../d1-home/diag-router-src/` | Open-source DIAG router (host-side) |
| `.../d1-home/rmtfs-src/` | Open-source RMTFS daemon (host-side) |
| `.../d1-home/ghidra-proj/` | Ghidra projects for modem analysis |

### Local reference

| Path | Description |
|------|-------------|
| `../modem-firmware-source-search.md` | Comprehensive search report |
| `../modem-adsp-feasibility-report.md` | Prior feasibility analysis |
| `../repos/realme-6-pro-linux/src/kernel_realme_sm7125/` | Vendor kernel source |

### Open-source host-side projects

| Project | License | Relevance |
|---------|---------|-----------|
| diag-router | BSD (Linux Foundation/Linaro) | DIAG protocol definition |
| rmtfs | BSD (CAF) | QMI RMTFS protocol definition |
| qrtr | BSD | QRTR transport layer |
| pd-mapper | BSD | Protection domain mapping |
| libqmi / ModemManager | GPL | QMI client implementation |
| Kernel PIL/PAS loaders | GPLv2 | Firmware loading mechanism |

---

## PAS Authentication — Why Custom Firmware Cannot Load

```
Kernel PIL driver
  → qcom_mdt_load()           Parse MDT/ELF, load segments to memory
  → qcom_scm_pas_init_image() Pass MDT header (hash + signature) to TrustZone
  → qcom_scm_pas_mem_setup()  Configure memory protection (XPU/MPU)
  → qcom_scm_pas_auth_and_reset()
       → TrustZone (QSEE) — Secure World
       │  1. Verify hash segment against loaded segment contents
       │  2. Verify X.509 certificate chain against fused root key hash
       │  3. If valid → release DSP core from reset
       │  4. If invalid → auth fails, subsystem stays off
       ▼
  DSP boots at ELF entry point
```

| Subsystem | PAS ID | Auth path |
|-----------|--------|-----------|
| Modem (MPSs) | MBA/PBL | RMB registers → MBA authentication |
| ADSP (LPASS) | 1 | `qcom_scm_pas_auth_and_reset(1)` |
| SLPI | 12 | `qcom_scm_pas_auth_and_reset(12)` |
| CDSP | (TBD) | `qcom_scm_pas_auth_and_reset()` |
| WCNSS | 6 | `qcom_scm_pas_auth_and_reset(6)` |

---

## Future Work

1. **Extract ADSP/CDSP firmware** from the device (see `ADSP_CDSP_EXTRACTION.md`)
2. **Expand modem function coverage** — the 15.7 MB `modem-code.elf` contains
   thousands of functions; only 3 have been reconstructed so far
3. **Document APR protocol** (ADSP audio) from kernel `q6adm`/`q6asm`/`q6afe` drivers
4. **Document SSC protocol** (CDSP sensors) from libssc
5. **Reconstruct additional QMI service handlers** (DMS, NAS, WDS message processors)
6. **Build a Ghidra/IDA analysis pipeline** for systematic function-level reconstruction

---

*Generated 2026-12-24 as part of the Luma phone project.
Methodology follows the `reatoll-firmware-reconstruction-r1` project.*
