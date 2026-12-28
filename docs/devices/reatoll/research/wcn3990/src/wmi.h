// SPDX-License-Identifier: ISC
// Upstream reference: Linux kernel ath10k wmi.h (ISC)
// Copyright (c) 2005-2011 Atheros Communications Inc.
// Copyright (c) 2011-2017 Qualcomm Atheros, Inc.
// Copyright (c) 2018-2019, The Linux Foundation. All rights reserved.
// Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.

/*
 * wmi.h — Clean-room WMI (WLAN Management Interface) definitions
 *
 * Derived from binary analysis of wlanmdsp.mbn (WCN3990 WLAN DSP firmware)
 * and the open-source Linux kernel ath10k driver (wmi.h).
 *
 * WMI is the CONTROL PLANE protocol between the host driver and the
 * WCN3990 firmware. It carries commands (host→target) and events
 * (target→host) over HTC endpoints on CE pipes 2 (target→host) and
 * 3 (host→target).
 *
 * Command ID structure (32-bit):
 *   Bits [31:24] — PLT private (platform-specific)
 *   Bits [23:12] — Group ID (WMI_GRP_*)
 *   Bits [11:0]  — Command within group
 *
 * Transport: HTC (Host-Target Control) over CE pipes
 *   CE2: target→host (WMI events)
 *   CE3: host→target (WMI commands)
 *
 * IMPORTANT: This is REVIEWABLE DOCUMENTATION derived from binary analysis.
 * It is NOT a loadable replacement. The firmware is PAS-locked.
 *
 * Project: Luma phone (Realme 6 Pro, SM7125, codename reatoll)
 */

#ifndef __WMI_H__
#define __WMI_H__

#include <stdint.h>

/* ==========================================================================
 * Protocol Version
 * ========================================================================== */

#define WMI_PROTOCOL_VERSION    0x0002
#define HTC_PROTOCOL_VERSION    0x0002

/* ==========================================================================
 * WMI Command Header
 * ========================================================================== */

struct wmi_cmd_hdr {
	uint32_t cmd_id;   /* Command ID (see bit layout above) */
} __attribute__((packed));

#define WMI_CMD_HDR_CMD_ID_MASK   0x00FFFFFF
#define WMI_CMD_HDR_CMD_ID_LSB    0
#define WMI_CMD_HDR_PLT_PRIV_MASK 0xFF000000
#define WMI_CMD_HDR_PLT_PRIV_LSB  24

/* ==========================================================================
 * Command Group IDs
 * ========================================================================== */

#define WMI_GRP_START          0x3

enum wmi_cmd_group {
	WMI_GRP_SCAN        = 0x3,   /* Scan operations */
	WMI_GRP_PDEV        = 0x4,   /* PHY device config */
	WMI_GRP_VDEV        = 0x5,   /* Virtual device (VAP) */
	WMI_GRP_PEER        = 0x6,   /* Peer (STA) management */
	WMI_GRP_MGMT        = 0x7,   /* Management frames */
	WMI_GRP_BA_NEG      = 0x8,   /* Block ACK negotiation */
	WMI_GRP_STA_PS      = 0x9,   /* Station power save */
	WMI_GRP_DFS         = 0xA,   /* DFS radar detection */
	WMI_GRP_ROAM        = 0xB,   /* Roaming */
	WMI_GRP_OFL_SCAN    = 0xC,   /* Offloaded scan */
	WMI_GRP_P2P         = 0xD,   /* WiFi Direct (P2P) */
	WMI_GRP_AP_PS       = 0xE,   /* AP power save */
	WMI_GRP_RATE_CTRL   = 0xF,   /* Rate control */
	WMI_GRP_PROFILE     = 0x10,  /* WLAN profiling */
	WMI_GRP_SUSPEND     = 0x11,  /* Suspend/resume */
	WMI_GRP_BCN_FILTER  = 0x12,  /* Beacon filtering */
	WMI_GRP_WOW         = 0x13,  /* Wake-on-WLAN */
	WMI_GRP_RTT         = 0x14,  /* Round-trip time */
	WMI_GRP_SPECTRAL    = 0x15,  /* Spectral scan */
	WMI_GRP_STATS       = 0x16,  /* Statistics */
	WMI_GRP_ARP_NS_OFL  = 0x17,  /* ARP/NS offload */
	WMI_GRP_NLO_OFL     = 0x18,  /* Network list offload */
	WMI_GRP_GTK_OFL     = 0x19,  /* GTK rekey offload */
	WMI_GRP_CSA_OFL     = 0x1A,  /* Channel switch offload */
	WMI_GRP_CHATTER     = 0x1B,  /* Chatter (coex) */
	WMI_GRP_TID_ADDBA   = 0x1C,  /* TID-specific ADDBA */
	WMI_GRP_MISC        = 0x1D,  /* Miscellaneous */
	WMI_GRP_GPIO        = 0x1E,  /* GPIO */
};

/* Command ID within group: ((grp_id) << 12) | cmd_num */
#define WMI_CMD_GRP(grp_id)   (((grp_id) << 12) | 0x1)
#define WMI_EVT_GRP_START_ID(grp_id)  ((grp_id) << 12)

/* ==========================================================================
 * Command IDs — by group
 * ========================================================================== */

/* --- Group 0x0: System --- */
#define WMI_INIT_CMDID                    0x1

/* --- Group 0x3: Scan --- */
#define WMI_START_SCAN_CMDID              WMI_CMD_GRP(WMI_GRP_SCAN)        /* 0x3001 */
#define WMI_STOP_SCAN_CMDID               (WMI_CMD_GRP(WMI_GRP_SCAN) + 1)  /* 0x3002 */
#define WMI_SCAN_CHAN_LIST_CMDID          (WMI_CMD_GRP(WMI_GRP_SCAN) + 2)  /* 0x3003 */
#define WMI_SCAN_SCH_PRIO_TBL_CMDID       (WMI_CMD_GRP(WMI_GRP_SCAN) + 3)  /* 0x3004 */

