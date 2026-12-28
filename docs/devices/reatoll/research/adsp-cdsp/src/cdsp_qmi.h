// SPDX-License-Identifier: GPL-2.0-only
/*
 * cdsp_qmi.h — Clean-room QMI service definitions for Qualcomm CDSP
 *
 * Target: Realme 6 Pro (SM7125, codename "reatoll"/"atoll")
 * Source: Derived from binary analysis of cdsp.mdt + cdsp.b00..b10
 *         and vendor kernel source (drivers/soc/qcom/qdsp6v2/cdsp-loader.c,
 *         arch/arm64/boot/dts/19721/atoll.dtsi)
 *
 * CLASSIFICATION: Clean-room documentation. All definitions here are
 * derived from public kernel headers and binary string analysis.
 * This is NOT Qualcomm confidential material.
 *
 * PAS ID: 18 (node name: qcom,turing@8300000, firmware-name: "cdsp")
 * QMI instance ID: 76 (from cdspr.jsn)
 * Entry point: 0x8ed00000
 * Core: Hexagon 692 (QDSP6 V66)
 * SMEM ID: 601, SSCTL instance: 0x17, Minidump ID: 7, Sysmon ID: 7
 */

#ifndef _CDSP_QMI_H_CLEANROOM_
#define _CDSP_QMI_H_CLEANROOM_

#include <stdint.h>

/* ================================================================
 * 1. QMI Service Registry (from cdspr.jsn on modem partition)
 * ================================================================ */

/*
 * Service registry domain descriptor found in:
 *   /run/msm-firmware-loader/mnt/modem/image/cdspr.jsn
 *
 * CDSP uses QMI instance ID 76 and registers with "tms"/"servreg".
 * Only root_pd is present (no sensor_pd or audio_pd like ADSP).
 */

#define CDSP_QMI_INSTANCE_ID          76

/* Protection domain observed in service registry JSON */
#define CDSP_PD_ROOT                  "root_pd"     /* cdspr.jsn */

/* Service providers observed */
#define CDSP_SVC_PROVIDER_TMS         "tms"         /* Task Management Services */
#define CDSP_SVC_NAME_SERVREG         "servreg"     /* Service registry */

/* Service registry version (from JSON) */
#define CDSP_SR_VERSION_MAJOR         1
#define CDSP_SR_VERSION_MINOR         1
#define CDSP_SR_VERSION_PATCH         1

/* ================================================================
 * 2. CDSP Subsystem Identity (from atoll.dtsi)
 * ================================================================ */

#define CDSP_PAS_ID                   18
#define CDSP_SMEM_ID                  601
#define CDSP_SSCTL_INSTANCE_ID        0x17
#define CDSP_MINIDUMP_ID              7
#define CDSP_SYSMON_ID                7
#define CDSP_FIRMWARE_NAME            "cdsp"
#define CDSP_NODE_NAME                "qcom,turing@8300000"
#define CDSP_PHYS_BASE                0x8ed00000
#define CDSP_MEM_SIZE                 (3 * 1024 * 1024)  /* ~3.2 MiB */

/* ================================================================
 * 3. fastRPC — Primary CDSP Interface
 *    Source: Binary strings from cdsp.b05, kernel drivers/char/adsprpc.c
 * ================================================================ */

/*
 * fastRPC is the primary communication mechanism between the AP and CDSP.
 * The CDSP exposes compute contexts ("compute-cb@1" through "compute-cb@8")
 * for offloading tasks to the Hexagon vector extensions (HVX).
 *
 * Firmware strings observed:
 *   adsprpc, adsp_addref_mmap, adsp_release_mmap, adsp_mmap_fd_getinfo
 *   adsp_process_group, adsp_process_group_create
 *   adsp_process_group_mmap64, adsp_process_group_munmap64
 *   adsp_current_process, adsp_default_listener, adsp_listener
 *   ADSP_LIBRARY_PATH, ADSP_DRIVER_POOL
 *   "Cannot create QMI table entry for %s, ID: %ld"
 *
 * AP-side components:
 *   - Kernel: drivers/char/adsprpc.c (fastrpc device driver)
 *   - Userspace: hexagonrpcd (file serving daemon)
 *   - Device nodes: /dev/fastrpc-cdsp, /dev/fastrpc-adsp
 */

#define CDSP_FASTRPC_DEVICE            "/dev/fastrpc-cdsp"
#define CDSP_COMPUTE_CB_COUNT          8

