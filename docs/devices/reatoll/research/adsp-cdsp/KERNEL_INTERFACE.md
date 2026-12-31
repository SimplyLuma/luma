<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Kernel Interface Analysis — ADSP/CDSP Loading Mechanism

> **Source:** Vendor kernel source at
> `<workspace>/repos/realme-6-pro-linux/src/kernel_realme_sm7125/`
> **Classification:** Clean-room — derived from GPL-2.0 kernel source.

---

## 1. Overview

The SM7125 (atoll) uses two different loading mechanisms for its DSPs:

| Subsystem | Driver | Auth Method | PAS ID |
|-----------|--------|-------------|--------|
| **Modem** | `qcom_q6v5_pil.c` | MBA/PBL (RMB registers) | 4 |
| **ADSP** | `qcom_adsp_pil.c` | Standard PAS (SCM calls) | 1 |
| **CDSP** | `cdsp-loader.c` + `pil-tz-generic` | Standard PAS (SCM calls) | 18 |
| **SLPI** | `qcom_adsp_pil.c` | Standard PAS (SCM calls) | 12 |

The modem uses a completely different mechanism (MBA/PBL with RMB mailbox
registers) because it needs to authenticate its own boot chain. ADSP/CDSP/SLPI
use the standard PAS (Peripheral Authentication Service) via SCM
(Secure Channel Manager) calls to TrustZone.

---

## 2. ADSP Loading — `qcom_adsp_pil.c`

**File:** `drivers/remoteproc/qcom_adsp_pil.c`

### 2.1 Device Tree Configuration

```c
static const struct adsp_data adsp_resource_init = {
    .crash_reason_smem = 423,       /* SMEM item for crash reason */
    .firmware_name = "adsp.mdt",    /* Firmware file name */
    .pas_id = 1,                    /* PAS identifier */
    .has_aggre2_clk = false,
    .ssr_name = "lpass",            /* Subsystem restart name */
};

static const struct adsp_data slpi_resource_init = {
    .crash_reason_smem = 424,
    .firmware_name = "slpi.mdt",
    .pas_id = 12,
    .has_aggre2_clk = true,
    .ssr_name = "dsps",
};
```

### 2.2 Load Sequence

```
┌──────────────────────────────────────────────────────────────┐
│ 1. adsp_probe()                                              │
│    - rproc_alloc() with firmware_name "adsp.mdt"             │
│    - adsp_alloc_memory_region() — parse "memory-region"      │
│      from DT, ioremap the carveout                           │
│    - adsp_init_clock() — get "xo" clock                      │
│    - adsp_init_regulator() — get "cx" and "px" supplies      │
│    - Request IRQs: wdog, fatal, ready, handover, stop-ack    │
│    - qcom_smem_state_get("stop") — SMP2P stop bit            │
│    - qcom_add_glink_subdev() — GLINK transport               │
│    - qcom_add_smd_subdev() — SMD transport                   │
│    - qcom_add_ssr_subdev() — subsystem restart ("lpass")     │
├──────────────────────────────────────────────────────────────┤
│ 2. adsp_load() — called by remoteproc core                   │
│    → qcom_mdt_load(dev, fw, "adsp.mdt", pas_id=1,            │
│                     mem_region, mem_phys, mem_size)          │
│                                                              │
│    Inside qcom_mdt_load() (drivers/soc/qcom/mdt_loader.c):   │
│    a. qcom_scm_pas_init_image(1, mdt_data, mdt_size)         │
│       → SCM: SVC_PIL(0x2), INIT_IMAGE(0x1)                   │
│       → TrustZone receives MDT header (hash + signature)     │
│    b. For each PT_LOAD phdr:                                 │
│       - Construct filename: "adsp.bNN"                       │
│       - request_firmware_into_buf("adsp.bNN", ...)           │
│       - Copy segment to mem_region + (p_paddr - mem_reloc)   │
│       - Zero BSS: memset(ptr + filesz, 0, memsz - filesz)    │
│    c. qcom_scm_pas_mem_setup(1, mem_phys, mem_size)          │
│       → SCM: SVC_PIL(0x2), MEM_SETUP(0x2)                    │
│       → TrustZone configures XPU/MPU protection              │
├──────────────────────────────────────────────────────────────┤
│ 3. adsp_start()                                              │
│    - clk_prepare_enable(xo)                                  │
│    - regulator_enable(cx_supply)                             │
│    - regulator_enable(px_supply)                             │
│    - qcom_scm_pas_auth_and_reset(1)                          │
│       → SCM: SVC_PIL(0x2), AUTH_AND_RESET(0x5)               │
│       → TrustZone (QSEE):                                    │
│         a. Verify hash segment against loaded segments       │
│         b. Verify X.509 chain against fused root key hash    │
│         c. If valid: release ADSP core from reset            │
│         d. If invalid: auth fails, ADSP stays off            │
│    - wait_for_completion_timeout(start_done, 5000ms)         │
│      → Completed by adsp_handover_interrupt()                │
├──────────────────────────────────────────────────────────────┤
│ 4. ADSP boots at entry point 0x90b00000                      │
│    - QuRT kernel init                                        │
│    - APR services register (CORE, AFE, ASM, ADM, CVS, CVP...) │
│    - GLINK channels open                                     │
│    - "adsp is now up" → handover IRQ → start_done complete   │
└──────────────────────────────────────────────────────────────┘
```

