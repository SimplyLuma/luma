// SPDX-License-Identifier: ISC
// Upstream reference: Linux kernel ath10k qmi_wlfw_v01.h (ISC)
// Copyright (c) 2018 The Linux Foundation. All rights reserved.
// Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.
/*
 * qmi_wlan.h — Clean-room QMI WLAN Service (WLFW) definitions
 *
 * Derived from binary analysis of wlanmdsp.mbn (WCN3990 WLAN DSP firmware)
 * and the open-source Linux kernel ath10k driver (qmi_wlfw_v01.h).
 *
 * This header documents the QMI WLAN Firmware service protocol used between
 * the applications processor (host) and the WCN3990 WLAN DSP (target).
 *
 * Service ID: 0x45 (WLFW)
 * Version:    0x01
 * Transport:  QMI over QRTR (AF_QIPCRTR)
 *
 * IMPORTANT: This is REVIEWABLE DOCUMENTATION derived from binary analysis.
 * It is NOT a loadable replacement. The firmware is PAS-locked and signed
 * with Qualcomm test keys. Custom builds cannot be loaded on production
 * devices.
 *
 * Project: Luma phone (Realme 6 Pro, SM7125, codename reatoll)
 */

#ifndef __QMI_WLAN_H__
#define __QMI_WLAN_H__

#include <stdint.h>

/* ==========================================================================
 * Service Identity
 * ========================================================================== */

#define QMI_WLFW_SERVICE_ID_V01       0x45    /* WLFW service ID */
#define QMI_WLFW_SERVICE_VERS_V01     0x01    /* Service version */

/* Host client ID used by ath10k kernel driver */
#define QMI_WLFW_HOST_CLIENT_ID       0x4b4e454c  /* "KNEL" */

/* ==========================================================================
 * Message IDs — Requests (Host → Firmware)
 * ========================================================================== */

#define QMI_WLFW_IND_REGISTER_REQ_V01           0x0020
#define QMI_WLFW_WLAN_MODE_REQ_V01              0x0022
#define QMI_WLFW_WLAN_CFG_REQ_V01               0x0023
#define QMI_WLFW_CAP_REQ_V01                    0x0024
#define QMI_WLFW_BDF_DOWNLOAD_REQ_V01           0x0025
#define QMI_WLFW_CAL_REPORT_REQ_V01             0x0026
#define QMI_WLFW_CAL_DOWNLOAD_REQ_V01           0x0027
#define QMI_WLFW_CAL_UPDATE_REQ_V01             0x0029
#define QMI_WLFW_MSA_INFO_REQ_V01               0x002D
#define QMI_WLFW_MSA_READY_REQ_V01              0x002E
#define QMI_WLFW_INI_REQ_V01                    0x002F
#define QMI_WLFW_ATHDIAG_READ_REQ_V01           0x0030
#define QMI_WLFW_ATHDIAG_WRITE_REQ_V01          0x0031
#define QMI_WLFW_VBATT_REQ_V01                  0x0032
#define QMI_WLFW_MAC_ADDR_REQ_V01               0x0033
#define QMI_WLFW_HOST_CAP_REQ_V01               0x0034
#define QMI_WLFW_RESPOND_MEM_REQ_V01            0x0036
#define QMI_WLFW_REJUVENATE_ACK_REQ_V01         0x003A
#define QMI_WLFW_DYNAMIC_FEATURE_MASK_REQ_V01   0x003B
#define QMI_WLFW_M3_INFO_REQ_V01                0x003C

/* ==========================================================================
 * Message IDs — Responses (Firmware → Host)
 * ========================================================================== */

