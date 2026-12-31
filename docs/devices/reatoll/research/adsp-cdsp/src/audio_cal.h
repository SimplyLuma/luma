// SPDX-License-Identifier: GPL-2.0-only
/*
 * audio_cal.h — Clean-room audio calibration data structures
 *
 * Target: Realme 6 Pro (SM7125, codename "reatoll"/"atoll")
 * Source: Derived from vendor kernel UAPI header:
 *         techpack/audio/4.0/include/uapi/linux/msm_audio_calibration.h
 *
 * CLASSIFICATION: Clean-room documentation. All structures here are
 * derived from the public kernel UAPI header (GPL-2.0 licensed).
 * This is NOT Qualcomm confidential material.
 *
 * These structures define the ioctl interface between AP userspace
 * and the kernel audio calibration driver, which in turn communicates
 * with the ADSP via APR (Audio Process Request) packets.
 */

#ifndef _AUDIO_CAL_H_CLEANROOM_
#define _AUDIO_CAL_H_CLEANROOM_

#include <stdint.h>
#include <sys/ioctl.h>

/* ================================================================
 * 1. IOCTL Interface
 * ================================================================ */

#define CAL_IOCTL_MAGIC  'a'

#define AUDIO_ALLOCATE_CALIBRATION   _IOWR(CAL_IOCTL_MAGIC, 200, void *)
#define AUDIO_DEALLOCATE_CALIBRATION _IOWR(CAL_IOCTL_MAGIC, 201, void *)
#define AUDIO_PREPARE_CALIBRATION    _IOWR(CAL_IOCTL_MAGIC, 202, void *)
#define AUDIO_SET_CALIBRATION        _IOWR(CAL_IOCTL_MAGIC, 203, void *)
#define AUDIO_GET_CALIBRATION        _IOWR(CAL_IOCTL_MAGIC, 204, void *)
#define AUDIO_POST_CALIBRATION       _IOWR(CAL_IOCTL_MAGIC, 205, void *)

/* Real-Time Audio Calibration (RTAC) */
#define AUDIO_GET_RTAC_ADM_INFO      _IOR(CAL_IOCTL_MAGIC, 207, void *)
#define AUDIO_GET_RTAC_VOICE_INFO    _IOR(CAL_IOCTL_MAGIC, 208, void *)
#define AUDIO_GET_RTAC_ADM_CAL       _IOWR(CAL_IOCTL_MAGIC, 209, void *)
#define AUDIO_SET_RTAC_ADM_CAL       _IOWR(CAL_IOCTL_MAGIC, 210, void *)
#define AUDIO_GET_RTAC_ASM_CAL       _IOWR(CAL_IOCTL_MAGIC, 211, void *)
#define AUDIO_SET_RTAC_ASM_CAL       _IOWR(CAL_IOCTL_MAGIC, 212, void *)
#define AUDIO_GET_RTAC_CVS_CAL       _IOWR(CAL_IOCTL_MAGIC, 213, void *)
#define AUDIO_SET_RTAC_CVS_CAL       _IOWR(CAL_IOCTL_MAGIC, 214, void *)
#define AUDIO_GET_RTAC_CVP_CAL       _IOWR(CAL_IOCTL_MAGIC, 215, void *)
#define AUDIO_SET_RTAC_CVP_CAL       _IOWR(CAL_IOCTL_MAGIC, 216, void *)
#define AUDIO_GET_RTAC_AFE_CAL       _IOWR(CAL_IOCTL_MAGIC, 217, void *)
#define AUDIO_SET_RTAC_AFE_CAL       _IOWR(CAL_IOCTL_MAGIC, 218, void *)

#define MAX_IOCTL_CMD_SIZE           512

/* ================================================================
 * 2. Calibration Types
 * ================================================================ */

enum audio_cal_type {
    /* Voice (CVP/CVS) calibration types */
    CVP_VOC_RX_TOPOLOGY_CAL_TYPE = 0,
    CVP_VOC_TX_TOPOLOGY_CAL_TYPE,
    CVP_VOCPROC_STATIC_CAL_TYPE,
    CVP_VOCPROC_DYNAMIC_CAL_TYPE,
    CVS_VOCSTRM_STATIC_CAL_TYPE,
    CVP_VOCDEV_CFG_CAL_TYPE,
    CVP_VOCPROC_STATIC_COL_CAL_TYPE,
    CVP_VOCPROC_DYNAMIC_COL_CAL_TYPE,
    CVS_VOCSTRM_STATIC_COL_CAL_TYPE,

