<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 WLAN DSP Firmware — Architecture Documentation

> **Derived from binary analysis** of `wlanmdsp.mbn` (Hexagon QDSP6 ELF) and the
> open-source `ath10k` kernel driver. This document describes the firmware's
> architecture for review purposes. It is **not** a loadable replacement —
> the firmware is PAS-locked and signed with Qualcomm test keys.

| Property | Value |
|----------|-------|
| **Target chip** | WCN3990 (Qualcomm) |
| **Host SoC** | Snapdragon 712 / SM7125 (Realme 6 Pro, `reatoll`) |
| **Firmware file** | `wlanmdsp.mbn` (3,725,044 bytes) |
| **Architecture** | Hexagon QDSP6 (QUALCOMM DSP6, EM_QDSP6) |
| **OS** | QuRT (Qualcomm Real-Time OS) — dynamically linked against `CORE_USER.so` |
| **Firmware version** | `WLAN.HL.2.0-01387-QCAHLSWMTPLZ-1` |
| **Image variant** | `QCAHLAWPDLQ` |
| **Entry point** | `0xb0000000` |
| **Signature** | X.509 test certificate chain (Qualcomm SecTools — not production) |

---

## 1. Memory Map (from ELF Program Headers)

The firmware is a 32-bit LSB Hexagon ELF executable with 7 program headers.
Section headers are stripped; all structure is derived from the program
headers and dynamic segment.

### 1.1 Program Header Table

| Idx | Type | File Offset | Vaddr | FileSz | MemSz | Flags | Description |
|-----|------|------------|-------|--------|-------|-------|-------------|
| 0 | `PT_NULL` | `0x000000` | `0x00000000` | `0x114` | 0 | — | ELF header / hash segment |
| 1 | `PT_NULL` | `0x001000` | `0xb074e000` | `0x1a08` | `0x2000` | `0x1000` | **Signature / certificate segment** |
| 2 | `PT_LOAD` | `0x010000` | `0xb0000000` | `0x2e1558` | `0x2e1558` | R+X | **Code segment (~2.9 MB)** |
| 3 | `PT_LOAD` | `0x300000` | `0xb0300000` | `0x023668` | `0x3f2af4` | RW | **Data + BSS** (~230 KB file, ~4 MB mem) |
| 4 | `PT_DYNAMIC` | `0x3219a4` | `0xb03219a4` | `0x98` | `0x98` | RW | Dynamic linking info |
| 5 | `PT_LOAD` | `0x333000` | `0xb06f3000` | `0x05a6f4` | `0x05a6f4` | R | **Read-only data (~370 KB)** |
| 6 | `PT_NOTE` | `0x2ed1bc` | `0xb02dd1bc` | `0x2e` | `0x2e` | R | Note segment |

### 1.2 Virtual Memory Layout

```
0xb0000000 ┌──────────────────────────┐
           │  CODE (R+X)              │  ~2.9 MB  — Hexagon QDSP6 instructions
           │  entry: 0xb0000000       │
           │  _init:  0xb0000100      │
           │  _fini:  0xb02840a0      │
0xb02e1558 ├──────────────────────────┤
           │  (gap)                   │
0xb0300000 ├──────────────────────────┤
           │  DATA (RW)               │  ~230 KB initialized
           │  PLTGOT: 0xb0300020      │
           │  DYNAMIC: 0xb03219a4     │
           │  BSS (RW, zero-fill)     │  ~3.8 MB uninitialized
0xb06f2af4 ├──────────────────────────┤
           │  RODATA (R)              │  ~370 KB — strings, tables, maps
           │  rcinit maps, blob lists │
0xb074e000 ├──────────────────────────┤
           │  SIGNATURE (0x1000)      │  X.509 cert chain, SHA-256 hashes
0xb074fa08 └──────────────────────────┘
```

### 1.3 Dynamic Linking

The firmware is **dynamically linked** against `CORE_USER.so` (the QuRT
user-space runtime library). The dynamic segment at `0xb03219a4` contains:

| Tag | Value | Meaning |
|-----|-------|---------|
| `DT_NEEDED` | `CORE_USER.so` | Required shared library |
| `DT_INIT` | `0xb0000100` | `_init` — C++ static constructors, TLS setup |
| `DT_FINI` | `0xb02840a0` | `_fini` — cleanup routine |
| `DT_SYMTAB` | `0xb02dec90` | Symbol table (230 entries × 16 bytes) |
| `DT_STRTAB` | `0xb02dfaf0` | String table (4,119 bytes) |
| `DT_STRSZ` | `4119` | String table size |
| `DT_SYMENT` | `16` | Symbol entry size (ELF32) |
| `DT_HASH` | (SysV) | Hash table — gives symbol count (230) |
| `DT_PLTGOT` | `0xb0300020` | Procedure linkage table / GOT |
| `DT_JMPREL` | `0xb02e0b08` | PLT relocations (2,592 bytes) |
| `DT_RELA` | `0xb02e1528` | RELA relocations (48 bytes) |

---

## 2. QuRT OS Dependency Analysis (CORE_USER.so)

The firmware imports **217 symbols** from `CORE_USER.so`. This is not
bare-metal firmware — it is a full **RTOS application** running on QuRT.
The imports reveal the complete OS service dependency surface.

### 2.1 QuRT Kernel Primitives (60+ symbols)

| Category | Symbols | Purpose |
|----------|---------|---------|
| **Threads** | `qurt_thread_create`, `qurt_thread_exit`, `qurt_thread_join`, `qurt_thread_set_priority`, `qurt_thread_get_id`, `qurt_thread_set_gp` | Multi-threaded execution — the WLAN stack runs as multiple QuRT threads |
| **Mutexes** | `qurt_mutex_init`, `qurt_mutex_lock`, `qurt_mutex_unlock`, `qurt_mutex_destroy`, `qurt_rmutex_init`, `qurt_rmutex_lock`, `qurt_rmutex_unlock`, `qurt_rmutex_destroy` | Mutual exclusion (normal + recursive) |
| **Semaphores** | `qurt_sem_init`, `qurt_sem_init_val`, `qurt_sem_down`, `qurt_sem_up`, `qurt_sem_add`, `qurt_sem_destroy` | Counting semaphores for producer/consumer |
| **Signals** | `qurt_signal_init`, `qurt_signal_wait`, `qurt_signal_set`, `qurt_signal_clear`, `qurt_signal_get`, `qurt_signal_destroy`, `qurt_anysignal_set`, `qurt_anysignal_clear` | Event notification between threads |
| **Barriers** | `qurt_barrier_init`, `qurt_barrier_wait`, `qurt_barrier_destroy` | Thread synchronization barriers |
| **Memory** | `qurt_mapping_create`, `qurt_mapping_remove`, `qurt_mem_region_create`, `qurt_mem_region_attr_init`, `qurt_mem_region_attr_get`, `qurt_mem_pool_attach`, `qurt_mem_dcache_inv`, `qurt_mem_dcache_clean`, `qurt_mem_dcache_cleaninv`, `qurt_lookup_physaddr_64` | Virtual memory mapping, cache management, physical address translation |
| **TLS** | `qurt_tls_create_key`, `qurt_tls_set_specific`, `qurt_tls_get_specific`, `qurt_tls_delete_key` | Thread-local storage |
| **Interrupt/Exception** | `qurt_exception_raise_nonfatal` | Non-fatal exception handling |
| **System** | `qurt_user_mode_init`, `qurt_sysenv_get_arch_version`, `qurt_sysclock_get_hw_ticks` | User-mode init, architecture info, hardware tick counter |
| **QDI** | `qurt_qdi_qhi3`, `qurt_qdi_qhi4`, `qurt_qdi_close` | QDI (Qualcomm Driver Interface) — IPC to kernel drivers |