/* --- Group 0x4: PDEV (PHY device) --- */
#define WMI_PDEV_SET_REGDOMAIN_CMDID      WMI_CMD_GRP(WMI_GRP_PDEV)        /* 0x4001 */
#define WMI_PDEV_SET_CHANNEL_CMDID        (WMI_CMD_GRP(WMI_GRP_PDEV) + 1)  /* 0x4002 */
#define WMI_PDEV_SET_PARAM_CMDID          (WMI_CMD_GRP(WMI_GRP_PDEV) + 2)  /* 0x4003 */
#define WMI_PDEV_PKTLOG_ENABLE_CMDID      (WMI_CMD_GRP(WMI_GRP_PDEV) + 3)  /* 0x4004 */
#define WMI_PDEV_PKTLOG_DISABLE_CMDID     (WMI_CMD_GRP(WMI_GRP_PDEV) + 4)  /* 0x4005 */
#define WMI_PDEV_SET_WMM_PARAMS_CMDID     (WMI_CMD_GRP(WMI_GRP_PDEV) + 5)  /* 0x4006 */
#define WMI_PDEV_SET_HT_CAP_IE_CMDID      (WMI_CMD_GRP(WMI_GRP_PDEV) + 6)  /* 0x4007 */
#define WMI_PDEV_SET_VHT_CAP_IE_CMDID     (WMI_CMD_GRP(WMI_GRP_PDEV) + 7)  /* 0x4008 */
#define WMI_PDEV_SET_DSCP_TID_MAP_CMDID   (WMI_CMD_GRP(WMI_GRP_PDEV) + 8)  /* 0x4009 */
#define WMI_PDEV_SET_QUIET_MODE_CMDID     (WMI_CMD_GRP(WMI_GRP_PDEV) + 9)  /* 0x400A */
#define WMI_PDEV_GREEN_AP_PS_ENABLE_CMDID (WMI_CMD_GRP(WMI_GRP_PDEV) + 10) /* 0x400B */
#define WMI_PDEV_GET_TPC_CONFIG_CMDID     (WMI_CMD_GRP(WMI_GRP_PDEV) + 11) /* 0x400C */
#define WMI_PDEV_SET_BASE_MACADDR_CMDID   (WMI_CMD_GRP(WMI_GRP_PDEV) + 12) /* 0x400D */

/* --- Group 0x5: VDEV (Virtual device / VAP) --- */
#define WMI_VDEV_CREATE_CMDID             WMI_CMD_GRP(WMI_GRP_VDEV)        /* 0x5001 */
#define WMI_VDEV_DELETE_CMDID             (WMI_CMD_GRP(WMI_GRP_VDEV) + 1)  /* 0x5002 */
#define WMI_VDEV_START_REQUEST_CMDID      (WMI_CMD_GRP(WMI_GRP_VDEV) + 2)  /* 0x5003 */
#define WMI_VDEV_RESTART_REQUEST_CMDID    (WMI_CMD_GRP(WMI_GRP_VDEV) + 3)  /* 0x5004 */
#define WMI_VDEV_UP_CMDID                 (WMI_CMD_GRP(WMI_GRP_VDEV) + 4)  /* 0x5005 */
#define WMI_VDEV_STOP_CMDID               (WMI_CMD_GRP(WMI_GRP_VDEV) + 5)  /* 0x5006 */
#define WMI_VDEV_DOWN_CMDID               (WMI_CMD_GRP(WMI_GRP_VDEV) + 6)  /* 0x5007 */
#define WMI_VDEV_SET_PARAM_CMDID          (WMI_CMD_GRP(WMI_GRP_VDEV) + 7)  /* 0x5008 */
#define WMI_VDEV_INSTALL_KEY_CMDID        (WMI_CMD_GRP(WMI_GRP_VDEV) + 8)  /* 0x5009 */

/* --- Group 0x6: PEER (Station) --- */
#define WMI_PEER_CREATE_CMDID             WMI_CMD_GRP(WMI_GRP_PEER)        /* 0x6001 */
#define WMI_PEER_DELETE_CMDID             (WMI_CMD_GRP(WMI_GRP_PEER) + 1)  /* 0x6002 */
#define WMI_PEER_FLUSH_TIDS_CMDID         (WMI_CMD_GRP(WMI_GRP_PEER) + 2)  /* 0x6003 */
#define WMI_PEER_SET_PARAM_CMDID          (WMI_CMD_GRP(WMI_GRP_PEER) + 3)  /* 0x6004 */
#define WMI_PEER_ASSOC_CMDID              (WMI_CMD_GRP(WMI_GRP_PEER) + 4)  /* 0x6005 */
#define WMI_PEER_ADD_WDS_ENTRY_CMDID      (WMI_CMD_GRP(WMI_GRP_PEER) + 5)  /* 0x6006 */
#define WMI_PEER_REMOVE_WDS_ENTRY_CMDID   (WMI_CMD_GRP(WMI_GRP_PEER) + 6)  /* 0x6007 */
#define WMI_PEER_MCAST_GROUP_CMDID        (WMI_CMD_GRP(WMI_GRP_PEER) + 7)  /* 0x6008 */

/* --- Group 0x7: MGMT (Management frames) --- */
#define WMI_BCN_TX_CMDID                  WMI_CMD_GRP(WMI_GRP_MGMT)        /* 0x7001 */
#define WMI_PDEV_SEND_BCN_CMDID           (WMI_CMD_GRP(WMI_GRP_MGMT) + 1)  /* 0x7002 */
#define WMI_BCN_TMPL_CMDID                (WMI_CMD_GRP(WMI_GRP_MGMT) + 2)  /* 0x7003 */
#define WMI_BCN_FILTER_RX_CMDID           (WMI_CMD_GRP(WMI_GRP_MGMT) + 3)  /* 0x7004 */
#define WMI_PRB_REQ_FILTER_RX_CMDID       (WMI_CMD_GRP(WMI_GRP_MGMT) + 4)  /* 0x7005 */
#define WMI_MGMT_TX_CMDID                 (WMI_CMD_GRP(WMI_GRP_MGMT) + 5)  /* 0x7006 */
#define WMI_PRB_TMPL_CMDID                (WMI_CMD_GRP(WMI_GRP_MGMT) + 6)  /* 0x7007 */

