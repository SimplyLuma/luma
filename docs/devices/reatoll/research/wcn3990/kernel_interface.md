<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# Kernel Driver Interface — ath10k_snoc ↔ WCN3990 Firmware

> **Derived from**: Linux kernel `ath10k` driver source at
> `repos/realme-6-pro-linux/src/kernel_realme_sm7125/drivers/net/wireless/ath/ath10k/`
> Cross-referenced with binary analysis of `wlanmdsp.mbn`.

---

## 1. Overview

The `ath10k_snoc` driver is the Linux kernel driver that communicates with
the WCN3990 WLAN firmware. "SNOC" refers to the **System NoC** (Network on
Chip) bus that connects the applications processor (AP) to the WCN3990
connectivity subsystem.

```
┌─────────────────────────────────────────────────────────────────┐
│                    Applications Processor (SM7125)              │
│  ┌─────────────┐  ┌──────────────┐  ┌───────────────────────┐  │
│  │  mac80211   │  │   ath10k     │  │  QMI / QRTR           │  │
│  │  (cfg80211) │◄►│   core       │◄►│  (qmi.c, qmi_wlfw)    │  │
│  └─────────────┘  └──────┬───────┘  └──────────┬────────────┘  │
│                          │                      │               │
│                   ┌──────┴───────┐      ┌───────┴────────┐     │
│                   │  HTC (htc.c)  │      │  QRTR socket    │     │
│                   │  WMI (wmi.c)  │      │  (AF_QIPCRTR)   │     │
│                   │  HTT (htt_*.c)│      └───────┬────────┘     │
│                   └────────┬───────┘              │              │
│                   ┌───────┴────────┐    ┌────────┴────────┐    │
│                   │  CE (ce.c)     │    │  SCM (TrustZone) │    │
│                   │  Copy Engine   │    │  qcom_scm_       │    │
│                   │  DMA rings     │    │  assign_mem()    │    │
│                   └────────┬───────┘    └────────┬────────┘    │
└──────────────────────────┼──────────────────────┼──────────────┘
                           │ SNOC bus             │ SCM calls
┌──────────────────────────┼──────────────────────┼──────────────┐
│                          ▼                      ▼              │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │              WCN3990 Connectivity Subsystem               │  │
│  │  ┌────────────────────┐  ┌─────────────────────────────┐ │  │
│  │  │  WLAN DSP (Hexagon) │  │  BT Controller (ARM)        │ │  │
│  │  │  wlanmdsp.mbn       │  │  crbtfw21.tlv + crnv21.bin  │ │  │
│  │  │  QuRT OS            │  │                             │ │  │
│  │  └────────────────────┘  └─────────────────────────────┘ │  │
│  └──────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

### Key driver files

| File | Size | Purpose |
|------|------|---------|
| `snoc.c` | 43 KB | SNOC bus interface — probe, CE config, power management |
| `qmi.c` | 27 KB | QMI client — WLFW service communication |
| `qmi_wlfw_v01.c` | 62 KB | QMI WLFW message encode/decode |
| `qmi_wlfw_v01.h` | 19 KB | QMI WLFW message ID and structure definitions |
| `core.c` | 83 KB | Driver core — firmware fetch, registration |
| `wmi.c` | 287 KB | WMI command/event processing |
| `wmi.h` | 206 KB | WMI command/event ID and structure definitions |
| `htt.c` | 10 KB | HTT initialization |
| `htt.h` | 61 KB | HTT message and structure definitions |
| `htt_tx.c` | 45 KB | HTT transmit path |
| `htt_rx.c` | 80 KB | HTT receive path |
| `htc.c` | 24 KB | Host-Target Control protocol |
| `ce.c` | 56 KB | Copy Engine management |
| `mac.c` | 221 KB | mac80211 interface |
| `hw.c` | 27 KB | Hardware register definitions |
| `bmi.c` | 11 KB | Bootloader Message Interface (for PCI/SDIO devices) |

---

## 2. Firmware Loading Sequence

### 2.1 Probe and Initialization (`ath10k_snoc_probe`)

```
ath10k_snoc_probe(pdev)
│
├── 1. Allocate ath10k private data (ath10k_core_create)
│
├── 2. Parse device tree
│   ├── Regulators: vdd-0.8-cx-mx, vdd-1.8-xo, vdd-1.3-rfa, vdd-3.3-ch0
│   ├── Clocks: cxo_ref_clk_pin
│   ├── memory-region: MSA reserved memory (optional)
│   └── qcom,msa_fixed_perm: boolean (skip SCM permission setup)
│
├── 3. Enable regulators and clocks
│
├── 4. Setup MSA memory (ath10k_qmi_setup_msa_resources)
│   ├── If device tree has memory-region:
│   │   └── Use reserved memory (devm_memremap)
│   └── Else:
│       └── dmam_alloc_coherent(1 MB) — DMA coherent allocation
│
├── 5. Initialize QMI (ath10k_qmi_init)
│   ├── qmi_handle_init(max_msg_len=6182, ops, msg_handlers)
│   ├── alloc_workqueue("ath10k_qmi_driver_event")
│   └── qmi_add_lookup(WLFW_SERVICE_ID_V01=0x45, WLFW_SERVICE_VERS_V01=0x01)
│
├── 6. Setup CE resources (ath10k_snoc_setup_resource)
│   ├── For each CE pipe (0-11):
│   │   └── ath10k_ce_alloc_pipe(ar, i, &host_ce_config_wlan[i])
│   └── ath10k_snoc_init_napi(ar)
│
├── 7. Request IRQs
│   ├── CE interrupts (one per active CE pipe)
│   └── Wake IRQ (ATH10K_SNOC_WAKE_IRQ = 2)
│
├── 8. Set DMA mask (DMA_BIT_MASK(35))
│
└── 9. Wait for QMI service arrival (async)
```

### 2.2 QMI Service Arrival and Boot (`ath10k_qmi_event_server_arrive`)

```
QMI service arrives (WLFW ID 0x45)
│
├── ath10k_qmi_new_server()
│   ├── kernel_connect() to remote QRTR port
│   └── Post ATH10K_QMI_EVENT_SERVER_ARRIVE
│
└── ath10k_qmi_event_server_arrive() [workqueue context]
    │
    ├── Step 1: ath10k_qmi_ind_register_send_sync_msg()
    │   ├── QMI_WLFW_IND_REGISTER_REQ_V01 (0x0020)
    │   ├── client_id = 0x4b4e454c ("KNEL")
    │   ├── fw_ready_enable = 1
    │   ├── msa_ready_enable = 1
    │   └── Response: fw_status bitmask (check QMI_WLFW_FW_READY_V01)
    │
    ├── Step 2: ath10k_qmi_host_cap_send_sync()
    │   ├── QMI_WLFW_HOST_CAP_REQ_V01 (0x0034)
    │   ├── daemon_support = 0
    │   └── Response: success/failure
    │
    ├── Step 3: ath10k_qmi_msa_mem_info_send_sync_msg()
    │   ├── QMI_WLFW_MSA_INFO_REQ_V01 (0x002D)
    │   ├── msa_addr = <MSA physical address>
    │   ├── size = <MSA size>
    │   └── Response: mem_region_info[] — firmware's memory requirements
    │       ├── region_addr (u64)
    │       ├── size (u32)
    │       └── secure_flag (u8)
    │
    ├── Step 4: ath10k_qmi_setup_msa_permissions()
    │   ├── For each memory region:
    │   │   └── qcom_scm_assign_mem()
    │   │       ├── src: QCOM_SCM_VMID_HLOS
    │   │       ├── dst[0]: QCOM_SCM_VMID_MSS_MSA (RW)
    │   │       ├── dst[1]: QCOM_SCM_VMID_WLAN (RW)
    │   │       └── dst[2]: QCOM_SCM_VMID_WLAN_CE (RW) — if non-secure
    │   └── (Skip if qcom,msa_fixed_perm in device tree)
    │
    ├── Step 5: ath10k_qmi_msa_ready_send_sync_msg()
    │   ├── QMI_WLFW_MSA_READY_REQ_V01 (0x002E)
    │   └── Response: success/failure
    │
    └── Step 6: ath10k_qmi_cap_send_sync_msg()
        ├── QMI_WLFW_CAP_REQ_V01 (0x0024)
        └── Response:
            ├── chip_info: chip_id, chip_family
            ├── board_info: board_id (used for board-2.bin selection)
            ├── soc_info: soc_id
            ├── fw_version_info: fw_version, fw_build_timestamp
            └── fw_build_id: build ID string