### 2.2 What CORE_USER.so Provides

`CORE_USER.so` is the QuRT user-space runtime. It provides:

1. **Thread scheduler** — preemptive multi-threading with priorities
2. **Synchronization** — mutexes, semaphores, signals, barriers
3. **Memory management** — virtual memory, cache ops, physical address lookup
4. **QDI framework** — user-space IPC to QuRT kernel drivers (watchdog, error handling, power management, IPC router, etc.)
5. **C runtime** — `malloc`/`free`, string functions, math (Hexagon-optimized)
6. **Interrupt handling** — exception dispatch

Without `CORE_USER.so`, the firmware **cannot run**. This is a hard
deterministic dependency on Qualcomm's proprietary QuRT OS.

---

## 3. QMI Service Interface

The firmware communicates with the applications processor (AP) via
**QMI (Qualcomm Messaging Interface)** over **QRTR (Qualcomm Router)**.

### 3.1 QMI Client Symbols (host → firmware requests)

| Symbol | Purpose |
|--------|---------|
| `qmi_client_init` | Initialize QMI client handle |
| `qmi_client_init_instance` | Initialize with specific instance ID |
| `qmi_client_send_msg_sync` | Send synchronous request, wait for response |
| `qmi_client_send_msg_async` | Send asynchronous request |
| `qmi_client_register_notify_cb` | Register service arrival/departure callback |
| `qmi_client_register_error_cb` | Register error callback |
| `qmi_client_get_service_list` | Enumerate available services |
| `qmi_client_release` | Release client handle |
| `qmi_client_notifier_init` | Initialize service notifier |
| `qmi_client_message_decode` | Decode incoming QMI message |

### 3.2 QMI CSI Server Symbols (firmware → host indications)

| Symbol | Purpose |
|--------|---------|
| `qmi_csi_register_with_options` | Register as QMI service server |
| `qmi_csi_handle_event` | Handle QMI server events |
| `qmi_csi_send_resp` | Send response to a request |
| `qmi_csi_send_ind` | Send indication (unsolicited message) |
| `qmi_csi_unregister` | Unregister service |

### 3.3 QMI IDL (Interface Description Language)

| Symbol | Purpose |
|--------|---------|
| `qmi_idl_message_encode` | Encode C struct → QMI TLV wire format |
| `qmi_idl_message_decode` | Decode QMI TLV wire format → C struct |
| `qmi_idl_get_message_c_struct_len` | Get decoded struct size |
| `qmi_idl_get_max_message_len` | Get max wire message size |

### 3.4 QMI WLAN Service (WLFW)

The firmware exposes the **WLAN Firmware service** (service ID `0x45`,
version `0x01`) to the host. This service handles:

- Firmware mode setting (mission, FTM, off, etc.)
- CE (Copy Engine) pipe configuration
- Board data file (BDF) download
- Calibration data exchange
- Memory region (MSA) negotiation
- Capability query (chip ID, board ID, firmware version)
- MAC address provisioning

See **`QMI_WLAN_SERVICE.md`** for the complete message ID table and TLV
structures.

---

## 4. WMI / HTT Protocol Documentation

### 4.1 Protocol Stack Overview

```
┌─────────────────────────────────────────────────────────────┐
│                    Linux Kernel (AP)                        │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌───────────┐  │
│  │  mac80211│  │  ath10k  │  │  QMI     │  │  QRTR     │  │
│  │  (cfg80211)│ │  core    │  │  wlfw    │  │  socket   │  │
│  └────┬─────┘  └────┬─────┘  └────┬─────┘  └─────┬─────┘  │
└───────┼─────────────┼─────────────┼───────────────┼────────┘
        │ WMI cmds    │ HTT data    │ QMI control   │ QMI
        │ (HTC CE3)   │ (HTC CE4/5) │ (QRTR)        │ (QRTR)
┌───────┼─────────────┼─────────────┼───────────────┼────────┐
│       ▼             ▼             ▼               ▼        │
│  ┌─────────────────────────────────────────────────────┐  │
│  │              HTC (Host-Target Control)               │  │
│  │         Multiplexes WMI, HTT over CE pipes           │  │
│  └─────────────────────────────────────────────────────┘  │
│  ┌─────────────────────────────────────────────────────┐  │
│  │         CE (Copy Engine) — DMA rings                 │  │
│  │  CE0-CE11: 12 bidirectional DMA pipes               │  │
│  └─────────────────────────────────────────────────────┘  │
│                          │                                 │
│                    WCN3990 Hardware                        │
│  ┌─────────────────────────────────────────────────────┐  │
│  │         wlanmdsp.mbn (Hexagon QDSP6 + QuRT)          │  │
│  │  ┌───────┐ ┌───────┐ ┌───────┐ ┌───────┐ ┌───────┐ │  │
│  │  │ WMI   │ │ HTT   │ │ QMI   │ │ MAC   │ │ PHY   │ │  │
│  │  │ svc   │ │ tgt   │ │ wlfw  │ │ layer │ │ layer │ │  │
│  │  └───┬───┘ └───┬───┘ └───┬───┘ └───┬───┘ └───┬───┘ │  │
│  │      └─────────┴─────────┴─────────┴─────────┘       │  │
│  │                    QuRT OS + CORE_USER.so             │  │
│  └─────────────────────────────────────────────────────┘  │
└───────────────────────────────────────────────────────────┘
```

### 4.2 WMI (WLAN Management Interface)

WMI is the **control plane** protocol between the host driver and the
firmware. It carries commands (host→target) and events (target→host).

