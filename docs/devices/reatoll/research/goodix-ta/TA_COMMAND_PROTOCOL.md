<!-- SPDX-License-Identifier: CC-BY-4.0 -->

> **Provenance blocker:** direct decompilation-derived source material is withheld from the current tree pending maintainer/legal review. See [`PROVENANCE-BLOCKED.md`](../PROVENANCE-BLOCKED.md). These notes are not a license grant or a buildable-source claim.

# Goodix TA — Command Protocol Specification

**Target:** Realme 6 Pro (SM7125, codename `reatoll`)
**Component:** Goodix fingerprint Trusted Application (`goodixfp`)
**Label:** Clean-room reconstruction from binary analysis — **NOT original Goodix/Qualcomm source code**
**Input SHA-256:** `1720cffa5c2a7dc61f33b2db97c19d4b8a85ae28ef66d93e07ec2cab943c18af`

---

## 1. Overview

The Goodix TA communicates with the non-secure world (Linux daemon
`goodixfpd` / fingerprint HAL) through QSEECom shared memory. Commands
are sent as structured requests; the TA processes them inside the secure
world and returns results through the same shared buffer.

This specification was reconstructed from:
- TBH jump table analysis of `gf_ta_invoke_cmd_entry_point` @ 0x185b0
- Disassembly of individual case handlers
- Symbol table (`goodixfp.symbols.json`)
- Ghidra decompilation (`ta_decomp.c`)
- Goodix fingerprint HAL protocol documentation

---

## 2. Transport Layer

```
┌──────────────────┐         ┌──────────────────┐
│  goodixfpd       │         │  QSEE Runtime    │
│  (Linux daemon)  │ ──────▶ │  (secure world)  │
│                  │ ◀────── │                  │
└──────────────────┘  shared  └────────┬─────────┘
                        memory          │
                               ┌────────▼─────────┐
                               │  Goodix TA       │
                               │  gf_ta_invoke_   │
                               │  cmd_entry_point │
                               └──────────────────┘
```

### 2.1 Entry Point Signature

```
int gf_ta_invoke_cmd_entry_point(
    u32  cmd_id,      // r0: command identifier (1000-1105)
    void *req_buf,    // r1: shared buffer pointer (must be non-NULL)
    u32  req_size     // r2: shared buffer size (must be > 95 bytes)
);
```

### 2.2 Parameter Validation

| Parameter | Constraint | Error if violated |
|---|---|---|
| `req_buf` | Must be non-NULL | Returns `0x3eb` (1003) |
| `req_size` | Must be > 95 (0x5f) | Returns `0x3eb` (1003) |
| `cmd_id` | Must be in [1000, 1105] | Routes to default handler |

Validation assembly (raw 0x18620-0x1862e):
```
cmp.w  r8, #0          ; check req_buf != NULL
it     ne
cmpne.w fp, #0x5f      ; check req_size > 95
bhi    #0x1868e        ; OK → continue
; fall through → error path, return 0x3eb
```

---

## 3. Command ID Table

The dispatcher uses a TBH (Table Branch Halfword) instruction at raw
0x186f2 with a 106-entry halfword jump table at 0x186f6. Command IDs
range from 1000 to 1105. Entries pointing to 0x1896a are unimplemented
(default handler).

### 3.1 Active Commands

