<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 Bluetooth Patch — Architecture Documentation

## Clean-Room Reconstruction from Binary Analysis

**Target**: Qualcomm WCN3990 Bluetooth controller
**Firmware**: `crbtfw21.tlv` (177,060 bytes)
**Architecture**: ARM Thumb-2 (Cortex-M core inside WCN3990 combo chip)
**Build**: `BTFM.CHE.2.1.3.c7-00024-QCACHROM-1` — Dec 4 2018 01:29:49
**Project**: Luma phone (Realme 6 Pro, SM7125, codename reatoll)

---

## 1. Overview

The WCN3990 is a WiFi/Bluetooth combo chip. Its Bluetooth subsystem consists of:

- **ROM code** — Base Bluetooth stack burned into mask ROM at manufacturing
- **crbtfw21.tlv** — ARM Thumb-2 "rampatch" that patches/extends the ROM code
- **crnv21.bin** — NVRAM configuration data (BD_ADDR, RF calibration, etc.)

The rampatch mechanism allows Qualcomm to fix bugs and add features without
respinning the mask ROM. When the BT controller boots:

1. ROM bootloader runs from mask ROM
2. Host downloads `crbtfw21.tlv` via HCI vendor commands
3. Patch is loaded into RAM and the redirection table is applied
4. ROM function calls are redirected to patch implementations
5. Host downloads `crnv21.bin` with configuration data
6. Controller enters operational mode

**PAS-Locked**: The WCN3990 requires Qualcomm-signed firmware. Custom patches
cannot be loaded on production devices. This documentation exists for security
research and educational purposes.

---

## 2. TLV Container Format

### 2.1 File Layout

```
Offset    Size      Description
--------  --------  -------------------------------------------
0x000000  4         TLV header (type=1 PATCH, length=0x02b3a0)
0x000004  24        Patch header (see below)
0x00001c  176,776   ARM Thumb-2 patch data
--------  --------  -------------------------------------------
Total:    177,060 bytes
```

### 2.2 Patch Header (24 bytes at offset 0x04)

| Field | Offset | Size | Value | Description |
|-------|--------|------|-------|-------------|
| total_size | 0x00 | 4 | 0x0002b2a0 | Total size including all headers |
| data_length | 0x04 | 4 | 0x0002b288 | Length of patch data (176,776) |
| format_version | 0x08 | 1 | 0x01 | TLV format version |
| signature | 0x09 | 1 | 0x02 | Signature version |
| download_mode | 0x0a | 1 | 0x03 | QCA_SKIP_EVT_VSE_CC |
| reserved1 | 0x0b | 1 | 0x00 | Reserved |
| product_id | 0x0c | 2 | 0x000a | WCN3990 product ID |
| rom_build | 0x0e | 2 | 0x0201 | Target ROM build version |
| patch_version | 0x10 | 2 | 0x0002 | Patch version |
| reserved2 | 0x12 | 2 | 0x8000 | Reserved |
| entry | 0x14 | 4 | 0x000209e4 | Entry point address |

### 2.3 Download Mode

`download_mode = 3 (QCA_SKIP_EVT_VSE_CC)` means the controller skips both
Vendor Specific Events and Command Complete events during patch download,
only acknowledging the last segment. This speeds up the download process.

---

## 3. Memory Map

### 3.1 Address Space Layout

```
Address Range        Region          Description
-------------------  --------------  -----------------------------------------
0x00000000-0x0002b288  PATCH RAM      Patch code + data (loaded from TLV)
0x0002b289-0x0003xxxx  (gap)          Unused / other RAM
0x0003f000-0x00040fff  ROM Code       Mask ROM Bluetooth stack
0x0004xxxx-0x0005xxxx  ROM Data       ROM data tables
0x2xxxxxxx             Peripheral     UART, GPIO, RF registers, etc.
```

### 3.2 Patch Memory Organization

```
Patch Offset   Size        Content
-------------  ----------  -----------------------------------------
0x000000       ~0x1000     Entry point + init code
0x001000       ~0x22000    Patch code (HCI, LMP, LL, RF functions)
0x023000       ~0x001000   Function pointer / redirection tables
0x024000       ~0x006000   Data tables, lookup tables
0x02a000       ~0x001000   Build info, patch metadata tables
0x02b000       ~0x000288   Configuration data, default values
-------------  ----------  -----------------------------------------
Total:         0x2b288 (176,776 bytes)
```

### 3.3 Entry Point (0x209e4)

The entry point at patch offset 0x209e4 contains the same code as offset 0x0.
This is the reset/init handler that runs after the patch is loaded:

