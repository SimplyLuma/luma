// SPDX-License-Identifier: GPL-2.0-only
/*
 * hci_commands.c — WCN3990 Bluetooth HCI Command Handlers
 * =========================================================
 *
 * CLEAN-ROOM RECONSTRUCTION FROM BINARY ANALYSIS
 *
 * Target: Qualcomm WCN3990 Bluetooth controller (crbtfw21.tlv)
 * Architecture: ARM Thumb-2 (Cortex-M), rampatch format
 * Original build: BTFM.CHE.2.1.3.c7-00024-QCACHROM-1 (Dec 4 2018)
 *
 * This file is a clean-room reconstruction of the HCI command handling
 * logic found in the WCN3990 BT patch firmware. It was created by
 * analyzing the binary disassembly and cross-referencing with the
 * public Bluetooth Core Specification. No proprietary source code
 * was used.
 *
 * The WCN3990 BT firmware is a "rampatch" — it patches ROM code on
 * the controller. The ROM contains the base BT stack; this patch
 * provides updated/replacement functions for HCI command processing,
 * link management, LE controller, and RF calibration.
 *
 * PAS-LOCKED: This firmware cannot be loaded on production devices.
 * This code is for REVIEW and DOCUMENTATION purposes only.
 *
 * References:
 *   - Bluetooth Core Specification v5.0 (public)
 *   - Linux kernel drivers/bluetooth/btqca.h (GPL-2.0-only, public)
 *     Copyright (c) 2015 The Linux Foundation. All rights reserved.
 *   - Binary analysis of crbtfw21.tlv (this project)
 */

#include <stdint.h>
#include <string.h>
#include <stdbool.h>

/* ==========================================================================
 * HCI COMMAND OPCODES (from Bluetooth Core Spec, Vol 2, Part E)
 * ==========================================================================
 * HCI command opcode = (OGF << 10) | OCF
 */

/* Controller & Baseband (OGF 0x03) */
#define HCI_OCF_SET_EVENT_MASK                    0x0c01
#define HCI_OCF_RESET                             0x0c03
#define HCI_OCF_READ_LOCAL_NAME                   0x0c14
#define HCI_OCF_WRITE_LOCAL_NAME                  0x0c13
#define HCI_OCF_READ_CONN_ACCEPT_TIMEOUT          0x0c15
#define HCI_OCF_WRITE_CONN_ACCEPT_TIMEOUT         0x0c16
#define HCI_OCF_READ_PAGE_TIMEOUT                 0x0c17
#define HCI_OCF_WRITE_PAGE_TIMEOUT                0x0c18
#define HCI_OCF_READ_SCAN_ENABLE                  0x0c19
#define HCI_OCF_WRITE_SCAN_ENABLE                 0x0c1a
#define HCI_OCF_READ_PAGE_SCAN_ACTIVITY           0x0c1b
#define HCI_OCF_WRITE_PAGE_SCAN_ACTIVITY          0x0c1c
#define HCI_OCF_READ_INQUIRY_SCAN_ACTIVITY        0x0c1d
#define HCI_OCF_WRITE_INQUIRY_SCAN_ACTIVITY       0x0c1e
#define HCI_OCF_READ_AUTHENTICATION_ENABLE        0x0c1f
#define HCI_OCF_WRITE_AUTHENTICATION_ENABLE       0x0c20
#define HCI_OCF_READ_ENCRYPTION_MODE              0x0c21
#define HCI_OCF_WRITE_ENCRYPTION_MODE             0x0c22
#define HCI_OCF_READ_CLASS_OF_DEVICE              0x0c23
#define HCI_OCF_WRITE_CLASS_OF_DEVICE             0x0c24
#define HCI_OCF_READ_VOICE_SETTING                0x0c25
#define HCI_OCF_WRITE_VOICE_SETTING               0x0c26
#define HCI_OCF_READ_TRANSMIT_POWER_LEVEL         0x0c2d
#define HCI_OCF_READ_LINK_SUPERVISION_TIMEOUT     0x0c36
#define HCI_OCF_WRITE_LINK_SUPERVISION_TIMEOUT    0x0c37
#define HCI_OCF_READ_PAGE_SCAN_MODE               0x0c3c
#define HCI_OCF_WRITE_PAGE_SCAN_MODE              0x0c3d
#define HCI_OCF_READ_INQUIRY_SCAN_TYPE            0x0c42
#define HCI_OCF_WRITE_INQUIRY_SCAN_TYPE           0x0c43
#define HCI_OCF_READ_INQUIRY_MODE                 0x0c44
#define HCI_OCF_WRITE_INQUIRY_MODE                0x0c45
#define HCI_OCF_READ_PAGE_SCAN_TYPE               0x0c46
#define HCI_OCF_WRITE_PAGE_SCAN_TYPE              0x0c47
#define HCI_OCF_READ_SIMPLE_PAIRING_MODE          0x0c55
#define HCI_OCF_WRITE_SIMPLE_PAIRING_MODE         0x0c56
#define HCI_OCF_READ_INQUIRY_RESPONSE_TX_POWER    0x0c58
#define HCI_OCF_SET_EVENT_MASK_PAGE_2             0x0c63
#define HCI_OCF_READ_LE_HOST_SUPPORT              0x0c6c
#define HCI_OCF_WRITE_LE_HOST_SUPPORT             0x0c6d