```

### 2.3 MSA Ready → Board Data Download (`ath10k_qmi_event_msa_ready`)

```
Firmware sends QMI_WLFW_MSA_READY_IND_V01 (0x002B)
│
└── ath10k_qmi_msa_ready_ind() → post ATH10K_QMI_EVENT_MSA_READY_IND
    │
    └── ath10k_qmi_event_msa_ready() [workqueue context]
        │
        ├── Step 1: ath10k_qmi_fetch_board_file()
        │   ├── ar->hif.bus = ATH10K_BUS_SNOC
        │   ├── ar->id.qmi_board_id = <from CAP response>
        │   ├── ar->hw_params.fw.dir = "ath10k/WCN3990/hw1.0"
        │   └── ath10k_core_fetch_board_file(ATH10K_BD_IE_BOARD)
        │       │
        │       └── Reads from /lib/firmware/ath10k/WCN3990/hw1.0/board-2.bin
        │           ├── Parse QCA-ATH10K-BOARD magic
        │           ├── Find board data matching bus=snoc,qmi-board-id=<id>
        │           └── Store in ar->normal_mode_fw.board_data
        │
        ├── Step 2: ath10k_qmi_bdf_dnld_send_sync()
        │   ├── QMI_WLFW_BDF_DOWNLOAD_REQ_V01 (0x0025)
        │   ├── Send board data in 6144-byte segments:
        │   │   ├── file_id = 0
        │   │   ├── total_size = board_len (893,528 for this device)
        │   │   ├── seg_id = 0, 1, 2, ...
        │   │   ├── data_len = min(6144, remaining)
        │   │   ├── data = <segment bytes>
        │   │   └── end = 1 (on last segment)
        │   └── Wait for BDF_DOWNLOAD_RESP after each segment
        │
        └── Step 3: ath10k_qmi_send_cal_report_req()
            ├── QMI_WLFW_CAL_REPORT_REQ_V01 (0x0026)
            ├── meta_data[] = list of cal file IDs that were downloaded
            └── Response: success/failure