```
0x209e4:  push {r3, r4, r5, r6, r7, lr}     ; Function prologue
0x209e6:  ldr  r0, [pc, #0x24c]             ; Load clock control register
0x209e8:  movs r2, #5                        ;
0x209ea:  ldr  r1, [r0]                      ; Read current clock config
0x209ec:  lsls r2, r2, #0xc                  ; 5 << 12 = 0x5000
0x209ee:  subs r1, r1, r2                    ; Adjust clock divider
0x209f0:  ldr  r2, [pc, #0x244]              ; Load adjustment value
0x209f2:  movs r4, #0                        ;
0x209f4:  adds r1, r1, r2                    ; Apply adjustment
0x209f6:  str  r1, [r0]                      ; Write back clock config
...           (memory initialization loops)
0x20a98:  bl   #0x216c6                      ; Call init function 1
0x20a9c:  bl   #0x21f76                      ; Call init function 2
0x20aa0:  bl   #0x22586                      ; Call init function 3
...           (many more subsystem init calls — 80+ total)
0x20c4c:  pop  {r3, r4, r5, r6, r7, pc}     ; Return to ROM bootloader
```

The init sequence calls 80+ subsystem initialization functions covering:
- Clock and power domain setup
- Memory initialization (.data copy, .bss zero)
- HCI transport initialization
- Link manager initialization
- LE controller initialization
- RF calibration data loading
- Rampatch table application
- Interrupt handler registration

---

## 4. Rampatch Mechanism

### 4.1 Redirection Table (at patch offset ~0x238a4)

The patch contains a redirection table that maps ROM function addresses to
patch replacement addresses. When the ROM code calls a function that has been
patched, the call is redirected to the patch implementation.

Identified redirection entries (partial):

| ROM Address | Patch Address | Description (inferred) |
|-------------|---------------|------------------------|
| 0x0003f62f | 0x000130b8 | Patched ROM function |
| 0x0003f685 | 0x000131ec | Patched ROM function |
| 0x0003f70f | 0x00012e38 | Patched ROM function |
| 0x0003f785 | 0x000129ac | Patched ROM function |
| 0x0003fb4f | 0x0001299c | Patched ROM function |
| 0x0003fc13 | 0x00012df8 | Patched ROM function |
| 0x0003fd4d | 0x00012970 | Patched ROM function |

The table extends beyond these entries with additional function pointer pairs.
The exact count and full mapping requires deeper analysis of the table format.

### 4.2 Data Patch Table (at patch offset ~0x2af40)

A second table contains data patch entries — locations where data values in
ROM/RAM are overwritten with updated values from the patch:

| Target Addr | Length | Flags | Description (inferred) |
|-------------|--------|-------|------------------------|
| 0x000262b1 | 8 | 0x0000 | Data patch entry |
| 0x00025945 | 9 | 0x00ff | Data patch entry |
| 0x00025a0d | 10 | 0x00ff | Data patch entry |
| 0x00021fdd | 11 | 0x05ff | Data patch entry |
| 0x000260dd | 11 | 0x05ff | Data patch entry |
| 0x000260dd | 12 | 0x04ff | Data patch entry |
| 0x00025e19 | 23 | 0x00ff | Data patch entry |
| 0x000258e9 | 27 | 0x000a | Data patch entry |
| 0x00025c43 | 218 | 0x00ff | Data patch entry |
| 0x00025625 | 284 | 0x01ff | Data patch entry |
| 0x00025831 | 319 | 0x00ff | Data patch entry |
| 0x00026419 | 340 | 0x00ff | Data patch entry |
| 0x000255c1 | 368 | 0x00ff | Data patch entry |

Entry format appears to be: `[target_addr:4] [length:2] [flags:2]` (8 bytes each).

### 4.3 Build Information (at patch offset 0x2aed4)

```
0x02aed4: "Dec  4 2018\0"                    — Build date
0x02aee4: "01:29:49\0"                       — Build time
0x02aef4: "BTFM.CHE.2.1.3.c7-00024-QCACHROM-1\0"  — Build version string
```

---

## 5. Function Inventory

### 5.1 Detected Function Boundaries

126 function prologues were detected in the patch binary (push {...lr}
patterns). Key function areas:

| Address Range | Est. Functions | Subsystem (inferred) |
|---------------|---------------|----------------------|
| 0x000000-0x001000 | ~5 | Entry point, init, early startup |
| 0x001000-0x010000 | ~30 | HCI command processing, H4 transport |
| 0x010000-0x020000 | ~40 | LMP (Link Manager Protocol), connection management |
| 0x020000-0x023000 | ~20 | LE controller, LL (Link Layer) |
| 0x023000-0x025000 | ~15 | RF calibration, power management |
| 0x025000-0x02b288 | ~16 | Data tables, vendor commands, misc |

