<!-- SPDX-License-Identifier: CC-BY-4.0 -->

> **Provenance blocker:** direct decompilation-derived source material is withheld from the current tree pending maintainer/legal review. See [`PROVENANCE-BLOCKED.md`](../PROVENANCE-BLOCKED.md). These notes are not a license grant or a buildable-source claim.

# QMI / DIAG Protocol Handler Documentation — Modem Firmware

> **CLASSIFICATION: Clean-room documentation derived from binary analysis.**
> This document describes the protocol handlers implemented by the Qualcomm MPSS
> modem firmware, cross-referenced with open-source host-side implementations
> (diag-router, rmtfs, libqmi) and three decompiled functions from the modem binary.
> It is **NOT** original Qualcomm source code.

---

## 1. Overview

The modem firmware implements server-side handlers for three major protocol families:

| Protocol | Role | Transport | Host-side reference |
|----------|------|-----------|-------------------|
| **QMI** | Server | QRTR (SMD/GLINK) | libqmi, ModemManager, rmtfs |
| **DIAG** | Server | QRTR, HDLC (UART/USB) | diag-router |
| **NV/EFS** | Client | QMI RMTFS → AP filesystem | rmtfs, qcom-efsd |

---

## 2. QMI Services

### 2.1 QMI message structure

Every QMI message consists of a header followed by TLV (Type-Length-Value) structures:

```
struct qmi_header {
    uint8_t  if_type;        // 0x01 = QMI
    uint8_t  ctl_flags;      // 0x00=request, 0x02=response, 0x04=indication
    uint8_t  txn_id;         // Transaction ID (matches req/rsp)
    uint16_t msg_id;         // Message ID (little-endian)
    uint16_t length;         // Total TLV length (little-endian)
};

struct qmi_tlv {
    uint8_t  type;           // TLV type identifier
    uint16_t length;         // Value length (little-endian)
    uint8_t  value[];        // Value data
};
```

### 2.2 QMI services implemented by the modem

The following services are exposed by the modem over QRTR. Service IDs and
message IDs are derived from the open-source libqmi project and the
rmtfs daemon source.

#### DMS — Device Management Service (service ID 1)

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 0x0001 | `SET_OPERATING_MODE` | AP→Modem | Set operating mode (online, offline, reset) |
| 0x0002 | `GET_OPERATING_MODE` | AP→Modem | Get current operating mode |
| 0x0003 | `GET_DEVICE_IDS` | AP→Modem | Get ESN/IMEI/MEID |
| 0x0004 | `GET_DEVICE_CAPABILITIES` | AP→Modem | Get device capabilities |
| 0x0005 | `GET_DEVICE_MANUFACTURER` | AP→Modem | Get manufacturer name |
| 0x0006 | `GET_DEVICE_MODEL` | AP→Modem | Get model name |
| 0x0007 | `GET_DEVICE_REVISION` | AP→Modem | Get firmware revision |
| 0x0008 | `GET_DEVICE_SERIAL_NUMBERS` | AP→Modem | Get serial numbers |
| 0x0009 | `SET_EVENT_REPORT` | AP→Modem | Set event reporting |
| 0x000A | `EVENT_REPORT_IND` | Modem→AP | Event report indication |
| 0x000B | `GET_POWER_STATE` | AP→Modem | Get power state |
| 0x000C | `SET_POWER_STATE` | AP→Modem | Set power state |
| 0x0020 | `GET_BAND_CAPABILITIES` | AP→Modem | Get RF band capabilities |
| 0x0024 | `GET_HARDWARE_REVISION` | AP→Modem | Get hardware revision |
| 0x0025 | `GET_MANUFACTURER_ID` | AP→Modem | Get manufacturer ID |
| 0x0026 | `GET_MODEL_ID` | AP→Modem | Get model ID |
| 0x002C | `UIM_GET_SLOT_STATUS` | AP→Modem | Get UIM slot status |
| 0x002D | `UIM_SLOT_STATUS_IND` | Modem→AP | UIM slot status indication |
| 0x0031 | `GET_DEVICE_MULTISIM_STATUS` | AP→Modem | Get multi-SIM status |