| Cmd ID | Name | Dispatch Target | Primary Handler | Handler Address |
|---|---|---|---|---|
| 1000 | `DETECT_SENSOR` | 0x187ca | `gf_spi_init` + `gf_nav_init_global_variable` | 0x655f8 / 0x107bc |
| 1002 | `STATE_EXECUTE` | 0x18980 | `gf_state_execute_operation` | 0x13f60 |
| 1005 | `INIT_FINISHED` | 0x18a2e | `cpl_malloc`/`cpl_free`/`cpl_memset` | 0x68ba4/0x68bac/0x69f5c |
| 1006 | `PRE_ENROLL` | 0x18c32 | `gf_ta_pre_enroll` | 0x14518 |
| 1007 | `ENROLL` | 0x18c46 | `gf_ta_enroll` | 0x14894 |
| 1008 | `POST_ENROLL` | 0x18c5a | `gf_ta_post_enroll` (inferred) | 0x15d30 |
| 1009 | `CANCEL` | 0x18cfa | `gf_ta_cancel` | 0x1614c |
| 1010 | `AUTHENTICATE` | 0x18d0e | `gf_ta_authenticate` | 0x162c0 |
| 1011 | `SET_GROUP_ID` | 0x18d22 | Context store (64-bit write at +0x60) | — |
| 1012 | `SAVE` | 0x18d3e | `gf_ta_save` | 0x16ac8 |
| 1013 | `REMOVE` | 0x18d56 | `gf_ta_remove` | 0x173d8 |
| 1014 | `SET_ACTIVE_GROUP` | 0x18d6e | `gf_ta_set_active_group` | 0x177d8 |
| 1015 | `ENUMERATE` | 0x18d8e | `gf_ta_enumerate` | 0x17944 |
| 1016 | `IRQ` | 0x18da2 | `gf_irq` | 0x5ce1c |
| 1017 | `GET_OPERATION` | 0x18db6 | `gf_state_get_current_operation` + `gf_state_get_next_operation` | 0x1314c / 0x12f10 |
| 1018 | `HAS_ENROLLED` | 0x18ef4 | `gf_fingerlist_has_enrolled_fingerprints` | 0x4658 |
| 1020 | `SET_SAFE_CLASS` | 0x18fb6 | `gf_algo_set_safe_class` | 0x6dff8 |
| 1021 | `STATE_EXECUTE2` | 0x1906c | `gf_state_execute_operation` | 0x13f60 |
| 1022 | `CANCEL_TEST` | 0x1911a | `gf_state_cancel_test_operation` | 0x13c84 |
| 1023 | `NAV_SET_MODE` | 0x19178 | `gf_nav_set_mode` | 0x10b2c |
| 1071 | `NAV_SET_MODE2` | 0x1921a | `gf_nav_set_mode` | 0x10b2c |
| 1078 | `MEMCPY_OP` | 0x192c4 | `cpl_memcpy` + internal | 0x69e2a |
| 1085 | `CMD_1085` | 0x1967c | (beyond decoded range) | — |
| 1090 | `CMD_1090` | 0x19772 | (beyond decoded range) | — |
| 1091 | `CMD_1091` | 0x19824 | (beyond decoded range) | — |
| 1101 | `CMD_1101` | 0x198da | (beyond decoded range) | — |
| 1102 | `CMD_1102` | 0x198fa | (beyond decoded range) | — |
| 1104 | `CMD_1104` | 0x19910 | (beyond decoded range) | — |
| 1105 | `CMD_1105` | 0x19aea | (beyond decoded range) | — |

### 3.2 Reserved / Default Commands

The following command IDs route to the default handler at 0x1896a
(return error `0x3eb`):

```
1001, 1003, 1004, 1019,
1024-1070, 1072-1077, 1079-1084,
1086-1089, 1092-1100, 1103
```

---

## 4. Request/Response Formats

### 4.1 Common Buffer Layout

All commands share the same transport buffer. The buffer must be at
least 96 bytes. The exact layout is command-specific.

```
Offset  Size  Description
------  ----  -------------------------------------------
0       4     Command-specific field 0
4       4     Command-specific field 1
8       4     Command-specific field 2
...     ...   (command-specific)
```

### 4.2 Command-Specific Formats

#### 4.2.1 DETECT_SENSOR (1000)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | — | — | No parameters |
| Response | 0 | 4 | Status code (0 = sensor detected) |
| Response | 4 | 4 | Sensor type/ID |