/* fastRPC handle types (derived from adsprpc.c kernel driver) */
#define FASTRPC_IOCTL_INIT             0
#define FASTRPC_IOCTL_MMAP             1
#define FASTRPC_IOCTL_MUNMAP           2
#define FASTRPC_IOCTL_INVOKE           3
#define FASTRPC_IOCTL_INIT_ATTACH      4
#define FASTRPC_IOCTL_INIT_CREATE_STATICPD  5
#define FASTRPC_IOCTL_MMAP_64          14
#define FASTRPC_IOCTL_MUNMAP_64        15

/* ================================================================
 * 4. Sensor Subsystem (SSC) — Snapdragon Sensors Core
 *    Source: Binary strings, project knowledge
 * ================================================================ */

/*
 * The CDSP firmware strings reference sensor-related paths:
 *   /adsp/sysmon/sensors
 *   CDSP:SSCTL SUBSYS_EVENT: %s
 *
 * The Snapdragon Sensors Core (SSC) runs on the CDSP and provides:
 *   - MEMS sensor drivers (accelerometer, gyroscope, magnetometer)
 *   - Sensor fusion and processing
 *   - Low-power sensor polling
 *
 * AP-side interface: libssc (userspace), IIO framework (kernel)
 * Communication: QMI/protobuf over fastRPC or GLINK
 *
 * Note: On the Luma phone project, an "oplus sensor devinfo shim"
 * kernel module is required (see kernel-pack/firmware/MANIFEST.md).
 */

#define CDSP_SSC_SYSMON_PATH          "/adsp/sysmon/sensors"

/* ================================================================
 * 5. QuRT RTOS Services
 *    Source: Binary strings from cdsp.b05
 * ================================================================ */

/*
 * Both ADSP and CDSP run QuRT (Qualcomm RTOS) on the Hexagon core.
 * Common QuRT services observed in CDSP strings:
 *   - Thread/task management (TCB allocation)
 *   - Futex/queue operations (ABORT_FUTEX_ALLOC_QUEUE_FAIL)
 *   - Memory management (region structures, fs_region)
 *   - Interrupt management (DAL interrupt controller)
 *   - Diag communication (diagcomm_io_udp_get_srv_addr)
 *   - Dog (watchdog) heartbeat (dog_hb_register_qurt)
 *   - Process reaper (process reaper - running dangerously inline)
 *   - Secure process management (Cannot start secure process %s)
 *   - SRM (Secure Resource Manager) (Cannot start SRM)
 *   - PD (Protection Domain) monitoring (User PD %s not started by TMS/PD_MON)
 *   - Minidump support (CDSP_MINIDUMP)
 */

/* ================================================================
 * 6. CDSP Power Management
 *    Source: Binary strings from cdsp.b05
 * ================================================================ */

/*
 * CDSP power management strings:
 *   CDSP_AHBE, CDSP_HW, CDSP_SW
 *   CDSP_BWMON_BWMON_BWMON_BWMON_1_2 (bandwidth monitor)
 *   CDSP_BWMON_THROTTLE_0_THROTTLE_0_THROTTLE
 *   CDSP_BWMON_THROTTLE_BWMON_WRAPPER_1
 *   CDSP_VAPSS_HCP_VMA, CDSP_VAPSS_UBWC_DMA
 *   BusMgr_ApplyAdspDdrBwConcurrencyFactor
 *   busMgrProcessClocks
 *   BUS_PEAKS_OBSERVATION_WINDOW_COMPUTE
 *   BUS_PEAKS_TO_BUMPUP_COMPUTE
 *   ADSP_CACHE_SIZE_BW_SCALING_TABLE
 *   ADSP_CACHE_SIZE_MPPS_THRESHOLD_TABLE
 *   ADSP_LEC_SNOC_BW_VOTING_TABLE
 *   ADSP_SNOC_BW_VOTING_TABLE
 *   ADSP_TO_AHBE_FREQ_TABLE_V1
 *   ADSP_TO_AHBIX_FREQ_TABLE_V1
 *   ADSP_TO_LECHW_FREQ_TABLE_V1
 *   AGGRE_NOC_A1NOC_SERVICE_NETWORK
 *   AGGRE_NOC_A2NOC_SERVICE_NETWORK
 *   CNOC_SERVICE_NETWORK
 *
 * The CDSP has its own clock manager (AdspClkMgr_*) and bus manager
 * (BusMgr_*) for DVFS (dynamic voltage/frequency scaling).
 * L3 cache governance: qcom,cdsp-cdsp-l3-gov (from atoll.dtsi)
 */