```

### 2.4 Firmware Ready → Driver Registration

```
Firmware sends QMI_WLFW_FW_READY_IND_V01 (0x0021)
│
└── ath10k_qmi_fw_ready_ind() → post ATH10K_QMI_EVENT_FW_READY_IND
    │
    └── ath10k_qmi_event_fw_ready_ind()
        │
        └── ath10k_snoc_fw_indication(ATH10K_QMI_EVENT_FW_READY_IND)
            │
            └── ath10k_core_register(ar, &bus_params)
                ├── bus_params.dev_type = ATH10K_DEV_TYPE_LL (low-latency)
                ├── bus_params.chip_id = soc_version
                │
                ├── ath10k_core_fetch_firmware_api() — reads firmware-5.bin
                ├── ath10k_wmi_attach() — initialize WMI
                ├── ath10k_htc_init() — initialize HTC
                ├── ath10k_htt_init() — initialize HTT
                │
                ├── `WMI_INIT_CMDID` → firmware
                ├── Wait for `WMI_SERVICE_READY_EVENTID`
                ├── Wait for `WMI_READY_EVENTID` (contains MAC addr, capabilities)
                │
                ├── HTT version negotiation (HTT_H2T_MSG_TYPE_VERSION_REQ)
                ├── HTT RX ring configuration (HTT_H2T_MSG_TYPE_RX_RING_CFG)
                │
                └── ieee80211_register_hw() — register with mac80211
