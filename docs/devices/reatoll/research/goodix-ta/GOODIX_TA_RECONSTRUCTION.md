<!-- SPDX-License-Identifier: CC-BY-4.0 -->

> **Provenance blocker:** direct decompilation-derived source material is withheld from the current tree pending maintainer/legal review. See [`PROVENANCE-BLOCKED.md`](../PROVENANCE-BLOCKED.md). These notes are not a license grant or a buildable-source claim.

# Goodix Fingerprint TA — Clean-Room Reconstruction Report

**Target:** Realme 6 Pro (SM7125, codename `reatoll`)
**Component:** Goodix fingerprint Trusted Application (`goodixfp.mdt` + `goodixfp.b00`–`b07`)
**Input SHA-256:** `1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af`
**Label:** Clean-room reconstruction from binary analysis — **NOT original Goodix/Qualcomm source code**

---

## 1. Executive Summary

This report documents the clean-room reconstruction of the Goodix fingerprint
Trusted Application (TA) running in the Qualcomm Secure Execution Environment
(QSEE) on the Realme 6 Pro. The TA is a PAS-signed binary — custom builds
cannot be loaded on the device — so the goal is **reviewable source code**
that documents what the binary does.

The reconstruction builds on a prior project
(`reatoll-firmware-reconstruction-r1`) which validated several low-level
functions through QEMU differential testing. This report completes the two
remaining partial reconstructions (`cpl_memcpy`, `gf_free`) and adds new
reconstructions for security-critical function groups.

### Reconstruction Status at a Glance

| Function Group | Status | Evidence Level |
|---|---|---|
| `cpl_memcpy` (0x69e2a, 306 bytes, 114 instr) | **Complete** | 5,492 QEMU differential cases, 57-check reports, 12 negative controls |
| `cpl_memset` (0x69f5c, 22 bytes wrapper) | **Complete** | 3,657 three-way cases, 50-check reports |
| `cpl_memcmp` (0x68bb0 wrapper + 0x6c7b0 impl) | **Complete** | 320 three-way cases, 46-check reports |
| `cpl_malloc` / `cpl_free` / `cpl_realloc` | **Complete** (tail-call wrappers) | Direct disassembly (4 bytes each) |
| `gf_malloc` (0x67198, 136 bytes) | **Reconstructed** | Disassembly analysis (53 instructions) |
| `gf_free` (0x67220, 10 bytes) | **Complete** (local path) | 58 static/dynamic checks, 8-case QEMU domain |
| `gf_free` → `qsee_free` (external) | **Open** | GOT/PLT/veneer path documented; external semantics unrecovered |
| `gf_realloc` (0x67250, 46 bytes) | **Reconstructed** | Disassembly analysis (19 instructions) |
| `gf_malloc_with_default_value` (0x6722a, 38 bytes) | **Reconstructed** | Disassembly analysis (15 instructions) |
| `gf_spi_init` (0x655f8, 4 bytes) | **Complete** | Direct disassembly (2 instructions) |
| `gf_secspi_open` (0x65600, 196 bytes) | **Reconstructed** | Disassembly analysis (82 instructions) |
| `gf_secspi_close` (0x656c4, 144 bytes) | **Reconstructed** | Disassembly analysis (57 instructions) |
| `gf_spi_write` (0x6593c, 284 bytes) | **Reconstructed** | Disassembly analysis (111 instructions) |
| `gf_spi_read` (0x65a58, 316 bytes) | **Reconstructed** | Disassembly analysis (120 instructions) |
| `gf_aes_encrypt` / `gf_aes_decrypt` | **Reconstructed** | Disassembly analysis (16 instructions each) |
| `gf_tee_*` (object storage) | **Partial** | Ghidra shows error stubs only; SFS call patterns inferred |
| `gf_fingerlist_*` (template list) | **Partial** | Disassembly shape analyzed; full logic requires more work |
| `gf_ta_create_entry_point` (0x17acc, 304 bytes) | **Reconstructed** | Disassembly analysis (97 instructions) |
| `gf_ta_invoke_cmd_entry_point` (0x185b0, 9700 bytes) | **Not reconstructed** | TBB dispatch validated by prior work; full switch requires analysis |
| `EncodeFingerTemplate` / `DecodeFingerTemplate` | **Not reconstructed** | 3476/8100 bytes; dedicated analysis needed |
| `fingerFeatureRecognition` (matching) | **Not reconstructed** | Core biometric algorithm; most complex part |
| HMAC functions (`gf_set/get_hmac_key`, `gf_generate_hmac_*`) | **Not reconstructed** | Ghidra shows error stubs; QSEE HMAC syscall used |