    /* Audio Device Manager (ADM) calibration types */
    ADM_TOPOLOGY_CAL_TYPE,
    ADM_CUST_TOPOLOGY_CAL_TYPE,
    ADM_AUDPROC_CAL_TYPE,
    ADM_AUDVOL_CAL_TYPE,

    /* Audio Stream Manager (ASM) calibration types */
    ASM_TOPOLOGY_CAL_TYPE,
    ASM_CUST_TOPOLOGY_CAL_TYPE,
    ASM_AUDSTRM_CAL_TYPE,

    /* Audio Front End (AFE) calibration types */
    AFE_COMMON_RX_CAL_TYPE,
    AFE_COMMON_TX_CAL_TYPE,
    AFE_ANC_CAL_TYPE,
    AFE_AANC_CAL_TYPE,
    AFE_FB_SPKR_PROT_CAL_TYPE,
    AFE_HW_DELAY_CAL_TYPE,
    AFE_SIDETONE_CAL_TYPE,
    AFE_TOPOLOGY_CAL_TYPE,
    AFE_CUST_TOPOLOGY_CAL_TYPE,

    /* Listen Sound Model (LSM) calibration types */
    LSM_CUST_TOPOLOGY_CAL_TYPE,
    LSM_TOPOLOGY_CAL_TYPE,
    LSM_CAL_TYPE,

    /* RTAC info types */
    ADM_RTAC_INFO_CAL_TYPE,
    VOICE_RTAC_INFO_CAL_TYPE,
    ADM_RTAC_APR_CAL_TYPE,
    ASM_RTAC_APR_CAL_TYPE,
    VOICE_RTAC_APR_CAL_TYPE,

    /* Miscellaneous */
    MAD_CAL_TYPE,
    ULP_AFE_CAL_TYPE,
    ULP_LSM_CAL_TYPE,
    DTS_EAGLE_CAL_TYPE,
    AUDIO_CORE_METAINFO_CAL_TYPE,
    SRS_TRUMEDIA_CAL_TYPE,
    CORE_CUSTOM_TOPOLOGIES_CAL_TYPE,
    ADM_RTAC_AUDVOL_CAL_TYPE,
    ULP_LSM_TOPOLOGY_ID_CAL_TYPE,
    AFE_FB_SPKR_PROT_TH_VI_CAL_TYPE,
    AFE_FB_SPKR_PROT_EX_VI_CAL_TYPE,
    AFE_SIDETONE_IIR_CAL_TYPE,
    AFE_LSM_TOPOLOGY_CAL_TYPE,
    AFE_LSM_TX_CAL_TYPE,
    ADM_LSM_TOPOLOGY_CAL_TYPE,
    ADM_LSM_AUDPROC_CAL_TYPE,
    ADM_LSM_AUDPROC_PERSISTENT_CAL_TYPE,
    ADM_AUDPROC_PERSISTENT_CAL_TYPE,

    MAX_CAL_TYPES
};

/* ================================================================
 * 3. Common Header Structures
 * ================================================================ */

struct audio_cal_header {
    int32_t data_size;      /* Total size of calibration data */
    int32_t version;        /* Version of the calibration data */
    int32_t cal_type;       /* enum audio_cal_type */
    int32_t cal_type_size;  /* Size of the cal_type specific structure */
};

struct audio_cal_type_header {
    int32_t version;
    int32_t buffer_number;
};

struct audio_cal_data {
    int32_t cal_size;       /* Size of cal data at mem_handle or vaddr */
    int32_t mem_handle;     /* Shared memory handle (if used) */
};

/* ================================================================
 * 4. Generic Calibration Structures (ALLOC/DEALLOC/PREPARE/POST)
 * ================================================================ */

struct audio_cal_type_alloc {
    struct audio_cal_type_header cal_hdr;
    struct audio_cal_data        cal_data;
};

struct audio_cal_alloc {
    struct audio_cal_header      hdr;
    struct audio_cal_type_alloc  cal_type;
};

struct audio_cal_type_dealloc {
    struct audio_cal_type_header cal_hdr;
    struct audio_cal_data        cal_data;
};

