// SPDX-License-Identifier: GPL-2.0-only
/*
 * adsp_qmi.h — Clean-room QMI service definitions for Qualcomm ADSP (LPASS)
 *
 * Target: Realme 6 Pro (SM7125, codename "reatoll"/"atoll")
 * Source: Derived from binary analysis of adsp.mdt + adsp.b00..b32
 *         and vendor kernel source (techpack/audio/4.0, drivers/soc/qcom)
 *
 * CLASSIFICATION: Clean-room documentation. All definitions here are
 * derived from public kernel headers and binary string analysis.
 * This is NOT Qualcomm confidential material.
 *
 * PAS ID: 1 (lpass)
 * QMI instance ID: 74 (from adspr.jsn/adsps.jsn/adspua.jsn)
 * Entry point: 0x90b00000
 * Core: Hexagon 692 (QDSP6 V66)
 */

#ifndef _ADSP_QMI_H_CLEANROOM_
#define _ADSP_QMI_H_CLEANROOM_

#include <stdint.h>

/* ================================================================
 * 1. QMI Service Registry (from .jsn files on modem partition)
 * ================================================================ */

/*
 * Service registry domain descriptors found in:
 *   /run/msm-firmware-loader/mnt/modem/image/adspr.jsn
 *   /run/msm-firmware-loader/mnt/modem/image/adsps.jsn
 *   /run/msm-firmware-loader/mnt/modem/image/adspua.jsn
 *
 * All three use QMI instance ID 74 and register with "tms"/"servreg".
 * The audio_pd additionally provides "avs"/"audio".
 */

#define ADSP_QMI_INSTANCE_ID          74

/* Protection domains observed in service registry JSON */
#define ADSP_PD_ROOT                  "root_pd"     /* adspr.jsn */
#define ADSP_PD_SENSOR                "sensor_pd"   /* adsps.jsn */
#define ADSP_PD_AUDIO                 "audio_pd"    /* adspua.jsn */

/* Service providers observed */
#define ADSP_SVC_PROVIDER_TMS         "tms"         /* Task Management Services */
#define ADSP_SVC_NAME_SERVREG         "servreg"     /* Service registry */
#define ADSP_SVC_PROVIDER_AVS         "avs"         /* Audio/Voice Services */
#define ADSP_SVC_NAME_AUDIO           "audio"

/* Service registry version (from JSON) */
#define ADSP_SR_VERSION_MAJOR         1
#define ADSP_SR_VERSION_MINOR         1
#define ADSP_SR_VERSION_PATCH         1

/* ================================================================
 * 2. APR (Audio Process Request) — Transport Layer
 *    Source: techpack/audio/4.0/include/ipc/apr.h
 * ================================================================ */

/* APR packet header — 20 bytes, sent over GLINK/SMD */
struct apr_hdr {
    uint16_t hdr_field;     /* msg_type:2 | hdr_len:4 | version:4 (packed) */
    uint16_t pkt_size;      /* Total packet size including header */
    uint8_t  src_svc;       /* Source service ID */
    uint8_t  src_domain;    /* Source domain ID */
    uint16_t src_port;      /* Source port */
    uint8_t  dest_svc;      /* Destination service ID */
    uint8_t  dest_domain;   /* Destination domain ID */
    uint16_t dest_port;     /* Destination port */
    uint32_t token;         /* Transaction token */
    uint32_t opcode;        /* Command/response opcode */
} __attribute__((packed));

#define APR_HDR_SIZE              sizeof(struct apr_hdr)  /* 20 bytes */
#define APR_PKT_VER               0x0

/* APR header field packing */
#define APR_HDR_FIELD(msg_type, hdr_len, ver) \
    ((((msg_type) & 0x3) << 8) | (((hdr_len) & 0xF) << 4) | ((ver) & 0xF))

/* APR message types */
#define APR_MSG_TYPE_EVENT        0x0
#define APR_MSG_TYPE_CMD_RSP      0x1
#define APR_MSG_TYPE_SEQ_CMD      0x2
#define APR_MSG_TYPE_NSEQ_CMD     0x3

/* APR basic response opcodes */
#define APR_BASIC_RSP_RESULT      0x000110E8
#define APR_RSP_ACCEPTED          0x000100BE
#define RESET_EVENTS              0x000130D7
#define LPASS_RESTART_EVENT       0x1000
#define LPASS_RESTART_READY       0x1001