---

## 2. TA Architecture

### 2.1 Binary Format

The TA firmware consists of 9 files:

| File | Role |
|---|---|
| `goodixfp.mdt` | MDT header — ELF32 little-endian ARM with 8 program headers |
| `goodixfp.b00` | First loadable segment (MDT = b00 \|\| b01) |
| `goodixfp.b01`–`b07` | Additional loadable segments |

Each `bNN` file size equals its corresponding `p_filesz` in the MDT program
headers. The reconstructed ELF (`ta.elf`) is 5,138,999 bytes.

### 2.2 Memory Map

The TA executes in the secure world with the following address space layout
(recovered from ELF program headers and symbol addresses):

```
0x00000000 - 0x00016c7b0   Executable segment (PH #2, file offset 0x3000)
                           ├── 0x00000000-0x00000110:  PLT stubs (ARM mode)
                           ├── 0x00000110-0x00016c7b0: TA code (Thumb mode)
                           │   ├── 0x00010000: QSEE import wrappers
                           │   ├── 0x000285b0: gf_ta_invoke_cmd_entry_point
                           │   ├── 0x00067198: gf_malloc
                           │   ├── 0x00069e2a: cpl_memcpy
                           │   └── ...
                           └── 0x00016c7b0:  Thumb→ARM veneers
0x004d3060                 GOT entry for qsee_free (relocation 21)
0x004e3000+                GOT/data segment
0x004f7000+                Import address table (IAT)
```

**Address mapping note:** Ghidra virtual addresses are offset by +0x10000
from raw binary addresses. Example: `cpl_memcpy` is at raw 0x69e2a =
Ghidra 0x79e2a.

### 2.3 Entry Points

The TA follows the GlobalPlatform TEE API convention:

| Entry Point | Raw Address | Size | Purpose |
|---|---|---|---|
| `gf_ta_create_entry_point` | 0x17acc | 304 bytes | TA load: config init, sensor init, context init |
| `gf_ta_destroy_entry_point` | 0x17ed4 | 248 bytes | TA unload: cleanup |
| `gf_ta_invoke_cmd_entry_point` | 0x185b0 | 9700 bytes | Main command dispatcher |
| `gf_ta_invoke_dump_cmd_entry_point` | 0x1b1e0 | — | Debug dump commands |
| `gf_ta_invoke_test_cmd_entry_point` | 0x1c96c | — | Factory test commands |
| `gf_ta_invoke_user_cmd_entry_point` | 0x204b4 | — | User commands |

### 2.4 QSEE Syscall Interface

The TA imports ~67 QSEE services through a PLT/GOT mechanism:

1. **Thumb code** executes `blx #0xNN` to a PLT stub (ARM mode, at 0x00-0x110)
2. **PLT stub** loads the target address from a GOT entry and jumps to it
3. **Runtime loader** resolves GOT entries when the TA is loaded
4. **Frozen image** has all import GOT entries zeroed

Key imports (PLT offset → symbol):

| PLT | Symbol | Used By |
|---|---|---|
| 0x00 | `qsee_printf` | Logging |
| 0x0c | `qsee_log` | Logging |
| 0x54 | `qsee_spi_open` | `gf_secspi_open` |
| 0x60 | `qsee_spi_close` | `gf_secspi_close` |
| 0x6c-0x9c | `qsee_tlmm_*` | `gf_hw_cs_high` (GPIO control) |
| 0xa8 | `qsee_spi_write` | `gf_spi_write` |
| 0xb4 | `qsee_spi_full_duplex` | `gf_spi_read` |
| 0xe4 | `qsee_hmac` | HMAC operations |
| 0xf0 | `qsee_malloc` | `gf_malloc`, `gf_realloc` |
| 0xfc | `qsee_free` | `gf_free` (via veneer 0x16c7b0) |