**Transport**: HTC endpoint over CE pipes 2 (target→host) and 3 (host→target).

**Command ID structure**:
```
Bits  [31:24]  — PLT private (platform-specific)
Bits  [23:0]   — Command ID
                  Bits [23:12] — Group ID (WMI_GRP_*)
                  Bits [11:0]  — Command within group
```

**Command groups** (from `wmi.h`):

| Group | ID | Base CmdID | Purpose |
|-------|-----|-----------|---------|
| `WMI_GRP_SCAN` | 0x3 | 0x3001 | Scan start/stop, channel list |
| `WMI_GRP_PDEV` | 0x4 | 0x4001 | PHY device config, regdomain, channel |
| `WMI_GRP_VDEV` | 0x5 | 0x5001 | Virtual device (VAP) create/start/stop |
| `WMI_GRP_PEER` | 0x6 | 0x6001 | Peer (STA) create/delete/assoc |
| `WMI_GRP_MGMT` | 0x7 | 0x7001 | Beacon, management TX, probe filters |
| `WMI_GRP_BA_NEG` | 0x8 | 0x8001 | Block ACK negotiation |
| `WMI_GRP_STA_PS` | 0x9 | 0x9001 | Station power save |
| `WMI_GRP_DFS` | 0xA | 0xA001 | DFS radar detection |
| `WMI_GRP_ROAM` | 0xB | 0xB001 | Roaming |
| `WMI_GRP_OFL_SCAN` | 0xC | 0xC001 | Offloaded scan |
| `WMI_GRP_P2P` | 0xD | 0xD001 | WiFi Direct (P2P) |
| `WMI_GRP_AP_PS` | 0xE | 0xE001 | AP power save |
| `WMI_GRP_RATE_CTRL` | 0xF | 0xF001 | Rate control |
| `WMI_GRP_PROFILE` | 0x10 | 0x10001 | WLAN profiling |
| `WMI_GRP_SUSPEND` | 0x11 | 0x11001 | Suspend/resume |
| `WMI_GRP_BCN_FILTER` | 0x12 | 0x12001 | Beacon filtering |
| `WMI_GRP_WOW` | 0x13 | 0x13001 | Wake-on-WLAN |
| `WMI_GRP_RTT` | 0x14 | 0x14001 | Round-trip time measurement |
| `WMI_GRP_SPECTRAL` | 0x15 | 0x15001 | Spectral scan |
| `WMI_GRP_STATS` | 0x16 | 0x16001 | Statistics request |
| `WMI_GRP_ARP_NS_OFL` | 0x17 | 0x17001 | ARP/NS offload |
| `WMI_GRP_NLO_OFL` | 0x18 | 0x18001 | Network list offload |
| `WMI_GRP_GTK_OFL` | 0x19 | 0x19001 | GTK rekey offload |
| `WMI_GRP_CSA_OFL` | 0x1A | 0x1A001 | Channel switch announcement offload |
| `WMI_GRP_CHATTER` | 0x1B | 0x1B001 | Chatter (coex) |
| `WMI_GRP_TID_ADDBA` | 0x1C | 0x1C001 | TID-specific ADDBA/DELBA |
| `WMI_GRP_MISC` | 0x1D | 0x1D001 | Echo, debug log, FTM, keepalive |
| `WMI_GRP_GPIO` | 0x1E | 0x1E001 | GPIO config/output |

**Key events** (target→host):

| Event | ID | Purpose |
|-------|-----|---------|
| `WMI_SERVICE_READY_EVENTID` | 0x1 | Service ready |
| `WMI_READY_EVENTID` | 0x2 | Firmware ready (with MAC, capabilities) |
| `WMI_SCAN_EVENTID` | 0x3001 | Scan result |
| `WMI_PDEV_TPC_CONFIG_EVENTID` | 0x4001 | TPC config |
| `WMI_CHAN_INFO_EVENTID` | 0x4002 | Channel info |
| `WMI_PHYERR_EVENTID` | 0x4003 | PHY error (radar, etc.) |
| `WMI_VDEV_START_RESP_EVENTID` | 0x5001 | VDEV start response |
| `WMI_VDEV_STOPPED_EVENTID` | 0x5002 | VDEV stopped |
| `WMI_PEER_STA_KICKOUT_EVENTID` | 0x6001 | STA kicked out |
| `WMI_MGMT_RX_EVENTID` | 0x7001 | Management frame received |
| `WMI_HOST_SWBA_EVENTID` | 0x7002 | SWBA (beacon alert) |
| `WMI_ROAM_EVENTID` | 0xB001 | Roam event |
| `WMI_WOW_WAKEUP_HOST_EVENTID` | 0x13001 | WoW wakeup |
| `WMI_GTK_OFFLOAD_STATUS_EVENTID` | 0x19001 | GTK offload status |
| `WMI_CSA_HANDLING_EVENTID` | 0x1A001 | CSA handling |

### 4.3 HTT (Host-Target Transport)

HTT is the **data plane** protocol for TX/RX packet transfer.

**Transport**: Dedicated CE pipes (CE4 host→target, CE5/CE9/CE10 target→host).

**Host→Target messages** (`htt_h2t_msg_type`):

| Message | ID | Purpose |
|---------|-----|---------|
| `VERSION_REQ` | 0 | HTT version negotiation |
| `TX_FRM` | 1 | Transmit frame descriptor |
| `RX_RING_CFG` | 2 | Configure RX ring buffer |
| `STATS_REQ` | 3 | Request statistics |
| `SYNC` | 4 | Synchronization |
| `AGGR_CFG` | 5 | Aggregation config |
| `FRAG_DESC_BANK_CFG` | 6 | Fragment descriptor bank config |
| `MGMT_TX` | 7 | Management frame TX (HTT < 3.0) |
| `TX_FETCH_RESP` | 11 | TX fetch response |

**Target→Host messages** (`htt_t2h_msg_type`):

| Message | ID | Purpose |
|---------|-----|---------|
| `VERSION_CONF` | 0 | HTT version confirmation |
| `RX_IND` | 1 | RX packet indication |
| `RX_FLUSH` | 2 | RX flush |
| `PEER_MAP` | 3 | Peer MAC→ID mapping |
| `PEER_UNMAP` | 4 | Peer unmapping |
| `RX_ADDBA` | 5 | RX ADDBA indication |
| `RX_DELBA` | 6 | RX DELBA indication |
| `TX_COMPL_IND` | 7 | TX completion indication |
| `PKTLOG` | 8 | Packet log data |
| `STATS_CONF` | 9 | Statistics confirmation |
| `RX_FRAG_IND` | 10 | RX fragment indication |
| `SEC_IND` | 11 | Security indication |
| `RC_UPDATE_IND` | 12 | Rate control update |
| `TX_INSPECT_IND` | 13 | TX inspect indication |
| `MGMT_TX_COMPLETION` | 14 | Management TX completion |
| `TX_CREDIT_UPDATE_IND` | 15 | TX credit update |
| `RX_PN_IND` | 16 | RX packet number indication |
| `RX_OFFLOAD_DELIVER_IND` | 17 | RX offload deliver |
| `CHAN_CHANGE` | 20 | Channel change indication |
| `PEER_STATS` | 29 | Per-peer statistics |