/* --- Group 0x8: BA_NEG (Block ACK negotiation) --- */
#define WMI_ADDBA_CLEAR_RESP_CMDID        WMI_CMD_GRP(WMI_GRP_BA_NEG)      /* 0x8001 */
#define WMI_ADDBA_SEND_CMDID              (WMI_CMD_GRP(WMI_GRP_BA_NEG) + 1)/* 0x8002 */
#define WMI_ADDBA_STATUS_CMDID            (WMI_CMD_GRP(WMI_GRP_BA_NEG) + 2)/* 0x8003 */
#define WMI_DELBA_SEND_CMDID              (WMI_CMD_GRP(WMI_GRP_BA_NEG) + 3)/* 0x8004 */
#define WMI_ADDBA_SET_RESP_CMDID          (WMI_CMD_GRP(WMI_GRP_BA_NEG) + 4)/* 0x8005 */
#define WMI_SEND_SINGLEAMSDU_CMDID        (WMI_CMD_GRP(WMI_GRP_BA_NEG) + 5)/* 0x8006 */

/* --- Group 0x9: STA_PS (Station power save) --- */
#define WMI_STA_POWERSAVE_MODE_CMDID      WMI_CMD_GRP(WMI_GRP_STA_PS)      /* 0x9001 */
#define WMI_STA_POWERSAVE_PARAM_CMDID     (WMI_CMD_GRP(WMI_GRP_STA_PS) + 1)/* 0x9002 */
#define WMI_STA_MIMO_PS_MODE_CMDID        (WMI_CMD_GRP(WMI_GRP_STA_PS) + 2)/* 0x9003 */

/* --- Group 0xA: DFS --- */
#define WMI_PDEV_DFS_ENABLE_CMDID         WMI_CMD_GRP(WMI_GRP_DFS)         /* 0xA001 */
#define WMI_PDEV_DFS_DISABLE_CMDID        (WMI_CMD_GRP(WMI_GRP_DFS) + 1)   /* 0xA002 */

/* --- Group 0xB: ROAM --- */
#define WMI_ROAM_SCAN_MODE               WMI_CMD_GRP(WMI_GRP_ROAM)         /* 0xB001 */

/* --- Group 0xC: OFL_SCAN (Offloaded scan) --- */
#define WMI_OFL_SCAN_ADD_AP_PROFILE      WMI_CMD_GRP(WMI_GRP_OFL_SCAN)     /* 0xC001 */

/* --- Group 0xD: P2P (WiFi Direct) --- */
#define WMI_P2P_DEV_SET_DEVICE_INFO      WMI_CMD_GRP(WMI_GRP_P2P)          /* 0xD001 */
#define WMI_P2P_SET_VENDOR_IE_DATA_CMDID  (WMI_CMD_GRP(WMI_GRP_P2P) + 1)   /* 0xD002 */

/* --- Group 0xE: AP_PS (AP power save) --- */
#define WMI_AP_PS_PEER_PARAM_CMDID       WMI_CMD_GRP(WMI_GRP_AP_PS)        /* 0xE001 */
#define WMI_AP_PS_PEER_UAPSD_COEX_CMDID  (WMI_CMD_GRP(WMI_GRP_AP_PS) + 1)  /* 0xE002 */

/* --- Group 0xF: RATE_CTRL --- */
#define WMI_PEER_RATE_RETRY_SCHED_CMDID  WMI_CMD_GRP(WMI_GRP_RATE_CTRL)    /* 0xF001 */

/* --- Group 0x10: PROFILE --- */
#define WMI_WLAN_PROFILE_TRIGGER_CMDID           WMI_CMD_GRP(WMI_GRP_PROFILE)      /* 0x10001 */
#define WMI_WLAN_PROFILE_SET_HIST_INTVL_CMDID    (WMI_CMD_GRP(WMI_GRP_PROFILE) + 1) /* 0x10002 */
#define WMI_WLAN_PROFILE_GET_PROFILE_DATA_CMDID  (WMI_CMD_GRP(WMI_GRP_PROFILE) + 2) /* 0x10003 */
#define WMI_WLAN_PROFILE_ENABLE_PROFILE_ID_CMDID (WMI_CMD_GRP(WMI_GRP_PROFILE) + 3) /* 0x10004 */
#define WMI_WLAN_PROFILE_LIST_PROFILE_ID_CMDID   (WMI_CMD_GRP(WMI_GRP_PROFILE) + 4) /* 0x10005 */

/* --- Group 0x11: SUSPEND --- */
#define WMI_PDEV_SUSPEND_CMDID            WMI_CMD_GRP(WMI_GRP_SUSPEND)     /* 0x11001 */
#define WMI_PDEV_RESUME_CMDID             (WMI_CMD_GRP(WMI_GRP_SUSPEND) + 1)/* 0x11002 */

/* --- Group 0x12: BCN_FILTER --- */
#define WMI_ADD_BCN_FILTER_CMDID          WMI_CMD_GRP(WMI_GRP_BCN_FILTER)  /* 0x12001 */
#define WMI_RMV_BCN_FILTER_CMDID          (WMI_CMD_GRP(WMI_GRP_BCN_FILTER) + 1)/* 0x12002 */

/* --- Group 0x13: WOW (Wake-on-WLAN) --- */
#define WMI_WOW_ADD_WAKE_PATTERN_CMDID           WMI_CMD_GRP(WMI_GRP_WOW)         /* 0x13001 */
#define WMI_WOW_DEL_WAKE_PATTERN_CMDID           (WMI_CMD_GRP(WMI_GRP_WOW) + 1)   /* 0x13002 */
#define WMI_WOW_ENABLE_DISABLE_WAKE_EVENT_CMDID  (WMI_CMD_GRP(WMI_GRP_WOW) + 2)   /* 0x13003 */
#define WMI_WOW_ENABLE_CMDID                     (WMI_CMD_GRP(WMI_GRP_WOW) + 3)   /* 0x13004 */
#define WMI_WOW_HOSTWAKEUP_FROM_SLEEP_CMDID      (WMI_CMD_GRP(WMI_GRP_WOW) + 4)   /* 0x13005 */

/* --- Group 0x14: RTT (Round-trip time) --- */
#define WMI_RTT_MEASREQ_CMDID             WMI_CMD_GRP(WMI_GRP_RTT)         /* 0x14001 */
#define WMI_RTT_TSF_CMDID                 (WMI_CMD_GRP(WMI_GRP_RTT) + 1)   /* 0x14002 */