Additional imports (SFS, FTS, cipher, RSA) are used by the template storage
and crypto subsystems.

### 2.5 Stack Protection

Nearly all non-trivial functions use a stack canary:

```
Prologue:  push {r4-r7, lr}; add r7, sp, #0xc; str fp, [sp, #-4]!; sub sp, #N
           ldr  rX, [GOT_canary]; ldr rX, [rX]; str rX, [sp, #N-4]
Epilogue:  ldr  r0, [GOT_canary]; ldr r1, [sp, #N-4]; ldr r0, [r0]
           subs r0, r0, r1
           itttt eq → return normally
           bl   #0x6bb64  (stack_chk_fail) on mismatch
```

---

## 3. Function Inventory

### 3.1 Memory Management (`cpl_memory.c`)

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `cpl_malloc` | 0x68ba4 | 4 bytes | Tail-call to `gf_malloc_with_default_value` |
| `cpl_realloc` | 0x68ba8 | 4 bytes | Tail-call to `gf_realloc` |
| `cpl_free` | 0x68bac | 4 bytes | Tail-call to `gf_free` |
| `cpl_memcmp` | 0x68bb0 | 4 bytes | Tail-call to internal memcmp at 0x6c7b0 |
| `cpl_memset` | 0x69f5c | 22 bytes | Wrapper: NULL check + call internal memset at 0x6cafc |
| `cpl_memcpy` | 0x69e2a | 306 bytes | Full memcpy with NEON optimization and huge-path |
| `gf_malloc` | 0x67198 | 136 bytes | `qsee_malloc` wrapper with error logging + canary |
| `gf_free` | 0x67220 | 10 bytes | NULL check + branch to `qsee_free` via veneer |
| `gf_realloc` | 0x67250 | 46 bytes | Alloc-new + copy (NOT a true realloc — leaks old ptr) |
| `gf_malloc_with_default_value` | 0x6722a | 38 bytes | `qsee_malloc` + memset with default value |

### 3.2 SPI Communication (`gf_spi.c`)

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `gf_spi_init` | 0x655f8 | 4 bytes | Stub — always returns 0 |
| `gf_secspi_open` | 0x65600 | 196 bytes | Opens secure SPI channel via `qsee_spi_open` |
| `gf_secspi_close` | 0x656c4 | 144 bytes | Closes SPI + raises CS GPIO |
| `gf_hw_cs_high` | 0x65754 | — | Drives CS GPIO high via `qsee_tlmm_*` |
| `gf_spi_write` | 0x6593c | 284 bytes | SPI write with clock speed selection |
| `gf_spi_read` | 0x65a58 | 316 bytes | SPI full-duplex read with clock speed selection |

**SPI clock speeds:** 960 kHz (≤4 bytes), 4.8 MHz (≤8 bytes), 9.6 MHz (>8 bytes).

### 3.3 Cryptography (`gf_crypto.c`)

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `gf_aes_encrypt` | 0x6714c | 38 bytes | Data-movement wrapper (NOT actual AES) |
| `gf_aes_decrypt` | 0x67172 | 38 bytes | Data-movement wrapper (NOT actual AES) |
| `gf_set_hmac_key` | 0x665b0 | 1060 bytes | HMAC key injection (not yet reconstructed) |
| `gf_get_hmac_key` | 0x662c4 | 372 bytes | HMAC key retrieval (not yet reconstructed) |
| `gf_generate_hmac_enroll` | 0x66c20 | 364 bytes | Enroll HMAC generation (not yet reconstructed) |
| `gf_generate_hmac_authenticate` | 0x66f4c | 512 bytes | Auth HMAC generation (not yet reconstructed) |

**Finding:** The functions named `gf_aes_encrypt`/`gf_aes_decrypt` do NOT
perform AES. They are simple data-copy wrappers around `ta_internal_memcpy`
(0x6c7ce). Actual cryptographic operations use QSEE cipher/HMAC syscalls or
the obfuscated algorithm functions.