#### NAS — Network Access Service (service ID 2)

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 0x0001 | `SET_EVENT_REPORT` | AP→Modem | Set network event reporting |
| 0x0002 | `EVENT_REPORT_IND` | Modem→AP | Network event indication |
| 0x0003 | `GET_SIGNAL_STRENGTH` | AP→Modem | Get signal strength |
| 0x0004 | `GET_RF_BAND_INFO` | AP→Modem | Get RF band information |
| 0x0005 | `GET_SYSTEM_SELECTION_PREFERENCE` | AP→Modem | Get system selection prefs |
| 0x0006 | `SET_SYSTEM_SELECTION_PREFERENCE` | AP→Modem | Set system selection prefs |
| 0x0007 | `GET_SERVING_SYSTEM` | AP→Modem | Get serving system info |
| 0x0008 | `SERVING_SYSTEM_IND` | Modem→AP | Serving system indication |
| 0x0009 | `GET_HOME_NETWORK` | AP→Modem | Get home network (MCC/MNC) |
| 0x000A | `GET_PREFERRED_NETWORKS` | AP→Modem | Get preferred network list |
| 0x000B | `SET_PREFERRED_NETWORKS` | AP→Modem | Set preferred network list |
| 0x000C | `GET_TECHNOLOGY_PREFERENCE` | AP→Modem | Get technology preference |
| 0x000D | `SET_TECHNOLOGY_PREFERENCE` | AP→Modem | Set technology preference |
| 0x0024 | `GET_SYSTEM_INFO` | AP→Modem | Get system information |
| 0x0025 | `SYSTEM_INFO_IND` | Modem→AP | System information indication |
| 0x0037 | `GET_LTE_CPHY_CA_INFO` | AP→Modem | Get LTE carrier aggregation info |
| 0x0038 | `GET_SERVING_SYSTEM_DCM` | AP→Modem | Get serving system DCM info |

#### WDS — Wireless Data Service (service ID 3)

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 0x0001 | `SET_EVENT_REPORT` | AP→Modem | Set data event reporting |
| 0x0002 | `EVENT_REPORT_IND` | Modem→AP | Data event indication |
| 0x0020 | `START_NETWORK_INTERFACE` | AP→Modem | Start data call (PDP context) |
| 0x0021 | `STOP_NETWORK_INTERFACE` | AP→Modem | Stop data call |
| 0x0022 | `GET_PKT_SRVC_STATUS` | AP→Modem | Get packet service status |
| 0x0023 | `GET_PKT_SRVC_STATUS_IND` | Modem→AP | Packet service status indication |
| 0x0024 | `GET_CURRENT_DATA_BEARER_TECHNOLOGY` | AP→Modem | Get current data bearer |
| 0x0028 | `GET_DATA_CALL_STATUS` | AP→Modem | Get data call status |
| 0x002B | `GET_DEFAULT_PROFILE_NUM` | AP→Modem | Get default profile number |
| 0x002C | `SET_DEFAULT_PROFILE_NUM` | AP→Modem | Set default profile number |
| 0x002D | `GET_PROFILE_LIST` | AP→Modem | Get profile list |
| 0x002E | `GET_PROFILE_SETTINGS` | AP→Modem | Get profile settings |
| 0x002F | `SET_PROFILE_SETTINGS` | AP→Modem | Set profile settings |
| 0x0052 | `GET_LTE_ATTACH_PARAMS` | AP→Modem | Get LTE attach parameters |
| 0x0053 | `SET_LTE_ATTACH_PARAMS` | AP→Modem | Set LTE attach parameters |

#### WMS — Wireless Messaging Service (service ID 4)

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 0x0001 | `SET_EVENT_REPORT` | AP→Modem | Set SMS event reporting |
| 0x0002 | `EVENT_REPORT_IND` | Modem→AP | SMS event indication |
| 0x0020 | `SEND_SMS` | AP→Modem | Send SMS message |
| 0x0021 | `SEND_SMS_IND` | Modem→AP | SMS send result indication |
| 0x0022 | `GET_SMS_CENTER_ADDR` | AP→Modem | Get SMSC address |
| 0x0023 | `SET_SMS_CENTER_ADDR` | AP→Modem | Set SMSC address |
| 0x0024 | `GET_SMS_STORAGE` | AP→Modem | Get SMS storage info |
| 0x0025 | `READ_SMS` | AP→Modem | Read SMS from storage |
| 0x0026 | `DELETE_SMS` | AP→Modem | Delete SMS from storage |
| 0x0027 | `WRITE_SMS` | AP→Modem | Write SMS to storage |
| 0x0030 | `GET_MESSAGE_WAITING` | AP→Modem | Get message waiting indicator |