/* --- Group 0x15: SPECTRAL --- */
#define WMI_VDEV_SPECTRAL_SCAN_CONFIGURE_CMDID  WMI_CMD_GRP(WMI_GRP_SPECTRAL)     /* 0x15001 */
#define WMI_VDEV_SPECTRAL_SCAN_ENABLE_CMDID     (WMI_CMD_GRP(WMI_GRP_SPECTRAL) + 1)/* 0x15002 */

/* --- Group 0x16: STATS --- */
#define WMI_REQUEST_STATS_CMDID           WMI_CMD_GRP(WMI_GRP_STATS)       /* 0x16001 */

/* --- Group 0x17: ARP_NS_OFL --- */
#define WMI_SET_ARP_NS_OFFLOAD_CMDID      WMI_CMD_GRP(WMI_GRP_ARP_NS_OFL)  /* 0x17001 */

/* --- Group 0x18: NLO_OFL (Network list offload) --- */
#define WMI_NETWORK_LIST_OFFLOAD_CONFIG_CMDID  WMI_CMD_GRP(WMI_GRP_NLO_OFL) /* 0x18001 */

/* --- Group 0x19: GTK_OFL (GTK rekey offload) --- */
#define WMI_GTK_OFFLOAD_CMDID             WMI_CMD_GRP(WMI_GRP_GTK_OFL)     /* 0x19001 */

/* --- Group 0x1A: CSA_OFL (Channel switch offload) --- */
#define WMI_CSA_OFFLOAD_ENABLE_CMDID      WMI_CMD_GRP(WMI_GRP_CSA_OFL)     /* 0x1A001 */
#define WMI_CSA_OFFLOAD_CHANSWITCH_CMDID  (WMI_CMD_GRP(WMI_GRP_CSA_OFL) + 1)/* 0x1A002 */

/* --- Group 0x1B: CHATTER --- */
#define WMI_CHATTER_SET_MODE_CMDID        WMI_CMD_GRP(WMI_GRP_CHATTER)     /* 0x1B001 */

/* --- Group 0x1C: TID_ADDBA --- */
#define WMI_PEER_TID_ADDBA_CMDID          WMI_CMD_GRP(WMI_GRP_TID_ADDBA)   /* 0x1C001 */
#define WMI_PEER_TID_DELBA_CMDID          (WMI_CMD_GRP(WMI_GRP_TID_ADDBA) + 1)/* 0x1C002 */

/* --- Group 0x1D: MISC --- */
#define WMI_ECHO_CMDID                    WMI_CMD_GRP(WMI_GRP_MISC)        /* 0x1D001 */
#define WMI_PDEV_UTF_CMDID                (WMI_CMD_GRP(WMI_GRP_MISC) + 1)  /* 0x1D002 */
#define WMI_DBGLOG_CFG_CMDID              (WMI_CMD_GRP(WMI_GRP_MISC) + 2)  /* 0x1D003 */
#define WMI_PDEV_QVIT_CMDID               (WMI_CMD_GRP(WMI_GRP_MISC) + 3)  /* 0x1D004 */
#define WMI_PDEV_FTM_INTG_CMDID           (WMI_CMD_GRP(WMI_GRP_MISC) + 4)  /* 0x1D005 */
#define WMI_VDEV_SET_KEEPALIVE_CMDID      (WMI_CMD_GRP(WMI_GRP_MISC) + 5)  /* 0x1D006 */
#define WMI_VDEV_GET_KEEPALIVE_CMDID      (WMI_CMD_GRP(WMI_GRP_MISC) + 6)  /* 0x1D007 */
#define WMI_FORCE_FW_HANG_CMDID           (WMI_CMD_GRP(WMI_GRP_MISC) + 7)  /* 0x1D008 */

/* --- Group 0x1E: GPIO --- */
#define WMI_GPIO_CONFIG_CMDID             WMI_CMD_GRP(WMI_GRP_GPIO)        /* 0x1E001 */
#define WMI_GPIO_OUTPUT_CMDID             (WMI_CMD_GRP(WMI_GRP_GPIO) + 1)  /* 0x1E002 */

/* ==========================================================================
 * Event IDs — by group
 * ========================================================================== */

/* --- System events --- */
#define WMI_SERVICE_READY_EVENTID         0x1
#define WMI_READY_EVENTID                 0x2
#define WMI_SERVICE_AVAILABLE_EVENTID     0x3

/* --- Group 0x3: Scan events --- */
#define WMI_SCAN_EVENTID                  WMI_EVT_GRP_START_ID(WMI_GRP_SCAN)  /* 0x3000 */

/* --- Group 0x4: PDEV events --- */
#define WMI_PDEV_TPC_CONFIG_EVENTID       WMI_EVT_GRP_START_ID(WMI_GRP_PDEV)  /* 0x4000 */
#define WMI_CHAN_INFO_EVENTID             (WMI_EVT_GRP_START_ID(WMI_GRP_PDEV) + 1) /* 0x4001 */
#define WMI_PHYERR_EVENTID                (WMI_EVT_GRP_START_ID(WMI_GRP_PDEV) + 2) /* 0x4002 */

/* --- Group 0x5: VDEV events --- */
#define WMI_VDEV_START_RESP_EVENTID       WMI_EVT_GRP_START_ID(WMI_GRP_VDEV)  /* 0x5000 */
#define WMI_VDEV_STOPPED_EVENTID          (WMI_EVT_GRP_START_ID(WMI_GRP_VDEV) + 1) /* 0x5001 */
#define WMI_VDEV_INSTALL_KEY_COMPLETE_EVENTID (WMI_EVT_GRP_START_ID(WMI_GRP_VDEV) + 2) /* 0x5002 */

/* --- Group 0x6: PEER events --- */
#define WMI_PEER_STA_KICKOUT_EVENTID      WMI_EVT_GRP_START_ID(WMI_GRP_PEER)  /* 0x6000 */

