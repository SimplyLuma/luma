<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# QMI WLAN Service (WLFW) — Protocol Documentation

> **Derived from**: `qmi_wlfw_v01.h` and `qmi_wlfw_v01.c` in the open-source
> `ath10k` kernel driver, cross-referenced with QMI imports found in
> `wlanmdsp.mbn` binary analysis.

## 1. Service Identity

| Property | Value |
|----------|-------|
| **Service Name** | WLFW (WLAN Firmware) |
| **Service ID** | `0x45` (69 decimal) |
| **Version** | `0x01` |
| **Transport** | QMI over QRTR (Qualcomm Router) — `AF_QIPCRTR` socket |
| **Server** | WCN3990 WLAN DSP firmware (`wlanmdsp.mbn`) |
| **Client** | Linux kernel `ath10k_snoc` driver (`qmi.c`) |
| **Client ID** | `0x4b4e454c` ("KNEL" — KERNEL) |
| **Timeout** | 30 seconds (`ATH10K_QMI_TIMEOUT`) |

### Firmware-side QMI imports (from binary analysis)

The firmware imports these QMI symbols from `CORE_USER.so`:

**Client-side** (firmware acts as QMI client to other services):
`qmi_client_init`, `qmi_client_init_instance`, `qmi_client_send_msg_sync`,
`qmi_client_send_msg_async`, `qmi_client_register_notify_cb`,
`qmi_client_register_error_cb`, `qmi_client_get_service_list`,
`qmi_client_release`, `qmi_client_notifier_init`, `qmi_client_message_decode`

**Server-side / CSI** (firmware acts as QMI service provider):
`qmi_csi_register_with_options`, `qmi_csi_handle_event`, `qmi_csi_send_resp`,
`qmi_csi_send_ind`, `qmi_csi_unregister`

**IDL** (message encoding/decoding):
`qmi_idl_message_encode`, `qmi_idl_message_decode`,
`qmi_idl_get_message_c_struct_len`, `qmi_idl_get_max_message_len`

**Framework**:
`qmi_fw_init`

---

## 2. Message ID Table

### 2.1 Requests (Host → Firmware)

| Message ID | Name | Direction | Max Len | Description |
|-----------|------|-----------|---------|-------------|
| `0x0020` | `QMI_WLFW_IND_REGISTER_REQ_V01` | H→F | 50 | Register for indications |
| `0x0022` | `QMI_WLFW_WLAN_MODE_REQ_V01` | H→F | 11 | Set WLAN operating mode |
| `0x0023` | `QMI_WLFW_WLAN_CFG_REQ_V01` | H→F | 803 | Configure CE pipes, shadow regs |
| `0x0024` | `QMI_WLFW_CAP_REQ_V01` | H→F | 0 | Query firmware capabilities |
| `0x0025` | `QMI_WLFW_BDF_DOWNLOAD_REQ_V01` | H→F | 6182 | Download board data file |
| `0x0026` | `QMI_WLFW_CAL_REPORT_REQ_V01` | H→F | 28 | Report calibration data |
| `0x0027` | `QMI_WLFW_CAL_DOWNLOAD_REQ_V01` | H→F | 6178 | Download calibration data |
| `0x0029` | `QMI_WLFW_CAL_UPDATE_REQ_V01` | H→F | 14 | Request calibration update |
| `0x002D` | `QMI_WLFW_MSA_INFO_REQ_V01` | H→F | 18 | Provide MSA memory info |
| `0x002E` | `QMI_WLFW_MSA_READY_REQ_V01` | H→F | 0 | MSA memory ready |
| `0x002F` | `QMI_WLFW_INI_REQ_V01` | H→F | 4 | Set firmware log mode |
| `0x0030` | `QMI_WLFW_ATHDIAG_READ_REQ_V01` | H→F | 21 | Read diagnostic memory |
| `0x0031` | `QMI_WLFW_ATHDIAG_WRITE_REQ_V01` | H→F | 6163 | Write diagnostic memory |
| `0x0032` | `QMI_WLFW_VBATT_REQ_V01` | H→F | 11 | Report battery voltage |
| `0x0033` | `QMI_WLFW_MAC_ADDR_REQ_V01` | H→F | 9 | Provide MAC address |
| `0x0034` | `QMI_WLFW_HOST_CAP_REQ_V01` | H→F | 189 | Report host capabilities |
| `0x0036` | `QMI_WLFW_RESPOND_MEM_REQ_V01` | H→F | 260 | Respond to memory request |
| `0x003A` | `QMI_WLFW_REJUVENATE_ACK_REQ_V01` | H→F | 0 | Acknowledge rejuvenation |
| `0x003B` | `QMI_WLFW_DYNAMIC_FEATURE_MASK_REQ_V01` | H→F | 11 | Set dynamic feature mask |
| `0x003C` | `QMI_WLFW_M3_INFO_REQ_V01` | H→F | 18 | Provide M3 firmware info |