```

### 2.5 WLAN Enable (CE Configuration)

```
ath10k_snoc_hif_power_up()
│
├── ath10k_snoc_wlan_enable()
│   │
│   ├── Build tgt_cfg[] from target_ce_config_wlan[]
│   │   (12 CE pipe configurations)
│   │
│   ├── Build svc_cfg[] from target_service_to_ce_map_wlan[]
│   │   (HTC service → CE pipe mappings)
│   │
│   ├── Build shadow_reg[] from target_shadow_reg_cfg_map[]
│   │   (CE ring index shadow register offsets)
│   │
│   ├── ath10k_qmi_cfg_send_sync_msg()
│   │   └── QMI_WLFW_WLAN_CFG_REQ_V01 (0x0023)
│   │       ├── tgt_cfg[] → firmware configures target-side CE pipes
│   │       ├── svc_cfg[] → firmware maps HTC services to CE pipes
│   │       └── shadow_reg[] → firmware writes ring indices to shared memory
│   │
│   └── ath10k_qmi_mode_send_sync_msg(QMI_WLFW_MISSION_V01)
│       └── QMI_WLFW_WLAN_MODE_REQ_V01 (0x0022)
│           ├── mode = QMI_WLFW_MISSION_V01 (0)
│           └── hw_debug = 0
│
├── ath10k_ce_alloc_rri() — allocate RRI (Register Retention Interface)
├── ath10k_snoc_init_pipes() — initialize CE pipes
└── napi_enable(&ar->napi) — enable NAPI polling
```

---

## 3. Board Data (board-2.bin) Usage

### 3.1 File Format

```
Offset  Size  Description
0x00    17    "QCA-ATH10K-BOARD\0" magic
0x11    3     "mmm\0" (version string)
0x18    4     Board ID / version (0x67 = 103)
0x20    4     Length of following string (24)
0x24    24    "bus=snoc,qmi-board-id=67"
...     ...   Board data entries (RF cal, regulatory, antenna config)
```

### 3.2 Board Data Fetch Flow

```
ath10k_core_fetch_board_file(ATH10K_BD_IE_BOARD)
│
├── 1. Construct firmware path:
│      "/lib/firmware/ath10k/WCN3990/hw1.0/board-2.bin"
│
├── 2. Read file into memory (893,528 bytes)
│
├── 3. Parse board data file:
│   ├── Verify "QCA-ATH10K-BOARD" magic
│   ├── Iterate board data entries
│   ├── Match entry where:
│   │   ├── bus == "snoc" (ATH10K_BUS_SNOC)
│   │   └── qmi-board-id == ar->id.qmi_board_id (from QMI CAP response)
│   └── Extract matching board data
│
├── 4. Store in ar->normal_mode_fw.board_data
│      └── ar->normal_mode_fw.board_len = data length
│
└── 5. Download to firmware via QMI_WLFW_BDF_DOWNLOAD_REQ_V01
```

### 3.3 Board Data Content

The board-2.bin contains:
- **RF calibration data**: Power limits, gain tables, frequency compensation
- **Regulatory domain data**: Channel power limits per regulatory domain
- **Antenna configuration**: TX/RX antenna patterns, chain masks
- **Hardware parameters**: Capabilities, timing parameters

The firmware uses this data to configure the RF front-end (RFA) via
`wcn39x0_rfa_config.c` and PHY calibration via `halphy_bdf_tpc.c`,
`qca61x0_bdf.c`.

---

## 4. Regulatory Domain Handling

### 4.1 Flow

```
1. Host reads regulatory domain from:
   ├── cfg80211 regulatory database (kernel)
   ├── Board data file (board-2.bin) — regulatory limits
   └── Firmware regulatory database (wlan_regdb_offload.c)