#### UIM — USIM Interface Module (service ID 5)

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 0x0001 | `SET_EVENT_REPORT` | AP→Modem | Set UIM event reporting |
| 0x0002 | `EVENT_REPORT_IND` | Modem→AP | UIM event indication |
| 0x0020 | `GET_CARD_STATUS` | AP→Modem | Get SIM card status |
| 0x0021 | `CARD_STATUS_IND` | Modem→AP | Card status indication |
| 0x0022 | `GET_SLOT_STATUS` | AP→Modem | Get slot status |
| 0x0032 | `READ_TRANSPARENT` | AP→Modem | Read transparent file |
| 0x0033 | `WRITE_TRANSPARENT` | AP→Modem | Write transparent file |
| 0x0034 | `READ_RECORD` | AP→Modem | Read record file |
| 0x0035 | `WRITE_RECORD` | AP→Modem | Write record file |
| 0x0039 | `GET_FILE_ATTRIBUTES` | AP→Modem | Get file attributes |
| 0x003A | `VERIFY_PIN` | AP→Modem | Verify PIN |
| 0x003B | `UNBLOCK_PIN` | AP→Modem | Unblock PIN (PUK) |
| 0x003C | `CHANGE_PIN` | AP→Modem | Change PIN |
| 0x003D | `SET_PIN_PROTECTION` | AP→Modem | Enable/disable PIN |

#### RMTFS — Remote File System (service ID 7)

The RMTFS service allows the modem to access files on the AP's filesystem.
Full protocol definition from `rmtfs-src/rmtfs-1.3/qmi_rmtfs.qmi`:

| Message ID | Name | Direction | Description |
|-----------|------|-----------|-------------|
| 1 | `OPEN` | Modem→AP | Open a file path, returns caller_id |
| 2 | `CLOSE` | Modem→AP | Close a file by caller_id |
| 3 | `RW_IOVEC` | Modem→AP | Read/write sectors via iovec array |
| 4 | `ALLOC_BUFF` | Modem→AP | Allocate shared memory buffer |
| 5 | `GET_DEV_ERROR` | Modem→AP | Get device error status |
| 6 | `FORCE_SYNC_IND` | AP→Modem | Force sync indication |

**RMTFS message structures (from `qmi_rmtfs.h`):**

```c
/* Result code embedded in every response */
struct rmtfs_qmi_result {
    uint16_t result;   // 0=success, 1=failure
    uint16_t error;    // 0=none, 1=internal, 2=malformed
};

/* Iovec entry for sector-level read/write */
struct rmtfs_iovec_entry {
    uint32_t sector_addr;   // Sector address in file
    uint32_t phys_offset;   // Physical offset in shared buffer
    uint32_t num_sector;    // Number of sectors to transfer
};

/* OPEN request: path string (max 256 bytes) */
/* OPEN response: result + optional caller_id (u32) */

/* CLOSE request: caller_id (u32) */
/* CLOSE response: result */

/* RW_IOVEC request:
 *   caller_id (u32)
 *   direction (u8): 0=read (AP→modem), 1=write (modem→AP)
 *   iovec array (up to 255 entries)
 *   is_force_sync (u8)
 */
/* RW_IOVEC response: result */

/* ALLOC_BUFF request: caller_id (u32), buff_size (u32) */
/* ALLOC_BUFF response: result + optional buff_address (u64) */

/* GET_DEV_ERROR request: caller_id (u32) */
/* GET_DEV_ERROR response: result + optional status (u8) */

/* FORCE_SYNC indication: caller_id array (up to 10 entries) */
```

---

## 3. DIAG Command Set

### 3.1 DIAG protocol overview

DIAG (Diagnostic) is Qualcomm's diagnostic protocol for logging, debugging,
and testing. The modem implements a DIAG command processor that receives
commands from the AP (via diag-router) and sends log/event packets back.

### 3.2 Transport

| Transport | Encoding | Usage |
|-----------|----------|-------|
| QRTR/SMD | Raw bytes | AP↔modem (Luma configuration) |
| UART | HDLC (0x7E delimiter + CRC-16) | External diagnostic tools |
| USB (FunctionFS) | HDLC | QPST/QXDM on Windows |
| TCP socket | Raw (port 2500) | Network diagnostic access |

