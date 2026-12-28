<!-- SPDX-License-Identifier: CC-BY-4.0 -->
# WCN3990 WLAN DSP — Annotated Symbol Map

> **Derived from**: Dynamic symbol table extraction from `wlanmdsp.mbn`
> using `tools/extract_symbols.py`. The ELF has no section headers; symbols
> are recovered from the `PT_DYNAMIC` segment (SysV hash table + symbol table
> at `0xb02dec90`, string table at `0xb02dfaf0`).

**Total symbols**: 230 (219 FUNC + 10 OBJECT + 1 NOTYPE)
**Imports** (UNDEFINED, from `CORE_USER.so`): 217
**Exports** (DEFINED in this firmware): 13

---

## 1. Exported Symbols (Defined in wlanmdsp.mbn)

These 13 symbols are **provided by** the WLAN firmware. They are the
firmware's public interface to the QuRT loader and other components.

| Address | Size | Type | Name | Description |
|---------|------|------|------|-------------|
| `0xb0000100` | 84 | FUNC | `_init` | ELF initialization routine. Runs C++ static constructors, sets up TLS, calls `lib_qurt_init` and `osal_qurt_init`. Entry point for the QuRT loader. |
| `0xb0001e20` | 44 | FUNC | `DevCfg_ManagerInit` | Device Configuration manager initialization. Parses device config blob (devcfg) for hardware parameters. |
| `0xb02840a0` | 48 | FUNC | `_fini` | ELF finalization routine. Calls `__cxa_finalize` for C++ cleanup. |
| `0xb0287870` | 400 | OBJECT | `rcinit_internal_name_map` | RCInit (Resource Initialization) name map. Maps resource names to init functions. 400 bytes = ~50 entries. |
| `0xb0287a00` | 4 | OBJECT | `rcinit_internal_name_map_size` | Size of the name map (number of entries). |
| `0xb0287a08` | 16 | OBJECT | `rcinit_internal_policy_map` | RCInit policy map. Defines initialization ordering policies. |
| `0xb0287a18` | 4 | OBJECT | `rcinit_internal_policy_map_size` | Size of the policy map. |
| `0xb0287a20` | 8 | OBJECT | `rcinit_internal_policy_list` | RCInit policy list pointer. |
| `0xb031fb28` | 24 | OBJECT | `blob_mappings` | Blob memory mappings. Describes how firmware segments map to physical memory. |
| `0xb0321878` | 8 | OBJECT | `rcinit_internal_groups` | RCInit group definitions. Groups related init functions. |
| `0xb06f0918` | 8 | OBJECT | `blob_loadlist` | Blob load list. List of blobs to load during initialization. |
| `0xb06f2af0` | 4 | OBJECT | `timer_non_defer_group` | Timer group for non-deferrable timers. Used by the timer subsystem. |

---

## 2. Imported Symbols — Categorized

All 217 imports are **UNDEFINED** (value `0x00000000`) and resolved at load
time from `CORE_USER.so` (the QuRT user-space runtime library).

### 2.1 QuRT OS — Threads (6 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_thread_create` | Create a new QuRT thread with stack, priority, entry point | All multi-threaded modules (MLME, scan, roam, WMI, HTT) |
| `qurt_thread_exit` | Terminate the calling thread | Thread cleanup paths |
| `qurt_thread_join` | Wait for a thread to terminate | Shutdown sequences |
| `qurt_thread_set_priority` | Change thread priority dynamically | Power save (boost priority on TX/RX) |
| `qurt_thread_get_id` | Get current thread ID | Logging, debugging, TLS |
| `qurt_thread_set_gp` | Set global pointer for thread | Thread-local data access on Hexagon |

### 2.2 QuRT OS — Mutexes (8 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_mutex_init` | Initialize a mutex | All subsystems with shared data |
| `qurt_mutex_lock` | Acquire a mutex (blocking) | Protect shared state (peer tables, vdev lists) |
| `qurt_mutex_unlock` | Release a mutex | Critical section exit |
| `qurt_mutex_destroy` | Destroy a mutex | Cleanup |
| `qurt_rmutex_init` | Initialize a recursive mutex | Subsystems with nested locking (MLME, WMI) |
| `qurt_rmutex_lock` | Acquire a recursive mutex | Re-entrant critical sections |
| `qurt_rmutex_unlock` | Release a recursive mutex | Re-entrant critical section exit |
| `qurt_rmutex_destroy` | Destroy a recursive mutex | Cleanup |