### 2.2 Responses (Firmware → Host)

| Message ID | Name | Max Len | Description |
|-----------|------|---------|-------------|
| `0x0020` | `QMI_WLFW_IND_REGISTER_RESP_V01` | 18 | Indication registration response |
| `0x0022` | `QMI_WLFW_WLAN_MODE_RESP_V01` | 7 | WLAN mode response |
| `0x0023` | `QMI_WLFW_WLAN_CFG_RESP_V01` | 7 | WLAN config response |
| `0x0024` | `QMI_WLFW_CAP_RESP_V01` | 207 | Capability response |
| `0x0025` | `QMI_WLFW_BDF_DOWNLOAD_RESP_V01` | 7 | BDF download response |
| `0x0026` | `QMI_WLFW_CAL_REPORT_RESP_V01` | 7 | Cal report response |
| `0x0027` | `QMI_WLFW_CAL_DOWNLOAD_RESP_V01` | 7 | Cal download response |
| `0x0029` | `QMI_WLFW_CAL_UPDATE_RESP_V01` | 6181 | Cal update response (with data) |
| `0x002D` | `QMI_WLFW_MSA_INFO_RESP_V01` | 37 | MSA info response |
| `0x002E` | `QMI_WLFW_MSA_READY_RESP_V01` | 7 | MSA ready response |
| `0x002F` | `QMI_WLFW_INI_RESP_V01` | 7 | INI response |
| `0x0030` | `QMI_WLFW_ATHDIAG_READ_RESP_V01` | 6156 | ATHDIAG read response (with data) |
| `0x0031` | `QMI_WLFW_ATHDIAG_WRITE_RESP_V01` | 7 | ATHDIAG write response |
| `0x0032` | `QMI_WLFW_VBATT_RESP_V01` | 7 | VBATT response |
| `0x0033` | `QMI_WLFW_MAC_ADDR_RESP_V01` | 7 | MAC address response |
| `0x0034` | `QMI_WLFW_HOST_CAP_RESP_V01` | 7 | Host capability response |
| `0x0036` | `QMI_WLFW_RESPOND_MEM_RESP_V01` | 7 | Respond mem response |
| `0x003A` | `QMI_WLFW_REJUVENATE_ACK_RESP_V01` | 7 | Rejuvenate ack response |
| `0x003B` | `QMI_WLFW_DYNAMIC_FEATURE_MASK_RESP_V01` | 29 | Feature mask response |
| `0x003C` | `QMI_WLFW_M3_INFO_RESP_V01` | 7 | M3 info response |

### 2.3 Indications (Firmware → Host, unsolicited)