#define QMI_WLFW_IND_REGISTER_RESP_V01          0x0020
#define QMI_WLFW_WLAN_MODE_RESP_V01             0x0022
#define QMI_WLFW_WLAN_CFG_RESP_V01              0x0023
#define QMI_WLFW_CAP_RESP_V01                   0x0024
#define QMI_WLFW_BDF_DOWNLOAD_RESP_V01          0x0025
#define QMI_WLFW_CAL_REPORT_RESP_V01            0x0026
#define QMI_WLFW_CAL_DOWNLOAD_RESP_V01          0x0027
#define QMI_WLFW_CAL_UPDATE_RESP_V01            0x0029
#define QMI_WLFW_MSA_INFO_RESP_V01              0x002D
#define QMI_WLFW_MSA_READY_RESP_V01             0x002E
#define QMI_WLFW_INI_RESP_V01                   0x002F
#define QMI_WLFW_ATHDIAG_READ_RESP_V01          0x0030
#define QMI_WLFW_ATHDIAG_WRITE_RESP_V01         0x0031
#define QMI_WLFW_VBATT_RESP_V01                 0x0032
#define QMI_WLFW_MAC_ADDR_RESP_V01              0x0033
#define QMI_WLFW_HOST_CAP_RESP_V01              0x0034
#define QMI_WLFW_RESPOND_MEM_RESP_V01           0x0036
#define QMI_WLFW_REJUVENATE_ACK_RESP_V01        0x003A
#define QMI_WLFW_DYNAMIC_FEATURE_MASK_RESP_V01  0x003B
#define QMI_WLFW_M3_INFO_RESP_V01               0x003C

/* ==========================================================================
 * Message IDs — Indications (Firmware → Host, unsolicited)
 * ========================================================================== */

#define QMI_WLFW_FW_READY_IND_V01               0x0021  /* Firmware ready */
#define QMI_WLFW_INITIATE_CAL_DOWNLOAD_IND_V01  0x0028  /* Request cal download */
#define QMI_WLFW_INITIATE_CAL_UPDATE_IND_V01    0x002A  /* Request cal update */
#define QMI_WLFW_MSA_READY_IND_V01              0x002B  /* MSA ready */
#define QMI_WLFW_PIN_CONNECT_RESULT_IND_V01     0x002C  /* Pin connect result */
#define QMI_WLFW_REQUEST_MEM_IND_V01            0x0035  /* Request memory */
#define QMI_WLFW_MEM_READY_IND_V01              0x0037  /* Memory ready */
#define QMI_WLFW_FW_INIT_DONE_IND_V01           0x0038  /* FW init done */
#define QMI_WLFW_REJUVENATE_IND_V01             0x0039  /* Rejuvenation request */
#define QMI_WLFW_XO_CAL_IND_V01                 0x003D  /* XO calibration data */

/* ==========================================================================
 * Size Limits
 * ========================================================================== */

#define QMI_WLFW_MAX_MEM_REG_V01              2       /* Max memory regions */
#define QMI_WLFW_MAX_NUM_MEM_SEG_V01          16      /* Max memory segments */
#define QMI_WLFW_MAX_NUM_CAL_V01              5       /* Max cal files */
#define QMI_WLFW_MAX_DATA_SIZE_V01            6144    /* Max data payload */
#define QMI_WLFW_FUNCTION_NAME_LEN_V01        128     /* Max function name */
#define QMI_WLFW_MAX_NUM_CE_V01               12      /* Max CE pipes */
#define QMI_WLFW_MAX_TIMESTAMP_LEN_V01        32      /* Max timestamp len */
#define QMI_WLFW_MAX_ATHDIAG_DATA_SIZE_V01    6144    /* Max athdiag data */
#define QMI_WLFW_MAX_NUM_GPIO_V01             32      /* Max GPIOs */
#define QMI_WLFW_MAX_BUILD_ID_LEN_V01         128     /* Max build ID len */
#define QMI_WLFW_MAX_NUM_MEM_CFG_V01          2       /* Max mem configs */
#define QMI_WLFW_MAX_STR_LEN_V01              16      /* Max string len */
#define QMI_WLFW_MAX_NUM_SHADOW_REG_V01       24      /* Max shadow regs */
#define QMI_WLFW_MAC_ADDR_SIZE_V01            6       /* MAC address size */
#define QMI_WLFW_MAX_SHADOW_REG_V2            36      /* Max shadow regs v2 */
#define QMI_WLFW_MAX_NUM_SVC_V01              24      /* Max service configs */

/* ==========================================================================
 * Enumerations
 * ========================================================================== */

/* Driver operating modes */
enum qmi_wlfw_driver_mode {
	QMI_WLFW_MISSION_V01      = 0,  /* Normal operation */
	QMI_WLFW_FTM_V01          = 1,  /* Factory Test Mode */
	QMI_WLFW_EPPING_V01       = 2,  /* Endpoint ping */
	QMI_WLFW_WALTEST_V01      = 3,  /* WAL test */
	QMI_WLFW_OFF_V01          = 4,  /* WLAN off */
	QMI_WLFW_CCPM_V01         = 5,  /* CCPM mode */
	QMI_WLFW_QVIT_V01         = 6,  /* QVIT test */
	QMI_WLFW_CALIBRATION_V01  = 7,  /* Calibration mode */
};