See **`src/htt.h`** for the complete HTT structure definitions.

---

## 5. Subsystem Inventory (from string analysis)

The firmware binary contains source file path strings that reveal the
internal module structure. This is derived from `strings` analysis of
`wlanmdsp.mbn`.

### 5.1 Core WLAN Stack (`wlan_*.c`)

| Module | Files | Purpose |
|--------|-------|---------|
| **MLME** | `wlan_mlme_host_wmi_seq.c`, `wlan_mlme_if.c`, `wlan_mlme_reassoc.c`, `wlan_mlme_thread.c`, `wlan_mlme_wmi_helper.c` | MAC sublayer management entity — association, authentication, reassociation |
| **Scan** | `wlan_scan_mgr.c`, `wlan_scan_sch.c`, `wlan_scan_sm.c`, `wlan_scan.c` | Scan manager, scheduler, state machine |
| **Roam** | `wlan_roam.c`, `wlan_roam_htt.c`, `wlan_roam_internal.c`, `wlan_roam_per.c`, `wlan_roam_sm.c`, `wlan_roam_subnet_detection.c`, `wlan_roam_thread.c` | Roaming state machine, subnet detection |
| **VDEV** | `wlan_vdev.c`, `wlan_vdev_misc.c`, `wlan_vdev_pause.c`, `wlan_vdev_schedule.c` | Virtual device (VAP) management |
| **Peer** | `wlan_peer.c` | Peer (STA) entry management |
| **Power save** | `wlan_powersave.c`, `wlan_powersave_sta.c`, `wlan_powersave_ap.c`, `wlan_powersave_tdls.c`, `wlan_smps.c`, `wlan_smps_sm.c` | STA/AP power save, SMPS |
| **WMI interface** | `wlan_wmi.c`, `wlan_wmi_events.c`, `wmi_svc.c`, `wmi_tlv_helper.c`, `umac_wmi_events.c` | WMI command/event handling |
| **Beacon** | `wlan_beacon.c`, `wlan_beacon_tx_offload.c`, `wlan_swbmiss_offload.c`, `wlan_hwbmiss_offload.c` | Beacon transmission and offload |
| **Key management** | `wlan_key_mgmt.c`, `mywpa_common.c`, `suppl_auth.c`, `suppl_thread.c` | WPA/WPA2 key management, supplicant auth |
| **Crypto** | `aes-siv.c`, `sha1.c`, `sha2.c`, `fils.c` | AES-SIV (FILS), SHA-1/SHA-2, FILS auth |
| **Offload** | `wlan_arp_ns_offload.c`, `wlan_gtk_offload.c`, `wlan_network_list_offload.c`, `wlan_11d_scan_offload.c`, `wlan_11k_offload.c`, `wlan_obss_scan_offload.c`, `wlan_pmf_offload.c`, `wlan_regdb_offload.c`, `wlan_ipa_offload_config.c` | Various protocol offloads to firmware |
| **P2P** | `p2p_main.c`, `p2p_go_ps.c`, `p2p_schedules.c`, `wlan_p2p_listen_offload_int.c`, `mwlan_p2p_listen_offload.c` | WiFi Direct (P2P) |
| **TDLS** | `tdls.c`, `wlan_tdls.c`, `wlan_tdls_peer.c`, `wlan_tdls_uapsd.c` | Tunneled Direct Link Setup |
| **NAN** | `wlan_nan.c`, `wlan_nan_*.c` (20+ files) | Neighborhood Aware Networking |
| **RTT** | `wlan_rtt.c`, `wlan_rtt_tlv_helper.c`, `wal_rtt.c`, `ar_wal_rtt.c` | Round-trip time (802.11mc) |
| **ExtScan** | `wlan_extscan_*.c` (5 files) | Extended scan (batch scan, hotlist) |
| **WoW** | `wlan_wow_enhance.c`, `wlan_d0wow.c` | Wake-on-WLAN |
| **Thermal** | `wlan_thermal_mgr.c` | Thermal management |
| **BTM/WNM** | `wlan_btm_offload.c`, `wlan_wnm.c` | BSS transition management, WNM |
| **FILS** | `fils.c`, `m1_m4_frame.c` | Fast Initial Link Setup |
| **LPI** | `wlan_lpi.c` | Low Power Idle |
| **MAWC** | `wlan_mawc.c` | Multi-AP Wireless Controller |

### 5.2 WAL (Wireless Abstraction Layer) — `ar_wal_*.c` / `wal_*.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **TX path** | `ar_wal_tx_*.c` (15+ files), `ar_tx_q_enque.c` | TX queueing, scheduling, flow control, A-MPDU aggregation |
| **RX path** | `ar_wal_rx.c`, `ar_wal_rx_mu.c`, `ar_wal_rx_offload.c`, `data_rx.c`, `data_rx_peer.c`, `data_rx_pn.c`, `data_rx_reorder.c` | RX processing, reorder, PN check, MU-MIMO |
| **PHY device** | `ar_wal_phy_dev.c`, `wal_phy_dev_hw.c` | PHY device control, data stall detection |
| **SOC device** | `ar_wal_soc_dev.c`, `wal_soc_dev_hw.c` | SoC-level device management |
| **VDEV (WAL)** | `ar_wal_vdev.c`, `ar_wal_vdev_hw.c` | WAL-level VDEV management |
| **Peer (WAL)** | `ar_wal_peer.c`, `ar_wal_peer_mcast.c`, `ar_wal_ast.c` | WAL peer entries, AST (address search table) |
| **Coex** | `wal_coex_bt.c`, `wal_coex_main.c`, `wal_coex_mws.c`, `wal_coex_sched.c`, `wal_coex_wghts.c`, `wlan_coex_main.c`, `whal_coex.c`, `whal_mci.c` | BT/WiFi coexistence (MWS, MCI) |
| **Power mgmt** | `wal_powersave.c`, `wal_powersave_sta.c`, `wal_powersave_ap.c`, `wal_wmac_pm.c`, `wal_pm_arbiter.c`, `wlan_pm_arbiter.c` | Power management arbitration |
| **Beacon (WAL)** | `wal_beacon.c`, `wal_swba.c`, `whal_beacon.c` | Beacon management, SWBA |
| **Channel** | `channel_mgr.c`, `channel_mgr_sm.c`, `wal_channel_change_hw.c`, `virtual_channel_arbiter.c`, `Gvirtual_channel.c` | Channel management, virtual channel arbitration |
| **Resource mgr** | `resmgr.c`, `resmgr_*.c` (5 files), `3resmgr_chainmask_mgr.c` | Resource management, chainmask, OCS, DBS |
| **RMC** | `ar_wal_rmc.c` | Radio Management Controller |
| **DISA** | `ar_wal_disa.c` | DISA (Direct Interface for Spectrum Analysis) |
| **TXBF** | `ar_wal_txbf.c`, `bwlan_txbf.c` | Transmit beamforming |
| **Concurrency** | `wal_concurrency.c` | Multi-vdev concurrency |
| **CSS** | `wal_css_sm.c`, `whal_css_recipe.c` | Clock/Sleep State machine |
| **EGAP** | `wal_egap_proxy.c`, `wlan_egap.c` | Enhanced Group Addressed Privacy |
| **Cold boot cal** | `wal_cold_boot_cal.c` | Cold boot calibration |
| **WDCVS** | `wal_wdcvs.c` | WDCVS (vendor-specific) |