### 3.4 Template Storage (`gf_tee.c`)

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `gf_tee_object_exist` | 0x67280 | 200 bytes | Check if secure object exists |
| `gf_tee_open_object` | 0x67348 | 512 bytes | Open secure object (SFS) |
| `gf_tee_get_object_size` | 0x67548 | — | Get object size |
| `gf_tee_read_object_data` | 0x6770c | 484 bytes | Read from secure object |
| `gf_tee_write_object_data` | 0x678f0 | 480 bytes | Write to secure object |
| `gf_tee_delete_object` | 0x67ad0 | — | Delete secure object |
| `gf_tee_close_object` | 0x67cc8 | — | Close object handle |
| `EncodeFingerTemplate` | 0xd0c2c | 3476 bytes | Serialize template for storage |
| `DecodeFingerTemplate` | 0xd1d94 | 8100 bytes | Deserialize template from storage |
| `SizeofFingerTemplate` | 0xd4b7c | — | Compute serialized template size |

### 3.5 Finger List Management (`gf_fingerlist.c`)

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `gf_fingerlist_init` | 0x2528 | — | Initialize list |
| `gf_fingerlist_destroy` | 0x2c62c | — | Destroy list |
| `gf_fingerlist_add_finger_node` | 0x2c5c | 764 bytes | Allocate + link new node |
| `gf_fingerlist_generate_finger_id` | 0x2f58 | — | Generate unique finger ID |
| `gf_fingerlist_add` | 0x31f0 | 1764 bytes | Add template (enrollment storage) |
| `gf_fingerlist_remove` | 0x3b04 | 800 bytes | Remove template |
| `gf_fingerlist_enumerate` | 0x38d4 | — | List enrolled fingers |
| `gf_fingerlist_authenticate` | 0x47d8 | 396 bytes | Search list for matching template |
| `gf_fingerlist_find_finger_by_id` | 0x2944 | — | Look up node by ID |

### 3.6 Fingerprint Matching

| Function | Raw VA | Size | Description |
|---|---|---|---|
| `fingerFeatureRecognition` | 0x10beb4 | 716 bytes | Core feature matching |
| `fingerFeatureRecognitionNoStrategy` | 0x113e1c | 234 bytes | Matching without strategy |
| `FpRecogPreProc` | 0x1242a8 | — | Pre-processing before match |
| `FpRecogPostProc` | 0x1242cc | — | Post-processing after match |
| `bio_set_auth_result` | 0x13bef0 | 368 bytes | Set authentication result token |
| `bio_get_auth_result` | 0x13c060 | 468 bytes | Get authentication result token |
| `bio_serialize_auth_result` | 0x13c360 | — | Serialize auth result for HAL |
| `gf_bio_set_auth_result` | 0x6a7bc | 696 bytes | Goodix-specific auth result |

### 3.7 Command Dispatch (`gf_ta_entry.c`)

The main dispatcher (`gf_ta_invoke_cmd_entry_point` @ 0x185b0, 9700 bytes)
routes commands from the non-secure world. Known command IDs:

| Command ID | Name | Handler |
|---|---|---|
| 1000 | `GF_CMD_DETECT_SENSOR` | `gf_hw_detect_sensor` @ 0x40450 |
| 1001 | `GF_CMD_INIT` | `gf_milan_chip_init` @ 0x40ec8 |
| 1005 | `GF_CMD_INIT_FINISHED` | `gf_base_init_finished` @ 0x320d8 |
| 1006 | `GF_CMD_PRE_ENROLL` | `gf_ta_pre_enroll` @ 0x24518 |
| 1007 | `GF_CMD_ENROLL` | `gf_ta_enroll` @ 0x24894 |
| 1008 | `GF_CMD_POST_ENROLL` | `gf_ta_post_enroll` @ 0x25d30 |
| 1009 | `GF_CMD_CANCEL` | `gf_ta_cancel` @ 0x2614c |
| 1010 | `GF_CMD_AUTHENTICATE` | `gf_fingerlist_authenticate` path |
| 1012 | `GF_CMD_SAVE` | `gf_fingerlist_add` + TEE storage |
| 1013 | `GF_CMD_REMOVE` | `gf_ta_remove` @ 0x273d8 |
| 1014 | `GF_CMD_SET_ACTIVE_GROUP` | `gf_ta_set_active_group` @ 0x277d8 |
| 1015 | `GF_CMD_ENUMERATE` | `gf_ta_enumerate` @ 0x27944 |
| 1016 | `GF_CMD_IRQ` | `gf_irq` @ 0x6ce1c |
| 1052 | `TEST_INTERRUPT_PIN` | Test command |
| 1060 | `TEST_UNTRUSTED_ENROLL` | Test command |
| 1086 | `GF_CMD_AUTHENTICATE_FINISH` | Auth completion |