| Message ID | Name | Max Len | Description |
|-----------|------|---------|-------------|
| `0x0021` | `QMI_WLFW_FW_READY_IND_V01` | 0 | **Firmware is ready** — triggers `ath10k_core_register()` |
| `0x0028` | `QMI_WLFW_INITIATE_CAL_DOWNLOAD_IND_V01` | 7 | Firmware requests calibration download |
| `0x002A` | `QMI_WLFW_INITIATE_CAL_UPDATE_IND_V01` | 14 | Firmware requests calibration update |
| `0x002B` | `QMI_WLFW_MSA_READY_IND_V01` | 0 | **MSA ready** — triggers board data download |
| `0x002C` | `QMI_WLFW_PIN_CONNECT_RESULT_IND_V01` | 21 | Pin connection result |
| `0x0035` | `QMI_WLFW_REQUEST_MEM_IND_V01` | 564 | Firmware requests memory segments |
| `0x0037` | `QMI_WLFW_MEM_READY_IND_V01` | 0 | Memory ready |
| `0x0038` | `QMI_WLFW_FW_INIT_DONE_IND_V01` | 0 | Firmware init done |
| `0x0039` | `QMI_WLFW_REJUVENATE_IND_V01` | 144 | Firmware rejuvenation request |
| `0x003D` | `QMI_WLFW_XO_CAL_IND_V01` | 4 | XO calibration data |

---

## 3. TLV Structures

QMI messages use **TLV (Type-Length-Value)** encoding. Each field in a
message is a TLV with:
- **Type** (1 byte): Field identifier
- **Length** (2 bytes): Length of value in bytes
- **Value** (variable): Field data

Optional fields are preceded by a **validity flag** (1 byte, `0x01` = present).

### 3.1 Common Response Structure

All responses include a standard result TLV:

```
struct qmi_response_type_v01 {
    u32 result;    // QMI_RESULT_SUCCESS_V01 (0) or QMI_RESULT_FAILURE_V01 (1)
    u32 error;     // QMI_ERR_* code if result == FAILURE
};
```

### 3.2 Key Message Structures

#### `QMI_WLFW_IND_REGISTER_REQ_V01` (0x0020) — Max 50 bytes

Registers which indications the host wants to receive.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `fw_ready_enable` | opt u8 | 1 | Enable FW_READY indication |
| `initiate_cal_download_enable` | opt u8 | 1 | Enable cal download indication |
| `initiate_cal_update_enable` | opt u8 | 1 | Enable cal update indication |
| `msa_ready_enable` | opt u8 | 1 | Enable MSA_READY indication |
| `pin_connect_result_enable` | opt u8 | 1 | Enable pin connect result |
| `client_id` | opt u32 | 4 | Client identifier (0x4b4e454c) |
| `request_mem_enable` | opt u8 | 1 | Enable memory request indication |
| `mem_ready_enable` | opt u8 | 1 | Enable mem ready indication |
| `fw_init_done_enable` | opt u8 | 1 | Enable fw init done indication |
| `rejuvenate_enable` | opt u32 | 4 | Enable rejuvenate indication |
| `xo_cal_enable` | opt u8 | 1 | Enable XO cal indication |

#### `QMI_WLFW_IND_REGISTER_RESP_V01` (0x0020) — Max 18 bytes

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `resp` | mandatory | 8 | Standard result (result + error) |
| `fw_status` | opt u64 | 8 | Current firmware status bitmask |

**Firmware status bits**:
| Bit | Value | Meaning |
|-----|-------|---------|
| 0 | `0x01` | `QMI_WLFW_ALREADY_REGISTERED_V01` |
| 1 | `0x02` | `QMI_WLFW_FW_READY_V01` — firmware already ready |
| 2 | `0x04` | `QMI_WLFW_MSA_READY_V01` |
| 3 | `0x08` | `QMI_WLFW_MEM_READY_V01` |
| 4 | `0x10` | `QMI_WLFW_FW_INIT_DONE_V01` |

#### `QMI_WLFW_WLAN_MODE_REQ_V01` (0x0022) — Max 11 bytes

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `mode` | mandatory enum | 4 | Driver mode (see below) |
| `hw_debug` | opt u8 | 1 | Hardware debug enable |