/* APR domain IDs */
#define APR_DOMAIN_SIM            0x1
#define APR_DOMAIN_PC             0x2
#define APR_DOMAIN_MODEM          0x3
#define APR_DOMAIN_ADSP           0x4
#define APR_DOMAIN_APPS           0x5

/* ================================================================
 * 3. ADSP APR Service IDs
 *    Source: techpack/audio/4.0/include/ipc/apr.h
 * ================================================================ */

#define APR_SVC_TEST_CLIENT       0x02
#define APR_SVC_ADSP_CORE         0x03   /* Core service: version, licenses, topologies */
#define APR_SVC_AFE               0x04   /* Audio Front End: ports, DAIs, clocks */
#define APR_SVC_VSM               0x05   /* Voice Stream Manager (modem-side) */
#define APR_SVC_VPM               0x06   /* Voice Process Manager (modem-side) */
#define APR_SVC_ASM               0x07   /* Audio Stream Manager: sessions, streams */
#define APR_SVC_ADM               0x08   /* Audio Device Manager: routing, COPP */
#define APR_SVC_ADSP_MVM          0x09   /* Multimedia Voice Manager */
#define APR_SVC_ADSP_CVS          0x0A   /* Core Voice Stream */
#define APR_SVC_ADSP_CVP          0x0B   /* Core Voice Processor */
#define APR_SVC_USM               0x0C   /* Ultrasound Stream Manager */
#define APR_SVC_LSM               0x0D   /* Listen Sound Model (keyword detection) */
#define APR_SVC_VIDC              0x16   /* Video Core */
#define APR_SVC_MAX               0x17

/* Modem-side APR service IDs (for voice calls) */
#define APR_SVC_MVS               0x3    /* Modem Voice Stream */
#define APR_SVC_MVM               0x4    /* Modem Voice Manager */
#define APR_SVC_CVS               0x5    /* Core Voice Stream (modem) */
#define APR_SVC_CVP               0x6    /* Core Voice Processor (modem) */
#define APR_SVC_SRD               0x7    /* Speaker/Receiver Driver */

#define APR_MAX_PORTS             0x80
#define APR_NAME_MAX              0x40

/* ================================================================
 * 4. ADSP Core Service (APR_SVC_ADSP_CORE = 0x03)
 *    Source: techpack/audio/4.0/include/dsp/q6core.h
 * ================================================================ */

#define AVCS_CMD_ADSP_EVENT_GET_STATE          0x0001290C
#define AVCS_CMDRSP_ADSP_EVENT_GET_STATE       0x0001290D
#define AVCS_API_VERSION_V4                    4
#define APRV2_IDS_SERVICE_ID_ADSP_CORE_V       0x3

/* License management */
#define AVCS_CMD_SET_LICENSE                   0x00012919
#define AVCS_CMD_GET_LICENSE_VALIDATION_RESULT 0x0001291A
#define AVCS_CMDRSP_GET_LICENSE_VALIDATION_RESULT 0x0001291B
#define ADSP_CMD_SET_DTS_EAGLE_DATA_ID         0x00012919
#define DTS_EAGLE_LICENSE_ID                   0x00028346
#define ADSP_CMD_SET_DOLBY_MANUFACTURER_ID     0x00012918
#define DOLBY_DS1_LICENSE_ID                   0x00000001

/* Shared memory management */
#define AVCS_CMD_SHARED_MEM_MAP_REGIONS        0x00012924
#define AVCS_CMDRSP_SHARED_MEM_MAP_REGIONS     0x00012925
#define AVCS_CMD_SHARED_MEM_UNMAP_REGIONS      0x00012926
#define AVCS_CMD_MAP_MDF_SHARED_MEMORY         0x00012930

/* Topology management */
#define AVCS_CMD_REGISTER_TOPOLOGIES           0x00012923
#define AVCS_CMD_DEREGISTER_TOPOLOGIES         0x0001292A
#define AVCS_CMD_LOAD_TOPO_MODULES             0x0001296C
#define AVCS_CMD_UNLOAD_TOPO_MODULES           0x0001296D
#define AVCS_MODE_DEREGISTER_ALL_CUSTOM_TOPOLOGIES 2