**Security:** Read-only sensor detection. No sensitive data.

#### 4.2.2 PRE_ENROLL (1006)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Group ID |
| Request | 4 | 4 | User ID |
| Response | 0 | 4 | Status code |
| Response | 4 | 4 | Enrollment session handle |

**Security:** Starts enrollment session inside TA. Session state is
maintained in secure memory.

#### 4.2.3 ENROLL (1007)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Session handle |
| Request | 4 | 4 | Enrollment step number |
| Response | 0 | 4 | Status code |
| Response | 4 | 4 | Progress percentage (0-100) |
| Response | 8 | 4 | Template quality score |

**Security:** Fingerprint image data is captured via secure SPI inside
the TA. Raw image data never leaves the secure world. Only progress
and quality metrics are returned.

#### 4.2.4 POST_ENROLL (1008)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Session handle |
| Response | 0 | 4 | Status code |
| Response | 4 | 4 | Generated finger ID |

**Security:** Finalizes enrollment. Template is encoded via
`EncodeFingerTemplate` and prepared for storage.

#### 4.2.5 AUTHENTICATE (1010)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Group ID |
| Request | 4 | 4 | Session handle |
| Response | 0 | 4 | Status code (0 = match, non-zero = no match) |
| Response | 4 | 4 | Matched finger ID (if match) |
| Response | 8 | 32 | HMAC-SHA256 auth token (if match) |

**Security:** The core biometric matching happens entirely inside the
TA. The response includes an HMAC-signed token (via
`gf_generate_hmac_authenticate`) that prevents the non-secure world
from forging authentication success.

#### 4.2.6 SAVE (1012)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Session handle |
| Request | 4 | 4 | Finger ID |
| Response | 0 | 4 | Status code |

**Security:** Encodes the current template via `EncodeFingerTemplate`
and stores it in the TEE secure filesystem via `gf_tee_write_object_data`.
The template is CRC-32 protected and stored only in secure storage.

#### 4.2.7 REMOVE (1013)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Finger ID |
| Request | 4 | 4 | Group ID |
| Response | 0 | 4 | Status code |

**Security:** Removes the template from both the in-memory fingerlist
and the TEE secure filesystem.

#### 4.2.8 SET_ACTIVE_GROUP (1014)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Group ID |
| Response | 0 | 4 | Status code |

**Security:** Sets the active user group. Subsequent enroll/auth
operations apply to this group.

#### 4.2.9 ENUMERATE (1015)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Group ID |
| Request | 4 | 4 | Max count |
| Response | 0 | 4 | Status code |
| Response | 4 | 4 | Actual count |
| Response | 8 | N*4 | Array of finger IDs |

**Security:** Returns only finger IDs, not template data.

#### 4.2.10 IRQ (1016)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | IRQ type/flags |
| Response | 0 | 4 | Status code |

**Security:** Handles sensor interrupt. Used during enroll/auth to
signal finger presence.

#### 4.2.11 CANCEL (1009)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Session handle |
| Response | 0 | 4 | Status code |

**Security:** Aborts the current enroll/auth operation.

#### 4.2.12 SET_GROUP_ID (1011)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | — | — | (uses internal context) |
| Response | 0 | 4 | Status code |

**Security:** Stores a 64-bit value into the TA context at offset +0x60.
The value is loaded from a TA global, not from the request buffer.

#### 4.2.13 GET_OPERATION (1017)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | — | — | No parameters |
| Response | 0 | 4 | Current operation ID |
| Response | 4 | 4 | Next operation ID |

**Security:** Read-only state query.

#### 4.2.14 HAS_ENROLLED (1018)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | — | — | No parameters |
| Response | 0 | 4 | 1 if fingerprints enrolled, 0 otherwise |

**Security:** Read-only query.

#### 4.2.15 SET_SAFE_CLASS (1020)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Safe class level |
| Response | 0 | 4 | Status code |