/* Calibration temperature indices */
enum qmi_wlfw_cal_temp_id {
	QMI_WLFW_CAL_TEMP_IDX_0_V01 = 0,
	QMI_WLFW_CAL_TEMP_IDX_1_V01 = 1,
	QMI_WLFW_CAL_TEMP_IDX_2_V01 = 2,
	QMI_WLFW_CAL_TEMP_IDX_3_V01 = 3,
	QMI_WLFW_CAL_TEMP_IDX_4_V01 = 4,
};

/* CE pipe directions */
enum qmi_wlfw_pipedir {
	QMI_WLFW_PIPEDIR_NONE_V01  = 0,
	QMI_WLFW_PIPEDIR_IN_V01    = 1,  /* Target → Host */
	QMI_WLFW_PIPEDIR_OUT_V01   = 2,  /* Host → Target */
	QMI_WLFW_PIPEDIR_INOUT_V01 = 3,  /* Bidirectional */
};

/* Memory types */
enum qmi_wlfw_mem_type {
	QMI_WLFW_MEM_TYPE_MSA_V01 = 0,  /* Modem Shared Memory Area */
	QMI_WLFW_MEM_TYPE_DDR_V01 = 1,  /* DDR memory */
};

/* ==========================================================================
 * CE Attribute Flags
 * ========================================================================== */

#define QMI_WLFW_CE_ATTR_FLAGS_V01              0x00
#define QMI_WLFW_CE_ATTR_NO_SNOOP_V01           0x01
#define QMI_WLFW_CE_ATTR_BYTE_SWAP_DATA_V01     0x02
#define QMI_WLFW_CE_ATTR_SWIZZLE_DESCRIPTORS_V01 0x04
#define QMI_WLFW_CE_ATTR_DISABLE_INTR_V01       0x08
#define QMI_WLFW_CE_ATTR_ENABLE_POLL_V01        0x10

/* ==========================================================================
 * Firmware Status Bits (from IND_REGISTER_RESP)
 * ========================================================================== */

#define QMI_WLFW_ALREADY_REGISTERED_V01  (1ULL << 0)
#define QMI_WLFW_FW_READY_V01            (1ULL << 1)
#define QMI_WLFW_MSA_READY_V01           (1ULL << 2)
#define QMI_WLFW_MEM_READY_V01           (1ULL << 3)
#define QMI_WLFW_FW_INIT_DONE_V01        (1ULL << 4)

#define QMI_WLFW_FW_REJUVENATE_V01       (1ULL << 0)

/* ==========================================================================
 * Common Structures
 * ========================================================================== */

/* Standard QMI response — included in all response messages */
struct qmi_wlfw_response {
	uint32_t result;   /* 0 = SUCCESS, 1 = FAILURE */
	uint32_t error;    /* QMI error code if result == FAILURE */
};

/* CE target pipe configuration (20 bytes) */
struct qmi_wlfw_ce_tgt_pipe_cfg {
	uint32_t pipe_num;    /* CE pipe number (0-11) */
	uint32_t pipe_dir;    /* enum qmi_wlfw_pipedir */
	uint32_t nentries;    /* Number of ring entries */
	uint32_t nbytes_max;  /* Max bytes per transfer */
	uint32_t flags;       /* QMI_WLFW_CE_ATTR_* flags */
};

/* CE service-to-pipe configuration (12 bytes) */
struct qmi_wlfw_ce_svc_pipe_cfg {
	uint32_t service_id;  /* HTC service ID */
	uint32_t pipe_dir;    /* enum qmi_wlfw_pipedir */
	uint32_t pipe_num;    /* CE pipe number */
};

/* Shadow register configuration (4 bytes) */
struct qmi_wlfw_shadow_reg_cfg {
	uint16_t id;          /* CE pipe ID */
	uint16_t offset;      /* Register offset (0x3C=SRC, 0x40=DST) */
};

/* Shadow register v2 configuration (4 bytes) */
struct qmi_wlfw_shadow_reg_v2_cfg {
	uint32_t addr;        /* Register address */
};

/* Memory region info (16 bytes) */
struct qmi_wlfw_memory_region_info {
	uint64_t region_addr; /* Physical address */
	uint32_t size;        /* Region size */
	uint8_t  secure_flag; /* 1 = secure (TrustZone), 0 = non-secure */
};