**Driver modes** (`wlfw_driver_mode_enum_v01`):
| Value | Name | Description |
|-------|------|-------------|
| 0 | `QMI_WLFW_MISSION_V01` | Normal operation |
| 1 | `QMI_WLFW_FTM_V01` | Factory Test Mode |
| 2 | `QMI_WLFW_EPPING_V01` | Endpoint ping |
| 3 | `QMI_WLFW_WALTEST_V01` | WAL test |
| 4 | `QMI_WLFW_OFF_V01` | WLAN off |
| 5 | `QMI_WLFW_CCPM_V01` | CCPM mode |
| 6 | `QMI_WLFW_QVIT_V01` | QVIT test |
| 7 | `QMI_WLFW_CALIBRATION_V01` | Calibration mode |

#### `QMI_WLFW_WLAN_CFG_REQ_V01` (0x0023) — Max 803 bytes

Configures CE pipes, service mappings, and shadow registers.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `host_version` | opt string | 17 | Host version string |
| `tgt_cfg` | opt array | var | Target CE pipe configs (max 12) |
| `svc_cfg` | opt array | var | Service-to-pipe configs (max 24) |
| `shadow_reg` | opt array | var | Shadow register configs (max 24) |
| `shadow_reg_v2` | opt array | var | Shadow register v2 configs (max 36) |

**`wlfw_ce_tgt_pipe_cfg_s_v01`** (20 bytes each):
```
struct wlfw_ce_tgt_pipe_cfg_s_v01 {
    u32 pipe_num;    // CE pipe number (0-11)
    u32 pipe_dir;    // PIPEDIR_IN (1) or PIPEDIR_OUT (2)
    u32 nentries;    // Number of ring entries
    u32 nbytes_max;  // Max bytes per transfer
    u32 flags;       // CE_ATTR_* flags
};
```

**`wlfw_ce_svc_pipe_cfg_s_v01`** (12 bytes each):
```
struct wlfw_ce_svc_pipe_cfg_s_v01 {
    u32 service_id;  // HTC service ID
    u32 pipe_dir;    // PIPEDIR_IN or PIPEDIR_OUT
    u32 pipe_num;    // CE pipe number
};
```

**`wlfw_shadow_reg_cfg_s_v01`** (4 bytes each):
```
struct wlfw_shadow_reg_cfg_s_v01 {
    u16 id;          // CE pipe ID
    u16 offset;      // Register offset (0x3C=SRC_WR_IDX, 0x40=DST_WR_IDX)
};
```

#### `QMI_WLFW_CAP_RESP_V01` (0x0024) — Max 207 bytes

Returns firmware and hardware capabilities.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `resp` | mandatory | 8 | Standard result |
| `chip_info` | opt struct | 8 | `chip_id` + `chip_family` |
| `board_info` | opt struct | 4 | `board_id` |
| `soc_info` | opt struct | 4 | `soc_id` |
| `fw_version_info` | opt struct | 37 | `fw_version` + `fw_build_timestamp[33]` |
| `fw_build_id` | opt string | 129 | Firmware build ID string |
| `num_macs` | opt u8 | 1 | Number of MAC addresses |

#### `QMI_WLFW_BDF_DOWNLOAD_REQ_V01` (0x0025) — Max 6182 bytes

Downloads board data file (board-2.bin) in segments.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `valid` | mandatory u8 | 1 | Always 1 |
| `file_id` | opt enum | 4 | Calibration file ID (temp index) |
| `total_size` | opt u32 | 4 | Total file size |
| `seg_id` | opt u32 | 4 | Segment ID (0, 1, 2, ...) |
| `data` | opt array | var | Segment data (max 6144 bytes) |
| `end` | opt u8 | 1 | 1 = last segment |
| `bdf_type` | opt u8 | 1 | BDF type |