### 2.3 QuRT OS — Semaphores (6 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_sem_init` | Initialize a semaphore to 0 | Producer/consumer queues (HTT TX/RX) |
| `qurt_sem_init_val` | Initialize a semaphore to a value | Resource counting (buffer pools) |
| `qurt_sem_down` | Decrement semaphore (blocking wait) | Wait for buffer/event |
| `qurt_sem_up` | Increment semaphore (signal) | Signal buffer/event available |
| `qurt_sem_add` | Add a value to semaphore | Bulk release |
| `qurt_sem_destroy` | Destroy a semaphore | Cleanup |

### 2.4 QuRT OS — Signals (8 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_signal_init` | Initialize a signal object | Event notification between threads |
| `qurt_signal_wait` | Wait for signal(s) with mask | Thread event loops (WMI, HTT, MLME) |
| `qurt_signal_set` | Set signal bits | Notify waiting thread |
| `qurt_signal_clear` | Clear signal bits | Acknowledge event |
| `qurt_signal_get` | Read current signal value | Polling signal state |
| `qurt_signal_destroy` | Destroy a signal object | Cleanup |
| `qurt_anysignal_set` | Set signals for any waiting thread | Broadcast notification |
| `qurt_anysignal_clear` | Clear any-signal state | Cleanup |

### 2.5 QuRT OS — Barriers (3 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_barrier_init` | Initialize a barrier with thread count | Multi-threaded init synchronization |
| `qurt_barrier_wait` | Wait at barrier until all threads arrive | Synchronized startup/shutdown |
| `qurt_barrier_destroy` | Destroy a barrier | Cleanup |

### 2.6 QuRT OS — Memory Management (11 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_mapping_create` | Create a virtual memory mapping | Map shared memory (MSA, SMEM) |
| `qurt_mapping_remove` | Remove a virtual memory mapping | Unmap shared memory |
| `qurt_mem_region_create` | Create a memory region object | Define memory pools |
| `qurt_mem_region_attr_init` | Initialize memory region attributes | Set cache policy, permissions |
| `qurt_mem_region_attr_get` | Get memory region attributes | Query region properties |
| `qurt_mem_pool_attach` | Attach to a memory pool | Buffer allocation from pools |
| `qurt_mem_dcache_inv` | Invalidate data cache | DMA buffer sync (RX) |
| `qurt_mem_dcache_clean` | Clean (write-back) data cache | DMA buffer sync (TX) |
| `qurt_mem_dcache_cleaninv` | Clean and invalidate data cache | Bidirectional DMA sync |
| `qurt_lookup_physaddr_64` | Translate virtual → physical address (64-bit) | DMA descriptor setup |
| `sys_sbrk_override` | Override heap extension function | Custom heap management |

### 2.7 QuRT OS — TLS (4 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_tls_create_key` | Create a thread-local storage key | Per-thread context (logging, error state) |
| `qurt_tls_set_specific` | Set thread-specific value | Store per-thread data |
| `qurt_tls_get_specific` | Get thread-specific value | Retrieve per-thread data |
| `qurt_tls_delete_key` | Delete a TLS key | Cleanup |

### 2.8 QuRT OS — System / Exception (5 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_user_mode_init` | Initialize QuRT user-mode runtime | Early boot |
| `qurt_sysenv_get_arch_version` | Get Hexagon architecture version | Feature detection |
| `qurt_sysclock_get_hw_ticks` | Get hardware tick count | Timestamping, profiling |
| `qurt_exception_raise_nonfatal` | Raise a non-fatal exception | Error handling without crash |
| `qurt_lookup_physaddr_64` | (see Memory section) | DMA setup |

### 2.9 QuRT OS — QDI (3 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qurt_qdi_qhi3` | QDI call with 3 arguments | IPC to QuRT kernel drivers |
| `qurt_qdi_qhi4` | QDI call with 4 arguments | IPC to QuRT kernel drivers |
| `qurt_qdi_close` | Close a QDI handle | Release driver connection |

---

### 2.10 QMI — Client (10 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qmi_client_init` | Initialize QMI client handle | Connect to remote QMI services |
| `qmi_client_init_instance` | Init with specific instance ID | Multi-instance services |
| `qmi_client_send_msg_sync` | Send synchronous QMI request | Blocking request/response |
| `qmi_client_send_msg_async` | Send asynchronous QMI request | Non-blocking with callback |
| `qmi_client_register_notify_cb` | Register service notify callback | Service arrival/departure |
| `qmi_client_register_error_cb` | Register error callback | QMI error handling |
| `qmi_client_get_service_list` | Enumerate available QMI services | Service discovery |
| `qmi_client_release` | Release QMI client handle | Cleanup |
| `qmi_client_notifier_init` | Initialize service notifier | Watch for service registration |
| `qmi_client_message_decode` | Decode incoming QMI message | TLV → C struct |