---

## 4. Completed Reconstructions

### 4.1 `cpl_memcpy` — COMPLETE (114 instructions, 306 bytes)

**Address:** 0x69e2a..0x69f5c (raw), 0x79e2a..0x79f5c (Ghidra)

The prior reconstruction validated all 114 instructions through 5,492 QEMU
differential test cases. This report completes the documentation:

**Behavior:**
1. NULL destination → return NULL
2. NULL source or count==0 → return original destination
3. Overlap detected → return original destination without copying
4. count ≥ 0x40000000 → **huge path**: byte-by-byte 8-byte chunks,
   returns `dst + (count & ~7)` (NOT the original dst)
5. count < 8 → byte-by-byte tail loop only
6. count ≤ 15 → 8-byte NEON copy + byte tail
7. count > 15 → NEON 64-byte block loop + 16-byte cleanup + byte tail

**Key detail — huge path return value:** The hardware advances `r0` by 8 per
chunk in the huge-path loop. The byte tail uses a separate index register
(`r2`) and does NOT advance `r0`. Final return = `original_dst + (count & ~7)`.

**Flag fix (from prior work):** The guard at 0x69e50 uses `sub.w r8, r2, #1`
(S-bit=0, flags NOT set), not `subs.w`. Flags are dead on every path — the
normal flow has `cmp r8, r6` at 0x69e58 which unconditionally overwrites flags,
and the huge-path entry has `subs r2, r2, r3` at 0x69ef2 (16-bit, always sets
flags) before any consumer. Confirmed by 672 normal-flow + 8,160 huge-path runs
across all 16 initial APSR states.

**Limits:** Actual end-to-end copies of ≥1 GiB have not been executed
(environment limitation, not a semantic gap). The C model reproduces final
memory state and return value, not the transient NEON load/store sequence.

### 4.2 `gf_free` — COMPLETE (local path), OPEN (external `qsee_free`)

**Address:** 0x67220..0x6722a (raw), 10 bytes, 4 instructions

```
0x67220: cmp  r0, #0
0x67222: it   ne
0x67224: bne.w #0x16c7b0    ; Thumb→ARM veneer
0x67228: bx   lr            ; return (NULL case)
```

**Full call path for non-NULL pointer:**

```
gf_free (Thumb) @ 0x67220
  → bne.w #0x16c7b0 (veneer: Thumb→ARM switch)
  → veneer @ 0x16c7b0: ldr pc, [pc, #0]; .word 0xfc
  → PLT 0xfc (ARM): ldr ip, [pc, #...]; ldr pc, [ip]
  → GOT 0x4d3060 (relocation 21, symbol 859 "qsee_free")
  → qsee_free(ptr)  [external — resolved by runtime loader]
```

**What is validated:**
- NULL input returns locally without external call (statically + 8-case QEMU)
- Non-NULL input branches to veneer 0x16c7b0 (statically confirmed)
- Veneer switches to ARM and targets PLT 0xfc (byte + PC-arithmetic verified)
- PLT 0xfc is relocation 21 for undefined symbol `qsee_free` (859), GOT 0x4d3060
- All 67 PLT entries match their relocations (independent calculation)
- Frozen GOT 0x4d3060 is zero (runtime loader state unknown)

**What remains OPEN (M1-Goodix-external-qsee_free):**
- The real `qsee_free` implementation, prototype, and side effects
- Runtime loader relocation state
- No implementation evidence exists in the frozen image