/* LPASS NPA (power) client management */
#define AVCS_CMD_CREATE_LPASS_NPA_CLIENT       0x00012985
#define AVCS_CMDRSP_CREATE_LPASS_NPA_CLIENT    0x00012986
#define AVCS_CMD_REQUEST_LPASS_NPA_RESOURCES   0x00012987
#define AVCS_CMD_DESTROY_LPASS_NPA_CLIENT      0x00012988
#define AVCS_SLEEP_ISLAND_CORE_DRIVER_NODE_ID  0x00000001
#define AVCS_SLEEP_NODE_ISLAND_TRANSITION_RESOURCE_ID 0x00000001
#define SLEEP_RESTRICT_ISLAND                  0x0
#define SLEEP_ALLOW_ISLAND                     0x1

struct avcs_cmd_register_topologies {
    struct apr_hdr hdr;
    uint32_t payload_addr_lsw;
    uint32_t payload_addr_msw;
    uint32_t mem_map_handle;
    uint32_t payload_size;
} __attribute__((packed));

struct avcs_cmd_set_license {
    struct apr_hdr hdr;
    uint32_t id;           /* License identifier */
    uint32_t overwrite;    /* 0=keep existing, 1=overwrite */
    uint32_t size;         /* License data size in bytes */
    /* uint8_t data[] follows */
} __attribute__((packed));

/* ================================================================
 * 5. Audio Stream Manager (APR_SVC_ASM = 0x07)
 *    Source: techpack/audio/4.0/include/dsp/q6asm-v2.h
 * ================================================================ */

/* Stream directions */
#define ASM_DIR_IN                0x000
#define ASM_DIR_OUT               0x001

/* Channel modes */
#define ASM_CH_MODE_MONO          0x001
#define ASM_CH_MODE_STEREO        0x002

/* Audio format IDs (subset — full list in q6asm-v2.h) */
#define ASM_FORMAT_LINEAR_PCM     0x0000
#define ASM_FORMAT_MP3            0x0004
#define ASM_FORMAT_MPEG4_AAC      0x0005
#define ASM_FORMAT_AMRNB          0x0006
#define ASM_FORMAT_AMRWB          0x0007
#define ASM_FORMAT_FLAC           0x0016
#define ASM_FORMAT_ALAC           0x0017
#define ASM_FORMAT_VORBIS         0x0018
#define ASM_FORMAT_APTX           0x001E

/* Stream commands */
#define ASM_CMD_PAUSE             0x0001
#define ASM_CMD_FLUSH             0x0002
#define ASM_CMD_EOS               0x0003
#define ASM_CMD_CLOSE             0x0004
#define ASM_CMD_OUT_FLUSH         0x0005
#define ASM_CMD_SUSPEND           0x0006

#define ASM_ACTIVE_STREAMS_ALLOWED  0xF
#define ASM_CONTROL_SESSION         (ASM_ACTIVE_STREAMS_ALLOWED + 1)

/* ================================================================
 * 6. Audio Device Manager (APR_SVC_ADM = 0x08)
 *    Source: techpack/audio/4.0/include/dsp/q6adm-v2.h
 * ================================================================ */

/* ADM operates on COPPs (Connectivity Port Proxy) for routing.
 * Key functions: open/close COPP, set routing, apply calibration.
 * Calibration types: ADM_TOPOLOGY_CAL_TYPE, ADM_AUDPROC_CAL_TYPE,
 *                    ADM_AUDVOL_CAL_TYPE (see audio_cal.h)
 */

/* ================================================================
 * 7. Audio Front End (APR_SVC_AFE = 0x04)
 *    Source: techpack/audio/4.0/include/dsp/q6afe-v2.h
 * ================================================================ */

/* AFE manages hardware ports (I2S, SLIMbus, PDM, etc.), clocks,
 * and hardware parameters. Key cal types:
 *   AFE_COMMON_RX_CAL_TYPE, AFE_COMMON_TX_CAL_TYPE,
 *   AFE_ANC_CAL_TYPE, AFE_AANC_CAL_TYPE,
 *   AFE_SIDETONE_CAL_TYPE, AFE_TOPOLOGY_CAL_TYPE
 * See firmware strings: AFEAancCmdHandler.cpp, AFEClientHandler.cpp,
 * AFEDeviceDriver.cpp, AFEDmaManagerUtils.cpp, AFELimiter.cpp
 */

/* ================================================================
 * 8. Voice Services (APR_SVC_ADSP_CVS=0x0A, APR_SVC_ADSP_CVP=0x0B)
 *    Source: techpack/audio/4.0/include/dsp/q6voice.h
 * ================================================================ */

#define VSS_IVERSION_CMD_GET      0x00011378
#define VSS_IVERSION_RSP_GET      0x00011379
#define CVD_VERSION_STRING_MAX_SIZE 31