### 3.3 DIAG command codes (from `diag.h` and `common_cmds.c`)

#### Common commands (handled by diag-router on AP side, forwarded to modem)

| Cmd code | Hex | Name | Description |
|----------|-----|------|-------------|
| 75 | 0x4B | `DIAG_CMD_SUBSYS_DISPATCH` | Subsystem dispatch v1 |
| 128 | 0x80 | `DIAG_CMD_SUBSYS_DISPATCH_V2` | Subsystem dispatch v2 |
| 96 | 0x60 | `DIAG_CMD_EVENT_REPORT_CONTROL` | Toggle event reporting on/off |
| 115 | 0x73 | `DIAG_CMD_LOGGING_CONFIGURATION` | Log mask configuration |
| 125 | 0x7D | `DIAG_CMD_EXTENDED_MESSAGE_CONFIGURATION` | Message mask configuration |
| 129 | 0x81 | `DIAG_CMD_GET_MASK` | Get event mask |
| 130 | 0x82 | `DIAG_CMD_SET_MASK` | Set event mask |

#### Logging configuration (cmd 0x73) operations

| Operation | Value | Description |
|-----------|-------|-------------|
| `DIAG_CMD_OP_LOG_DISABLE` | 0 | Disable all logging |
| `DIAG_CMD_OP_GET_LOG_RANGE` | 1 | Get valid equipment ID ranges |
| `DIAG_CMD_OP_SET_LOG_MASK` | 3 | Set log mask for equipment ID |
| `DIAG_CMD_OP_GET_LOG_MASK` | 4 | Get log mask for equipment ID |

Request format:
```
struct diag_log_cmd_header {
    uint8_t  cmd_code;      // 0x73
    uint8_t  reserved[3];
    uint32_t operation;     // Operation code
} __packed;
```

#### Extended message configuration (cmd 0x7D) operations

| Operation | Value | Description |
|-----------|-------|-------------|
| `DIAG_CMD_OP_GET_SSID_RANGE` | 1 | Get SSID ranges |
| `DIAG_CMD_OP_GET_BUILD_MASK` | 2 | Get build-time message mask |
| `DIAG_CMD_OP_GET_MSG_MASK` | 3 | Get runtime message mask |
| `DIAG_CMD_OP_SET_MSG_MASK` | 4 | Set runtime message mask |
| `DIAG_CMD_OP_SET_ALL_MSG_MASK` | 5 | Set all message masks |

#### Event commands

| Cmd code | Hex | Name | Description |
|----------|-----|------|-------------|
| 96 | 0x60 | `EVENT_REPORT_CONTROL` | Enable/disable event reporting |
| 129 | 0x81 | `GET_MASK` | Get event mask (returns bitmask) |
| 130 | 0x82 | `SET_MASK` | Set event mask (bitmask of events to report) |

### 3.4 Subsystem dispatch

Commands 75 (0x4B) and 128 (0x80) allow dispatching to subsystem-specific
command handlers:

```
struct diag_subsys_cmd {
    uint8_t  cmd_code;        // 75 or 128
    uint8_t  subsys_id;       // Subsystem identifier
    uint16_t subsys_cmd_code; // Subsystem-specific command (LE)
    uint8_t  payload[];       // Subsystem-specific payload
} __packed;
```

Known subsystem IDs (inferred):

| Subsys ID | Subsystem | Description |
|-----------|-----------|-------------|
| 0 | Reserve | Reserved |
| 1 | 1X | CDMA 1X subsystem |
| 2 | HDR | EV-DO subsystem |
| 3 | GSM | GSM subsystem |
| 4 | WCDMA | WCDMA/UMTS subsystem |
| 5 | LTE | LTE subsystem |
| 6 | TDSCDMA | TD-SCDMA subsystem |
| 7 | WLAN | WLAN subsystem |
| 8 | GPS | GPS subsystem |
| 9 | MULTIMODE | Multi-mode subsystem |
| 10 | AUDIO | Audio subsystem |
| 11 | MCS | Modem Common Subsystem |
| 12 | CM | Call Manager |
| 13 | NAS | Non-Access Stratum |
| 14 | RRC | Radio Resource Control |
| 15 | RLC | Radio Link Control |
| 16 | MAC | Medium Access Control |
| 17 | PHY | Physical Layer |
| 18 | RF | Radio Frequency |
| 19 | NV | Non-Volatile storage |
| 20 | DIAG | Diagnostic subsystem |