### 2.3 Stop Sequence

```
adsp_stop():
  1. qcom_smem_state_update_bits(state, BIT(stop_bit), BIT(stop_bit))
     → Signal ADSP to shut down via SMP2P
  2. wait_for_completion_timeout(stop_done, 5000ms)
     → Completed by adsp_stop_ack_interrupt()
  3. qcom_smem_state_update_bits(state, BIT(stop_bit), 0)
  4. qcom_scm_pas_shutdown(1)
     → SCM: SVC_PIL(0x2), SHUTDOWN(0x6)
```

### 2.4 Interrupt Handling

| IRQ | Handler | Purpose |
|-----|---------|---------|
| `wdog` | `adsp_wdog_interrupt()` | Watchdog bark → `rproc_report_crash(RPROC_WATCHDOG)` |
| `fatal` | `adsp_fatal_interrupt()` | Fatal error → read SMEM item 423 for crash reason string |
| `ready` | `adsp_ready_interrupt()` | ADSP ready notification (no-op) |
| `handover` | `adsp_handover_interrupt()` | Boot complete → `complete(&start_done)` |
| `stop-ack` | `adsp_stop_ack_interrupt()` | Stop acknowledged → `complete(&stop_done)` |

---

## 3. CDSP Loading — `cdsp-loader.c` + `pil-tz-generic`

**Files:**
- `drivers/soc/qcom/qdsp6v2/cdsp-loader.c`
- Device tree: `arch/arm64/boot/dts/19721/atoll.dtsi` (node `qcom,turing@8300000`)

### 3.1 Device Tree Configuration

```dts
qcom,turing@8300000 {
    compatible = "qcom,pil-tz-generic";
    reg = <0x8300000 0x100000>;

    vdd_cx-supply = <&VDD_CX_LEVEL>;
    vdd_mx-supply = <&VDD_MX_LEVEL>;
    qcom,proxy-reg-names = "vdd_cx", "vdd_mx";

    clocks = <&clock_rpmh RPMH_CXO_CLK>;
    clock-names = "xo";
    qcom,proxy-clock-names = "xo";

    qcom,pas-id = <18>;              ← CDSP PAS ID
    qcom,proxy-timeout-ms = <10000>;
    qcom,smem-id = <601>;
    qcom,minidump-id = <7>;
    qcom,sysmon-id = <7>;
    qcom,ssctl-instance-id = <0x17>;
    qcom,firmware-name = "cdsp";     ← Firmware file prefix
};
```

### 3.2 Load Sequence

The CDSP uses the generic `qcom,pil-tz-generic` driver (not `qcom_adsp_pil.c`).
The `cdsp-loader.c` module provides a sysfs interface to trigger loading:

```
┌──────────────────────────────────────────────────────────────┐
│ 1. Userspace writes "1" to /sys/kernel/boot_cdsp/boot        │
│    → cdsp_boot_store() → cdsp_loader_do()                    │
├──────────────────────────────────────────────────────────────┤
│ 2. cdsp_loader_do()                                          │
│    - Read "qcom,proc-img-to-load" from DT → "cdsp"           │
│    - subsystem_get("cdsp")                                   │
│      → Triggers the pil-tz-generic driver's probe/start      │
├──────────────────────────────────────────────────────────────┤
│ 3. pil-tz-generic driver (not in this kernel tree, but       │
│    follows the same PAS pattern as qcom_adsp_pil.c):         │
│    a. request_firmware("cdsp.mdt")                           │
│    b. qcom_scm_pas_init_image(18, mdt_data, mdt_size)        │
│    c. Load segments: request_firmware("cdsp.bNN")            │
│    d. qcom_scm_pas_mem_setup(18, mem_phys, mem_size)         │
│    e. qcom_scm_pas_auth_and_reset(18)                        │
│       → TrustZone verifies and releases CDSP from reset      │
├──────────────────────────────────────────────────────────────┤
│ 4. CDSP boots at entry point 0x8ed00000                      │
│    - QuRT kernel init                                        │
│    - fastRPC endpoints open                                  │
│    - SSC (sensor) services register                          │
│    - SSR (subsystem restart) notifications via GLINK         │
└──────────────────────────────────────────────────────────────┘
```