**Cross-reference**: Linux kernel equivalent is `drivers/soc/qcom/qmi_interface.c`
(`qmi_handle_init`, `qmi_send_request`, `qmi_txn_wait`).

### 2.11 QMI — CSI Server (5 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qmi_csi_register_with_options` | Register as QMI service server | Expose WLFW service (ID 0x45) to host |
| `qmi_csi_handle_event` | Handle QMI server events | Process incoming requests |
| `qmi_csi_send_resp` | Send response to a request | Reply to host QMI requests |
| `qmi_csi_send_ind` | Send indication (unsolicited) | FW_READY_IND, MSA_READY_IND, etc. |
| `qmi_csi_unregister` | Unregister QMI service | Shutdown |

### 2.12 QMI — IDL (4 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qmi_idl_message_encode` | Encode C struct → QMI TLV wire format | Serialize outgoing messages |
| `qmi_idl_message_decode` | Decode QMI TLV → C struct | Deserialize incoming messages |
| `qmi_idl_get_message_c_struct_len` | Get decoded struct size | Buffer allocation |
| `qmi_idl_get_max_message_len` | Get max wire message size | Buffer allocation |

### 2.13 QMI — Framework (1 symbol)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `qmi_fw_init` | Initialize QMI firmware framework | Early boot — sets up QMI transport |

---

### 2.14 DIAG — Diagnostic Logging (16 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `Diag_LSM_Init` | Initialize DIAG Listener/Sender Module | Early boot — DIAG framework |
| `diag_lsm_f3_trace_init` | Initialize F3 trace logging | Trace buffer setup |
| `diagpkt_tbl_reg_append_proc` | Register DIAG packet table | Add custom DIAG commands |
| `diagpkt_subsys_alloc` | Allocate a DIAG subsystem packet | Build DIAG response |
| `diagpkt_subsys_get_cmd_code` | Get DIAG command code | Parse DIAG request |
| `diagpkt_err_rsp` | Send DIAG error response | Error reporting |
| `diag_set_pd_buf_mode` | Set protection domain buffer mode | DIAG buffer config |
| `diag_get_pd_buf_mode` | Get protection domain buffer mode | DIAG buffer query |
| `event_report_payload` | Report a DIAG event with payload | Event logging |
| `log_alloc` | Allocate a DIAG log packet | Build log entry |
| `log_commit` | Commit a DIAG log packet | Send log to DIAG |
| `log_status` | Query log status | Check if log code is enabled |
| `msg_v2_send` | Send DIAG message (printf-style) | Debug logging |
| `msg_v2_send_1` | Send DIAG msg with 1 arg | Debug logging |
| `msg_v2_send_2` | Send DIAG msg with 2 args | Debug logging |
| `msg_v2_send_3` | Send DIAG msg with 3 args | Debug logging |
| `msg_v2_send_var` | Send DIAG msg with variable args | Debug logging |
| `msg_sprintf` | Sprintf-style DIAG message | Formatted logging |

**Cross-reference**: DIAG is Qualcomm's proprietary diagnostic protocol.
Open-source equivalent: kernel `drivers/char/diag/` (if present) or
`diag_router` in Android kernels.

---

### 2.15 DAL — Device Abstraction Layer (12 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `DALSYS_Init` | Initialize DAL framework | Early boot |
| `DALSYS_Malloc` | Allocate memory via DAL | DAL-compatible allocation |
| `DALSYS_Free` | Free DAL memory | DAL-compatible free |
| `DALSYS_SyncCreate` | Create a DAL synchronization object | DAL mutex/semaphore |
| `DALSYS_SyncEnter` | Enter DAL sync object | Acquire DAL lock |
| `DALSYS_SyncLeave` | Leave DAL sync object | Release DAL lock |
| `DALSYS_MemRegionAlloc` | Allocate a DAL memory region | Contiguous memory allocation |
| `DALSYS_MemInfo` | Get DAL memory info | Query memory properties |
| `DALSYS_ReadSocHwInfo` | Read SoC hardware info | Chip version, hardware ID |
| `DALSYS_DestroyObject` | Destroy a DAL object | Cleanup |
| `DAL_DeviceAttach` | Attach to a DAL device | Open device driver |
| `DAL_DeviceAttachEx` | Attach to DAL device with options | Extended device open |
| `DAL_DeviceDetach` | Detach from a DAL device | Close device |
| `DAL_StringDeviceAttach` | Attach to device by name string | Named device lookup |