/* --- Group 0x7: MGMT events --- */
#define WMI_MGMT_RX_EVENTID               WMI_EVT_GRP_START_ID(WMI_GRP_MGMT)  /* 0x7000 */
#define WMI_HOST_SWBA_EVENTID             (WMI_EVT_GRP_START_ID(WMI_GRP_MGMT) + 1) /* 0x7001 */
#define WMI_TBTTOFFSET_UPDATE_EVENTID     (WMI_EVT_GRP_START_ID(WMI_GRP_MGMT) + 2) /* 0x7002 */

/* --- Group 0x8: BA_NEG events --- */
#define WMI_TX_DELBA_COMPLETE_EVENTID     WMI_EVT_GRP_START_ID(WMI_GRP_BA_NEG) /* 0x8000 */
#define WMI_TX_ADDBA_COMPLETE_EVENTID     (WMI_EVT_GRP_START_ID(WMI_GRP_BA_NEG) + 1) /* 0x8001 */

/* --- Group 0xB: ROAM events --- */
#define WMI_ROAM_EVENTID                  WMI_EVT_GRP_START_ID(WMI_GRP_ROAM)  /* 0xB000 */

/* --- Group 0x13: WOW events --- */
#define WMI_WOW_WAKEUP_HOST_EVENTID       WMI_EVT_GRP_START_ID(WMI_GRP_WOW)   /* 0x13000 */

/* --- Group 0x14: RTT events --- */
#define WMI_RTT_MEASUREMENT_REPORT_EVENTID WMI_EVT_GRP_START_ID(WMI_GRP_RTT)  /* 0x14000 */
#define WMI_TSF_MEASUREMENT_REPORT_EVENTID (WMI_EVT_GRP_START_ID(WMI_GRP_RTT) + 1) /* 0x14001 */
#define WMI_RTT_ERROR_REPORT_EVENTID      (WMI_EVT_GRP_START_ID(WMI_GRP_RTT) + 2) /* 0x14002 */

/* --- Group 0x19: GTK_OFL events --- */
#define WMI_GTK_OFFLOAD_STATUS_EVENTID    WMI_EVT_GRP_START_ID(WMI_GRP_GTK_OFL) /* 0x19000 */
#define WMI_GTK_REKEY_FAIL_EVENTID        (WMI_EVT_GRP_START_ID(WMI_GRP_GTK_OFL) + 1) /* 0x19001 */

/* --- Group 0x1A: CSA_OFL events --- */
#define WMI_CSA_HANDLING_EVENTID          WMI_EVT_GRP_START_ID(WMI_GRP_CSA_OFL) /* 0x1A000 */

/* --- Group 0x1D: MISC events --- */
#define WMI_ECHO_EVENTID                  WMI_EVT_GRP_START_ID(WMI_GRP_MISC)  /* 0x1D000 */
#define WMI_PDEV_UTF_EVENTID              (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 1) /* 0x1D001 */
#define WMI_DEBUG_MESG_EVENTID            (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 2) /* 0x1D002 */
#define WMI_UPDATE_STATS_EVENTID          (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 3) /* 0x1D003 */
#define WMI_DEBUG_PRINT_EVENTID           (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 4) /* 0x1D004 */
#define WMI_DCS_INTERFERENCE_EVENTID      (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 5) /* 0x1D005 */
#define WMI_PDEV_QVIT_EVENTID             (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 6) /* 0x1D006 */
#define WMI_WLAN_PROFILE_DATA_EVENTID     (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 7) /* 0x1D007 */
#define WMI_PDEV_FTM_INTG_EVENTID         (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 8) /* 0x1D008 */
#define WMI_WLAN_FREQ_AVOID_EVENTID       (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 9) /* 0x1D009 */
#define WMI_VDEV_GET_KEEPALIVE_EVENTID    (WMI_EVT_GRP_START_ID(WMI_GRP_MISC) + 10) /* 0x1D00A */

/* --- Group 0x1E: GPIO events --- */
#define WMI_GPIO_INPUT_EVENTID            WMI_EVT_GRP_START_ID(WMI_GRP_GPIO)  /* 0x1E000 */

/* ==========================================================================
 * 10.x firmware event IDs (high range)
 * ========================================================================== */

#define WMI_10X_SERVICE_READY_EVENTID     0x8000
#define WMI_10X_READY_EVENTID             0x8001
#define WMI_10X_START_EVENTID             0x9000
#define WMI_10X_END_EVENTID               0x9FFF

#define WMI_10X_SCAN_EVENTID              0x9000
#define WMI_10X_ECHO_EVENTID              0x9001
#define WMI_10X_DEBUG_MESG_EVENTID        0x9002
#define WMI_10X_UPDATE_STATS_EVENTID      0x9003
#define WMI_10X_INST_RSSI_STATS_EVENTID   0x9004
#define WMI_10X_VDEV_START_RESP_EVENTID   0x9005
#define WMI_10X_VDEV_STANDBY_REQ_EVENTID  0x9006
#define WMI_10X_VDEV_RESUME_REQ_EVENTID   0x9007
#define WMI_10X_VDEV_STOPPED_EVENTID      0x9008
#define WMI_10X_PEER_STA_KICKOUT_EVENTID  0x9009
#define WMI_10X_HOST_SWBA_EVENTID         0x900A
#define WMI_10X_TBTTOFFSET_UPDATE_EVENTID 0x900B
#define WMI_10X_MGMT_RX_EVENTID           0x900C
#define WMI_10X_CHAN_INFO_EVENTID         0x900D
#define WMI_10X_PHYERR_EVENTID            0x900E
#define WMI_10X_ROAM_EVENTID              0x900F
#define WMI_10X_DEBUG_PRINT_EVENTID       0x9010
#define WMI_10X_PDEV_QVIT_EVENTID         0x9011
#define WMI_10X_WLAN_PROFILE_DATA_EVENTID 0x9012
#define WMI_10X_RTT_MEASUREMENT_REPORT_EVENTID 0x9013

/* ==========================================================================
 * WMI Service Bitmap (from WMI_SERVICE_READY_EVENTID)
 * ========================================================================== */

/*
 * The firmware reports its capabilities via a service bitmap.
 * Each bit represents a service feature. Key services include:
 */