struct audio_cal_dealloc {
    struct audio_cal_header      hdr;
    struct audio_cal_type_dealloc cal_type;
};

struct audio_cal_type_prepare {
    struct audio_cal_type_header cal_hdr;
    struct audio_cal_data        cal_data;
};

struct audio_cal_prepare {
    struct audio_cal_header      hdr;
    struct audio_cal_type_prepare cal_type;
};

struct audio_cal_type_post {
    struct audio_cal_type_header cal_hdr;
    struct audio_cal_data        cal_data;
};

struct audio_cal_post {
    struct audio_cal_header      hdr;
    struct audio_cal_type_post   cal_type;
};

struct audio_cal_type_basic {
    struct audio_cal_type_header cal_hdr;
    struct audio_cal_data        cal_data;
};

struct audio_cal_basic {
    struct audio_cal_header      hdr;
    struct audio_cal_type_basic  cal_type;
};

/* ================================================================
 * 5. Calibration Info Structures (per-service)
 * ================================================================ */

/* Path types */
enum {
    RX_DEVICE,
    TX_DEVICE,
    MAX_PATH_TYPE
};

/* ADM topology info */
struct audio_cal_info_adm_top {
    int32_t topology;
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t app_type;
    int32_t sample_rate;
};

/* ADM audio processing info */
struct audio_cal_info_audproc {
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t app_type;
    int32_t sample_rate;
};

/* ADM audio volume info */
struct audio_cal_info_audvol {
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t app_type;
    int32_t vol_index;
};

/* AFE common info */
struct audio_cal_info_afe {
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t sample_rate;
};

/* AFE topology info */
struct audio_cal_info_afe_top {
    int32_t topology;
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t sample_rate;
};

/* ASM topology info */
struct audio_cal_info_asm_top {
    int32_t topology;
    int32_t app_type;
};

/* ASM audio stream info */
struct audio_cal_info_audstrm {
    int32_t app_type;
};

/* AANC (Adaptive ANC) info */
struct audio_cal_info_aanc {
    int32_t acdb_id;
};

/* Hardware delay info */
#define MAX_HW_DELAY_ENTRIES  25

struct audio_cal_hw_delay_entry {
    uint32_t sample_rate;
    uint32_t delay_usec;
};

struct audio_cal_hw_delay_data {
    uint32_t num_entries;
    struct audio_cal_hw_delay_entry entry[MAX_HW_DELAY_ENTRIES];
};

struct audio_cal_info_hw_delay {
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t property_type;
    struct audio_cal_hw_delay_data data;
};

/* Speaker protection */
enum msm_spkr_prot_states {
    MSM_SPKR_PROT_CALIBRATED,
    MSM_SPKR_PROT_CALIBRATION_IN_PROGRESS,
    MSM_SPKR_PROT_DISABLED,
    MSM_SPKR_PROT_NOT_CALIBRATED,
    MSM_SPKR_PROT_PRE_CALIBRATED,
    MSM_SPKR_PROT_IN_FTM_MODE,
    MSM_SPKR_PROT_IN_V_VALI_MODE
};

enum msm_spkr_count {
    SP_V2_SPKR_1,
    SP_V2_SPKR_2,
    SP_V2_NUM_MAX_SPKRS
};

struct audio_cal_info_spk_prot_cfg {
    int32_t  r0[SP_V2_NUM_MAX_SPKRS];
    int32_t  t0[SP_V2_NUM_MAX_SPKRS];
    uint32_t quick_calib_flag;
    uint32_t mode;         /* 0=Start spk prot, 1=Start calib, 2=Disable */
    uint32_t sp_version;
    int32_t  limiter_th[SP_V2_NUM_MAX_SPKRS];
};

/* Sidetone info */
struct audio_cal_info_sidetone {
    uint16_t enable;
    uint16_t gain;
    int32_t  tx_acdb_id;
    int32_t  rx_acdb_id;
    int32_t  mid;          /* Module ID */
    int32_t  pid;          /* Parameter ID */
};

#define MAX_SIDETONE_IIR_DATA_SIZE  224
#define MAX_NO_IIR_FILTER_STAGE     10