### 3.5 DIAG feature flags (from `diag.h`)

The modem advertises its DIAG capabilities via feature flags:

| Flag | Bit | Description |
|------|-----|-------------|
| `FEATURE_MASK_SUPPORT` | 0 | Supports feature mask query |
| `DIAG_MASTER_SETS_COMMON_MASK` | 1 | Master sets common mask |
| `LOG_ON_DEMAND_APPS` | 2 | Log on demand for apps |
| `DIAG_VERSION_RSP_ON_MASTER` | 3 | Version response on master |
| `REQ_RSP_SUPPORT` | 4 | Request/response support |
| `DIAG_PRESET_MASKS` | 5 | Preset masks supported |
| `APPS_HDLC_ENCODE` | 6 | Apps-side HDLC encoding |
| `STM` | 9 | STM (System Trace Macrocell) |
| `PERIPHERAL_BUFFERING` | 10 | Peripheral-side buffering |
| `MASK_CENTRALIZATION` | 11 | Mask centralization |
| `SOCKETS_ENABLED` | 13 | Socket interface enabled |
| `DCI_EXTENDED_HEADER` | 14 | DCI extended header |
| `DIAG_ID` | 15 | DIAG ID support |
| `PKT_HEADER_UNTAG` | 16 | Packet header untagging |
| `DIAG_ID_FEATURE_MASK` | 19 | DIAG ID feature mask |

---

## 4. NV Item Structure

### 4.1 NV item overview

NV (Non-Volatile) items are persistent configuration/calibration values stored
in the modem's EFS (Embedded File System). They are accessed via:
- **QMI DMS/NAS** messages from the AP (indirect)
- **DIAG commands** from diagnostic tools (direct)
- **Internal modem functions** (the decompiled functions below)

### 4.2 NV item ID 0xc356

The decompiled functions reference NV item `0xc356` (50,006 decimal).
Based on the BCD digit parsing logic, this appears to be a device identifier
stored as 15 ASCII digits packed into BCD format — consistent with an **IMEI**
or similar identifier.

### 4.3 NV read function analysis (`FUN_c0590d9c`)

**Decompiled from:** `decomp_c0590d9c.c` (Ghidra output, Hexagon VA 0xc0590d9c)

**Purpose:** Read NV item 0xc356 from EFS, parse BCD-encoded digits,
and store the result in a global array `DAT_d0594c98`.

**Function call graph:**
```
FUN_c0590d9c(param_1 = slot_index)
├── FUN_c058e434(0xc356)                    → Get NV item size
├── FUN_c0590694(0xc356, 0, buf, size, slot) → Read NV item from EFS
├── func_0xc0028734(0xf82020f8, status)      → Log status
├── [if read successful:]
│   ├── func_0xc001bce0(dst, src, 0x80)      → memcpy 128 bytes
│   ├── func_0xc00457d0(buf, &DAT_c0b16c20, 0x80) → memcpy from global
│   ├── FUN_c0595a0c(...)                     → QMI dispatch (send request)
│   ├── [if QMI successful:]
│   │   ├── FUN_c0595bd4(&local_c8, 0x15)    → QMI response cleanup
│   │   ├── FUN_c0597a80()                    → Get expected value
│   │   ├── [if response matches expected:]
│   │   │   ├── func_0xc00457d0(local_d8, src+6, 0xf) → Copy 15 bytes
│   │   │   ├── BCD parsing loop:             → Convert ASCII digits to packed BCD
│   │   │   │   for (i = 1; i < 15; i += 2) {
│   │   │   │       if (digit[i] - '0' > 9) return;  // Validate digit
│   │   │   │       bcd[i/2] = (digit[i]-'0') | (digit[i+1]<<4);
│   │   │   │   }
│   │   │   └── Store to DAT_d0594c98[slot*9]
│   │   └── [else:] FUN_c056d020(0xf8202108)  → Log error
│   └── [else:] FUN_c056d020(0xf8202100)      → Log error
└── [else:] (read failed, just return)
```