**Do NOT claim** external `qsee_free` semantics or hardware behavior.

### 4.3 `gf_malloc` — RECONSTRUCTED (53 instructions, 136 bytes)

Wrapper around `qsee_malloc` (PLT 0xf0) with:
- Stack canary protection
- Error logging path (gf_ta_sprintf + gf_get_cur_time + qsee_log) on NULL return
- Returns the allocated pointer in r0

### 4.4 `gf_realloc` — RECONSTRUCTED (19 instructions, 46 bytes)

**Important finding:** This is NOT a true realloc. It:
1. Allocates new memory via `qsee_malloc(new_size)`
2. If both old and new pointers are non-NULL, copies `new_size` bytes from old to new
3. Does NOT free the old pointer (memory leak by design or bug)
4. Returns the new pointer

### 4.5 SPI Functions — RECONSTRUCTED

All six SPI functions (`gf_spi_init`, `gf_secspi_open`, `gf_secspi_close`,
`gf_hw_cs_high`, `gf_spi_write`, `gf_spi_read`) are reconstructed from
disassembly. Key findings:

- `gf_spi_init` is a trivial stub returning 0
- `gf_secspi_open` configures SPI mode (1), bits/word (8), and calls `qsee_spi_open`
- `gf_spi_write`/`gf_spi_read` select clock speed based on transfer length
- `gf_spi_read` pre-zeros the receive buffer (except first byte) before the transfer
- All functions use stack canaries and extensive error logging

### 4.6 `gf_aes_encrypt`/`gf_aes_decrypt` — RECONSTRUCTED

**Finding:** Despite their names, these functions do NOT perform AES operations.
They are 16-instruction data-movement wrappers that call `ta_internal_memcpy`
(0x6c7ce). They return 0x3f2 (1010) on NULL parameters, 0 on success.
Actual AES operations use QSEE cipher syscalls or obfuscated algorithm functions.

---

## 5. Security Analysis

### 5.1 What the TA Protects

1. **Fingerprint template data** — Enrolled templates are stored in the TEE
   secure filesystem (`gf_tee_*` → `qsee_sfs_*`), encrypted and integrity-
   protected via FTS (`qsee_fts_*`). The non-secure world never sees raw
   template data.

2. **Fingerprint matching** — The actual match decision (`fingerFeatureRecognition`)
   happens entirely inside the TA. The non-secure world only receives a
   yes/no result token (HMAC-authenticated via `bio_set_auth_result`).

3. **SPI communication** — The fingerprint sensor is accessed exclusively
   from the secure world via `qsee_spi_*`. The non-secure world cannot
   directly read sensor data.

4. **HMAC keys** — Authentication result tokens are HMAC-signed with keys
   managed inside the TA (`gf_set_hmac_key`/`gf_get_hmac_key`). The keys
   are provisioned from the keymaster TA.

5. **Secure memory** — All TA heap allocations use `qsee_malloc`/`qsee_free`
   which allocate from the secure heap, inaccessible to the non-secure world.

### 5.2 Non-Secure World Communication

```
┌─────────────────┐     QSEECom      ┌──────────────────┐
│  goodixfpd      │ ────────────────▶ │  QSEE Runtime    │
│  (Linux daemon) │ ◀──────────────── │  (secure world)  │
└─────────────────┘   shared memory   └────────┬─────────┘
                                               │
                                      ┌────────▼─────────┐
                                      │  Goodix TA       │
                                      │  (goodixfp)      │
                                      │                  │
                                      │  ┌────────────┐  │
                                      │  │ SPI sensor │  │
                                      │  │ (GF3626)   │  │
                                      │  └────────────┘  │
                                      │                  │
                                      │  ┌────────────┐  │
                                      │  │ TEE SFS    │  │
                                      │  │ (templates)│  │
                                      │  └────────────┘  │
                                      └──────────────────┘
```

Commands are sent as structured requests through QSEECom shared memory.
The TA also runs **listener services** (file service, QIS) that call back
into the non-secure world for filesystem operations on behalf of the TA.

### 5.3 Attack Surface Observations