### 5.3 HAL (Hardware Abstraction Layer) — `whal_*.c` / `halphy_*.c` / `qca61x0_*.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **HAL main** | `whal_main.c`, `whal_mac_cmn.c`, `whal_interrupt_wifi_ip02.c` | HAL initialization, interrupt handling |
| **HAL TX/RX** | `whal_xmit.c`, `whal_recv.c` | Hardware TX/RX descriptors |
| **HAL reset** | `whal_reset.c`, `halphy_reset.c`, `qca61x0_reset.c` | Hardware reset sequences |
| **HAL keycache** | `whal_keycache.c` | Hardware key cache (crypto engine) |
| **HAL RRI** | `whal_mac_rri.c` | RRI (Register Retention Interface) |
| **HAL power** | `whal_power_config_seq.c`, `whal_retention.c` | Power config sequences, retention |
| **HAL HW sched** | `whal_hwsch.c`, `whal_wmac_recipes.c` | Hardware scheduler, WMAC recipes |
| **HAL FIPS** | `whal_fips.c` | FIPS compliance |
| **HAL CCE** | `whal_cce.c`, `wal_cce.c` | CCE (Copy Engine Extensions) |
| **HAL RTT** | `whal_rtt_ip02.c` | RTT hardware support |
| **PHY init** | `halphy_init.c`, `qca61x0_phy.c` | PHY initialization |
| **PHY ANI** | `halphy_ani.c`, `qca61x0_ani.c`, `qca61x0_agc_history.c` | ANI (Adaptive Noise Immunity), AGC history |
| **PHY cal** | `halphy_cal_sm.c`, `halphy_caldb.c`, `cal_sm_comb_device.c`, `cal_utility_common.c`, `cal_utility_rxdco_device.c` | Calibration state machine, cal database |
| **PHY TPC** | `halphy_bdf_tpc.c`, `qca61x0_tpc.c`, `tpcCal.c`, `tpcOnepointCal.c`, `gtx_tpcCal.c` | Transmit power control calibration |
| **PHY BDF** | `qca61x0_bdf.c` | Board data file parsing |
| **PHY PAPD** | `qca61x0_paprd.c` | PAPD (Power Amplifier Pre-Distortion) |
| **PHY spur** | `qca61x0_spurMit.c` | Spur mitigation |
| **RFA config** | `wcn39x0_rfa_config.c` | RFA (RF Front-end) configuration for WCN39x0 |

### 5.4 Platform / OS Abstraction — `platform_*.c` / `cmnos_*.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **Platform init** | `platform_init.c`, `platform_main.c`, `platform_common.c` | Platform initialization |
| **Helium** | `platform_helium.c`, `platform_helium_init.c`, `platform_helium_deinit.c`, `platform_helium_copy_data.c`, `platform_helium_service_map_and_ce_cfg.c` | Helium (WCN3990 codename) platform setup, CE config |
| **MSA** | `platform_msa.c` | MSA (Modem Shared Memory) management |
| **Rejuvenate** | `platform_rejuvenate.c` | Firmware rejuvenation (watchdog recovery) |
| **SMP2P** | `platform_smp2p.c` | SMP2P (Shared Memory Point-to-Point) |
| **Athdiag** | `platform_athdiag.c` | ATHDIAG (diagnostic read/write) |
| **QMI platform** | `qmi_platform.c`, `qmi_wfc.c` | QMI platform integration, WFC |
| **CMNOS** | `cmnos_*.c` (6 files) | CMNOS — OS abstraction (threads, timers, interrupts, allocation) |
| **Malloc** | `malloc.c`, `cmnos_allocram.c`, `platform_allocram.c`, `qheap.c`, `buf_pool.c`, `buf_chunk_api.c`, `pool_mgr_api.c` | Memory allocation, buffer pools |

### 5.5 HIF / Copy Engine — `hif_*.c` / `cepipe.c` / `copy_engine*.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **HIF CE** | `hif_ce.c`, `hif_install.c` | Host Interface over Copy Engine |
| **Copy engine** | `copy_engine.c`, `copy_engine_debug.c`, `cepipe.c`, `genpipe.c`, `pipe_install.c` | CE pipe management |
| **HTT target** | `htt_tgt_hif_svc.c`, `htt_tgt_rx.c`, `htt_tgt_rx_event.c`, `htt_tgt_stats.c`, `htt_tgt_tx.c` | HTT target-side implementation |

### 5.6 WDI / IPA — `wdi_*.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **WDI** | `wdi_ipa.c`, `wdi_ipa_rx.c`, `wdi_ipa_tx.c` | WDI (WLAN Driver Interface) to IPA (Internet Packet Accelerator) — hardware data path offload |

### 5.7 Test / FTM — `tcmd*.c` / `ftm_*.c` / `endpointping.c`

| Module | Files | Purpose |
|--------|-------|---------|
| **TCMD** | `tcmd.c`, `tcmd_rx.c`, `tcmd_tx.c`, `tcmd_thread.c` | Test command interface |
| **FTM** | `ftm_init.c`, `wmi_ftm_attach.c` | Factory Test Mode |
| **Endpoint ping** | `endpointping.c` | Endpoint ping test |
| **UTF** | (via WMI `WMI_PDEV_UTF_CMDID`) | Unit Test Framework |

### 5.8 Misc