**Segment size**: `QMI_WLFW_MAX_DATA_SIZE_V01` = 6144 bytes.
The host sends the board data in 6144-byte chunks. For the 893,528-byte
board-2.bin, this requires ~146 segments.

#### `QMI_WLFW_MSA_INFO_REQ_V01` (0x002D) — Max 18 bytes

Host provides MSA (Modem Shared Memory Area) physical address.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `msa_addr` | mandatory u64 | 8 | Physical address of MSA region |
| `size` | mandatory u32 | 4 | Size of MSA region |

#### `QMI_WLFW_MSA_INFO_RESP_V01` (0x002D) — Max 37 bytes

Firmware returns memory region requirements.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `resp` | mandatory | 8 | Standard result |
| `mem_region_info` | opt array | var | Memory regions (max 2) |

**`wlfw_memory_region_info_s_v01`** (16 bytes each, but padded in TLV):
```
struct wlfw_memory_region_info_s_v01 {
    u64 region_addr;   // Physical address
    u32 size;          // Region size
    u8  secure_flag;   // 1 = secure (TrustZone), 0 = non-secure
};
```

#### `QMI_WLFW_HOST_CAP_REQ_V01` (0x0034) — Max 189 bytes

Host reports its capabilities to the firmware.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `daemon_support` | opt u32 | 4 | Daemon support flags |
| `wake_msi` | opt u32 | 4 | Wake MSI |
| `gpios` | opt array | var | GPIO array (max 32) |
| `nm_modem` | opt u8 | 1 | Non-modem flag |
| `bdf_support` | opt u8 | 1 | BDF support |
| `bdf_cache_support` | opt u8 | 1 | BDF cache support |
| `m3_support` | opt u8 | 1 | M3 support |
| `m3_cache_support` | opt u8 | 1 | M3 cache support |
| `cal_filesys_support` | opt u8 | 1 | Cal filesystem support |
| `cal_cache_support` | opt u8 | 1 | Cal cache support |
| `cal_done` | opt u8 | 1 | Calibration done |
| `mem_bucket` | opt u32 | 4 | Memory bucket |
| `mem_cfg_mode` | opt u8 | 1 | Memory config mode |

#### `QMI_WLFW_REQUEST_MEM_IND_V01` (0x0035) — Max 564 bytes

Firmware requests the host to allocate memory segments.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `mem_seg` | opt array | var | Memory segments (max 16) |

**`wlfw_mem_seg_s_v01`**:
```
struct wlfw_mem_seg_s_v01 {
    u32 size;           // Segment size
    enum mem_type type; // MSA (0) or DDR (1)
    u32 mem_cfg_len;    // Number of mem_cfg entries
    struct wlfw_mem_cfg_s_v01 mem_cfg[2]; // Memory config
};
```

#### `QMI_WLFW_RESPOND_MEM_REQ_V01` (0x0036) — Max 260 bytes

Host responds with allocated memory segment addresses.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `mem_seg` | opt array | var | Memory segment responses (max 16) |

**`wlfw_mem_seg_resp_s_v01`**:
```
struct wlfw_mem_seg_resp_s_v01 {
    u64 addr;           // Allocated physical address
    u32 size;           // Segment size
    enum mem_type type; // MSA (0) or DDR (1)
};
```

#### `QMI_WLFW_REJUVENATE_IND_V01` (0x0039) — Max 144 bytes

Firmware requests rejuvenation (restart) due to an error.

| Field | Type | Size | Description |
|-------|------|------|-------------|
| `cause_for_rejuvenation` | opt u8 | 1 | Cause code |
| `requesting_sub_system` | opt u8 | 1 | Subsystem ID |
| `line_number` | opt u16 | 2 | Source line number |
| `function_name` | opt string | 129 | Function name string |

---

## 4. Indication vs Response Patterns

### 4.1 Request-Response Pattern

Most host-initiated messages follow a synchronous request-response pattern:

```
Host                          Firmware
  │                              │
  │─── QMI_REQ (msg_id) ───────>│
  │                              │ (process)
  │<── QMI_RESP (msg_id) ───────│
  │                              │
```

The host uses `qmi_txn_init()` + `qmi_send_request()` + `qmi_txn_wait()`
with a 30-second timeout.

### 4.2 Indication Pattern

Firmware-initiated unsolicited messages:

```
Host                          Firmware
  │                              │
  │<── QMI_IND (msg_id) ───────│
  │ (handle event)               │
  │                              │
  │─── QMI_REQ (response) ─────>│  (optional, if indication requires ack)
  │<── QMI_RESP ────────────────│
  │                              │
```

Indications are registered via `QMI_WLFW_IND_REGISTER_REQ_V01`.
The kernel driver handles them via `qmi_msg_handler[]` callbacks.

### 4.3 Boot Sequence Message Flow

```
Host (ath10k_snoc)              Firmware (wlanmdsp.mbn)
       │                              │
       │── IND_REGISTER_REQ (0x20) ──>│  Register for indications
       │<── IND_REGISTER_RESP ────────│
       │                              │
       │── HOST_CAP_REQ (0x34) ──────>│  Report host capabilities
       │<── HOST_CAP_RESP ────────────│
       │                              │
       │── MSA_INFO_REQ (0x2D) ──────>│  Provide MSA address
       │<── MSA_INFO_RESP ────────────│  Returns mem regions
       │                              │
       │── MSA_READY_REQ (0x2E) ─────>│  MSA memory ready
       │<── MSA_READY_RESP ───────────│
       │                              │
       │── CAP_REQ (0x24) ───────────>│  Query capabilities
       │<── CAP_RESP ─────────────────│  chip_id, board_id, fw_version
       │                              │
       │<── MSA_READY_IND (0x2B) ─────│  Firmware MSA ready
       │                              │
       │── BDF_DOWNLOAD_REQ (0x25) ──>│  Download board-2.bin (segments)
       │<── BDF_DOWNLOAD_RESP ────────│  (repeated per segment)
       │                              │
       │── CAL_REPORT_REQ (0x26) ────>│  Report calibration data
       │<── CAL_REPORT_RESP ──────────│
       │                              │
       │<── FW_READY_IND (0x21) ──────│  ★ Firmware ready!
       │   (ath10k_core_register)     │
       │                              │
       │── WLAN_CFG_REQ (0x23) ──────>│  Configure CE pipes
       │<── WLAN_CFG_RESP ────────────│
       │                              │
       │── WLAN_MODE_REQ (0x22) ─────>│  Set mission mode
       │<── WLAN_MODE_RESP ───────────│
       │                              │
       │     (WMI/HTT communication begins over CE pipes)
       │                              │
```

---

## 5. Constants Reference

### 5.1 Size Limits

| Constant | Value | Description |
|----------|-------|-------------|
| `QMI_WLFW_MAX_MEM_REG_V01` | 2 | Max memory regions |
| `QMI_WLFW_MAX_NUM_MEM_SEG_V01` | 16 | Max memory segments |
| `QMI_WLFW_MAX_NUM_CAL_V01` | 5 | Max calibration files |
| `QMI_WLFW_MAX_DATA_SIZE_V01` | 6144 | Max data payload per message |
| `QMI_WLFW_FUNCTION_NAME_LEN_V01` | 128 | Max function name length |
| `QMI_WLFW_MAX_NUM_CE_V01` | 12 | Max CE pipes |
| `QMI_WLFW_MAX_TIMESTAMP_LEN_V01` | 32 | Max timestamp string length |
| `QMI_WLFW_MAX_ATHDIAG_DATA_SIZE_V01` | 6144 | Max ATHDIAG data size |
| `QMI_WLFW_MAX_NUM_GPIO_V01` | 32 | Max GPIOs |
| `QMI_WLFW_MAX_BUILD_ID_LEN_V01` | 128 | Max build ID length |
| `QMI_WLFW_MAX_NUM_MEM_CFG_V01` | 2 | Max mem configs per segment |
| `QMI_WLFW_MAX_STR_LEN_V01` | 16 | Max string length |
| `QMI_WLFW_MAX_NUM_SHADOW_REG_V01` | 24 | Max shadow registers |
| `QMI_WLFW_MAC_ADDR_SIZE_V01` | 6 | MAC address size |
| `QMI_WLFW_MAX_SHADOW_REG_V2` | 36 | Max shadow registers v2 |
| `QMI_WLFW_MAX_NUM_SVC_V01` | 24 | Max service configs |