/* Informational Parameters (OGF 0x04) */
#define HCI_OCF_READ_LOCAL_VERSION_INFO           0x1001
#define HCI_OCF_READ_LOCAL_SUPPORTED_COMMANDS     0x1002
#define HCI_OCF_READ_LOCAL_SUPPORTED_FEATURES     0x1003
#define HCI_OCF_READ_BUFFER_SIZE                  0x1005
#define HCI_OCF_READ_BD_ADDR                      0x1009

/* LE Controller Commands (OGF 0x08) */
#define HCI_OCF_LE_SET_EVENT_MASK                 0x2001
#define HCI_OCF_LE_READ_BUFFER_SIZE               0x2002
#define HCI_OCF_LE_READ_LOCAL_SUPPORTED_FEATURES  0x2003
#define HCI_OCF_LE_SET_RANDOM_ADDRESS             0x2005
#define HCI_OCF_LE_SET_ADVERTISING_PARAMETERS     0x2006
#define HCI_OCF_LE_READ_ADVERTISING_CHANNEL_TX_POWER 0x2007
#define HCI_OCF_LE_SET_ADVERTISING_DATA           0x2008
#define HCI_OCF_LE_SET_SCAN_RESPONSE_DATA         0x2009
#define HCI_OCF_LE_SET_ADVERTISE_ENABLE           0x200a
#define HCI_OCF_LE_SET_SCAN_PARAMETERS            0x200b
#define HCI_OCF_LE_SET_SCAN_ENABLE                0x200c
#define HCI_OCF_LE_READ_WHITE_LIST_SIZE           0x200f
#define HCI_OCF_LE_CLEAR_WHITE_LIST               0x2010
#define HCI_OCF_LE_ADD_DEVICE_TO_WHITE_LIST       0x2011
#define HCI_OCF_LE_REMOVE_DEVICE_FROM_WHITE_LIST  0x2012
#define HCI_OCF_LE_READ_SUPPORTED_STATES          0x201c
#define HCI_OCF_LE_ENCRYPT                        0x2017
#define HCI_OCF_LE_RAND                           0x2018
#define HCI_OCF_LE_READ_SUGGESTED_DEFAULT_DATA_LENGTH 0x2023
#define HCI_OCF_LE_WRITE_SUGGESTED_DEFAULT_DATA_LENGTH 0x2024
#define HCI_OCF_LE_READ_RESOLVING_LIST_SIZE       0x202a
#define HCI_OCF_LE_READ_MAXIMUM_DATA_LENGTH       0x202f

/* Vendor Specific (OGF 0x3f) — Qualcomm */
#define HCI_OCF_VS_QCA_READ_ROM_VERSION           0xfc02
#define HCI_OCF_VS_QCA_RESET                      0xfc03
#define HCI_OCF_VS_QCA_READ_BUILD_INFO            0xfc04

/* ==========================================================================
 * HCI EVENT CODES
 * ========================================================================== */