---

### 2.16 NPA — Node Power Architecture (10 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `npa_init` | Initialize NPA framework | Early boot — power management |
| `npa_create_sync_client_ex` | Create synchronous NPA client | Request power resources |
| `npa_issue_scalar_request` | Issue scalar resource request | Set clock frequency, voltage |
| `npa_issue_vector_request` | Issue vector resource request | Set multiple resources at once |
| `npa_complete_request` | Complete an async NPA request | Async request completion |
| `npa_query_resource_available` | Query resource availability | Check if resource exists |
| `npa_query_by_client` | Query resource by client handle | Get current resource value |
| `npa_resource_available_cb` | Resource availability callback | Notify when resource is ready |
| `npa_set_request_attribute` | Set NPA request attributes | Configure request behavior |
| `npa_destroy_client` | Destroy NPA client | Cleanup |

**Used by**: Power save (`wal_powersave.c`, `wlan_powersave.c`), clock
management (`ccpm_*.c`), PHY control (`halphy_*.c`).

---

### 2.17 Watchdog (6 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `dog_hb_init` | Initialize watchdog heartbeat | Early boot |
| `dog_hb_register` | Register with watchdog | Add to watchdog monitoring |
| `dog_hb_deregister` | Deregister from watchdog | Remove from monitoring |
| `dog_hb_report` | Report heartbeat (pet the dog) | Periodic watchdog feeding |
| `dog_hb_task` | Watchdog heartbeat task | Background watchdog thread |
| `dog_qdi_init` | Initialize watchdog QDI client | QDI-based watchdog access |

---

### 2.18 IPC / Communication (10 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `smp2p_create` | Create SMP2P endpoint | Shared memory point-to-point |
| `smp2p_write` | Write SMP2P value | Signal remote processor |
| `smp2p_user_init` | Initialize SMP2P user client | Early boot |
| `smp2p_user_close` | Close SMP2P user client | Cleanup |
| `smem_qdi_user_init` | Initialize shared memory QDI client | Access SMEM items |
| `ipc_router_qdi_init` | Initialize IPC router QDI client | QRTR transport setup |
| `ipcr_find_name` | Find IPC router port by name | Service discovery |
| `qsocket` | Create a QDSP6 socket | QRTR socket creation |
| `qbind` | Bind a QDSP6 socket | Bind to QRTR port |
| `qrecv` | Receive from QDSP6 socket | Receive QMI messages |
| `qsendto` | Send to QDSP6 socket | Send QMI messages |
| `qclose` | Close QDSP6 socket | Cleanup |
| `qsetsockopt` | Set QDSP6 socket option | Configure socket |

**Cross-reference**: Linux kernel equivalent is `net/qrtr/` (QRTR sockets)
and `drivers/soc/qcom/smp2p.c` (SMP2P).

---

### 2.19 Crypto / PRNG (2 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `PrngML_getdata` | Get random data from PRNG (ML = mid-level) | Crypto key generation, IV generation |
| `PrngELMutexInit` | Initialize PRNG mutex (EL = entry-level) | Thread-safe PRNG access |

**Used by**: Crypto engine (`whal_keycache.c`), key management
(`wlan_key_mgmt.c`), FILS (`fils.c`, `aes-siv.c`).

---

### 2.20 Timers (11 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `timer_client_init` | Initialize timer client | Early boot — timer framework |
| `timer_def_osal` | Define a timer (OSAL variant) | Create timer object |
| `timer_set_64` | Set a 64-bit timer value | Schedule timer with 64-bit ticks |
| `timer_clr_64` | Clear a 64-bit timer | Cancel 64-bit timer |
| `timer_set_absolute` | Set absolute timer expiry | Schedule at specific time |
| `timer_sleep` | Sleep for a duration | Blocking delay |
| `timer_stop` | Stop a timer | Cancel timer |
| `timer_undef` | Undefine a timer | Destroy timer object |
| `timer_clr` | Clear a timer | Cancel timer (32-bit) |
| `time_genoff_client_init` | Initialize time genoff client | Time offset management |
| `tms_timetick_init` | Initialize time tick service | System tick setup |
| `tms_utils_msg_init` | Initialize time utility messages | Time service IPC |