| Module | Files | Purpose |
|--------|-------|---------|
| **WLS** | `wls_fw.c`, `wls_main.c`, `wls_wlan_service_data.c`, `wls_wlif.c` | WLAN Service (QMI server side) |
| **GPIO** | `gpio.c`, `wmi_gpiohook.c` | GPIO control |
| **Pktlog** | `pktlog.c` | Packet logging |
| **Stats** | `stats.c`, `wlan_stats.c` | Statistics collection |
| **BPF offload** | `bpf_offload.c`, `bpf_offload_int.c` | BPF (Berkeley Packet Filter) offload |
| **CCPM** | `ccpm_*.c` (4 files) | CCPM (Clock and Power Management) |
| **Debug** | `wdiag.c`, `wmi_dbgloghook.c`, `ar_wal_tx_dbg.c`, `wal_power_debug.c`, `wal_tracer.c`, `whal_tracer.c` | Debug and tracing |
| **Frame gen** | `wlan_framegen.c` | Frame generation (for tests) |
| **BSS** | `Lwlan_bss.c` | BSS management |
| **Device** | `wlan_dev.c`, `wlan_init.c`, `mac_core_main.c` | Device init, MAC core main loop |
| **Offload mgr** | `offload_mgr.c`, `offloadif_data_hdlr.c`, `offloadif_hdlr.c` | Offload manager |
| **Traffic mon** | `wlan_traffic_mon.c` | Traffic monitoring |
| **Chainmask** | `zdwlan_chainmask_proxy.c` | Chainmask proxy |
| **Channel pred** | `wlan_channel_prediction.c` | Channel prediction |
| **Estimate link** | `wlan_estimate_linkspeed.c` | Link speed estimation |
| **Quiet IE** | `wlan_quiet_ie_sta.c`, `wlan_quiet_ie_ap.c` | 802.11h quiet information element |
| **PPM/PPS** | `wlan_pps.c`, `wlan_pps_priv.c` | PPS (Power Save Protocol) |
| **Bmiss** | `wal_adaptive_bmiss_to.c`, `wal_avg_bmiss.c` | Beacon miss detection |
| **DTIM** | `wal_sw_dtim.c`, `wal_sw_dtim_vdev_sm.c`, `wal_sw_dtim_wmac_sm.c` | DTIM (Delivery Traffic Indication Map) |
| **Rate ctrl** | `ratectrl_11ac.c`, `ratectrl_11ac_if.c`, `ar_wal_rc_wifi_ip02.c` | 802.11ac rate control |
| **Block ACK** | `blockack.c` | Block ACK management |
| **WMM** | `ar_wal_wmm.c` | WMM (WiFi Multimedia) |
| **TX seq** | `ar_wal_tx_seq.c` | TX sequence number management |
| **TX flush** | `ar_wal_tx_flush.c` | TX flush |
| **TX HCM** | `ar_wal_tx_hcm.c` | TX HCM (Hardware Cache Manager) |
| **TX selfgen** | `ar_wal_tx_send_selfgen.c` | Self-generated TX frames |
| **TX HAL send** | `ar_wal_tx_halphy_send.c` | TX to HAL PHY |
| **TX DM/DE** | `ar_wal_tx_dm.c`, `ar_wal_tx_de.c` | TX dequeue/demote |
| **TX cong ctrl** | `tx_cong_ctrl.c` | TX congestion control |
| **TX sched** | `tx_sched_wifi_ip02.c` | TX scheduler |
| **Local frames** | `ar_wal_local_frames_wifi_ip02.c` | Locally generated frames |
| **Conn pause** | `ar_wal_connection_pause.c` | Connection pause (for coex, scan, etc.) |
| **Chain mgmt** | `ar_wal_chain_mgmt.c` | Antenna chain management |
| **LWLAN utils** | `lputils.c` | Low-power utils |
| **Cmd processing** | `cmdProcessing.c` | Command processing |
| **Module ID** | `module_id.c` | Module identification |
| **ComDev BDF** | `comDev_bdf.c` | Common device BDF |
| **Buff** | `wlan_buf.c` | WLAN buffer management |
| **Dev cfg** | `DevCfg_ManagerInit` (exported symbol) | Device configuration manager |
| **Malloc dbg** | `hLtimeout_detect.c` | Timeout detection |
| **PHY error** | `wlan_phyerr_internal.c` | PHY error handling |
| **Host sync** | `Vwlan_mlme_host_sync.c` | MLME host synchronization |
| **Mgmt TX/RX** | `wlan_mgmt_txrx.c`, `wlan_mgmt_local_txrx.c` | Management frame TX/RX |
| **Opmode** | `wlan_opmode.c` | Operating mode |
| **WLAN thread** | `wlan_thread.c` | WLAN thread management |

---

## 6. Boot Flow and Initialization Sequence

The boot flow is derived from the kernel driver (`snoc.c`, `qmi.c`) and
the firmware's exported symbols and string references.

### 6.1 Host-Side Boot Sequence (Linux kernel `ath10k_snoc`)