/* Memory configuration entry */
struct qmi_wlfw_mem_cfg {
	uint64_t offset;      /* Offset within region */
	uint32_t size;        /* Size */
	uint8_t  secure_flag; /* Secure flag */
};

/* Memory segment request */
struct qmi_wlfw_mem_seg {
	uint32_t size;        /* Segment size */
	uint32_t type;        /* enum qmi_wlfw_mem_type */
	uint32_t mem_cfg_len; /* Number of mem_cfg entries */
	struct qmi_wlfw_mem_cfg mem_cfg[QMI_WLFW_MAX_NUM_MEM_CFG_V01];
};

/* Memory segment response */
struct qmi_wlfw_mem_seg_resp {
	uint64_t addr;        /* Allocated physical address */
	uint32_t size;        /* Segment size */
	uint32_t type;        /* enum qmi_wlfw_mem_type */
};

/* RF chip info */
struct qmi_wlfw_rf_chip_info {
	uint32_t chip_id;
	uint32_t chip_family;
};

/* RF board info */
struct qmi_wlfw_rf_board_info {
	uint32_t board_id;
};

/* SoC info */
struct qmi_wlfw_soc_info {
	uint32_t soc_id;
};

/* Firmware version info */
struct qmi_wlfw_fw_version_info {
	uint32_t fw_version;
	char     fw_build_timestamp[QMI_WLFW_MAX_TIMESTAMP_LEN_V01 + 1];
};

/* ==========================================================================
 * Message Structures — Requests
 * ========================================================================== */

/* QMI_WLFW_IND_REGISTER_REQ_V01 (0x0020) — Max 50 bytes
 * Registers which indications the host wants to receive.
 * Each field is optional (preceded by a validity flag in TLV encoding).
 */
struct qmi_wlfw_ind_register_req {
	uint8_t  fw_ready_enable_valid;
	uint8_t  fw_ready_enable;
	uint8_t  initiate_cal_download_enable_valid;
	uint8_t  initiate_cal_download_enable;
	uint8_t  initiate_cal_update_enable_valid;
	uint8_t  initiate_cal_update_enable;
	uint8_t  msa_ready_enable_valid;
	uint8_t  msa_ready_enable;
	uint8_t  pin_connect_result_enable_valid;
	uint8_t  pin_connect_result_enable;
	uint8_t  client_id_valid;
	uint32_t client_id;                    /* 0x4b4e454c ("KNEL") */
	uint8_t  request_mem_enable_valid;
	uint8_t  request_mem_enable;
	uint8_t  mem_ready_enable_valid;
	uint8_t  mem_ready_enable;
	uint8_t  fw_init_done_enable_valid;
	uint8_t  fw_init_done_enable;
	uint8_t  rejuvenate_enable_valid;
	uint32_t rejuvenate_enable;
	uint8_t  xo_cal_enable_valid;
	uint8_t  xo_cal_enable;
};

/* QMI_WLFW_WLAN_MODE_REQ_V01 (0x0022) — Max 11 bytes
 * Sets the WLAN operating mode.
 */
struct qmi_wlfw_wlan_mode_req {
	uint32_t mode;         /* enum qmi_wlfw_driver_mode */
	uint8_t  hw_debug_valid;
	uint8_t  hw_debug;
};

/* QMI_WLFW_WLAN_CFG_REQ_V01 (0x0023) — Max 803 bytes
 * Configures CE pipes, service mappings, and shadow registers.
 */
struct qmi_wlfw_wlan_cfg_req {
	uint8_t  host_version_valid;
	char     host_version[QMI_WLFW_MAX_STR_LEN_V01 + 1];
	uint8_t  tgt_cfg_valid;
	uint32_t tgt_cfg_len;
	struct qmi_wlfw_ce_tgt_pipe_cfg tgt_cfg[QMI_WLFW_MAX_NUM_CE_V01];
	uint8_t  svc_cfg_valid;
	uint32_t svc_cfg_len;
	struct qmi_wlfw_ce_svc_pipe_cfg svc_cfg[QMI_WLFW_MAX_NUM_SVC_V01];
	uint8_t  shadow_reg_valid;
	uint32_t shadow_reg_len;
	struct qmi_wlfw_shadow_reg_cfg shadow_reg[QMI_WLFW_MAX_NUM_SHADOW_REG_V01];
	uint8_t  shadow_reg_v2_valid;
	uint32_t shadow_reg_v2_len;
	struct qmi_wlfw_shadow_reg_v2_cfg shadow_reg_v2[QMI_WLFW_MAX_SHADOW_REG_V2];
};