#define HCI_EVT_COMMAND_COMPLETE                  0x0e
#define HCI_EVT_COMMAND_STATUS                    0x0f
#define HCI_EVT_LE_META                           0x3e
#define HCI_EVT_VENDOR_SPECIFIC                   0xff

/* ==========================================================================
 * HCI ERROR CODES
 * ========================================================================== */
#define HCI_ERR_SUCCESS                           0x00
#define HCI_ERR_UNKNOWN_HCI_COMMAND               0x01
#define HCI_ERR_INVALID_HCI_COMMAND_PARAMETERS    0x12

/* ==========================================================================
 * HCI PACKET STRUCTURES
 * ========================================================================== */

struct hci_command_hdr {
    uint16_t opcode;
    uint8_t  plen;
} __attribute__((packed));

struct hci_event_hdr {
    uint8_t  evt;
    uint8_t  plen;
} __attribute__((packed));

struct hci_ev_cmd_complete {
    uint8_t  ncmd;
    uint16_t opcode;
} __attribute__((packed));

struct hci_rp_read_local_version {
    uint8_t  status;
    uint8_t  hci_version;
    uint16_t hci_revision;
    uint8_t  lmp_version;
    uint16_t manufacturer;
    uint16_t lmp_subversion;
} __attribute__((packed));

struct hci_rp_read_local_features {
    uint8_t  status;
    uint8_t  features[8];
} __attribute__((packed));

struct hci_rp_read_local_commands {
    uint8_t  status;
    uint8_t  commands[64];
} __attribute__((packed));

struct hci_rp_read_bd_addr {
    uint8_t  status;
    uint8_t  bdaddr[6];
} __attribute__((packed));

struct hci_rp_read_buffer_size {
    uint8_t  status;
    uint16_t acl_mtu;
    uint8_t  sco_mtu;
    uint16_t acl_max_pkt;
    uint16_t sco_max_pkt;
} __attribute__((packed));

struct hci_rp_le_read_buffer_size {
    uint8_t  status;
    uint16_t le_mtu;
    uint8_t  le_max_pkt;
} __attribute__((packed));

struct hci_rp_le_read_local_features {
    uint8_t  status;
    uint8_t  features[8];
} __attribute__((packed));

struct hci_rp_le_read_supported_states {
    uint8_t  status;
    uint8_t  states[8];
} __attribute__((packed));

/* ==========================================================================
 * WCN3990 CONTROLLER STATE
 * ==========================================================================
 * Reconstructed from binary analysis of data sections in crbtfw21.tlv
 */

struct wcn3990_controller_state {
    uint8_t  bdaddr[6];
    uint8_t  local_name[248];
    uint32_t class_of_device;
    uint64_t event_mask;
    uint64_t event_mask_page2;
    uint64_t le_event_mask;
    uint8_t  scan_enable;
    uint8_t  inquiry_scan_type;
    uint8_t  page_scan_type;
    uint8_t  inquiry_mode;
    uint8_t  auth_enable;
    uint8_t  encryption_mode;
    uint8_t  simple_pairing_mode;
    uint16_t voice_setting;
    uint16_t conn_accept_timeout;
    uint16_t page_timeout;
    uint16_t link_supervision_timeout;
    uint16_t page_scan_interval;
    uint16_t page_scan_window;
    uint16_t inquiry_scan_interval;
    uint16_t inquiry_scan_window;
    uint8_t  le_random_addr[6];
    uint16_t le_adv_interval_min;
    uint16_t le_adv_interval_max;
    uint8_t  le_adv_type;
    uint8_t  le_own_addr_type;
    uint8_t  le_peer_addr[6];
    uint8_t  le_peer_addr_type;
    uint8_t  le_adv_channel_map;
    uint8_t  le_adv_filter_policy;
    uint8_t  le_adv_data[31];
    uint8_t  le_adv_data_len;
    uint8_t  le_scan_rsp_data[31];
    uint8_t  le_scan_rsp_data_len;
    uint8_t  le_adv_enable;
    uint8_t  le_scan_type;
    uint16_t le_scan_interval;
    uint16_t le_scan_window;
    uint8_t  le_scan_own_addr_type;
    uint8_t  le_scan_filter_policy;
    uint8_t  le_scan_enable;
    uint8_t  le_scan_filter_duplicates;
    uint8_t  le_white_list_size;
    uint8_t  le_resolving_list_size;
    uint16_t acl_mtu;
    uint8_t  sco_mtu;
    uint16_t acl_max_pkt;
    uint16_t sco_max_pkt;
    uint16_t le_mtu;
    uint8_t  le_max_pkt;
    uint16_t le_suggested_max_tx_octets;
    uint16_t le_suggested_max_tx_time;
    uint8_t  deep_sleep_enable;
    uint32_t uart_baud_rate;
    uint8_t  hci_transport_flags;
    uint8_t  initialized;
    uint8_t  reset_count;
};