struct audio_cal_info_sidetone_iir {
    uint16_t iir_enable;
    uint16_t num_biquad_stages;
    uint16_t pregain;
    int32_t  tx_acdb_id;
    int32_t  rx_acdb_id;
    int32_t  mid;
    int32_t  pid;
    uint8_t  iir_config[MAX_SIDETONE_IIR_DATA_SIZE];
};

/* LSM (Listen Sound Model) info */
struct audio_cal_info_lsm_top {
    int32_t topology;
    int32_t acdb_id;
    int32_t app_type;
};

struct audio_cal_info_lsm {
    int32_t acdb_id;
    int32_t path;          /* RX_DEVICE or TX_DEVICE */
    int32_t app_type;
};

/* ================================================================
 * 6. Voice Calibration Info Structures
 * ================================================================ */

#define VSS_NUM_CHANNELS_MAX  32
#define MAX_VOICE_COLUMNS     20

struct audio_cal_info_voc_top {
    int32_t  topology;
    int32_t  acdb_id;
    uint32_t num_channels;
    uint8_t  channel_mapping[VSS_NUM_CHANNELS_MAX];
};

struct audio_cal_info_vocproc {
    int32_t tx_acdb_id;
    int32_t rx_acdb_id;
    int32_t tx_sample_rate;
    int32_t rx_sample_rate;
};

enum {
    DEFAULT_FEATURE_SET,
    VOL_BOOST_FEATURE_SET,
};

struct audio_cal_info_vocvol {
    int32_t tx_acdb_id;
    int32_t rx_acdb_id;
    int32_t feature_set;   /* DEFAULT_ or VOL_BOOST_FEATURE_SET */
};

struct audio_cal_info_vocdev_cfg {
    int32_t tx_acdb_id;
    int32_t rx_acdb_id;
};

/* Voice column data (for network-specific calibration) */
union audio_cal_col_na {
    uint8_t  val8;
    uint16_t val16;
    uint32_t val32;
    uint64_t val64;
} __attribute__((packed));

struct audio_cal_col {
    uint32_t id;
    uint32_t type;
    union audio_cal_col_na na_value;
} __attribute__((packed));

struct audio_cal_col_data {
    uint32_t num_columns;
    struct audio_cal_col column[MAX_VOICE_COLUMNS];
} __attribute__((packed));

struct audio_cal_info_voc_col {
    int32_t table_id;
    int32_t tx_acdb_id;
    int32_t rx_acdb_id;
    struct audio_cal_col_data data;
};

/* ================================================================
 * 7. Speaker Protection Calibration Structures
 * ================================================================ */

struct audio_cal_info_sp_th_vi_ftm_cfg {
    uint32_t mode;         /* 0=normal, 1=calibration, 2=FTM */
    uint32_t wait_time[SP_V2_NUM_MAX_SPKRS];
    uint32_t ftm_time[SP_V2_NUM_MAX_SPKRS];
};

struct audio_cal_info_sp_th_vi_v_vali_cfg {
    uint32_t mode;         /* 0=normal, 1=cal, 2=FTM, 3=V-validation */
    uint32_t wait_time[SP_V2_NUM_MAX_SPKRS];
    uint32_t vali_time[SP_V2_NUM_MAX_SPKRS];
};

struct audio_cal_info_sp_ex_vi_ftm_cfg {
    uint32_t wait_time[SP_V2_NUM_MAX_SPKRS];
    uint32_t ftm_time[SP_V2_NUM_MAX_SPKRS];
    uint32_t mode;         /* 0=normal, 2=FTM */
};

struct audio_cal_info_sp_ex_vi_param {
    int32_t freq_q20[SP_V2_NUM_MAX_SPKRS];
    int32_t resis_q24[SP_V2_NUM_MAX_SPKRS];
    int32_t qmct_q24[SP_V2_NUM_MAX_SPKRS];
    int32_t status[SP_V2_NUM_MAX_SPKRS];
};

struct audio_cal_info_sp_th_vi_param {
    uint32_t mode;
    int32_t  r_dc_q24[SP_V2_NUM_MAX_SPKRS];
    int32_t  temp_q22[SP_V2_NUM_MAX_SPKRS];
    int32_t  status[SP_V2_NUM_MAX_SPKRS];
};

struct audio_cal_info_sp_th_vi_v_vali_param {
    uint32_t mode;
    uint32_t vrms_q24[SP_V2_NUM_MAX_SPKRS];
    int32_t  status[SP_V2_NUM_MAX_SPKRS];
};