/* QMI_WLFW_BDF_DOWNLOAD_REQ_V01 (0x0025) — Max 6182 bytes
 * Downloads board data file (board-2.bin) in 6144-byte segments.
 */
struct qmi_wlfw_bdf_download_req {
	uint8_t  valid;              /* Always 1 */
	uint8_t  file_id_valid;
	uint32_t file_id;            /* enum qmi_wlfw_cal_temp_id */
	uint8_t  total_size_valid;
	uint32_t total_size;         /* Total file size */
	uint8_t  seg_id_valid;
	uint32_t seg_id;             /* Segment ID (0, 1, 2, ...) */
	uint8_t  data_valid;
	uint32_t data_len;           /* Bytes in this segment (max 6144) */
	uint8_t  data[QMI_WLFW_MAX_DATA_SIZE_V01];
	uint8_t  end_valid;
	uint8_t  end;                /* 1 = last segment */
	uint8_t  bdf_type_valid;
	uint8_t  bdf_type;
};

/* QMI_WLFW_CAL_REPORT_REQ_V01 (0x0026) — Max 28 bytes
 * Reports which calibration files have been downloaded.
 */
struct qmi_wlfw_cal_report_req {
	uint32_t meta_data_len;
	uint32_t meta_data[QMI_WLFW_MAX_NUM_CAL_V01]; /* cal temp IDs */
	uint8_t  xo_cal_data_valid;
	uint8_t  xo_cal_data;
};

/* QMI_WLFW_MSA_INFO_REQ_V01 (0x002D) — Max 18 bytes
 * Host provides MSA physical address to firmware.
 */
struct qmi_wlfw_msa_info_req {
	uint64_t msa_addr;   /* Physical address of MSA region */
	uint32_t size;       /* Size of MSA region */
};

/* QMI_WLFW_INI_REQ_V01 (0x002F) — Max 4 bytes
 * Sets firmware log mode.
 */
struct qmi_wlfw_ini_req {
	uint8_t enablefwlog_valid;
	uint8_t enablefwlog;   /* 0 = DIAG, 1 = CE */
};

/* QMI_WLFW_ATHDIAG_READ_REQ_V01 (0x0030) — Max 21 bytes
 * Reads diagnostic memory from firmware.
 */
struct qmi_wlfw_athdiag_read_req {
	uint32_t offset;
	uint32_t mem_type;
	uint32_t data_len;
};

/* QMI_WLFW_ATHDIAG_WRITE_REQ_V01 (0x0031) — Max 6163 bytes
 * Writes diagnostic memory to firmware.
 */
struct qmi_wlfw_athdiag_write_req {
	uint32_t offset;
	uint32_t mem_type;
	uint32_t data_len;
	uint8_t  data[QMI_WLFW_MAX_ATHDIAG_DATA_SIZE_V01];
};

/* QMI_WLFW_VBATT_REQ_V01 (0x0032) — Max 11 bytes
 * Reports battery voltage to firmware.
 */
struct qmi_wlfw_vbatt_req {
	uint64_t voltage_uv;   /* Voltage in microvolts */
};

/* QMI_WLFW_MAC_ADDR_REQ_V01 (0x0033) — Max 9 bytes
 * Provides MAC address to firmware.
 */
struct qmi_wlfw_mac_addr_req {
	uint8_t mac_addr_valid;
	uint8_t mac_addr[QMI_WLFW_MAC_ADDR_SIZE_V01];
};

/* QMI_WLFW_HOST_CAP_REQ_V01 (0x0034) — Max 189 bytes
 * Host reports its capabilities to firmware.
 */