enum wmi_service_bit {
	WMI_SERVICE_BEACON_OFFLOAD = 0,
	WMI_SERVICE_SCAN_OFFLOAD,
	WMI_SERVICE_ROAM_OFFLOAD,
	WMI_SERVICE_BCN_MISS_OFFLOAD,
	WMI_SERVICE_STA_PWRSAVE,
	WMI_SERVICE_STA_ADVANCED_PWRSAVE,
	WMI_SERVICE_AP_UAPSD,
	WMI_SERVICE_AP_DFS,
	WMI_SERVICE_11AC,
	WMI_SERVICE_BLOCKACK,
	WMI_SERVICE_PHYERR,
	WMI_SERVICE_BCN_FILTER,
	WMI_SERVICE_RTT,
	WMI_SERVICE_RATECTRL,
	WMI_SERVICE_WOW,
	WMI_SERVICE_RATECTRL_CACHE,
	WMI_SERVICE_IRAM_TIDS,
	WMI_SERVICE_ARPNS_OFFLOAD,
	WMI_SERVICE_NLO,
	WMI_SERVICE_GTK_OFFLOAD,
	WMI_SERVICE_SCAN_SCH,
	WMI_SERVICE_CSA_OFFLOAD,
	WMI_SERVICE_CHATTER,
	WMI_SERVICE_COEX_FREQAVOID,
	WMI_SERVICE_PACKET_POWER_SAVE,
	WMI_SERVICE_FORCE_FW_HANG,
	WMI_SERVICE_GPIO,
	WMI_SERVICE_STA_DTIM_PS_MODULATED_DTIM,
	WMI_SERVICE_STA_UAPSD_BASIC_AUTO_TRIG,
	WMI_SERVICE_STA_UAPSD_VAR_AUTO_TRIG,
	WMI_SERVICE_STA_KEEP_ALIVE,
	WMI_SERVICE_TX_ENCAP,
	WMI_SERVICE_BURST,
	WMI_SERVICE_SMART_ANTENNA_SW_SUPPORT,
	WMI_SERVICE_SMART_ANTENNA_HW_SUPPORT,
	WMI_SERVICE_ROAM_SCAN_OFFLOAD,
	WMI_SERVICE_AP_PS_DETECT_OUT_OF_SYNC,
	WMI_SERVICE_EARLY_RX,
	WMI_SERVICE_STA_SMPS,
	WMI_SERVICE_FWTEST,
	WMI_SERVICE_STA_WMMAC,
	WMI_SERVICE_TDLS,
	WMI_SERVICE_MCC_BCN_INTERVAL_CHANGE,
	WMI_SERVICE_ADAPTIVE_OCS,
	WMI_SERVICE_BA_SSN_SUPPORT,
	WMI_SERVICE_FILTER_IPSEC_NATKEEPALIVE,
	WMI_SERVICE_WLAN_HB,
	WMI_SERVICE_LTE_ANT_SHARE_SUPPORT,
	WMI_SERVICE_BATCH_SCAN,
	WMI_SERVICE_QPOWER,
	WMI_SERVICE_PLMREQ,
	WMI_SERVICE_THERMAL_MGMT,
	WMI_SERVICE_RMC,
	WMI_SERVICE_MHF_OFFLOAD,
	WMI_SERVICE_COEX_SAR,
	WMI_SERVICE_BCN_TXRATE_OVERRIDE,
	WMI_SERVICE_NAN,
	WMI_SERVICE_L1SS_STAT,
	WMI_SERVICE_ESTIMATE_LINKSPEED,
	WMI_SERVICE_OBSS_SCAN,
	WMI_SERVICE_TDLS_OFFCHAN,
	WMI_SERVICE_TDLS_UAPSD_BUFFER_STA,
	WMI_SERVICE_TDLS_UAPSD_SLEEP_STA,
	WMI_SERVICE_IBSS_PWRSAVE,
	WMI_SERVICE_LPASS,
	WMI_SERVICE_EXTSCAN,
	WMI_SERVICE_D0WOW,
	WMI_SERVICE_HSOFFLOAD,
	WMI_SERVICE_ROAM_HO_OFFLOAD,
	WMI_SERVICE_RX_FULL_REORDER,
	WMI_SERVICE_DHCP_OFFLOAD,
	WMI_SERVICE_STA_RX_IPA_OFFLOAD_SUPPORT,
	WMI_SERVICE_MDNS_OFFLOAD,
	WMI_SERVICE_SAP_AUTH_OFFLOAD,
	WMI_SERVICE_ATF,
	WMI_SERVICE_COEX_GPIO,
	WMI_SERVICE_ENHANCED_PROXY_STA,
	WMI_SERVICE_TT,
	WMI_SERVICE_PEER_CACHING,
	WMI_SERVICE_AUX_SPECTRAL_INTF,
	WMI_SERVICE_AUX_CHAN_LOAD_INTF,
	WMI_SERVICE_BSS_CHANNEL_INFO_64,
	WMI_SERVICE_EXT_RES_CFG_SUPPORT,
	WMI_SERVICE_MESH_11S,
	WMI_SERVICE_MESH_NON_11S,
	WMI_SERVICE_PEER_STATS,
	WMI_SERVICE_RESTRT_CHNL_SUPPORT,
	WMI_SERVICE_PERIODIC_CHAN_STAT_SUPPORT,
	WMI_SERVICE_TX_MODE_PUSH_ONLY,
	WMI_SERVICE_TX_MODE_PUSH_PULL,
	WMI_SERVICE_TX_MODE_DYNAMIC,
	WMI_SERVICE_VDEV_RX_FILTER,
	WMI_SERVICE_BTCOEX,
	WMI_SERVICE_CHECK_CAL_VERSION,
	WMI_SERVICE_DBGLOG_WARN2,
	WMI_SERVICE_BTCOEX_DUTY_CYCLE,
	WMI_SERVICE_4_WIRE_COEX_SUPPORT,
	WMI_SERVICE_EXTENDED_NSS_SUPPORT,
	WMI_SERVICE_PROG_GPIO_BAND_SELECT,
	WMI_SERVICE_SMART_LOGGING_SUPPORT,
	WMI_SERVICE_TDLS_CONN_TRACKER_IN_HOST_MODE,
	WMI_SERVICE_TDLS_EXPLICIT_MODE_ONLY,
	WMI_SERVICE_MGMT_TX_WMI,
	WMI_SERVICE_TDLS_WIDER_BANDWIDTH,
	WMI_SERVICE_HTT_MGMT_TX_COMP_VALID_FLAGS,
	/* ... additional services up to bit 127+ ... */
};