struct audio_cal_info_msm_spk_prot_status {
    int32_t r0[SP_V2_NUM_MAX_SPKRS];
    int32_t status;
};

/* ================================================================
 * 8. Core Meta Info
 * ================================================================ */

struct audio_cal_info_metainfo {
    uint32_t nKey;
};

/* ================================================================
 * 9. Complete Calibration Message Wrappers
 *    (header + type header + data + info)
 * ================================================================ */

#define AUDIO_CAL_MSG_WRAPPER(name, info_struct) \
    struct audio_cal_type_##name { \
        struct audio_cal_type_header cal_hdr; \
        struct audio_cal_data        cal_data; \
        info_struct                  cal_info; \
    }; \
    struct audio_cal_##name { \
        struct audio_cal_header      hdr; \
        struct audio_cal_type_##name cal_type; \
    }

AUDIO_CAL_MSG_WRAPPER(adm_top,       struct audio_cal_info_adm_top);
AUDIO_CAL_MSG_WRAPPER(audproc,       struct audio_cal_info_audproc);
AUDIO_CAL_MSG_WRAPPER(audvol,        struct audio_cal_info_audvol);
AUDIO_CAL_MSG_WRAPPER(asm_top,       struct audio_cal_info_asm_top);
AUDIO_CAL_MSG_WRAPPER(audstrm,       struct audio_cal_info_audstrm);
AUDIO_CAL_MSG_WRAPPER(afe,           struct audio_cal_info_afe);
AUDIO_CAL_MSG_WRAPPER(afe_top,       struct audio_cal_info_afe_top);
AUDIO_CAL_MSG_WRAPPER(aanc,          struct audio_cal_info_aanc);
AUDIO_CAL_MSG_WRAPPER(hw_delay,      struct audio_cal_info_hw_delay);
AUDIO_CAL_MSG_WRAPPER(sidetone,      struct audio_cal_info_sidetone);
AUDIO_CAL_MSG_WRAPPER(sidetone_iir,  struct audio_cal_info_sidetone_iir);
AUDIO_CAL_MSG_WRAPPER(lsm_top,       struct audio_cal_info_lsm_top);
AUDIO_CAL_MSG_WRAPPER(lsm,           struct audio_cal_info_lsm);
AUDIO_CAL_MSG_WRAPPER(voc_top,       struct audio_cal_info_voc_top);
AUDIO_CAL_MSG_WRAPPER(vocproc,       struct audio_cal_info_vocproc);
AUDIO_CAL_MSG_WRAPPER(vocvol,        struct audio_cal_info_vocvol);
AUDIO_CAL_MSG_WRAPPER(vocdev_cfg,    struct audio_cal_info_vocdev_cfg);
AUDIO_CAL_MSG_WRAPPER(voc_col,       struct audio_cal_info_voc_col);
AUDIO_CAL_MSG_WRAPPER(fb_spk_prot_cfg,   struct audio_cal_info_spk_prot_cfg);
AUDIO_CAL_MSG_WRAPPER(sp_th_vi_ftm_cfg,  struct audio_cal_info_sp_th_vi_ftm_cfg);
AUDIO_CAL_MSG_WRAPPER(sp_th_vi_v_vali_cfg, struct audio_cal_info_sp_th_vi_v_vali_cfg);
AUDIO_CAL_MSG_WRAPPER(sp_ex_vi_ftm_cfg,  struct audio_cal_info_sp_ex_vi_ftm_cfg);
AUDIO_CAL_MSG_WRAPPER(fb_spk_prot_status, struct audio_cal_info_msm_spk_prot_status);
AUDIO_CAL_MSG_WRAPPER(sp_th_vi_param,     struct audio_cal_info_sp_th_vi_param);
AUDIO_CAL_MSG_WRAPPER(sp_th_vi_v_vali_param, struct audio_cal_info_sp_th_vi_v_vali_param);
AUDIO_CAL_MSG_WRAPPER(sp_ex_vi_param,     struct audio_cal_info_sp_ex_vi_param);
AUDIO_CAL_MSG_WRAPPER(metainfo,      struct audio_cal_info_metainfo);

#endif /* _AUDIO_CAL_H_CLEANROOM_ */