### 5.2 Key Identified Strings

Strings extracted from the binary that reveal subsystem functionality:

| Offset | String | Subsystem |
|--------|--------|-----------|
| 0x004288 | `PFAL_COEX_MWS_Init; Mode:%s; BDRate:%ldM` | BT/WiFi coexistence |
| 0x009ee2 | `PFAL_RM_HW_Write_TempCal_Registers: wrong Index:` | RF temp calibration |
| 0x00c898 | `decode error` | HCI packet decoding |
| 0x00f790 | `L2CAP PKT LEN ERROR` | L2CAP layer |
| 0x011cd0 | `Setup ScanAddr` | LE scanning |
| 0x013144 | `allocate memory for MultiAdvInfo_pLE_Conn failed!` | LE multi-advertising |
| 0x01949c | `Local Map ` | AFH channel mapping |
| 0x029300 | `ERROR on CFG_FM_SRCH_CONFIG_SRCHALGOTYPE` | FM search config |
| 0x02aed4 | `Dec  4 2018` | Build date |
| 0x02aef4 | `BTFM.CHE.2.1.3.c7-00024-QCACHROM-1` | Build version |

---

## 6. HCI Command Interface

### 6.1 Supported HCI Command Groups

Based on binary analysis and the Bluetooth Core Specification, the WCN3990
patch handles the following HCI command groups:

| OGF | Name | Commands | Reconstructed? |
|-----|------|----------|----------------|
| 0x01 | Link Control | Inquiry, Connect, Disconnect, Auth, etc. | Partial |
| 0x02 | Link Policy | Hold, Sniff, Park, Role Switch, QoS | No (in ROM) |
| 0x03 | Controller & Baseband | Reset, Event Mask, Scan, Auth, etc. | Yes (core subset) |
| 0x04 | Informational | Read Local Version, Features, BD_ADDR | Yes |
| 0x05 | Status | Read RSSI, Link Quality, AFH Map | No (in ROM) |
| 0x06 | Testing | Loopback, DUT mode, LE test | No (in ROM) |
| 0x08 | LE Controller | Adv, Scan, Connect, White List, etc. | Partial |
| 0x3f | Vendor Specific | Qualcomm proprietary commands | Partial |

### 6.2 Core HCI Commands (Reconstructed in hci_commands.c)

| Opcode | Command | Description |
|--------|---------|-------------|
| 0x0c03 | HCI_Reset | Reset controller to defaults |
| 0x0c01 | HCI_Set_Event_Mask | Set event mask (8 bytes) |
| 0x0c63 | HCI_Set_Event_Mask_Page_2 | Set event mask page 2 |
| 0x1001 | HCI_Read_Local_Version_Info | HCI/LMP version, manufacturer |
| 0x1002 | HCI_Read_Local_Supported_Commands | 64-byte command bitmask |
| 0x1003 | HCI_Read_Local_Supported_Features | 8-byte LMP features |
| 0x1005 | HCI_Read_Buffer_Size | ACL/SCO buffer sizes |
| 0x1009 | HCI_Read_BD_ADDR | Bluetooth device address |
| 0x0c13 | HCI_Write_Local_Name | Set local device name |
| 0x0c14 | HCI_Read_Local_Name | Get local device name |
| 0x0c23 | HCI_Read_Class_of_Device | Get class of device |
| 0x0c24 | HCI_Write_Class_of_Device | Set class of device |
| 0x0c19 | HCI_Read_Scan_Enable | Get scan enable state |
| 0x0c1a | HCI_Write_Scan_Enable | Set scan enable state |
| 0x0c1f | HCI_Read_Authentication_Enable | Get auth enable |
| 0x0c20 | HCI_Write_Authentication_Enable | Set auth enable |
| 0x0c21 | HCI_Read_Encryption_Mode | Get encryption mode |
| 0x0c22 | HCI_Write_Encryption_Mode | Set encryption mode |

### 6.3 LE Controller Commands (Reconstructed)