2. Host sends WMI_PDEV_SET_REGDOMAIN_CMDID (group 0x4)
   ├── reg_domain (u32) — regulatory domain code
   ├── reg_dmn2g (u32) — 2.4 GHz regulatory domain
   ├── reg_dmn5g (u32) — 5 GHz regulatory domain
   └── conformance_test_limit_* (u32) — power limits

3. Firmware applies regulatory limits:
   ├── Channel availability (which channels can be used)
   ├── TX power limits (per channel, per rate)
   ├── DFS requirements (radar detection on 5 GHz)
   └── Antenna gain compensation

4. Firmware enforces limits during:
   ├── Scan (wlan_scan_mgr.c) — only scan allowed channels
   ├── Association (wlan_mlme_*.c) — only associate on allowed channels
   ├── TX (ar_wal_tx_*.c) — limit TX power per regulatory
   └── Channel switch (channel_mgr.c) — only switch to allowed channels
```

### 4.2 Relevant WMI Commands

| Command | Group | Purpose |
|---------|-------|---------|
| `WMI_PDEV_SET_REGDOMAIN_CMDID` | PDEV (0x4) | Set regulatory domain |
| `WMI_PDEV_SET_CHANNEL_CMDID` | PDEV (0x4) | Set operating channel |
| `WMI_PDEV_DFS_ENABLE_CMDID` | DFS (0xA) | Enable DFS radar detection |
| `WMI_PDEV_DFS_DISABLE_CMDID` | DFS (0xA) | Disable DFS |
| `WMI_PDEV_SET_TPC_CONFIG_CMDID` | PDEV (0x4) | Set TX power control config |

### 4.3 Relevant Firmware Modules

| Module | File | Purpose |
|--------|------|---------|
| Regulatory DB offload | `wlan_regdb_offload.c` | Firmware-side regulatory database |
| 11d scan offload | `wlan_11d_scan_offload.c` | 802.11d country info element |
| TPC calibration | `halphy_bdf_tpc.c`, `qca61x0_tpc.c` | TX power control calibration |
| BDF parsing | `qca61x0_bdf.c`, `comDev_bdf.c` | Board data file parsing |
| RFA config | `wcn39x0_rfa_config.c` | RF front-end configuration |

---

## 5. Data Path Architecture

### 5.1 TX Path (Host → Firmware → Air)

```
mac80211 TX frame
│
├── ath10k_mac_tx() — mac80211 TX handler
│   ├── Classify frame (data, mgmt, QoS)
│   ├── Select vdev, peer, TID
│   └── Map to HTT TX descriptor
│
├── ath10k_htt_tx_tx() — build HTT TX descriptor
│   ├── struct htt_data_tx_desc:
│   │   ├── flags0: MAC_HDR_PRESENT, NO_AGGR, NO_ENCRYPT, pkt_type
│   │   ├── flags1: vdev_id, ext_tid, postponed, more_in_batch
│   │   ├── len: frame length
│   │   ├── id: descriptor ID (for completion tracking)
│   │   ├── frags_paddr: physical address of fragment descriptors
│   │   └── peerid: target peer ID
│   └── struct htt_data_tx_desc_frag[]:
│       ├── paddr: physical address of frame data
│       └── len: fragment length
│
├── ath10k_htc_send() — wrap in HTC header
│   ├── HTC header: endpoint ID, length, flags
│   └── Endpoint: based on service (WMI_DATA_VO/BK/BE/VI)
│
├── ath10k_ce_send() — DMA to CE pipe
│   ├── CE4 (HTT TX, polled, 256-byte descriptors)
│   └── CE3 (WMI commands, interrupt-driven, 2048-byte)
│
└── [SNOC bus] → WCN3990 firmware
    ├── CE DMA → target ring buffer
    ├── Firmware interrupt → HTT TX handler (htt_tgt_tx.c)
    ├── TX processing:
    │   ├── ar_tx_q_enque.c — TX queue management
    │   ├── tx_sched_wifi_ip02.c — TX scheduling
    │   ├── ar_wal_tx_send.c — WAL TX processing
    │   ├── whal_xmit.c — HAL TX descriptor setup
    │   └── Hardware DMA → RF → Air
    └── TX completion → HTT_T2H_MSG_TYPE_TX_COMPL_IND → host