**BCD parsing algorithm:**
The function reads 15 ASCII digit characters (example value redacted) and
packs them into BCD (Binary-Coded Decimal) format, 2 digits per byte:
- Byte 0: digits[1] (low nibble) | digits[2] (high nibble)
- Byte 1: digits[3] (low nibble) | digits[4] (high nibble)
- ...
- Byte 6: digits[13] (low nibble) | digits[14] (high nibble)

Each digit is validated: `digit - '0'` must be ≤ 9 (i.e., '0'-'9').

**Storage layout:**
- `DAT_d0594c98[slot * 9]` = 8 (length field)
- `DAT_d0594c98[slot * 9 + 1]` = 0 (flags)
- `DAT_d0594c98[slot * 9 + 2..8]` = 7 bytes of packed BCD data
- `DAT_d0594d2c[slot]` = 1 (valid flag)

### 4.4 NV write function analysis (`FUN_c0592474`)

**Decompiled from:** `decomp_c0592474.c` (Ghidra output, Hexagon VA 0xc0592474)

**Purpose:** Write an NV item to EFS, confirm the write, and update the
in-memory cache.

**Function call graph:**
```
FUN_c0592474(param_1 = request_ptr)
├── FUN_c056d020(0xf82021b0)                 → Log entry
├── Extract NV item ID from request→+8→+0x10
├── Copy 128 bytes from request data
├── Extract 18 bytes from request→+0x80..0x94 (NV item header?)
├── FUN_c0595a0c(...)                         → QMI dispatch (send request)
├── [if QMI successful:]
│   ├── FUN_c0595bd4(&local_c0, 0x15)        → QMI response cleanup
│   ├── Build 6-byte comparison value from DAT_d0594eca..cf
│   ├── FUN_c0628240(&local_c0, &cmp, 6)      → memcmp 6 bytes
│   ├── [if match:]
│   │   ├── Mark slot as busy (unaff_GP+0x3a9 = 1)
│   │   ├── FUN_c058e434(item_id)             → Get NV item size
│   │   ├── FUN_c0591534(item_id, 0, data, size, slot) → Write NV to EFS
│   │   ├── [if write successful:]
│   │   │   ├── Copy 15 bytes from response+6
│   │   │   ├── BCD parsing loop (same as read)
│   │   │   ├── FUN_c056e004(0xf82021c8, ...) → Log success with data
│   │   │   └── Mark slot as valid
│   │   └── [else:] (write failed)
│   └── [else:] FUN_c056d020(0xf82021c0), return 4  → Log error
├── [else:] FUN_c056d020(0xf82021b8), return 4  → Log error
└── return status (0=success, 4=error)
```

**Response codes (DIAG log codes):**

| Code | Meaning |
|------|---------|
| 0xf82021b0 | NV write function entry |
| 0xf82021b8 | QMI dispatch failed |
| 0xf82021c0 | Response verification failed (memcmp) |
| 0xf82021c8 | NV write successful (with data) |
| 0xf8202100 | QMI dispatch failed (read path) |
| 0xf8202108 | Response verification failed (read path) |
| 0xf82020f8 | NV read status log |

### 4.5 NV item storage format (inferred)

Based on the decompiled functions, the NV item storage format appears to be:

```
NV Item Record (in EFS):
┌─────────────────────────────────────────┐
│ Item ID (u16 or u32)                    │
│ Size (u16/u32)                          │
│ Data (variable, up to 128+ bytes)       │
│   ├── [0..5]   Header/unknown (6 bytes) │
│   ├── [6..20]  15 ASCII digits (BCD src)│
│   └── [21..]   Additional data          │
└─────────────────────────────────────────┘

In-memory cache (DAT_d0594c98):
┌─────────────────────────────────────────┐
│ Per-slot entry (9 bytes each):          │
│   [0]    Length (8)                     │
│   [1]    Flags (0)                      │
│   [2..8] Packed BCD data (7 bytes)      │
│          = 14 digits in BCD format      │
├─────────────────────────────────────────┤
│ Valid flags (DAT_d0594d2c):             │
│   [slot] = 1 if slot contains valid data│
└─────────────────────────────────────────┘
```

---

## 5. QMI Dispatch Function Analysis (`FUN_c0595a0c`)

**Decompiled from:** `decomp_c0595a0c.c` (Ghidra output, Hexagon VA 0xc0595a0c)