**Security:** Sets the algorithm security level. May affect matching
threshold and template format version.

#### 4.2.16 NAV_SET_MODE (1023, 1071)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Navigation mode |
| Response | 0 | 4 | Status code |

**Security:** Configures fingerprint sensor navigation mode (e.g.,
touch navigation vs. fingerprint mode).

#### 4.2.17 STATE_EXECUTE (1002, 1021)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Operation ID |
| Request | 4 | ... | Operation-specific parameters |
| Response | 0 | 4 | Status code |
| Response | 4 | ... | Operation-specific results |

**Security:** Generic state machine execution. The specific operation
determines the security properties.

#### 4.2.18 INIT_FINISHED (1005)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | — | — | No parameters |
| Response | 0 | 4 | Status code |

**Security:** Signals that TA initialization is complete. Performs
memory cleanup.

#### 4.2.19 CANCEL_TEST (1022)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Test operation ID |
| Response | 0 | 4 | Status code |

**Security:** Cancels a factory test operation.

#### 4.2.20 MEMCPY_OP (1078)

| Direction | Offset | Size | Field |
|---|---|---|---|
| Request | 0 | 4 | Source offset |
| Request | 4 | 4 | Destination offset |
| Request | 8 | 4 | Length |
| Response | 0 | 4 | Status code |

**Security:** Diagnostic/test command. Performs memory copy within
the shared buffer. Could be a security concern if offsets are not
validated.

---

## 5. Template Storage Format

Fingerprint templates are serialized using `EncodeFingerTemplate`
and stored in the TEE secure filesystem. The format is TLV-based with
CRC-32 integrity protection.

### 5.1 Encoded Template Header (10 bytes)

| Offset | Size | Field | Value |
|---|---|---|---|
| 0 | 1 | Magic | 0x87 |
| 1 | 4 | CRC-32 | CRC of bytes [10..end] |
| 5 | 1 | Marker | 0x86 |
| 6 | 4 | Data length | Length of bytes [10..end] |

### 5.2 TLV Record Format

Scalar fields: `[1-byte tag][4-byte LE value]` (5 bytes total)
Variable fields: `[1-byte tag][4-byte LE length][data...]`

### 5.3 Key TLV Tags

| Tag | Field | Source Offset |
|---|---|---|
| 0x81 | Version magic | constant 0x2e1503 |
| 0x88 | Field 0 | template+0x00 |
| 0x89 | Field 1 | template+0x04 |
| 0x98 | Algorithm type | template+0x08 |
| 0x9a | Field 4 | template+0x10 |
| 0x9b | Field 3 | template+0x0c |
| 0x91 | Feature count | template+0x24 |
| 0x97 | Field 10 | template+0x28 |
| 0x92 | Field 11 | template+0x2c |
| 0x9e | Max feature size | computed |
| 0x9f | Field 8 | template+0x20 |
| 0x9c | Field 5 | template+0x14 |
| 0x9d | Field 6 | template+0x18 |
| 0xfa | Field 0x233e | template+0x8cf8 |
| 0xfb | Field 0x233f | template+0x8cfc |
| 0x95 | Feature block start | — |
| 0x96 | Point record | — |
| 0x93 | Trailer start | — |

See `gf_template.h` for the complete tag list.

### 5.4 CRC-32

- **Polynomial:** 0x04C11DB7 (CRC-32/MPEG-2)
- **Initial value:** 0xFFFFFFFF
- **Final XOR:** 0xFFFFFFFF (complemented output)
- **Coverage:** Bytes [10..end] of the encoded template
- **Storage:** Offset 1 (4 bytes, little-endian)

---

## 6. HMAC Key Management Protocol

### 6.1 Key Hierarchy

```
Root Key (provisioned from keymaster TA)
  └── Device Key (derived from root + serial number)
        ├── Enroll Session Key (per-enrollment)
        ├── Auth Session Key (per-authentication)
        └── Auth Token Signing Key (for result tokens)
```