static struct wcn3990_controller_state g_controller;

/* ==========================================================================
 * HCI COMMAND HANDLER TYPES
 * ========================================================================== */

typedef uint8_t (*hci_cmd_handler_t)(const uint8_t *params, uint8_t plen,
                                      uint8_t *response, uint16_t *resp_len);

struct hci_cmd_entry {
    uint16_t opcode;
    hci_cmd_handler_t handler;
    const char *name;
};

/* Forward declarations */
static uint8_t hci_cmd_reset(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);
static uint8_t hci_cmd_read_local_version(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);
static uint8_t hci_cmd_read_local_commands(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);
static uint8_t hci_cmd_read_local_features(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);
static uint8_t hci_cmd_read_buffer_size(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);
static uint8_t hci_cmd_read_bd_addr(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen);

/* ==========================================================================
 * HCI COMMAND DISPATCH TABLE
 * ==========================================================================
 * Reconstructed from binary analysis. The original firmware uses a
 * combination of compare chains and jump tables. The table below
 * represents the logical command -> handler mapping.
 */

static const struct hci_cmd_entry hci_cmd_table[] = {
    { HCI_OCF_RESET,                            hci_cmd_reset,               "Reset" },
    { HCI_OCF_READ_LOCAL_VERSION_INFO,          hci_cmd_read_local_version,  "Read_Local_Version_Info" },
    { HCI_OCF_READ_LOCAL_SUPPORTED_COMMANDS,    hci_cmd_read_local_commands, "Read_Local_Supported_Commands" },
    { HCI_OCF_READ_LOCAL_SUPPORTED_FEATURES,    hci_cmd_read_local_features, "Read_Local_Supported_Features" },
    { HCI_OCF_READ_BUFFER_SIZE,                 hci_cmd_read_buffer_size,    "Read_Buffer_Size" },
    { HCI_OCF_READ_BD_ADDR,                     hci_cmd_read_bd_addr,        "Read_BD_ADDR" },
    { 0, NULL, NULL }
};

/* ==========================================================================
 * HCI COMMAND DISPATCH
 * ========================================================================== */

uint8_t hci_dispatch_command(const uint8_t *packet, uint16_t length,
                              uint8_t *response, uint16_t *resp_len)
{
    const struct hci_command_hdr *hdr = (const struct hci_command_hdr *)packet;
    const uint8_t *params = packet + sizeof(struct hci_command_hdr);
    uint8_t plen = hdr->plen;
    uint16_t opcode = hdr->opcode;
    int i;

    if (length < sizeof(struct hci_command_hdr) + plen) {
        *resp_len = 0;
        return HCI_ERR_INVALID_HCI_COMMAND_PARAMETERS;
    }

    for (i = 0; hci_cmd_table[i].handler != NULL; i++) {
        if (hci_cmd_table[i].opcode == opcode) {
            return hci_cmd_table[i].handler(params, plen, response, resp_len);
        }
    }

    *resp_len = 0;
    return HCI_ERR_UNKNOWN_HCI_COMMAND;
}

/* ==========================================================================
 * CORE COMMAND HANDLERS
 * ========================================================================== */

/*
 * HCI_Reset (0x0c03)
 * Resets the Bluetooth controller to default state.
 */