### 3.3 Sysfs Interface

```
/sys/kernel/boot_cdsp/boot
  Write "1" → boot CDSP (subsystem_get)
  Write "0" → unload CDSP (subsystem_put)
```

---

## 4. MDT Loader — `mdt_loader.c`

**File:** `drivers/soc/qcom/mdt_loader.c`

### 4.1 Key Functions

```c
// Compute total memory needed from program headers
ssize_t qcom_mdt_get_size(const struct firmware *fw)

// Load firmware segments into memory region
// Called by both ADSP (qcom_adsp_pil.c) and generic PIL drivers
int qcom_mdt_load(struct device *dev, const struct firmware *fw,
                  const char *firmware, int pas_id, void *mem_region,
                  phys_addr_t mem_phys, size_t mem_size)

// Find resource table in MDT
struct resource_table *qcom_mdt_find_rsc_table(...)
```

### 4.2 Segment Loading Algorithm

```c
// For each program header:
for (i = 0; i < ehdr->e_phnum; i++) {
    phdr = &phdrs[i];

    // Skip non-LOAD, hash, and zero-size segments
    if (!mdt_phdr_valid(phdr))
        continue;

    // Compute offset in carveout
    offset = phdr->p_paddr - mem_reloc;
    ptr = mem_region + offset;

    // Load segment file if it has file data
    if (phdr->p_filesz) {
        sprintf(fw_name + fw_name_len - 3, "b%02d", i);
        request_firmware_into_buf(&seg_fw, fw_name, dev,
                                  ptr, phdr->p_filesz);
    }

    // Zero BSS portion
    if (phdr->p_memsz > phdr->p_filesz)
        memset(ptr + phdr->p_filesz, 0,
               phdr->p_memsz - phdr->p_filesz);
}
```

### 4.3 Relocation Handling

If any program header has the `QCOM_MDT_RELOCATABLE` flag:
- `mem_reloc = min_addr` (lowest physical address among all segments)
- `qcom_scm_pas_mem_setup()` is called to configure TrustZone for relocation

Otherwise:
- `mem_reloc = mem_phys` (the carveout base address from DT)

---

## 5. SCM PAS Commands — `qcom_scm.h`

**File:** `drivers/firmware/qcom_scm.h`

```c
#define QCOM_SCM_SVC_PIL              0x2
#define QCOM_SCM_PAS_INIT_IMAGE_CMD   0x1
#define QCOM_SCM_PAS_MEM_SETUP_CMD    0x2
#define QCOM_SCM_PAS_AUTH_AND_RESET_CMD 0x5
#define QCOM_SCM_PAS_SHUTDOWN_CMD     0x6
#define QCOM_SCM_PAS_IS_SUPPORTED_CMD 0x7
#define QCOM_SCM_PAS_MSS_RESET        0xa
```

### 5.1 SCM Call Flow

| Step | SCM Service | Command | Description |
|------|------------|---------|-------------|
| 1 | `QCOM_SCM_SVC_PIL` (0x2) | `PAS_INIT_IMAGE` (0x1) | Send MDT header (hash + signature) to TrustZone |
| 2 | `QCOM_SCM_SVC_PIL` (0x2) | `PAS_MEM_SETUP` (0x2) | Configure XPU/MPU protection for carveout |
| 3 | `QCOM_SCM_SVC_PIL` (0x2) | `PAS_AUTH_AND_RESET` (0x5) | Verify signature and release DSP from reset |
| 4 | `QCOM_SCM_SVC_PIL` (0x2) | `PAS_SHUTDOWN` (0x6) | Shut down the DSP |

---

## 6. Modem Loading — `qcom_q6v5_pil.c` (for comparison)

**File:** `drivers/remoteproc/qcom_q6v5_pil.c`

The modem uses a fundamentally different **MBA/PBL** mechanism:

```
┌──────────────────────────────────────────────────────────────┐
│ 1. q6v5_start()                                              │
│    - Enable proxy regulators (mx, cx, pll)                   │
│    - Enable proxy clocks (xo)                                │
│    - Enable active regulators (mss)                          │
│    - Deassert mss_restart                                    │
│    - Enable active clocks (iface, bus, mem)                  │
│    - Write MBA phys address to RMB_MBA_IMAGE_REG             │
│    - q6v5proc_reset() — toggle QDSP6SS reset registers       │
│      → PBL (Primary Boot Loader) runs first                  │
│      → PBL loads and authenticates MBA                       │
│      → MBA (Modem Boot Authenticator) unlocks XPU            │
├──────────────────────────────────────────────────────────────┤
│ 2. q6v5_mpss_load()                                          │
│    - request_firmware("modem.mdt")                           │
│    - q6v5_mpss_init_image() — send MDT to MBA via RMB        │
│      → Write phys to RMB_PMI_META_DATA_REG                   │
│      → Write RMB_CMD_META_DATA_READY to RMB_MBA_COMMAND_REG  │
│      → Wait for RMB_MBA_META_DATA_AUTH_SUCCESS               │
│    - For each PT_LOAD phdr:                                  │
│      - request_firmware("modem.bNN")                         │
│      - Copy to MPSS region                                   │
│      - Update RMB_PMI_CODE_LENGTH_REG                        │
│    - Write RMB_CMD_LOAD_READY → MBA authenticates segments   │
│    - Wait for RMB_MBA_AUTH_COMPLETE                          │
├──────────────────────────────────────────────────────────────┤
│ 3. Modem boots at entry point                                │
│    - Wait for handover interrupt (start_done)                │
└──────────────────────────────────────────────────────────────┘
```

### 6.1 RMB (Remote Mailbox) Registers

| Register | Offset | Purpose |
|----------|--------|---------|
| `RMB_MBA_IMAGE_REG` | 0x00 | MBA image physical address |
| `RMB_PBL_STATUS_REG` | 0x04 | PBL status (1 = success) |
| `RMB_MBA_COMMAND_REG` | 0x08 | Command to MBA (1=meta ready, 2=load ready) |
| `RMB_MBA_STATUS_REG` | 0x0C | Status from MBA |
| `RMB_PMI_META_DATA_REG` | 0x10 | MDT metadata physical address |
| `RMB_PMI_CODE_START_REG` | 0x14 | Code start address |
| `RMB_PMI_CODE_LENGTH_REG` | 0x18 | Total code length |

### 6.2 MBA Status Values

| Value | Name | Meaning |
|-------|------|---------|
| 0x1 | `RMB_MBA_XPU_UNLOCKED` | XPU protection unlocked |
| 0x2 | `RMB_MBA_XPU_UNLOCKED_SCRIBBLED` | XPU unlocked (with scribble) |
| 0x3 | `RMB_MBA_META_DATA_AUTH_SUCCESS` | MDT header authenticated |
| 0x4 | `RMB_MBA_AUTH_COMPLETE` | All segments authenticated |

---

## 7. PAS ID Reference (SM7125/atoll)

From `arch/arm64/boot/dts/19721/atoll.dtsi`:

| Subsystem | PAS ID | SMEM ID | SSCTL ID | Node Name | Firmware |
|-----------|--------|---------|----------|-----------|----------|
| Modem | 4 | 421 | 0x12 | — | modem.mdt |
| **ADSP** | **1** | **423** | **0x14** | qcom,lpass@62400000 | adsp.mdt |
| **CDSP** | **18** | **601** | **0x17** | qcom,turing@8300000 | cdsp.mdt |
| SLPI | 12 | 424 | — | — | slpi.mdt |
| NPU | 23 | 622 | 0x18 | qcom,npu@9800000 | npu.mdt |
| Venus | 9 | — | — | qcom,venus@aae0000 | venus.mdt |
| IPA_FWS | 15 | — | — | — | ipa_fws.mdt |

---

## 8. What the AP Expects from ADSP/CDSP

### 8.1 From ADSP (via APR over GLINK)

| Service | What AP Sends | What ADSP Returns |
|---------|--------------|-------------------|
| **CORE** (0x03) | Version query, license data, topology registration, shared memory map | Version info, license status, map handles |
| **AFE** (0x04) | Port config (I2S/SLIMbus/PDM), clock settings, ANC/AANC params, sidetone | Port status, hardware delay info |
| **ASM** (0x07) | Stream open/close, format config, buffer addresses, pause/flush/EOS | Buffer done events, EOS confirmation, error events |
| **ADM** (0x08) | COPP open/close, routing matrix, volume, calibration data | Routing status, volume applied |
| **CVS** (0x0A) | Voice stream start/stop, network type, mute | Stream state, vocoder sync |
| **CVP** (0x0B) | Vocproc config, volume, device config, calibration columns | Vocproc status, volume applied |
| **LSM** (0x0D) | Sound model data, keyword config | Keyword detection events |

### 8.2 From CDSP (via fastRPC / QMI)

| Service | What AP Sends | What CDSP Returns |
|---------|--------------|-------------------|
| **fastRPC** | Invoke requests (function calls with arguments), mmap/munmap | Return values, output buffers |
| **SSC** | Sensor config, polling rates, batching commands | Sensor data events, FIFO data |
| **ADSPPM** | Clock/bandwidth votes | Clock frequency changes, BW allocations |
| **SSR** | Subsystem restart notifications | State change events (UP/DOWN) |

---

*Analysis generated 2026-12-24 from vendor kernel source.
Part of the Luma phone project.*