**Used by**: All subsystems — scan timers, beacon timers, power save timers,
roam timers, watchdog timers.

---

### 2.21 Error Handling (10 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `err_init` | Initialize error handling framework | Early boot |
| `err_Fatal_internal0` | Fatal error with 0 args | Unrecoverable error → crash |
| `err_Fatal_internal1` | Fatal error with 1 arg | Unrecoverable error with context |
| `err_Fatal_internal3` | Fatal error with 3 args | Unrecoverable error with context |
| `err_crash_cb_register` | Register crash callback | Pre-crash notification |
| `err_crash_cb_dereg_pre_STM` | Deregister crash callback (pre-STM) | Cleanup |
| `err_crash_cb_reg_pre_STM` | Register crash callback (pre-STM) | Early crash handling |
| `err_inject_crash_init` | Initialize crash injection | Test framework |
| `err_pd_init` | Initialize protection domain error handling | PD-specific errors |
| `err_policy_pdr_init` | Initialize PDR (Protection Domain Restart) policy | Error recovery policy |
| `err_qdi_client_init` | Initialize error QDI client | QDI-based error reporting |
| `err_set_image_version_info` | Set image version for error reports | Debug info in crash reports |

---

### 2.22 QDSS — Qualcomm Debug SubSystem (5 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `QDSSInit` | Initialize QDSS | Early boot — debug subsystem |
| `QDSSErrInit` | Initialize QDSS error handling | Debug error paths |
| `qdss_control_init` | Initialize QDSS control | Debug control channel |
| `qdss_ctrl_init` | Initialize QDSS controller | Debug controller setup |
| `qdss_qmi_ctrl_svc_task_init` | Initialize QDSS QMI control service task | QMI-based debug control |

---

### 2.23 C Standard Library (15 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `malloc` | Allocate memory | All subsystems |
| `calloc` | Allocate zeroed memory | All subsystems |
| `free` | Free memory | All subsystems |
| `memcpy` | Copy memory | All subsystems |
| `memmove` | Copy memory (overlap-safe) | All subsystems |
| `memset` | Set memory to value | All subsystems |
| `memcmp` | Compare memory | All subsystems |
| `memscpy` | Safe memory copy (size-checked) | Security-critical copies |
| `strlen` | String length | All subsystems |
| `strcmp` | String compare | All subsystems |
| `strncmp` | String compare (n chars) | All subsystems |
| `strstr` | Find substring | All subsystems |
| `snprintf` | Format string to buffer | Logging, debug |
| `setjmp` | Save execution context | Error recovery |
| `longjmp` | Restore execution context | Error recovery |
| `abort` | Abort program | Fatal error |

---

### 2.24 Hexagon Math (9 symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `__hexagon_adddf3` | Double-precision floating-point add | PHY calculations, rate control |
| `__hexagon_muldf3` | Double-precision floating-point multiply | PHY calculations |
| `__hexagon_divsi3` | Signed 32-bit integer division | General arithmetic |
| `__hexagon_divdi3` | Signed 64-bit integer division | General arithmetic |
| `__hexagon_udivsi3` | Unsigned 32-bit integer division | General arithmetic |
| `__hexagon_udivdi3` | Unsigned 64-bit integer division | General arithmetic |
| `__hexagon_umodsi3` | Unsigned 32-bit modulo | General arithmetic |
| `__hexagon_umoddi3` | Unsigned 64-bit modulo | General arithmetic |
| `__hexagon_memcpy_likely_aligned_min32bytes_mult8bytes` | Optimized memcpy for aligned data | High-performance data path |

---

### 2.25 Miscellaneous (25+ symbols)