| Opcode | Command | Description |
|--------|---------|-------------|
| 0x2001 | HCI_LE_Set_Event_Mask | Set LE event mask |
| 0x2002 | HCI_LE_Read_Buffer_Size | LE buffer size (MTU=251) |
| 0x2003 | HCI_LE_Read_Local_Supported_Features | LE features bitmask |
| 0x2005 | HCI_LE_Set_Random_Address | Set LE random address |
| 0x2006 | HCI_LE_Set_Advertising_Parameters | Set adv params |
| 0x2007 | HCI_LE_Read_Adv_Channel_TX_Power | Read adv TX power |
| 0x2008 | HCI_LE_Set_Advertising_Data | Set adv data (31 bytes) |
| 0x2009 | HCI_LE_Set_Scan_Response_Data | Set scan response data |
| 0x200a | HCI_LE_Set_Advertise_Enable | Enable/disable advertising |
| 0x200b | HCI_LE_Set_Scan_Parameters | Set scan params |
| 0x200c | HCI_LE_Set_Scan_Enable | Enable/disable scanning |
| 0x200f | HCI_LE_Read_White_List_Size | Read white list size (8) |
| 0x2010 | HCI_LE_Clear_White_List | Clear white list |
| 0x2011 | HCI_LE_Add_Device_To_White_List | Add to white list |
| 0x2012 | HCI_LE_Remove_Device_From_White_List | Remove from white list |
| 0x201c | HCI_LE_Read_Supported_States | LE supported states |
| 0x2017 | HCI_LE_Encrypt | AES-128 encrypt (hardware) |
| 0x2018 | HCI_LE_Rand | Random number (hardware PRNG) |
| 0x202a | HCI_LE_Read_Resolving_List_Size | Resolving list size (8) |
| 0x202f | HCI_LE_Read_Maximum_Data_Length | Max LE data length |
| 0x2023 | HCI_LE_Read_Suggested_Default_Data_Length | Suggested default data length |
| 0x2024 | HCI_LE_Write_Suggested_Default_Data_Length | Set suggested data length |

### 6.4 Vendor-Specific Commands (Qualcomm)

| Opcode | Command | Description |
|--------|---------|-------------|
| 0xfc00 | HCI_VS_QCA_Send_Patch_Request | Request patch segment download |
| 0xfc01 | HCI_VS_QCA_Download_NVM | Download NVM configuration |
| 0xfc02 | HCI_VS_QCA_Read_ROM_Version | Read ROM build version (0x0201) |
| 0xfc03 | HCI_VS_QCA_Reset | Vendor-specific reset |
| 0xfc04 | HCI_VS_QCA_Read_Build_Info | Read build info string |
| 0xfc05 | HCI_VS_QCA_Enable_Debug_Log | Enable diagnostic logging |
| 0xfc08 | HCI_VS_QCA_Set_UART_Baud | Change UART baud rate |
| 0xfc09 | HCI_VS_QCA_Enable_Sleep | Enable/disable sleep |
| 0xfc0a | HCI_VS_QCA_Read_BD_ADDR | Read BD_ADDR from NVM |
| 0xfc0b | HCI_VS_QCA_Set_BD_ADDR | Write BD_ADDR to NVM |

---

## 7. H4 UART Transport

### 7.1 Protocol Overview

The WCN3990 communicates with the host (apps processor) via UART using the
H4 transport protocol (Bluetooth Core Spec Vol 4, Part A).

```
Host (Apps Processor)                    WCN3990 (BT Controller)
---------------------                    ----------------------
     |                                          |
     |--- H4_CMD (0x01) + HCI Command --------->|
     |                                          |
     |<-- H4_EVT (0x04) + HCI Event ------------|
     |                                          |
     |<-> H4_ACL (0x02) + ACL Data <---------->|
     |                                          |
     |<-> H4_SCO (0x03) + SCO Data <---------->|
```

### 7.2 H4 Packet Types

| Type | Name | Direction | Header Size | Max Payload |
|------|------|-----------|-------------|-------------|
| 0x01 | HCI Command | Host -> Controller | 3 bytes | 255 bytes |
| 0x02 | HCI ACL Data | Bidirectional | 4 bytes | 1024 bytes |
| 0x03 | HCI SCO Data | Bidirectional | 3 bytes | 255 bytes |
| 0x04 | HCI Event | Controller -> Host | 2 bytes | 255 bytes |
| 0x05 | HCI ISO Data | Bidirectional | 4 bytes | 251 bytes |

### 7.3 UART Configuration (from NVM tag 17)

NVM tag 17 (HCI transport params) from crnv21.bin: `82 01 11 08 04 0a 28 02 15`

| Byte | Value | Description |
|------|-------|-------------|
| 0 | 0x82 | Flags: 0x80 = in-band sleep enabled, 0x02 = flow control |
| 1 | 0x01 | UART baud rate index |
| 2-8 | ... | Additional transport parameters |

Default baud rate: 115200 bps (can be changed via HCI_VS_QCA_SET_UART_BAUD
up to 3-4 Mbps for production use).