/* ==========================================================================
 * Key WMI Structure Definitions
 * ========================================================================== */

/*
 * All WMI structures use u32 members only (4-byte aligned).
 * No bitfields, no packed attributes — each member is naturally aligned.
 * u8/u16 fields are encoded within u32 variables using mask/shift macros.
 */

/* WMI_INIT_CMDID (0x1) — Initialize firmware */
struct wmi_init_cmd {
	uint32_t num_host_mem_chunks;
	/* Followed by host memory chunk descriptors */
};

/* WMI_START_SCAN_CMDID (0x3001) — Start scan */
struct wmi_start_scan_cmd {
	uint32_t scan_id;          /* Scan request ID */
	uint32_t scan_req_id;      /* Request identifier */
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t scan_type;        /* Scan type (active, passive) */
	uint32_t dwell_time_active;   /* Active dwell time (ms) */
	uint32_t dwell_time_passive;  /* Passive dwell time (ms) */
	uint32_t min_rest_time;    /* Min rest time between scans */
	uint32_t max_rest_time;    /* Max rest time between scans */
	uint32_t repeat_probe_time; /* Probe repeat time */
	uint32_t probe_spacing_time; /* Probe spacing */
	uint32_t idle_time;        /* Idle time */
	uint32_t max_scan_time;    /* Max scan duration */
	uint32_t probe_delay;      /* Probe delay */
	uint32_t num_channels;     /* Number of channels to scan */
	/* Followed by channel list */
};

/* WMI_PDEV_SET_REGDOMAIN_CMDID (0x4001) — Set regulatory domain */
struct wmi_pdev_set_regdomain_cmd {
	uint32_t reg_domain;       /* Regulatory domain code */
	uint32_t reg_dmn2g;        /* 2.4 GHz regulatory domain */
	uint32_t reg_dmn5g;        /* 5 GHz regulatory domain */
	uint32_t conformance_test_limit_2g;  /* 2.4 GHz power limit */
	uint32_t conformance_test_limit_5g;  /* 5 GHz power limit */
};

/* WMI_PDEV_SET_CHANNEL_CMDID (0x4002) — Set operating channel */
struct wmi_pdev_set_channel_cmd {
	uint32_t pdev_id;          /* PHY device ID */
	uint32_t chan_freq;        /* Channel frequency (MHz) */
	uint32_t chan_phymode;     /* PHY mode (11a, 11g, 11n, 11ac) */
	uint32_t chan_flags;       /* Channel flags */
	uint32_t chan_ieee;        /* IEEE channel number */
	uint32_t chan_maxpower;    /* Max TX power (dBm) */
	uint32_t chan_maxregpower; /* Max regulatory power (dBm) */
	uint32_t chan_antenna_max; /* Max antenna gain */
};

/* WMI_VDEV_CREATE_CMDID (0x5001) — Create virtual device */
struct wmi_vdev_create_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t vdev_type;        /* Type (STA, AP, IBSS, monitor) */
	uint32_t vdev_subtype;     /* Subtype */
	uint32_t mac_addr[3];      /* MAC address (6 bytes in 3 u32s) */
	uint32_t vdev_flags;       /* Creation flags */
};

/* WMI_VDEV_START_REQUEST_CMDID (0x5003) — Start VDEV */
struct wmi_vdev_start_request_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t chan_freq;        /* Channel frequency */
	uint32_t chan_phymode;     /* PHY mode */
	uint32_t chan_flags;       /* Channel flags */
	uint32_t chan_ieee;        /* IEEE channel number */
	uint32_t chan_maxpower;    /* Max TX power */
	uint32_t chan_maxregpower; /* Max regulatory power */
	uint32_t chan_antenna_max; /* Max antenna gain */
	uint32_t beacon_interval;  /* Beacon interval (TUs) */
	uint32_t dtim_period;      /* DTIM period */
	uint32_t hidden_ssid;      /* Hidden SSID flag */
	uint32_t ssid_len;         /* SSID length */
	/* Followed by SSID bytes */
};

/* WMI_PEER_CREATE_CMDID (0x6001) — Create peer (STA) */
struct wmi_peer_create_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t peer_mac[3];      /* Peer MAC address */
	uint32_t peer_type;        /* Peer type */
	uint32_t peer_flags;       /* Peer flags */
};

/* WMI_PEER_ASSOC_CMDID (0x6005) — Associate with peer */
struct wmi_peer_assoc_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t peer_mac[3];      /* Peer MAC address */
	uint32_t peer_associd;     /* Association ID */
	uint32_t peer_flags;       /* Association flags */
	uint32_t peer_caps;        /* Peer capabilities */
	uint32_t peer_listen_intval; /* Listen interval */
	uint32_t peer_ht_caps;     /* HT capabilities */
	uint32_t peer_vht_caps;    /* VHT capabilities */
	uint32_t peer_num_spatial_streams; /* Number of spatial streams */
	uint32_t peer_assoc_type;  /* Association type */
	uint32_t peer_amsdu_count; /* A-MSDU count */
	uint32_t peer_amsdu_size;  /* A-MSDU size */
};

/* WMI_VDEV_INSTALL_KEY_CMDID (0x5009) — Install encryption key */
struct wmi_vdev_install_key_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t key_idx;          /* Key index */
	uint32_t key_flags;        /* Key flags (TX/RX usage) */
	uint32_t key_cipher;       /* Cipher type (WEP, TKIP, CCMP, etc.) */
	uint32_t key_len;          /* Key length */
	uint32_t key_rsc[2];       /* Receive sequence counter */
	uint32_t key_tsc[2];       /* Transmit sequence counter */
	/* Followed by key data */
};

/* WMI_STA_POWERSAVE_MODE_CMDID (0x9001) — Set STA power save mode */
struct wmi_sta_powersave_mode_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t ps_mode;          /* Power save mode (enable/disable) */
};