/* Voice calibration types */
#define CVP_VOC_RX_TOPOLOGY_CAL   0
#define CVP_VOC_TX_TOPOLOGY_CAL   1
#define CVP_VOCPROC_CAL           2
#define CVP_VOCVOL_CAL            3
#define CVP_VOCDEV_CFG_CAL        4
#define CVP_VOCPROC_COL_CAL       5
#define CVP_VOCVOL_COL_CAL        6
#define CVS_VOCSTRM_CAL           7
#define CVS_VOCSTRM_COL_CAL       8
#define VOICE_RTAC_INFO_CAL       9
#define VOICE_RTAC_APR_CAL        10
#define MAX_VOICE_CAL_TYPES       11

#define VSS_NUM_CHANNELS_MAX      32
#define MAX_VOICE_COLUMNS         20

/* Voice session states */
#define VOC_INIT                  0
#define VOC_RUN                   1
#define VOC_CHANGE                2
#define VOC_RELEASE               3
#define VOC_ERROR                 4
#define VOC_STANDBY               5

/* Voice record directions */
#define VOC_REC_UPLINK            0x00
#define VOC_REC_DOWNLINK          0x01
#define VOC_REC_BOTH              0x02

/* ================================================================
 * 9. Listen Sound Model (APR_SVC_LSM = 0x0D)
 *    Source: techpack/audio/4.0/include/dsp/q6lsm.h
 * ================================================================ */

/* LSM provides always-on keyword detection (e.g. "OK Google").
 * Calibration types: LSM_TOPOLOGY_CAL_TYPE, LSM_CAL_TYPE,
 *                    LSM_CUST_TOPOLOGY_CAL_TYPE
 * Firmware strings reference: AFESwMad.cpp (software MAD),
 * LSM session management via APR.
 */

/* ================================================================
 * 10. Audio Calibration Database (ACDB) / AMDB
 *     Source: Binary strings from adsp.b23
 * ================================================================ */

/*
 * The ADSP firmware contains an Audio Module Database (AMDB):
 *   adsp_amdb.cpp, adsp_amdb_queue.cpp
 *   "adsp_amdb: AMDB entry type %s does not support overloading"
 *   "adsp amdb: Encountered error for dynamic module %s"
 *   "adsp avs config.acdb"
 *
 * ACDB (Audio Calibration Database) files are served to the ADSP
 * via fastRPC (adsprpc) from the AP filesystem.
 * Default path: ADSP_LIBRARY_PATH, /adsp/fatalerr, /adsp/sysmon/avs
 */

/* ================================================================
 * 11. ADSPPM (ADSP Power Manager)
 *     Source: Binary strings from adsp.b23/cdsp.b05
 * ================================================================ */

/*
 * ADSPPM manages clock and bandwidth voting for the ADSP:
 *   adsppm, adsppm_client, adsppm_adsp_power, adsppm_dcvs_request
 *   ADSPPM MIPS BW, ADSPPM SRV Log, ADSPPM_DRIVER_POOL
 *   AdspClkMgr_GetAdspClockFreqVote, AdspClkMgr_IssueAdspClockRequest
 *
 * Clients register with ADSPPM to request MIPS and DDR bandwidth.
 * AFE, AANC, and other services are ADSPPM clients.
 */

/* ================================================================
 * 12. GNSS Location (LOC) Service
 *     Source: Project knowledge (ADSP also runs GNSS LOC)
 * ================================================================ */

/*
 * The ADSP firmware also hosts the GNSS location engine.
 * The LOC service communicates via QRTR (Qualcomm Router) service 16.
 * AP-side client: gnssmon (NMEA output).
 * Note: GNSS strings were not prominently found in the extracted
 * segments — the LOC engine may reside in a separate segment or
 * be loaded as a dynamic module via AMDB.
 */

#define ADSP_QRTR_LOC_SERVICE_ID    16   /* QRTR service for GNSS LOC */

/* ================================================================
 * 13. fastRPC (adsprpc) — File Serving
 *     Source: Binary strings, kernel drivers/char/adsprpc.c
 * ================================================================ */

/*
 * fastRPC allows the ADSP to request files from the AP filesystem.
 * Used for: ACDB calibration data, dynamic module loading (AMDB),
 * license files. AP-side daemon: hexagonrpcd.
 * Device nodes: /dev/adsprpc-smd, /dev/fastrpc-adsp
 */

#endif /* _ADSP_QMI_H_CLEANROOM_ */