**Purpose:** Internal QMI message dispatch — validates parameters, acquires
a QMI client handle, configures the connection, sends a message, and
releases the handle.

**Function signature (reconstructed):**
```c
uint32_t qmi_dispatch(
    void   *req_buf,       // param_1: Request buffer
    uint32_t req_len,      // param_2: Request length
    void   *resp_buf,      // param_3: Response buffer
    void   *resp_buf2,     // param_4: Secondary response buffer
    uint32_t resp_len,     // param_5: Response length
    void   *flags,         // param_6: Flags structure
    uint32_t service_id,   // param_7: QMI service ID (3 = WDS?)
    uint16_t msg_id        // param_8: QMI message ID (0x15 = 21)
);
```

**Function call graph:**
```
FUN_c0595a0c(param_1..param_8)
├── Validate all 7 pointer parameters are non-NULL
│   └── [if any NULL:] return 1 (error)
├── Initialize local structure (12 dwords = 48 bytes)
├── thunk_FUN_c0546cec(&handle, 3)           → Allocate QMI client handle
│   └── [if fail:] log 0xf8000280, return 1
├── FUN_c053a808(handle, 3, 0, &flag)        → Set connection parameter 0
│   └── [if fail:] log 0xf8000288, return 4
├── FUN_c053a808(handle, 3, 2, &flag)        → Set connection parameter 2
│   └── [if fail:] log 0xf8000290, return 4
├── FUN_c053a808(handle, 3, 0x1004, &param4) → Set parameter 0x1004 (resp buf)
│   └── [if fail:] log 0xf8000298, return 4
├── FUN_c053a808(handle, 3, 0x1006, &param6) → Set parameter 0x1006 (flags)
│   └── [if fail:] log 0xf80002a0, return 4
├── FUN_c053aaf0(handle, 3, 2, param_1)      → Send QMI message
├── FUN_c056e004(0xf80002a8, msg_id, status, 0) → Log result
├── [if send successful:]
│   ├── return 0 (success)
│   └── thunk_FUN_c0546df4(&handle)          → Release QMI client handle
└── [else:]
    ├── FUN_c056e004(0xf80002b0, 0, 0, 0)    → Log error
    └── return 2 (send failed)
```

**Return codes:**

| Code | Meaning |
|------|---------|
| 0 | Success — message sent and handle released |
| 1 | Parameter validation failed (NULL pointer) |
| 2 | QMI send failed |
| 3 | (initial value, overwritten) |
| 4 | QMI client configuration failed |

**DIAG log codes emitted:**

| Code | Meaning |
|------|---------|
| 0xf8000280 | QMI handle allocation failed |
| 0xf8000288 | QMI param 0 set failed |
| 0xf8000290 | QMI param 2 set failed |
| 0xf8000298 | QMI param 0x1004 set failed |
| 0xf80002a0 | QMI param 0x1006 set failed |
| 0xf80002a8 | QMI send result (with msg_id and status) |
| 0xf80002b0 | QMI send failed |

**Inferred QMI client API (modem-side):**

The function names suggest an internal QMI client library within the modem:

| Function | Inferred purpose |
|----------|-----------------|-----------------|
| `FUN_c0546cec` / `thunk_FUN_c0546cec` | `qmi_client_init()` — allocate client handle |
| `FUN_c0546df4` / `thunk_FUN_c0546df4` | `qmi_client_release()` — free client handle |
| `FUN_c053a808` | `qmi_client_set_param()` — set connection parameter |
| `FUN_c053aaf0` | `qmi_client_send_msg()` — send QMI message |
| `FUN_c0595bd4` | `qmi_client_process_resp()` — process response |
| `FUN_c0597a80` | `qmi_get_expected_txn()` — get expected transaction ID |

---

## 6. Cross-reference: Decompiled Functions ↔ Protocol Documentation

### 6.1 How the three decompiled functions relate