/* WMI_PDEV_DFS_ENABLE_CMDID (0xA001) — Enable DFS */
struct wmi_pdev_dfs_enable_cmd {
	uint32_t pdev_id;          /* PHY device ID */
	uint32_t dfs_enable;       /* Enable flag */
};

/* WMI_WOW_ADD_WAKE_PATTERN_CMDID (0x13001) — Add WoW wake pattern */
struct wmi_wow_add_wake_pattern_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t pattern_id;       /* Pattern ID */
	uint32_t pattern_type;     /* Pattern type (magic packet, etc.) */
	uint32_t pattern_len;      /* Pattern length */
	/* Followed by pattern data and mask */
};

/* WMI_GTK_OFFLOAD_CMDID (0x19001) — GTK rekey offload */
struct wmi_gtk_offload_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t gtk_flags;        /* GTK flags */
	uint32_t kek_len;          /* KEK length */
	uint32_t kck_len;          /* KCK length */
	uint32_t replay_ctr[2];    /* Replay counter */
	/* Followed by KEK, KCK data */
};

/* WMI_SET_ARP_NS_OFFLOAD_CMDID (0x17001) — ARP/NS offload */
struct wmi_set_arp_ns_offload_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t flags;            /* Offload flags */
	uint32_t ipv4_addr;        /* IPv4 address */
	uint32_t ipv6_addr[4];     /* IPv6 address */
	uint32_t mac_addr[3];      /* MAC address */
};

/* WMI_MGMT_TX_CMDID (0x7006) — Transmit management frame */
struct wmi_mgmt_tx_cmd {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t buf_len;          /* Frame length */
	uint32_t tx_params;        /* TX parameters */
	uint32_t freq;             /* Frequency (0 = home channel) */
	uint32_t wait_time_ms;     /* Wait time for TX completion */
	/* Followed by frame data */
};

/* ==========================================================================
 * Event Structures (Target → Host)
 * ========================================================================== */

/* WMI_READY_EVENTID (0x2) — Firmware ready */
struct wmi_ready_event {
	uint32_t mac_addr[3];      /* MAC address */
	uint32_t status;           /* Ready status */
	uint32_t num_rf_chains;    /* Number of RF chains */
	uint32_t cap_flags;        /* Capability flags */
	uint32_t max_stations;     /* Max supported stations */
	uint32_t max_bssids;       /* Max supported BSSIDs */
	uint32_t fw_version;       /* Firmware version */
	uint32_t fw_build_timestamp; /* Build timestamp */
	uint32_t num_mem_chunks;   /* Number of memory chunks */
	/* Followed by service bitmap */
};

/* WMI_SCAN_EVENTID (0x3000) — Scan result */
struct wmi_scan_event {
	uint32_t scan_id;          /* Scan request ID */
	uint32_t scan_req_id;      /* Request identifier */
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t event_type;       /* Event type (started, completed, etc.) */
	uint32_t status;           /* Scan status */
};

/* WMI_MGMT_RX_EVENTID (0x7000) — Management frame received */
struct wmi_mgmt_rx_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t buf_len;          /* Frame length */
	uint32_t status;           /* RX status */
	uint32_t rssi;             /* RSSI */
	uint32_t rate;             /* RX rate */
	uint32_t phy_mode;         /* PHY mode */
	uint32_t chan_freq;        /* Channel frequency */
	/* Followed by frame data */
};

/* WMI_VDEV_START_RESP_EVENTID (0x5000) — VDEV start response */
struct wmi_vdev_start_resp_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t status;           /* Start status */
	uint32_t chan_freq;        /* Channel frequency */
	uint32_t tx_power;         /* TX power */
};

/* WMI_PEER_STA_KICKOUT_EVENTID (0x6000) — STA kicked out */
struct wmi_peer_sta_kickout_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t peer_mac[3];      /* Peer MAC address */
	uint32_t reason;           /* Kickout reason */
	uint32_t rssi;             /* RSSI at kickout */
};

/* WMI_HOST_SWBA_EVENTID (0x7001) — SWBA (beacon alert) */
struct wmi_host_swba_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t swba_idx;         /* SWBA index */
	uint32_t beacon_size;      /* Beacon size */
	uint32_t timestamp;        /* Timestamp */
};

/* WMI_ROAM_EVENTID (0xB000) — Roam event */
struct wmi_roam_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t roam_event_type;  /* Roam event type */
	uint32_t reason;           /* Roam reason */
	uint32_t rssi;             /* RSSI */
	uint32_t old_chan_freq;    /* Old channel frequency */
	uint32_t new_chan_freq;    /* New channel frequency */
};

/* WMI_WOW_WAKEUP_HOST_EVENTID (0x13000) — WoW wakeup */
struct wmi_wow_wakeup_host_event {
	uint32_t vdev_id;          /* Virtual device ID */
	uint32_t wake_reason;      /* Wake reason */
	uint32_t pattern_id;       /* Matching pattern ID */
};

/* WMI_UPDATE_STATS_EVENTID (0x1D003) — Statistics update */
struct wmi_update_stats_event {
	uint32_t stats_id;         /* Statistics ID */
	uint32_t status;           /* Status */
	uint32_t num_pdev_stats;   /* Number of PDEV stats */
	uint32_t num_vdev_stats;   /* Number of VDEV stats */
	uint32_t num_peer_stats;   /* Number of peer stats */
	/* Followed by stats data */
};

/* ==========================================================================
 * Firmware Source Module Cross-Reference
 *
 * The following firmware source files (identified from strings in
 * wlanmdsp.mbn) implement WMI command/event handling:
 *
 *   wlan_wmi.c              — Main WMI interface
 *   wlan_wmi_events.c       — WMI event processing
 *   umac_wmi_events.c       — UMAC WMI events
 *   wmi_svc.c               — WMI service management
 *   wmi_tlv_helper.c        — WMI TLV encoding/decoding
 *   wlan_mlme_wmi_helper.c  — MLME WMI helper
 *   wlan_mlme_host_wmi_seq.c — MLME host WMI sequences
 *   wmi_dbgloghook.c        — Debug log hook
 *   wmi_gpiohook.c          — GPIO hook
 *   wmi_ftm_attach.c        — FTM attach
 *
 * ==========================================================================
 */

#endif /* __WMI_H__ */