```

### 5.2 RX Path (Air → Firmware → Host)

```
[Air] → WCN3990 RF → Hardware
│
├── Hardware RX → whal_recv.c (HAL RX processing)
│   ├── RX descriptor processing
│   ├── data_rx.c — data RX handler
│   ├── data_rx_reorder.c — A-MPDU reordering
│   ├── data_rx_pn.c — PN (Packet Number) checking for replay protection
│   └── data_rx_peer.c — per-peer RX processing
│
├── Firmware builds HTT RX indication:
│   ├── htt_tgt_rx.c — HTT target RX handler
│   ├── HTT_T2H_MSG_TYPE_RX_IND message
│   │   ├── Ring buffer pointer
│   │   ├── MPDU/MSDUs metadata
│   │   └── RX status (FCS, rate, RSSI, etc.)
│   └── DMA via CE5/CE9/CE10 → host ring buffer
│
└── [SNOC bus] → Host
    ├── CE interrupt → ath10k_snoc_htt_rx_cb()
    ├── ath10k_htt_rx_ring_fill() — process RX ring
    ├── ath10k_htt_rx_h_msg() — handle HTT T2H message
    ├── ath10k_htt_rx_msdu() — extract MSDUs
    ├── ath10k_rx_msdu() — deliver to mac80211
    └── ieee80211_rx() — network stack
```

---

## 6. HTC (Host-Target Control) Protocol

HTC multiplexes multiple logical services over the CE pipes.

### 6.1 HTC Header

```
struct htc_frame_hdr {
    u8 endpoint_id;    // HTC endpoint (service)
    u8 flags;          // Flags
    __le16 length;     // Payload length
    u8 control[0];     // Control bytes (optional)
} __packed;
```

### 6.2 HTC Endpoints / Services

| Endpoint | Service ID | CE Pipe (UL) | CE Pipe (DL) | Purpose |
|----------|-----------|--------------|--------------|---------|
| 0 | `RSVD_CTRL` | CE0 | CE2 | Reserved control |
| 1 | `WMI_CONTROL` | CE3 | CE2 | WMI control plane |
| 2 | `WMI_DATA_VO` | CE3 | CE2 | WMI data — Voice |
| 3 | `WMI_DATA_BK` | CE3 | CE2 | WMI data — Background |
| 4 | `WMI_DATA_BE` | CE3 | CE2 | WMI data — Best Effort |
| 5 | `WMI_DATA_VI` | CE3 | CE2 | WMI data — Video |
| 6 | `HTT` | CE4 | CE5/9/10 | HTT data plane |
| 7 | `PKTLOG` | — | CE11 | Packet logging |

### 6.3 HTC Credit Flow Control

HTC uses a credit-based flow control mechanism:
- Host sends `HTC_MSG_READY` with credit count
- Target grants credits per endpoint
- Host must have credits before sending
- Target sends `HTC_MSG_SEND_CREDIT_UPDATE` to grant more credits

---

## 7. Power Management Interface

### 7.1 Suspend/Resume

```
ath10k_snoc_hif_suspend()
├── enable_irq_wake(wake_irq) — enable wake interrupt
├── ath10k_snoc_wlan_disable()
│   └── QMI_WLFW_WLAN_MODE_REQ_V01 with mode=QMI_WLFW_OFF_V01
└── Regulators/clocks may be gated by system suspend

ath10k_snoc_hif_resume()
├── disable_irq_wake(wake_irq)
├── ath10k_snoc_wlan_enable()
│   ├── QMI_WLFW_WLAN_CFG_REQ_V01 (reconfigure CE pipes)
│   └── QMI_WLFW_WLAN_MODE_REQ_V01 with mode=QMI_WLFW_MISSION_V01
└── ath10k_snoc_init_pipes()
```

### 7.2 Wake-on-WLAN (WoW)

```
Host configures WoW via WMI:
├── WMI_WOW_ADD_WAKE_PATTERN_CMDID — add wake pattern (magic packet, etc.)
├── WMI_WOW_ENABLE_CMDID — enable WoW
└── System suspends