```
1. Platform device probe (ath10k_snoc_probe)
   ├── Parse device tree (regulators, clocks, memory-region)
   ├── Enable regulators (vdd-0.8-cx-mx, vdd-1.8-xo, vdd-1.3-rfa, vdd-3.3-ch0)
   ├── Enable clocks (cxo_ref_clk_pin)
   ├── Allocate MSA memory (1 MB coherent DMA or from device tree)
   ├── Initialize QMI handle (ath10k_qmi_init)
   │   └── qmi_add_lookup(WLFW_SERVICE_ID_V01=0x45, WLFW_SERVICE_VERS_V01=0x01)
   ├── Allocate CE pipes (ath10k_snoc_setup_resource)
   └── Request IRQs (CE interrupts + wake IRQ)

2. QMI service arrival (ath10k_qmi_new_server)
   ├── kernel_connect() to remote QMI port
   └── Post ATH10K_QMI_EVENT_SERVER_ARRIVE

3. Server arrive handler (ath10k_qmi_event_server_arrive)
   ├── Send QMI_WLFW_IND_REGISTER_REQ (0x0020)
   │   ├── client_id = 0x4b4e454c ("KNEL")
   │   ├── fw_ready_enable = 1
   │   └── msa_ready_enable = 1
   ├── Send QMI_WLFW_HOST_CAP_REQ (0x0034)
   │   └── daemon_support = 0
   ├── Send QMI_WLFW_MSA_INFO_REQ (0x002D)
   │   ├── msa_addr = <physical address of MSA region>
   │   └── size = <MSA size>
   │   └── Response: mem_region_info[] (addr, size, secure_flag)
   ├── Setup MSA permissions via qcom_scm_assign_mem()
   │   ├── src: HLOS → dst: MSS_MSA (RW), WLAN (RW), [WLAN_CE (RW) if non-secure]
   ├── Send QMI_WLFW_MSA_READY_REQ (0x002E)
   └── Send QMI_WLFW_CAP_REQ (0x0024)
       └── Response: chip_info, board_info, soc_info, fw_version_info, fw_build_id

4. MSA ready indication (QMI_WLFW_MSA_READY_IND_V01 = 0x002B)
   ├── Fetch board file (ath10k_qmi_fetch_board_file)
   │   ├── Set ar->id.qmi_board_id from CAP response
   │   ├── Set fw.dir = WCN3990_HW_1_0_FW_DIR
   │   └── ath10k_core_fetch_board_file(ATH10K_BD_IE_BOARD)
   │       └── Reads board-2.bin from /lib/firmware/ath10k/WCN3990/hw1.0/
   ├── Send QMI_WLFW_BDF_DOWNLOAD_REQ (0x0025) in 6144-byte segments
   │   ├── file_id = 0, total_size = board_len, seg_id = N
   │   └── data = <board data segment>, end = 1 on last segment
   └── Send QMI_WLFW_CAL_REPORT_REQ (0x0026)
       └── meta_data[] = list of downloaded cal file IDs

5. Firmware ready indication (QMI_WLFW_FW_READY_IND_V01 = 0x0021)
   └── ath10k_snoc_fw_indication(ATH10K_QMI_EVENT_FW_READY_IND)
       └── ath10k_core_register(ar, &bus_params)
           ├── bus_params.dev_type = ATH10K_DEV_TYPE_LL
           ├── bus_params.chip_id = soc_version
           └── Register with mac80211 (ieee80211_alloc_hw, etc.)

6. WLAN enable (ath10k_snoc_hif_power_up → ath10k_snoc_wlan_enable)
   ├── Build CE target config from target_ce_config_wlan[]
   ├── Build CE service-to-pipe map from target_service_to_ce_map_wlan[]
   ├── Build shadow register config from target_shadow_reg_cfg_map[]
   ├── Send QMI_WLFW_WLAN_CFG_REQ (0x0023)
   │   ├── tgt_cfg[] = CE pipe configurations
   │   ├── svc_cfg[] = service-to-pipe mappings
   │   └── shadow_reg[] = shadow register offsets
   └── Send QMI_WLFW_WLAN_MODE_REQ (0x0022)
       ├── mode = QMI_WLFW_MISSION_V01 (0)
       └── hw_debug = 0

7. Firmware sends WMI_SERVICE_READY_EVENTID + WMI_READY_EVENTID
   └── Host continues with WMI_INIT_CMDID, HTT version negotiation, etc.
```

### 6.2 Firmware-Side Boot Sequence (inferred)

```
1. Reset vector (0xb0000000)
   └── Hexagon reset handler → _init (0xb0000100)

2. _init (ELF initialization)
   ├── C++ static constructors
   ├── TLS setup (qurt_tls_create_key)
   └── lib_qurt_init, osal_qurt_init

3. RCInit (Resource Initialization)
   ├── rcinit_internal_name_map (exported, 400 bytes)
   ├── rcinit_internal_policy_map (exported, 16 bytes)
   ├── rcinit_internal_groups (exported, 8 bytes)
   └── rcinit_handshake_startup()

4. QuRT user mode init
   ├── qurt_user_mode_init()
   ├── DALSYS_Init() — Device Abstraction Layer
   ├── err_init() — Error handling
   ├── npa_init() — Node Power Architecture
   ├── timer_client_init() — Timer subsystem
   ├── dog_hb_init() — Watchdog heartbeat
   ├── Diag_LSM_Init() — Diagnostic logging
   ├── QDSSInit() — Qualcomm Debug SubSystem
   └── ULogCore_LogCreate() — Unified logging

5. IPC setup
   ├── ipc_router_qdi_init() — IPC Router
   ├── smem_qdi_user_init() — Shared memory
   ├── smp2p_user_init() — SMP2P
   ├── qmi_fw_init() — QMI firmware framework
   └── servreg_locator_init() — Service registration locator

6. CNSS (Connectivity Subsystem) init
   ├── cnss_core_init() — WiFi core control
   └── devcfg_blob_append() — Device configuration

7. QMI WLFW service registration
   ├── qmi_csi_register_with_options(WLFW_SERVICE_ID_V01=0x45)
   └── Wait for host QMI client to connect

8. Host-driven initialization (via QMI WLFW)
   ├── Receive IND_REGISTER_REQ → register for indications
   ├── Receive HOST_CAP_REQ → store host capabilities
   ├── Receive MSA_INFO_REQ → return memory region info
   ├── Receive MSA_READY_REQ → MSA ready
   ├── Receive CAP_REQ → return chip/board/soc/fw info
   ├── Send MSA_READY_IND → trigger board data download
   ├── Receive BDF_DOWNLOAD_REQ → store board data
   ├── Receive CAL_REPORT_REQ → calibration report
   ├── Send FW_READY_IND → firmware ready
   ├── Receive WLAN_CFG_REQ → configure CE pipes
   └── Receive WLAN_MODE_REQ → set operating mode

9. WLAN stack initialization
   ├── MAC core init (mac_core_main.c)
   ├── HAL init (whal_main.c, halphy_init.c)
   ├── WAL init (ar_wal_soc_dev.c, ar_wal_phy_dev.c)
   ├── UMAC init (wlan_init.c, wlan_dev.c)
   ├── WMI service init (wmi_svc.c)
   ├── HTT target init (htt_tgt_hif_svc.c)
   └── Send WMI_SERVICE_READY_EVENTID + WMI_READY_EVENTID
```

---

## 7. CE (Copy Engine) Pipe Configuration

The WCN3990 has 12 Copy Engine (CE) pipes for DMA-based communication
between the host (AP) and the target (WCN3990 firmware).

### 7.1 Host CE Configuration (`host_ce_config_wlan[]`)

| CE | Direction | Entries | Max Size | Purpose |
|----|-----------|---------|----------|---------|
| CE0 | host→target | 16 src | 2048 | HTC control streams |
| CE1 | target→host | 512 dst | 2048 | HTT + HTC control |
| CE2 | target→host | 64 dst | 2048 | **WMI events** |
| CE3 | host→target | 32 src | 2048 | **WMI commands** |
| CE4 | host→target | 256 src | 256 | **HTT TX** (polled, no interrupt) |
| CE5 | target→host | 512 dst | 512 | HTT RX (IPA uc→target) |
| CE6 | — | 0 | 0 | Target autonomous hif_memcpy |
| CE7 | bidirectional | 2 src / 2 dst | 2048 | CE diagnostic window |
| CE8 | target→host | 128 dst | 2048 | Target to uMC |
| CE9 | target→host | 512 dst | 2048 | HTT RX |
| CE10 | target→host | 512 dst | 2048 | HTT RX |
| CE11 | target→host | 512 dst | 2048 | **PKTLOG** |