1. **Command dispatcher** (`gf_ta_invoke_cmd_entry_point`, 9700 bytes) —
   The largest function in the TA. Input validation at this boundary is
   critical. The prior reconstruction validated the TBB dispatchers.

2. **Shared buffer handling** — `qsee_register_shared_buffer` and
   `qsee_prepare_shared_buf_for_secure_read` mediate data exchange.
   Buffer size/offset validation is security-critical.

3. **Template parsing** — `DecodeFingerTemplate` (8100 bytes) parses
   persisted template data. Malformed templates could trigger memory
   corruption if bounds checks are insufficient.

4. **Integer overflow in `cpl_memcpy`** — The huge path threshold
   (0x40000000) and the `count - 1` calculation could be relevant for
   overflow analysis. The overlap check uses 32-bit arithmetic.

5. **`gf_realloc` memory leak** — The old pointer is never freed,
   which could be exploited for heap exhaustion if reachable from
   the non-secure world.

---

## 6. Prior Reconstruction Heritage

This work builds on `reatoll-firmware-reconstruction-r1` (2026-12-22),
which established:

| Checkpoint | Result |
|---|---|
| branch8 | 8 local-control-flow bodies, 757-case QEMU differential |
| branch3 | 3 bodies at 0x21d0, 0xad13c, 0xbf6b0; 395 cases |
| dispatch2 | TBB dispatchers 0x88bb8, 0x88bf0; 514 checks, 703 cases |
| cpl_memcmp | 14 instructions, 34 bytes; 320 three-way cases |
| cpl_memset | 68 instructions, 190 bytes; 3,657 three-way cases |
| cpl_memcpy (bounded) | 114 instructions, 306 bytes; 5,492 three-way cases |
| gf_free (local) | 4-instruction wrapper; 58 checks |
| literal-pool-r2 | 19 routines; 86-case clean runs |
| exclusion register | 136 addresses tracked across r2-r9 |

---

## 7. Deliverables

```
goodix-ta-completion/
├── GOODIX_TA_RECONSTRUCTION.md     (this report)
├── src/
│   ├── Makefile                     (documentation build)
│   ├── goodix_ta_types.h            (common types, QSEE PLT addresses)
│   ├── goodix_ta_qsee.h             (QSEE syscall interface)
│   ├── cpl_memory.c                 (cpl_* and gf_* memory functions)
│   ├── gf_spi.c                     (SPI communication)
│   ├── gf_crypto.c                  (crypto wrappers)
│   ├── gf_tee.c                     (TEE secure object storage)
│   ├── gf_fingerlist.c              (fingerprint template list)
│   └── gf_ta_entry.c                (TA entry points, command dispatch)
└── reference/
    ├── ta_decomp.c                  (233,815-line Ghidra decompilation)
    ├── goodixfp.disasm-summary.json (disassembly metadata)
    ├── goodixfp.symbols.json        (symbol table)
    └── disasm/                      (per-function disassembly files)
```

---

## 8. Constraints and Limits

- **All reconstructions are clean-room** from binary analysis. They are NOT
  original Goodix/Qualcomm source code.
- **The TA is PAS-signed.** Custom builds cannot be loaded on the device.
  Reviewable source is the goal, not a loadable binary.
- **External QSEE semantics are not claimed.** The `qsee_free` implementation,
  prototype, and side effects remain unrecovered.
- **No hardware qualification.** Static analysis and QEMU differential testing
  do not establish runtime equivalence on physical hardware.
- **Ghidra decompilation is incomplete** for functions using indirect PLT/GOT
  calls. Many functions show only error-path stubs in the decompilation.
- **Obfuscated function names** (e.g., `_4y32KT7z5cCh`, `b0vk3g6X8RjMs`) in
  the biometric algorithm core are not yet identified.

---

*Report generated as part of the Luma phone project (Realme 6 Pro Linux
bring-up). Clean-room reconstruction from binary analysis.*

## Limitations

This is a **partial clean-room reconstruction**. The TA command dispatch layer and entry points are documented, but the core fingerprint matching algorithm, template storage format, and cryptographic key derivation are **not reconstructed**. Do not treat this as a complete implementation.