struct qmi_wlfw_host_cap_req {
	uint8_t  daemon_support_valid;
	uint32_t daemon_support;
	uint8_t  wake_msi_valid;
	uint32_t wake_msi;
	uint8_t  gpios_valid;
	uint32_t gpios_len;
	uint32_t gpios[QMI_WLFW_MAX_NUM_GPIO_V01];
	uint8_t  nm_modem_valid;
	uint8_t  nm_modem;
	uint8_t  bdf_support_valid;
	uint8_t  bdf_support;
	uint8_t  bdf_cache_support_valid;
	uint8_t  bdf_cache_support;
	uint8_t  m3_support_valid;
	uint8_t  m3_support;
	uint8_t  m3_cache_support_valid;
	uint8_t  m3_cache_support;
	uint8_t  cal_filesys_support_valid;
	uint8_t  cal_filesys_support;
	uint8_t  cal_cache_support_valid;
	uint8_t  cal_cache_support;
	uint8_t  cal_done_valid;
	uint8_t  cal_done;
	uint8_t  mem_bucket_valid;
	uint32_t mem_bucket;
	uint8_t  mem_cfg_mode_valid;
	uint8_t  mem_cfg_mode;
};

/* QMI_WLFW_RESPOND_MEM_REQ_V01 (0x0036) — Max 260 bytes
 * Host responds with allocated memory segment addresses.
 */
struct qmi_wlfw_respond_mem_req {
	uint32_t mem_seg_len;
	struct qmi_wlfw_mem_seg_resp mem_seg[QMI_WLFW_MAX_NUM_MEM_SEG_V01];
};

/* QMI_WLFW_DYNAMIC_FEATURE_MASK_REQ_V01 (0x003B) — Max 11 bytes */
struct qmi_wlfw_dynamic_feature_mask_req {
	uint8_t  mask_valid;
	uint64_t mask;
};

/* QMI_WLFW_M3_INFO_REQ_V01 (0x003C) — Max 18 bytes */
struct qmi_wlfw_m3_info_req {
	uint64_t addr;
	uint32_t size;
};

/* ==========================================================================
 * Message Structures — Responses
 * ========================================================================== */

/* QMI_WLFW_IND_REGISTER_RESP_V01 (0x0020) — Max 18 bytes */
struct qmi_wlfw_ind_register_resp {
	struct qmi_wlfw_response resp;
	uint8_t  fw_status_valid;
	uint64_t fw_status;       /* QMI_WLFW_*_V01 bitmask */
};

/* Generic empty response (most responses are just the result TLV) */
struct qmi_wlfw_empty_resp {
	struct qmi_wlfw_response resp;
};

/* QMI_WLFW_CAP_RESP_V01 (0x0024) — Max 207 bytes
 * Returns firmware and hardware capabilities.
 */
struct qmi_wlfw_cap_resp {
	struct qmi_wlfw_response resp;
	uint8_t chip_info_valid;
	struct qmi_wlfw_rf_chip_info chip_info;
	uint8_t board_info_valid;
	struct qmi_wlfw_rf_board_info board_info;
	uint8_t soc_info_valid;
	struct qmi_wlfw_soc_info soc_info;
	uint8_t fw_version_info_valid;
	struct qmi_wlfw_fw_version_info fw_version_info;
	uint8_t fw_build_id_valid;
	char    fw_build_id[QMI_WLFW_MAX_BUILD_ID_LEN_V01 + 1];
	uint8_t num_macs_valid;
	uint8_t num_macs;
};

/* QMI_WLFW_MSA_INFO_RESP_V01 (0x002D) — Max 37 bytes
 * Firmware returns memory region requirements.
 */
struct qmi_wlfw_msa_info_resp {
	struct qmi_wlfw_response resp;
	uint32_t mem_region_info_len;
	struct qmi_wlfw_memory_region_info
		mem_region_info[QMI_WLFW_MAX_MEM_REG_V01];
};

/* QMI_WLFW_ATHDIAG_READ_RESP_V01 (0x0030) — Max 6156 bytes */
struct qmi_wlfw_athdiag_read_resp {
	struct qmi_wlfw_response resp;
	uint8_t  data_valid;
	uint32_t data_len;
	uint8_t  data[QMI_WLFW_MAX_ATHDIAG_DATA_SIZE_V01];
};

/* QMI_WLFW_DYNAMIC_FEATURE_MASK_RESP_V01 (0x003B) — Max 29 bytes */
struct qmi_wlfw_dynamic_feature_mask_resp {
	struct qmi_wlfw_response resp;
	uint8_t  prev_mask_valid;
	uint64_t prev_mask;
	uint8_t  curr_mask_valid;
	uint64_t curr_mask;
};

/* QMI_WLFW_CAL_UPDATE_RESP_V01 (0x0029) — Max 6181 bytes
 * Firmware returns calibration data.
 */