### 6.2 Key Slots

| Slot | Name | Purpose |
|---|---|---|
| 0 | Root key | Master key from keymaster |
| 1 | Device key | Derived device-specific key |
| 2 | Enroll key | HMAC for enrollment data |
| 3 | Auth key | HMAC for authentication tokens |
| 4 | Token key | HMAC for auth result tokens |

### 6.3 HMAC Operations

All HMAC operations use the QSEE `qsee_hmac` syscall (PLT 0xe4).
The algorithm is SHA-256 (output: 32 bytes).

| Function | Address | Purpose |
|---|---|---|
| `gf_set_hmac_key` | 0x665b0 | Provision a key slot |
| `gf_get_hmac_key` | 0x662c4 | Retrieve key metadata |
| `gf_ta_set_hmac_key` | 0x17bfc | TA entry: set key |
| `gf_ta_get_hmac_key` | 0x17d6c | TA entry: get key info |
| `gf_generate_hmac_enroll` | 0x66c20 | HMAC for enroll data |
| `gf_generate_hmac_authenticate` | 0x66f4c | HMAC for auth tokens |
| `gf_generate_random` | 0x66150 | Random byte generation |

---

## 7. Error Codes

| Code | Value | Meaning |
|---|---|---|
| `GF_OK` | 0 | Success |
| `GF_ERROR_GENERIC` | 0x3eb (1003) | Generic failure / invalid parameter / unknown command |
| `GF_ERROR_INVALID` | 0x3f2 (1010) | Invalid parameter (seen in gf_aes_encrypt/decrypt) |
| `GF_DECODE_ERR_ALLOC` | 0xffff0002 | Template decode: memory allocation failed |
| `GF_DECODE_ERR_FORMAT` | 0xffff0006 | Template decode: format/CRC validation failed |
| `GF_DECODE_ERR_RANGE` | 0xffff0007 | Template decode: version/range check failed |
| `GF_DECODE_ERR_INVALID_ARG` | 0x80000002 | Template decode: NULL pointer argument |

---

## 8. Security Properties Summary

| Property | Mechanism |
|---|---|
| **Template confidentiality** | Templates stored only in TEE secure filesystem; never leave secure world in raw form |
| **Template integrity** | CRC-32 (0x04C11DB7) over encoded template data |
| **Matching confidentiality** | Biometric matching entirely inside TA; only yes/no + HMAC token returned |
| **Auth token authenticity** | HMAC-SHA256 signature on auth result, key never leaves TA |
| **Sensor data confidentiality** | Fingerprint sensor accessed exclusively via secure SPI (qsee_spi_*) |
| **Key confidentiality** | HMAC keys stored in TA secure memory; used only via qsee_hmac syscall |
| **Command validation** | Buffer pointer and size validated at dispatcher entry |
| **Command routing** | TBH jump table with 106 entries; unknown IDs route to default error handler |

---

## 9. Reconstruction Confidence

| Area | Confidence | Basis |
|---|---|---|
| Command ID table | **High** | Direct TBH jump table extraction |
| Dispatch targets | **High** | Halfword offset calculation from disassembly |
| Handler function mapping | **High** | `bl` instruction target + symbol lookup |
| Parameter validation | **High** | Direct disassembly analysis |
| Request/response formats | **Medium** | Inferred from handler disassembly + HAL docs |
| Template TLV format | **High** | Ghidra decompilation of Encode/DecodeFingerTemplate |
| CRC-32 details | **High** | Ghidra decompilation of CRC functions |
| HMAC key hierarchy | **Low** | Inferred from symbol names; no disassembly available |
| Commands 1085+ handlers | **None** | Beyond decoded instruction range |

---

*Specification generated as part of the Luma phone project (Realme 6 Pro
Linux bring-up). Clean-room reconstruction from binary analysis.*