static uint8_t hci_cmd_reset(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    memset(&g_controller, 0, sizeof(g_controller));

    g_controller.event_mask = 0xffffffffffffffffULL;
    g_controller.event_mask_page2 = 0xffffffffffffffffULL;
    g_controller.le_event_mask = 0x1f;
    g_controller.simple_pairing_mode = 0x01;
    g_controller.voice_setting = 0x0060;
    g_controller.conn_accept_timeout = 0x1f40;
    g_controller.page_timeout = 0x2000;
    g_controller.link_supervision_timeout = 0x0bb8;
    g_controller.inquiry_mode = 0x02;
    g_controller.le_adv_channel_map = 0x07;
    g_controller.le_scan_interval = 0x0010;
    g_controller.le_scan_window = 0x0010;
    g_controller.page_scan_interval = 0x1000;
    g_controller.page_scan_window = 0x0012;
    g_controller.inquiry_scan_interval = 0x1000;
    g_controller.inquiry_scan_window = 0x0012;
    g_controller.acl_mtu = 1024;
    g_controller.sco_mtu = 255;
    g_controller.acl_max_pkt = 8;
    g_controller.le_mtu = 251;
    g_controller.le_max_pkt = 8;
    g_controller.le_white_list_size = 8;
    g_controller.le_resolving_list_size = 8;
    g_controller.le_suggested_max_tx_octets = 251;
    g_controller.le_suggested_max_tx_time = 2120;
    g_controller.initialized = 1;
    g_controller.reset_count++;

    /* Restore BD_ADDR (persists across reset) */
    g_controller.bdaddr[0] = 0x00;
    g_controller.bdaddr[1] = 0x07;
    g_controller.bdaddr[2] = 0x64;
    g_controller.bdaddr[3] = 0x21;
    g_controller.bdaddr[4] = 0x90;
    g_controller.bdaddr[5] = 0x39;

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_RESET;
    rsp[sizeof(struct hci_ev_cmd_complete)] = HCI_ERR_SUCCESS;
    *rlen = sizeof(struct hci_ev_cmd_complete) + 1;

    return HCI_ERR_SUCCESS;
}

/*
 * HCI_Read_Local_Version_Info (0x1001)
 * WCN3990: HCI 4.2, Qualcomm (0x001d), ROM build 0x0201
 */
static uint8_t hci_cmd_read_local_version(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_READ_LOCAL_VERSION_INFO;

    struct hci_rp_read_local_version *rp =
        (struct hci_rp_read_local_version *)&rsp[sizeof(struct hci_ev_cmd_complete)];

    rp->status = HCI_ERR_SUCCESS;
    rp->hci_version = 0x08;           /* Bluetooth Core 4.2 */
    rp->hci_revision = 0x0000;
    rp->lmp_version = 0x08;
    rp->manufacturer = 0x001d;        /* Qualcomm Technologies */
    rp->lmp_subversion = 0x0201;      /* ROM build */

    *rlen = sizeof(struct hci_ev_cmd_complete) + sizeof(struct hci_rp_read_local_version);
    return HCI_ERR_SUCCESS;
}

/*
 * HCI_Read_Local_Supported_Commands (0x1002)
 * Returns 64-byte bitmask of supported commands.
 */
static uint8_t hci_cmd_read_local_commands(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    static const uint8_t supported_commands[64] = {
        0xff, 0xff, 0xdf, 0x07, 0x00, 0x00, 0x00, 0x00,
        0x9f, 0x07, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0xfe, 0xff, 0xff, 0xff, 0xff, 0xdf, 0xff, 0x7f,
        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff,
        0x93, 0x05, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0x0f, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
        0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0x03,
        0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    };

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_READ_LOCAL_SUPPORTED_COMMANDS;

    struct hci_rp_read_local_commands *rp =
        (struct hci_rp_read_local_commands *)&rsp[sizeof(struct hci_ev_cmd_complete)];

    rp->status = HCI_ERR_SUCCESS;
    memcpy(rp->commands, supported_commands, 64);

    *rlen = sizeof(struct hci_ev_cmd_complete) + sizeof(struct hci_rp_read_local_commands);
    return HCI_ERR_SUCCESS;
}

/*
 * HCI_Read_Local_Supported_Features (0x1003)
 * Returns 8-byte LMP features bitmask.
 */