/* ================================================================
 * 7. CDSP Loading Mechanism
 *    Source: drivers/soc/qcom/qdsp6v2/cdsp-loader.c
 * ================================================================ */

/*
 * The CDSP is loaded via the "qcom,cdsp-loader" platform driver,
 * which uses subsystem_get("cdsp") / subsystem_put() to control
 * the PIL (Peripheral Image Loader) subsystem.
 *
 * The actual PAS authentication is performed by the generic
 * "qcom,pil-tz-generic" driver (not qcom_q6v5_pil.c which is
 * MBA/PBL-based for the modem).
 *
 * Loading sequence:
 *   1. cdsp-loader.c: subsystem_get("cdsp")
 *   2. pil-tz-generic: qcom_scm_pas_init_image(18, mdt_data, mdt_size)
 *   3. pil-tz-generic: Load segments via request_firmware("cdsp.bNN")
 *   4. pil-tz-generic: qcom_scm_pas_mem_setup(18, mem_phys, mem_size)
 *   5. pil-tz-generic: qcom_scm_pas_auth_and_reset(18)
 *   6. TrustZone verifies signature and releases CDSP from reset
 *   7. CDSP boots at 0x8ed00000 (QuRT init)
 *
 * Sysfs control: /sys/kernel/boot_cdsp/boot (write 1=boot, 0=unload)
 */

#define CDSP_SYSFS_BOOT_PATH          "/sys/kernel/boot_cdsp/boot"
#define CDSP_BOOT_CMD                 1
#define CDSP_UNLOAD_CMD               0

/* CDSP subsystem states (from cdsp-loader.c) */
#define CDSP_SUBSYS_DOWN              0
#define CDSP_SUBSYS_LOADED            1

/* ================================================================
 * 8. GLINK/SSR (Subsystem Restart) Interface
 *    Source: Binary strings, atoll.dtsi
 * ================================================================ */

/*
 * CDSP communicates SSR (Subsystem Restart) events via GLINK:
 *   qcom,cdsp_glink_ssr (from atoll.dtsi)
 *   "Cannot register SSR link notifications with %s@%s transport"
 *   "Cannot send SSR response (error: %d), it will be retried."
 *   CDSP:SSCTL SUBSYS_EVENT: %s
 *
 * QRTR (Qualcomm Router) node: qcom,cdsp_qrtr (from atoll.dtsi)
 */

/* ================================================================
 * 9. Memory Map (from cdsp.mdt program headers)
 * ================================================================ */

/*
 * CDSP physical memory layout (from readelf -l cdsp.mdt):
 *
 *   Segment  Phys Addr   Virt Addr   File Size  Mem Size   Flags
 *   -------  ----------  ----------  ---------  ---------  -----
 *   b02      0x8ed00000  0xfe000000  0x37fd4    0xad000    R E
 *   b03      0x8edad000  0xfe0ad000  0x19d9c    0x1a000    R E
 *   b04      0x8edc7000  0xc00c7000  0x002f0    0x01000    R E
 *   b05      0x8edc8000  0xc00c8000  0x2846a4   0x497000   RWE
 *   b06      0x8f25f000  0xc055f000  0x03ecc    0x04000    RW
 *   (b07)    0x8f263000  0xc0572000  0x00000    0x9d000    R
 *   b08      0x8f300000  0x01000000  0x53128    0xa6e000   RWE
 *   (b09)    0x8fd6e000  0xc060f000  0x00000    0x92000    R
 *   b10      0x8fe00000  0x74000000  0x0d614    0x42000    RWE
 *   (b11)    0x8fe42000  0x74042000  0x00000    0xcbe000   RWE
 *
 * Note: b00 and b01 are the hash and signature segments (NULL type).
 * Segments b07, b09, b11 have p_filesz=0 (BSS-only, zero-initialized).
 *
 * Hexagon virtual address windows observed:
 *   0xfe000000 — QuRT kernel/code
 *   0xc00c7000 — Shared memory / IPC
 *   0x01000000 — User PD / fastRPC compute
 *   0x74000000 — HVX/vector unit memory
 */

#define CDSP_VA_QURT_KERNEL           0xfe000000
#define CDSP_VA_SHARED_MEM            0xc00c7000
#define CDSP_VA_USER_PD               0x01000000
#define CDSP_VA_HVX                   0x74000000

#endif /* _CDSP_QMI_H_CLEANROOM_ */