```
┌─────────────────────────────────────────────────────────────┐
│                    Modem firmware                           │
│                                                             │
│  ┌──────────────────┐    ┌──────────────────┐               │
│  │  NV Read Path    │    │  NV Write Path   │               │
│  │  FUN_c0590d9c    │    │  FUN_c0592474    │               │
│  │                  │    │                  │               │
│  │  1. Read NV from │    │  1. Receive write│               │
│  │     EFS          │    │     request      │               │
│  │  2. Parse BCD    │    │  2. Send QMI     │               │
│  │     digits       │    │     request      │               │
│  │  3. Send QMI     │    │  3. Verify resp  │               │
│  │     notify       │    │  4. Write NV to  │               │
│  │  4. Store in     │    │     EFS          │               │
│  │     cache        │    │  5. Parse BCD    │               │
│  └────────┬─────────┘    └────────┬─────────┘               │
│           │                       │                         │
│           └──────────┬────────────┘                         │
│                      ▼                                      │
│           ┌──────────────────┐                              │
│           │  QMI Dispatch    │                              │
│           │  FUN_c0595a0c    │                              │
│           │                  │                              │
│           │  1. Validate     │                              │
│           │     params       │                              │
│           │  2. Alloc QMI    │                              │
│           │     client       │                              │
│           │  3. Configure    │                              │
│           │     connection   │                              │
│           │  4. Send message │                              │
│           │  5. Release      │                              │
│           │     client       │                              │
│           └────────┬─────────┘                              │
│                    │                                        │
│                    ▼                                        │
│           ┌──────────────────┐                              │
│           │  QMI Client Lib  │                              │
│           │  (internal)      │                              │
│           │  FUN_c053a808    │                              │
│           │  FUN_c053aaf0    │                              │
│           │  FUN_c0546cec    │                              │
│           │  FUN_c0546df4    │                              │
│           └────────┬─────────┘                              │
│                    │                                        │
│                    ▼                                        │
│           ┌──────────────────┐                              │
│           │  QRTR Transport  │                              │
│           │  (SMEM/GLINK)    │                              │
│           └────────┬─────────┘                              │
└────────────────────┼────────────────────────────────────────┘
                     │
                     ▼
        ┌────────────────────────┐
        │   AP (Application      │
        │   Processor)           │
        │                        │
        │  ┌──────────────────┐  │
        │  │  rmtfs daemon    │  │
        │  │  (QMI RMTFS      │  │
        │  │   server)        │  │
        │  └──────────────────┘  │
        │  ┌──────────────────┐  │
        │  │  diag-router     │  │
        │  │  (DIAG router)   │  │
        │  └──────────────────┘  │
        │  ┌──────────────────┐  │
        │  │  ModemManager    │  │
        │  │  (libqmi client) │  │
        │  └──────────────────┘  │
        └────────────────────────┘
```

### 6.2 NV item 0xc356 — what is it?

Based on the BCD parsing of 15 ASCII digits, NV item 0xc356 is most likely:
- **IMEI** (International Mobile Equipment Identity) — 15 digits
- **IMEISV** (IMEI Software Version) — 16 digits (but only 15 parsed here)
- Or a similar device identifier

The fact that both read and write functions parse the same BCD format
suggests this is a symmetric read/write NV item for device identification.

The storage in `DAT_d0594c98` as a per-slot array (slot index × 9 bytes)
suggests **multi-SIM support** — each SIM slot has its own cached copy
of the identifier.

---

## 7. References

### Decompiled functions (binary analysis)
- `reference/decomp_c0590d9c.c` — NV item read (Ghidra decompilation)
- `reference/decomp_c0592474.c` — NV item write (Ghidra decompilation)
- `reference/decomp_c0595a0c.c` — QMI dispatch (Ghidra decompilation)

### Open-source host-side protocol reference
- `reference/diag.h` — DIAG protocol definitions (Linux Foundation/Linaro)
- `reference/diag.c` — DIAG router main loop
- `reference/common_cmds.c` — DIAG common command handlers
- `reference/qmi_rmtfs.h` — QMI RMTFS structures (CAF)
- `reference/qmi_rmtfs.c` — QMI RMTFS TLV encoding (CAF)
- `reference/qmi_rmtfs.qmi` — QMI RMTFS IDL definition (CAF)

### Clean-room reconstructions (this project)
- `src/nv_read.c` — Clean-room reconstruction of NV read function
- `src/nv_write.c` — Clean-room reconstruction of NV write function
- `src/qmi_dispatch.c` — Clean-room reconstruction of QMI dispatch function

---

*Document generated 2026-12-24. All findings derived from binary analysis of
PAS-locked firmware and cross-referenced with open-source host-side implementations.
This is clean-room documentation, not original Qualcomm source code.*