Firmware (wlan_wow_enhance.c, wlan_d0wow.c):
├── Monitors for wake patterns while in low-power mode
├── On pattern match:
│   ├── Sends WMI_WOW_WAKEUP_HOST_EVENTID
│   ├── Triggers wake IRQ (ATH10K_SNOC_WAKE_IRQ = 2)
│   └── Host resumes
```

### 7.3 Firmware Log Mode

```
ath10k_snoc_hif_set_target_log_mode(fw_log_mode)
│
├── fw_log_mode = 0 → ATH10K_ENABLE_FW_LOG_DIAG
│   └── Firmware logs via DIAG (Qualcomm diagnostic interface)
│
└── fw_log_mode = 1 → ATH10K_ENABLE_FW_LOG_CE
    └── Firmware logs via CE7 (CE diagnostic window)

Sends QMI_WLFW_INI_REQ_V01 (0x002F) with enablefwlog flag.
```

---

## 8. Debug and Diagnostic Interfaces

### 8.1 ATHDIAG (Diagnostic Read/Write)

```
Host → QMI_WLFW_ATHDIAG_READ_REQ_V01 (0x0030)
├── offset: memory offset to read
├── mem_type: memory type (MSA, DDR, etc.)
├── data_len: bytes to read
└── Response: data[] (up to 6144 bytes)

Host → QMI_WLFW_ATHDIAG_WRITE_REQ_V01 (0x0031)
├── offset: memory offset to write
├── mem_type: memory type
├── data_len: bytes to write
└── data[]: data to write (up to 6144 bytes)
```

Used by: `platform_athdiag.c` in firmware, debugfs in kernel driver.

### 8.2 Packet Log (PKTLOG)

```
Firmware → CE11 → Host
├── pktlog.c (firmware) — packet logging
├── HTT_T2H_MSG_TYPE_PKTLOG message
└── Host: ath10k_htt_rx_pktlog() → debugfs relay
```

### 8.3 Firmware Crash / Rejuvenation

```
Firmware detects fatal error:
├── err_Fatal_internal*() — fatal error handler
├── Sends QMI_WLFW_REJUVENATE_IND_V01 (0x0039)
│   ├── cause_for_rejuvenation
│   ├── requesting_sub_system
│   ├── line_number
│   └── function_name
│
Host (ath10k_qmi):
├── Receives rejuvenate indication
├── Sends QMI_WLFW_REJUVENATE_ACK_REQ_V01 (0x003A)
├── Cleans up: ath10k_qmi_event_server_exit()
│   ├── Remove MSA permissions
│   ├── Free board files
│   └── Notify ATH10K_QMI_EVENT_FW_DOWN_IND
└── Waits for firmware to restart (QMI service re-arrival)
```

---

## 9. Device Tree Bindings

The WCN3990 is described in the device tree. Key properties:

```dts
wcn3990@... {
    compatible = "qcom,wcn3990-wlan";
    
    // Regulators
    vdd-0.8-cx-mx-supply = <&vreg_...>;
    vdd-1.8-xo-supply = <&vreg_...>;
    vdd-1.3-rfa-supply = <&vreg_...>;
    vdd-3.3-ch0-supply = <&vreg_...>;
    
    // Clocks
    clocks = <&cxo_ref_clk>;
    clock-names = "cxo_ref_clk_pin";
    
    // MSA memory region (optional)
    memory-region = <&wlan_msa_mem>;
    qcom,msa_fixed_perm;  // boolean — skip SCM permission setup
    
    // Interrupts
    interrupts = <...>;  // CE interrupts + wake IRQ
    interrupt-names = "ce0", "ce1", ..., "wake";
};
```

---

*Document derived from the open-source Linux kernel `ath10k` driver and
binary analysis of `wlanmdsp.mbn`. No proprietary Qualcomm source code
was used.*