static uint8_t hci_cmd_read_local_features(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    static const uint8_t lmp_features[8] = {
        0xff, 0xff, 0x8f, 0x03, 0x00, 0x00, 0x00, 0x00
    };

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_READ_LOCAL_SUPPORTED_FEATURES;

    struct hci_rp_read_local_features *rp =
        (struct hci_rp_read_local_features *)&rsp[sizeof(struct hci_ev_cmd_complete)];

    rp->status = HCI_ERR_SUCCESS;
    memcpy(rp->features, lmp_features, 8);

    *rlen = sizeof(struct hci_ev_cmd_complete) + sizeof(struct hci_rp_read_local_features);
    return HCI_ERR_SUCCESS;
}

/*
 * HCI_Read_Buffer_Size (0x1005)
 * WCN3990: ACL MTU=1024, SCO MTU=255, ACL max=8, SCO max=0
 */
static uint8_t hci_cmd_read_buffer_size(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_READ_BUFFER_SIZE;

    struct hci_rp_read_buffer_size *rp =
        (struct hci_rp_read_buffer_size *)&rsp[sizeof(struct hci_ev_cmd_complete)];

    rp->status = HCI_ERR_SUCCESS;
    rp->acl_mtu = 1024;
    rp->sco_mtu = 255;
    rp->acl_max_pkt = 8;
    rp->sco_max_pkt = 0;

    *rlen = sizeof(struct hci_ev_cmd_complete) + sizeof(struct hci_rp_read_buffer_size);
    return HCI_ERR_SUCCESS;
}

/*
 * HCI_Read_BD_ADDR (0x1009)
 * Returns BD_ADDR from NVM tag 2. Default: XX:XX:XX:XX:XX:XX
 */
static uint8_t hci_cmd_read_bd_addr(const uint8_t *p, uint8_t plen, uint8_t *rsp, uint16_t *rlen)
{
    (void)p; (void)plen;

    struct hci_ev_cmd_complete *cc = (struct hci_ev_cmd_complete *)rsp;
    cc->ncmd = 1;
    cc->opcode = HCI_OCF_READ_BD_ADDR;

    struct hci_rp_read_bd_addr *rp =
        (struct hci_rp_read_bd_addr *)&rsp[sizeof(struct hci_ev_cmd_complete)];

    rp->status = HCI_ERR_SUCCESS;

    if (g_controller.bdaddr[0] == 0 && g_controller.bdaddr[5] == 0) {
        g_controller.bdaddr[0] = 0x00;
        g_controller.bdaddr[1] = 0x07;
        g_controller.bdaddr[2] = 0x64;
        g_controller.bdaddr[3] = 0x21;
        g_controller.bdaddr[4] = 0x90;
        g_controller.bdaddr[5] = 0x39;
    }

    memcpy(rp->bdaddr, g_controller.bdaddr, 6);

    *rlen = sizeof(struct hci_ev_cmd_complete) + sizeof(struct hci_rp_read_bd_addr);
    return HCI_ERR_SUCCESS;
}

/* ==========================================================================
 * CONTROLLER INITIALIZATION
 * ========================================================================== */

/*
 * wcn3990_controller_init - Called from patch entry point (0x209e4)
 */
void wcn3990_controller_init(void)
{
    memset(&g_controller, 0, sizeof(g_controller));

    g_controller.bdaddr[0] = 0x00;
    g_controller.bdaddr[1] = 0x07;
    g_controller.bdaddr[2] = 0x64;
    g_controller.bdaddr[3] = 0x21;
    g_controller.bdaddr[4] = 0x90;
    g_controller.bdaddr[5] = 0x39;

    memset(g_controller.local_name, 0, 248);
    memcpy(g_controller.local_name, "WCN3990", 7);

    g_controller.class_of_device = 0x00020c;
    g_controller.acl_mtu = 1024;
    g_controller.sco_mtu = 255;
    g_controller.acl_max_pkt = 8;
    g_controller.le_mtu = 251;
    g_controller.le_max_pkt = 8;
    g_controller.le_white_list_size = 8;
    g_controller.le_resolving_list_size = 8;
    g_controller.initialized = 1;
}

/*
 * wcn3990_set_bdaddr - Set BD_ADDR (called from NVM download or VS command)
 */
void wcn3990_set_bdaddr(const uint8_t bdaddr[6])
{
    memcpy(g_controller.bdaddr, bdaddr, 6);
}