struct qmi_wlfw_cal_update_resp {
	struct qmi_wlfw_response resp;
	uint8_t  file_id_valid;
	uint32_t file_id;
	uint8_t  total_size_valid;
	uint32_t total_size;
	uint8_t  seg_id_valid;
	uint32_t seg_id;
	uint8_t  data_valid;
	uint32_t data_len;
	uint8_t  data[QMI_WLFW_MAX_DATA_SIZE_V01];
	uint8_t  end_valid;
	uint8_t  end;
};

/* ==========================================================================
 * Message Structures — Indications
 * ========================================================================== */

/* QMI_WLFW_FW_READY_IND_V01 (0x0021) — Max 0 bytes
 * Firmware is ready. Triggers ath10k_core_register() on host.
 * No payload.
 */

/* QMI_WLFW_MSA_READY_IND_V01 (0x002B) — Max 0 bytes
 * MSA is ready. Triggers board data download on host.
 * No payload.
 */

/* QMI_WLFW_INITIATE_CAL_DOWNLOAD_IND_V01 (0x0028) — Max 7 bytes */
struct qmi_wlfw_initiate_cal_download_ind {
	uint32_t cal_id;   /* enum qmi_wlfw_cal_temp_id */
};

/* QMI_WLFW_INITIATE_CAL_UPDATE_IND_V01 (0x002A) — Max 14 bytes */
struct qmi_wlfw_initiate_cal_update_ind {
	uint32_t cal_id;      /* enum qmi_wlfw_cal_temp_id */
	uint32_t total_size;
};

/* QMI_WLFW_PIN_CONNECT_RESULT_IND_V01 (0x002C) — Max 21 bytes */
struct qmi_wlfw_pin_connect_result_ind {
	uint8_t  pwr_pin_result_valid;
	uint32_t pwr_pin_result;
	uint8_t  phy_io_pin_result_valid;
	uint32_t phy_io_pin_result;
	uint8_t  rf_pin_result_valid;
	uint32_t rf_pin_result;
};

/* QMI_WLFW_REQUEST_MEM_IND_V01 (0x0035) — Max 564 bytes
 * Firmware requests the host to allocate memory segments.
 */
struct qmi_wlfw_request_mem_ind {
	uint32_t mem_seg_len;
	struct qmi_wlfw_mem_seg mem_seg[QMI_WLFW_MAX_NUM_MEM_SEG_V01];
};

/* QMI_WLFW_REJUVENATE_IND_V01 (0x0039) — Max 144 bytes
 * Firmware requests rejuvenation (restart) due to an error.
 */
struct qmi_wlfw_rejuvenate_ind {
	uint8_t  cause_for_rejuvenation_valid;
	uint8_t  cause_for_rejuvenation;
	uint8_t  requesting_sub_system_valid;
	uint8_t  requesting_sub_system;
	uint8_t  line_number_valid;
	uint16_t line_number;
	uint8_t  function_name_valid;
	char     function_name[QMI_WLFW_FUNCTION_NAME_LEN_V01 + 1];
};

/* QMI_WLFW_XO_CAL_IND_V01 (0x003D) — Max 4 bytes */
struct qmi_wlfw_xo_cal_ind {
	uint8_t xo_cal_data;
};

/* ==========================================================================
 * Boot Sequence Message Flow (reference)
 * ========================================================================== */

/*
 * 1. Host → IND_REGISTER_REQ (0x0020)     Register for indications
 * 2. Host → HOST_CAP_REQ (0x0034)          Report host capabilities
 * 3. Host → MSA_INFO_REQ (0x002D)          Provide MSA address
 * 4. Host → MSA_READY_REQ (0x002E)         MSA memory ready
 * 5. Host → CAP_REQ (0x0024)               Query capabilities
 * 6. FW   → MSA_READY_IND (0x002B)         Firmware MSA ready
 * 7. Host → BDF_DOWNLOAD_REQ (0x0025)      Download board-2.bin (segments)
 * 8. Host → CAL_REPORT_REQ (0x0026)        Report calibration data
 * 9. FW   → FW_READY_IND (0x0021)          ★ Firmware ready!
 *10. Host → WLAN_CFG_REQ (0x0023)          Configure CE pipes
 *11. Host → WLAN_MODE_REQ (0x0022)         Set mission mode
 *12.      (WMI/HTT communication begins over CE pipes)
 */

#endif /* __QMI_WLAN_H__ */