### 7.4 In-Band Sleep Protocol

The WCN3990 supports an in-band sleep protocol (Qualcomm proprietary) that
allows the UART to enter low-power states:

| Byte | Direction | Meaning |
|------|-----------|---------|
| 0xF0 | Host -> Controller | Host going to sleep |
| 0xF1 | Controller -> Host | Controller waking up |
| 0xF2 | Host -> Controller | Host waking up |
| 0xF3 | Controller -> Host | Controller going to sleep |

This is enabled by NVM tag 17 byte 0 bit 7 (0x80), which is set by the
Linux kernel btqca driver during initialization.

---

## 8. NVRAM Configuration (crnv21.bin)

### 8.1 Overview

The NVRAM file contains 44 configuration tags. It is already fully
reconstructed from source at:
`<workspace>/wcn3990-firmware-work/src/`

### 8.2 Key Tags

| Tag | Name | Length | Value/Description |
|-----|------|--------|-------------------|
| 2 | BD_ADDR | 6 | `XX XX XX XX XX XX` → XX:XX:XX:XX:XX:XX |
| 17 | HCI Transport | 9 | `82 01 11 08 04 0a 28 02 15` |
| 27 | Deep Sleep | 1 | `01` (enabled) |
| 22 | RF Calibration | 57 | RF calibration data |
| 35 | Power Table | 68 | TX power table |
| 60 | RF Calibration | 132 | RF calibration data |
| 64 | Lookup Table | 92 | Frequency lookup table |
| 111 | Config Block | 204 | Large config block |
| 112 | Config Block | 232 | Large config block |

---

## 9. What Remains (Not Reconstructed)

### 9.1 In ROM (Not Part of Patch)

- Base LMP (Link Manager Protocol) state machine
- Base LE Link Layer state machine
- L2CAP layer
- SDP (Service Discovery Protocol)
- RFCOMM
- Audio subsystems (A2DP sink/source, HFP)
- SMP (Security Manager Protocol) for LE pairing
- ATT/GATT (BLE attribute protocol)

### 9.2 In Patch (Too Complex to Reconstruct)

- Full LMP implementation (~40+ functions)
- Full LE LL implementation (~20+ functions)
- RF calibration algorithms (temperature compensation, power backoff)
- BT/WiFi coexistence arbitration (MWS — Multi-Wire Standard)
- Deep sleep state machines
- Diagnostic logging (DIAG)
- FM (Frequency Management) search algorithms
- Multi-advertising support
- Channel assessment / AFH algorithms

### 9.3 Effort Estimates

| Component | Effort to Reconstruct | Feasibility |
|-----------|----------------------|-------------|
| HCI command handlers (core) | 2-4 weeks | Done (this project) |
| H4 transport layer | 1-2 weeks | Done (this project) |
| TLV packaging | 2-3 days | Done (this project) |
| Full LMP stack | 6-12 months | Very hard |
| Full LE LL stack | 3-6 months | Hard |
| RF calibration | 3-6 months + lab | Very hard |
| BT/WiFi coexistence | 2-4 months | Hard |
| Full parity with original | Person-years | Not feasible |

---

## 10. Disassembly Artifacts

Full disassembly and analysis outputs are in `../disassembly/`:

| File | Description |
|------|-------------|
| `full_disasm.txt` | Complete linear disassembly (86,729 instructions) |
| `functions.txt` | Detected function boundaries (126 functions) |
| `strings.txt` | Extracted strings (3,140 strings) |
| `hci_patterns.txt` | HCI opcode pattern search results |
| `entry_disasm.txt` | Entry point disassembly (0x209e4) |
| `full_disasm.py` | Script used to generate the above |

---

## 11. References

1. **Bluetooth Core Specification v5.0** — Vol 2 (HCI), Vol 4 (H4 transport)
   https://www.bluetooth.com/specifications/specs/

2. **Linux kernel btqca driver** — `drivers/bluetooth/btqca.c`, `btqca.h`
   (TLV format, NVM tags, vendor commands)
   https://github.com/torvalds/linux/tree/master/drivers/bluetooth

3. **Linux kernel hci_h4 driver** — `drivers/bluetooth/hci_h4.c`
   (H4 transport implementation)

4. **WCN3990 Firmware Analysis Report** (this project)
   `<workspace>/wcn3990-firmware-work/reports/WCN3990_FIRMWARE_ANALYSIS_REPORT.md`

5. **Qualcomm WCN3990 Product Brief** (public marketing material)

---

*Document generated as part of the Luma phone project — clean-room
reconstruction of binary firmware blobs for review and education.*