| Symbol | What it does | Used by subsystem |
|--------|-------------|-------------------|
| `cnss_core_init` | Initialize CNSS (Connectivity Subsystem) core | WiFi core control — early boot |
| `cnss_core_deinit` | Deinitialize CNSS core | Shutdown |
| `rcinit_handshake_startup` | Start RCInit handshake | Resource init framework |
| `servreg_locator_init` | Initialize service registration locator | Service discovery |
| `devcfg_blob_append` | Append device config blob | Device configuration |
| `core_user_info` | Get core user info | Runtime info |
| `amssheap_get_sections_info` | Get AMSS heap section info | Memory layout info |
| `MMPM_Init_Ext` | Initialize multimedia power management (extended) | Power management |
| `pdc_clientQdiInit` | Initialize PDC QDI client | Power domain control |
| `pd_mon_user_init` | Initialize power domain monitor | Power monitoring |
| `procinfo_qdi_client_init` | Initialize process info QDI client | Process information |
| `sys_m_listen_user_init` | Initialize system memory listen | Memory monitoring |
| `hwevent_diag_init` | Initialize hardware event DIAG | Hardware event logging |
| `tcfg_event_simple_init` | Initialize simple config event | Config event handling |
| `ULogCore_LogCreate` | Create a ULog log | Unified logging |
| `ULogCore_HeaderSet` | Set ULog header | Log formatting |
| `ULogFront_RealTimePrintf` | Real-time printf to ULog | Real-time logging |
| `ULogFront_RealTimeString` | Real-time string to ULog | Real-time logging |
| `busywait` | Busy-wait for a duration | Short delays (hardware polling) |
| `crc_16_calc` | Calculate CRC-16 | Data integrity |
| `crc_16_step` | Step CRC-16 calculation | Incremental CRC |
| `gtcsrSOCHWVersion` | Get SoC hardware version from GTCSR | Hardware detection |
| `_Getpctype` | Get character type (ctype) | Character classification |
| `_Getptolower` | Convert to lowercase | String processing |
| `lib_qurt_init` | Initialize QuRT library | Early boot |
| `osal_qurt_init` | Initialize OSAL (OS Abstraction Layer) for QuRT | Early boot |
| `gen_cb_ctxt_init` | Initialize generic callback context | Callback framework |
| `__cxa_finalize` | C++ finalization | C++ runtime cleanup |

---

## 3. Symbol Category Summary

| Category | Count | Description |
|----------|-------|-------------|
| **QuRT OS kernel** | ~60 | Threads, mutexes, semaphores, signals, barriers, memory, TLS, QDI |
| **QMI** | ~30 | Client (10), CSI server (5), IDL (4), framework (1), sockets (6+) |
| **DIAG** | ~18 | Diagnostic logging, F3 traces, event reporting |
| **DAL** | 14 | Device Abstraction Layer |
| **NPA** | 10 | Node Power Architecture |
| **Timers** | 12 | Timer services, time tick, genoff |
| **Error handling** | 12 | Fatal errors, crash callbacks, PDR |
| **IPC** | ~13 | SMP2P, SMEM, IPC router, QDSP6 sockets |
| **Watchdog** | 6 | Heartbeat, QDI |
| **QDSS** | 5 | Debug subsystem |
| **C stdlib** | 16 | malloc, memcpy, string functions, setjmp/longjmp |
| **Hexagon math** | 9 | Float and integer arithmetic |
| **Crypto/PRNG** | 2 | PRNG data, mutex |
| **Misc** | ~28 | CNSS, RCInit, ULog, power, CRC, etc. |
| **Exports** | 13 | Defined in firmware (init, RCInit maps, blob info) |
| **TOTAL** | **230** | |

---

## 4. Open-Source Cross-Reference

| Firmware symbol(s) | Open-source equivalent | Location |
|-------------------|----------------------|----------|
| `qmi_client_*`, `qmi_csi_*` | `qmi_handle_init`, `qmi_send_request` | `drivers/soc/qcom/qmi_interface.c` |
| `qsocket`, `qbind`, `qrecv`, `qsendto` | QRTR sockets (`AF_QIPCRTR`) | `net/qrtr/` |
| `smp2p_*` | SMP2P driver | `drivers/soc/qcom/smp2p.c` |
| `smem_*` | SMEM driver | `drivers/soc/qcom/smem.c` |
| `npa_*` | (no direct equivalent — Qualcomm proprietary) | — |
| `timer_*` | `hrtimer`, `timer_list` | `kernel/time/` |
| `dog_hb_*` | `watchdog` subsystem | `drivers/watchdog/` |
| `err_*` | `panic()`, `BUG()` | `kernel/panic.c` |
| `Diag_*`, `log_*`, `msg_*` | (no direct equivalent — Qualcomm DIAG protocol) | — |
| `DALSYS_*` | (no direct equivalent — Qualcomm DAL) | — |
| `qurt_*` | (no direct equivalent — QuRT RTOS) | — |
| `ULog*` | `printk`, `trace_printk` | `kernel/printk/` |
| `PrngML_getdata` | `get_random_bytes()` | `drivers/char/random.c` |

---

*Symbol table extracted using `tools/extract_symbols.py` from
`<workspace>/wcn3990-firmware-work/blobs/wlanmdsp.mbn`.
All annotations are derived from binary analysis and open-source kernel
driver cross-referencing.*