### 5.2 CE Attribute Flags

| Flag | Value | Description |
|------|-------|-------------|
| `QMI_WLFW_CE_ATTR_FLAGS_V01` | `0x00` | Default flags |
| `QMI_WLFW_CE_ATTR_NO_SNOOP_V01` | `0x01` | No snooping |
| `QMI_WLFW_CE_ATTR_BYTE_SWAP_DATA_V01` | `0x02` | Byte swap data |
| `QMI_WLFW_CE_ATTR_SWIZZLE_DESCRIPTORS_V01` | `0x04` | Swizzle descriptors |
| `QMI_WLFW_CE_ATTR_DISABLE_INTR_V01` | `0x08` | Disable interrupts |
| `QMI_WLFW_CE_ATTR_ENABLE_POLL_V01` | `0x10` | Enable polling |

### 5.3 Memory Types

| Value | Name | Description |
|-------|------|-------------|
| 0 | `QMI_WLFW_MEM_TYPE_MSA_V01` | Modem Shared Memory Area |
| 1 | `QMI_WLFW_MEM_TYPE_DDR_V01` | DDR memory |

### 5.4 Pipe Directions

| Value | Name | Description |
|-------|------|-------------|
| 0 | `QMI_WLFW_PIPEDIR_NONE_V01` | No direction |
| 1 | `QMI_WLFW_PIPEDIR_IN_V01` | Target → Host |
| 2 | `QMI_WLFW_PIPEDIR_OUT_V01` | Host → Target |
| 3 | `QMI_WLFW_PIPEDIR_INOUT_V01` | Bidirectional |

### 5.5 Calibration Temperature IDs

| Value | Name |
|-------|------|
| 0 | `QMI_WLFW_CAL_TEMP_IDX_0_V01` |
| 1 | `QMI_WLFW_CAL_TEMP_IDX_1_V01` |
| 2 | `QMI_WLFW_CAL_TEMP_IDX_2_V01` |
| 3 | `QMI_WLFW_CAL_TEMP_IDX_3_V01` |
| 4 | `QMI_WLFW_CAL_TEMP_IDX_4_V01` |

---

## 6. Cross-Reference: Open-Source Implementations

| Implementation | Location | Notes |
|---------------|----------|-------|
| **Linux kernel ath10k** | `drivers/net/wireless/ath/ath10k/qmi.c` | Host-side QMI client |
| **Linux kernel qmi_wlfw_v01** | `drivers/net/wireless/ath/ath10k/qmi_wlfw_v01.{c,h}` | Message structures and encode/decode |
| **Linux QRTR** | `net/qrtr/` | QRTR socket implementation (`AF_QIPCRTR`) |
| **Linux QMI helpers** | `drivers/soc/qcom/qmi_interface.c` | `qmi_handle_init`, `qmi_send_request`, etc. |
| ** Modem restart ** | `drivers/remoteproc/qcom_q6v5_wcss.c` | WCSS (WLAN Subsystem) remoteproc driver |

---

*Document derived from binary analysis of `wlanmdsp.mbn` and the open-source
Linux kernel `ath10k` driver. No proprietary Qualcomm source code was used.*