### 7.2 HTC Service-to-CE Mapping

| HTC Service | Direction | CE Pipe |
|-------------|-----------|---------|
| `WMI_DATA_VO` | host→target | CE3 |
| `WMI_DATA_VO` | target→host | CE2 |
| `WMI_DATA_BK` | host→target | CE3 |
| `WMI_DATA_BK` | target→host | CE2 |
| `WMI_DATA_BE` | host→target | CE3 |
| `WMI_DATA_BE` | target→host | CE2 |
| `WMI_DATA_VI` | host→target | CE3 |
| `WMI_DATA_VI` | target→host | CE2 |
| `WMI_CONTROL` | host→target | CE3 |
| `WMI_CONTROL` | target→host | CE2 |
| `RSVD_CTRL` | host→target | CE0 |
| `RSVD_CTRL` | target→host | CE2 |

### 7.3 Shadow Register Configuration

Shadow registers allow the host to read CE ring indices without MMIO
access to the target. The firmware writes ring indices to shared memory
locations that the host can read directly.

| CE ID | Register Offset | Purpose |
|-------|----------------|---------|
| 0, 3, 4, 5, 7 | `0x3C` (SRC_WR_IDX) | Source ring write index |
| 1, 2, 7, 8, 9, 10, 11 | `0x40` (DST_WR_IDX) | Destination ring write index |

---

## 8. Power Management Architecture

### 8.1 NPA (Node Power Architecture)

The firmware uses NPA for power resource requests:

| Symbol | Purpose |
|--------|---------|
| `npa_init` | Initialize NPA framework |
| `npa_create_sync_client_ex` | Create synchronous NPA client |
| `npa_issue_scalar_request` | Request scalar resource (e.g., clock frequency) |
| `npa_issue_vector_request` | Request vector resource (e.g., multiple clocks) |
| `npa_complete_request` | Complete async request |
| `npa_query_resource_available` | Query resource availability |
| `npa_query_by_client` | Query by client handle |
| `npa_resource_available_cb` | Resource availability callback |
| `npa_set_request_attribute` | Set request attributes |
| `npa_destroy_client` | Destroy NPA client |

### 8.2 Power Domain Control

| Symbol | Purpose |
|--------|---------|
| `pdc_clientQdiInit` | PDC (Power Domain Control) QDI client init |
| `pd_mon_user_init` | Power domain monitor init |
| `MMPM_Init_Ext` | Multimedia power management init |

### 8.3 Watchdog

| Symbol | Purpose |
|--------|---------|
| `dog_hb_init` | Watchdog heartbeat init |
| `dog_hb_register` | Register with watchdog |
| `dog_hb_deregister` | Deregister from watchdog |
| `dog_hb_report` | Report heartbeat (pet the dog) |
| `dog_hb_task` | Watchdog heartbeat task |
| `dog_qdi_init` | Watchdog QDI init |

### 8.4 Sleep/Power Save Subsystems (from strings)

- `wal_powersave.c`, `wal_powersave_sta.c`, `wal_powersave_ap.c` — WAL power save
- `wlan_powersave.c`, `wlan_powersave_sta.c` — UMAC power save
- `wal_wmac_pm.c` — WMAC power management
- `wal_pm_arbiter.c`, `wlan_pm_arbiter.c` — Power management arbitration
- `wal_smps.c`, `wlan_smps.c` — Spatial Multiplexing Power Save
- `wlan_d0wow.c`, `wlan_wow_enhance.c` — Wake-on-WLAN, D0 WoW
- `ccpm_*.c` — Clock and Power Management
- `whal_power_config_seq.c`, `whal_retention.c` — HAL power sequences

---

## 9. Security and Signature

### 9.1 Signature Segment

The signature segment (PH[1], 6,664 bytes at file offset `0x1000`) contains:

- Header with version, sizes, offsets
- SHA-256 hashes of code and header segments
- **X.509 certificate chain** (ASN.1 SEQUENCE markers at offsets
  `0x208`, `0x2ea`, `0x49b`, `0x745`, `0x8e2`, `0xbae`, `0xd93`)

### 9.2 Certificate Details

| Field | Value |
|-------|-------|
| **Issuer** | Generated Test Attestation CA / Generated Test Root CA |
| **Organization** | SecTools (San Diego, California) — CDMA Technologies |
| **Key usage** | General Use Test Key (for testing only) |
| **Validity** | 2018-2038, 2015-2035 |
| **Extensions** | `SW_ID`, `HW_ID`, `OEM_ID`, `SW_SIZE`, `MODEL_ID`, `SHA256`, `DEBUG`, `IN_USE_SOC_HW_VERSION`, `SOC_VERS` |

### 9.3 Security Implications

> **Critical**: These are **test certificates** from Qualcomm SecTools,
> not production certificates. On a secure-boot device with production
> key enforcement (PAS — Production Authentication Signature), this
> firmware would be **rejected** by TrustZone.

This means:
1. **Custom firmware cannot be loaded** on production devices
2. The bootloader/TrustZone verifies the signature chain against
   production root keys
3. Only Qualcomm-signed firmware with production certificates will boot
4. The test certificates in this blob suggest it was built for
   engineering/development units

---

## 10. Feasibility Summary

| Aspect | Assessment |
|--------|-----------|
| **Code size** | ~2.9 MB Hexagon QDSP6 — comparable to a small Linux kernel |
| **Architecture** | Hexagon QDSP6 — proprietary Qualcomm DSP ISA |
| **OS dependency** | QuRT RTOS (`CORE_USER.so`) — not open source |
| **Protocol stacks** | Full 802.11 MAC/PHY, WMI, HTT, QMI — all proprietary |
| **Toolchain** | Requires Qualcomm Hexagon SDK (proprietary) |
| **Signature** | PAS-locked — requires Qualcomm production signing keys |
| **From-source replacement** | **NOT FEASIBLE** — person-years of effort |
| **Reviewable documentation** | **THIS DOCUMENT** — achievable and valuable |

---

*Document generated as part of the Luma phone project — creating reviewable
source code documentation for binary firmware blobs. All information is
derived from binary analysis of `wlanmdsp.mbn` and the open-source `ath10k`
kernel driver. No proprietary Qualcomm source code was used.*
