// SPDX-License-Identifier: ISC
// Upstream reference: Linux kernel ath10k htt.h (ISC)
// Copyright (c) 2005-2011 Atheros Communications Inc.
// Copyright (c) 2011-2017 Qualcomm Atheros, Inc.
// Copyright (c) 2018, The Linux Foundation. All rights reserved.
// Copyright (c) Qualcomm Technologies, Inc. and/or its subsidiaries.

/*
 * htt.h — Clean-room HTT (Host-Target Transport) definitions
 *
 * Derived from binary analysis of wlanmdsp.mbn (WCN3990 WLAN DSP firmware)
 * and the open-source Linux kernel ath10k driver (htt.h, htt_tx.c, htt_rx.c).
 *
 * HTT is the DATA PLANE protocol for TX/RX packet transfer between the
 * host driver and the WCN3990 firmware. It uses dedicated CE pipes:
 *   CE4:  host→target (TX descriptors, polled, 256-byte max)
 *   CE5:  target→host (RX indications)
 *   CE9:  target→host (RX indications)
 *   CE10: target→host (RX indications)
 *   CE11: target→host (packet log)
 *
 * HTT messages are carried over HTC (Host-Target Control) framing.
 *
 * IMPORTANT: This is REVIEWABLE DOCUMENTATION derived from binary analysis.
 * It is NOT a loadable replacement. The firmware is PAS-locked.
 *
 * Project: Luma phone (Realme 6 Pro, SM7125, codename reatoll)
 */

#ifndef __HTT_H__
#define __HTT_H__

#include <stdint.h>

/* ==========================================================================
 * HTT Command Header
 * ========================================================================== */

struct htt_cmd_hdr {
	uint8_t msg_type;   /* Message type (enum htt_h2t_msg_type or htt_t2h_msg_type) */
} __attribute__((packed));

/* ==========================================================================
 * Host → Target Message Types
 * ========================================================================== */

enum htt_h2t_msg_type {
	HTT_H2T_MSG_TYPE_VERSION_REQ        = 0,   /* HTT version negotiation */
	HTT_H2T_MSG_TYPE_TX_FRM             = 1,   /* Transmit frame descriptor */
	HTT_H2T_MSG_TYPE_RX_RING_CFG        = 2,   /* Configure RX ring buffer */
	HTT_H2T_MSG_TYPE_STATS_REQ          = 3,   /* Request statistics */
	HTT_H2T_MSG_TYPE_SYNC               = 4,   /* Synchronization */
	HTT_H2T_MSG_TYPE_AGGR_CFG           = 5,   /* Aggregation config */
	HTT_H2T_MSG_TYPE_FRAG_DESC_BANK_CFG = 6,   /* Fragment descriptor bank */
	HTT_H2T_MSG_TYPE_MGMT_TX            = 7,   /* Management TX (HTT < 3.0) */
	HTT_H2T_MSG_TYPE_TX_FETCH_RESP      = 11,  /* TX fetch response */
	HTT_H2T_NUM_MSGS,
};

/* ==========================================================================
 * Target → Host Message Types
 * ========================================================================== */

enum htt_t2h_msg_type {
	HTT_T2H_MSG_TYPE_VERSION_CONF           = 0,   /* Version confirmation */
	HTT_T2H_MSG_TYPE_RX_IND                 = 1,   /* RX packet indication */
	HTT_T2H_MSG_TYPE_RX_FLUSH               = 2,   /* RX flush */
	HTT_T2H_MSG_TYPE_PEER_MAP               = 3,   /* Peer MAC→ID mapping */
	HTT_T2H_MSG_TYPE_PEER_UNMAP             = 4,   /* Peer unmapping */
	HTT_T2H_MSG_TYPE_RX_ADDBA               = 5,   /* RX ADDBA indication */
	HTT_T2H_MSG_TYPE_RX_DELBA               = 6,   /* RX DELBA indication */
	HTT_T2H_MSG_TYPE_TX_COMPL_IND           = 7,   /* TX completion */
	HTT_T2H_MSG_TYPE_PKTLOG                 = 8,   /* Packet log data */
	HTT_T2H_MSG_TYPE_STATS_CONF             = 9,   /* Statistics confirmation */
	HTT_T2H_MSG_TYPE_RX_FRAG_IND            = 10,  /* RX fragment indication */
	HTT_T2H_MSG_TYPE_SEC_IND                = 11,  /* Security indication */
	HTT_T2H_MSG_TYPE_RC_UPDATE_IND          = 12,  /* Rate control update */
	HTT_T2H_MSG_TYPE_TX_INSPECT_IND         = 13,  /* TX inspect indication */
	HTT_T2H_MSG_TYPE_MGMT_TX_COMPLETION     = 14,  /* Mgmt TX completion */
	HTT_T2H_MSG_TYPE_TX_CREDIT_UPDATE_IND   = 15,  /* TX credit update */
	HTT_T2H_MSG_TYPE_RX_PN_IND              = 16,  /* RX packet number */
	HTT_T2H_MSG_TYPE_RX_OFFLOAD_DELIVER_IND = 17,  /* RX offload deliver */
	HTT_T2H_MSG_TYPE_RX_IN_ORD_PADDR_IND    = 18,  /* RX in-order paddr */
	HTT_T2H_MSG_TYPE_WDI_IPA_OP_RESPONSE    = 19,  /* WDI IPA response */
	HTT_T2H_MSG_TYPE_CHAN_CHANGE            = 20,  /* Channel change */
	HTT_T2H_MSG_TYPE_RX_OFLD_PKT_ERR        = 21,  /* RX offload packet error */
	HTT_T2H_MSG_TYPE_AGGR_CONF              = 22,  /* Aggregation confirmation */
	HTT_T2H_MSG_TYPE_STATS_NOUPLOAD         = 23,  /* Stats (no upload) */
	HTT_T2H_MSG_TYPE_TEST                   = 24,  /* Test message */
	HTT_T2H_MSG_TYPE_EN_STATS               = 25,  /* Enhanced stats */
	HTT_T2H_MSG_TYPE_TX_FETCH_IND           = 26,  /* TX fetch indication */
	HTT_T2H_MSG_TYPE_TX_FETCH_CONFIRM       = 27,  /* TX fetch confirm */
	HTT_T2H_MSG_TYPE_TX_MODE_SWITCH_IND     = 28,  /* TX mode switch */
	HTT_T2H_MSG_TYPE_PEER_STATS             = 29,  /* Per-peer statistics */
};

/* ==========================================================================
 * HTT Version Request/Confirm
 * ========================================================================== */

struct htt_ver_req {
	uint8_t pad[3];   /* Padding to 4-byte boundary */
} __attribute__((packed));

struct htt_ver_resp {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_VERSION_CONF */
	uint8_t  maj_ver;       /* Major version */
	uint8_t  min_ver;       /* Minor version */
	uint8_t  status;        /* Status (0 = success) */
} __attribute__((packed));

/* ==========================================================================
 * HTT TX Descriptor (Host → Target)
 *
 * The HTT TX MSDU descriptor is created by the host for each TX MSDU.
 * It contains the information the firmware needs for TX processing,
 * particularly for creating the hardware MSDU descriptor.
 * ========================================================================== */

/* Fragment descriptor — points to a frame data buffer */
struct htt_data_tx_desc_frag {
	union {
		struct {
			uint32_t paddr;   /* Physical address of fragment */
			uint32_t len;     /* Fragment length */
		} __attribute__((packed)) dword_addr;
		struct {
			uint32_t paddr_lo;  /* Physical address low 32 bits */
			uint16_t paddr_hi;  /* Physical address high 16 bits */
			uint16_t len_16;    /* Fragment length (16-bit) */
		} __attribute__((packed)) tword_addr;
	} __attribute__((packed));
} __attribute__((packed));

/* MSDU extension descriptor — checksum offload flags */
struct htt_msdu_ext_desc {
	uint32_t tso_flag[3];      /* TSO flags */
	uint16_t ip_identification; /* IP identification */
	uint8_t  flags;            /* Checksum flags (see below) */
	uint8_t  reserved;
	struct htt_data_tx_desc_frag frags[6]; /* Fragment descriptors */
};

/* MSDU extension descriptor (64-bit variant) */
struct htt_msdu_ext_desc_64 {
	uint32_t tso_flag[5];      /* TSO flags (extended) */
	uint16_t ip_identification;
	uint8_t  flags;
	uint8_t  reserved;
	struct htt_data_tx_desc_frag frags[6];
};

/* Checksum offload flags (32-bit variant) */
#define HTT_MSDU_EXT_DESC_FLAG_IPV4_CSUM_ENABLE       (1 << 0)
#define HTT_MSDU_EXT_DESC_FLAG_UDP_IPV4_CSUM_ENABLE   (1 << 1)
#define HTT_MSDU_EXT_DESC_FLAG_UDP_IPV6_CSUM_ENABLE   (1 << 2)
#define HTT_MSDU_EXT_DESC_FLAG_TCP_IPV4_CSUM_ENABLE   (1 << 3)
#define HTT_MSDU_EXT_DESC_FLAG_TCP_IPV6_CSUM_ENABLE   (1 << 4)

#define HTT_MSDU_CHECKSUM_ENABLE \
	(HTT_MSDU_EXT_DESC_FLAG_IPV4_CSUM_ENABLE | \
	 HTT_MSDU_EXT_DESC_FLAG_UDP_IPV4_CSUM_ENABLE | \
	 HTT_MSDU_EXT_DESC_FLAG_UDP_IPV6_CSUM_ENABLE | \
	 HTT_MSDU_EXT_DESC_FLAG_TCP_IPV4_CSUM_ENABLE | \
	 HTT_MSDU_EXT_DESC_FLAG_TCP_IPV6_CSUM_ENABLE)

/* Checksum offload flags (64-bit variant) */
#define HTT_MSDU_EXT_DESC_FLAG_IPV4_CSUM_ENABLE_64       (1 << 16)
#define HTT_MSDU_EXT_DESC_FLAG_UDP_IPV4_CSUM_ENABLE_64   (1 << 17)
#define HTT_MSDU_EXT_DESC_FLAG_UDP_IPV6_CSUM_ENABLE_64   (1 << 18)
#define HTT_MSDU_EXT_DESC_FLAG_TCP_IPV4_CSUM_ENABLE_64   (1 << 19)
#define HTT_MSDU_EXT_DESC_FLAG_TCP_IPV6_CSUM_ENABLE_64   (1 << 20)
#define HTT_MSDU_EXT_DESC_FLAG_PARTIAL_CSUM_ENABLE_64    (1 << 21)

/* TX descriptor flags0 */
enum htt_data_tx_desc_flags0 {
	HTT_DATA_TX_DESC_FLAGS0_MAC_HDR_PRESENT = (1 << 0),
	HTT_DATA_TX_DESC_FLAGS0_NO_AGGR         = (1 << 1),
	HTT_DATA_TX_DESC_FLAGS0_NO_ENCRYPT      = (1 << 2),
	HTT_DATA_TX_DESC_FLAGS0_NO_CLASSIFY     = (1 << 3),
	HTT_DATA_TX_DESC_FLAGS0_RSVD0           = (1 << 4),
};

#define HTT_DATA_TX_DESC_FLAGS0_PKT_TYPE_MASK  0xE0
#define HTT_DATA_TX_DESC_FLAGS0_PKT_TYPE_LSB   5

/* TX descriptor flags1 */
#define HTT_DATA_TX_DESC_FLAGS1_VDEV_ID_BITS   6
#define HTT_DATA_TX_DESC_FLAGS1_VDEV_ID_MASK   0x003F
#define HTT_DATA_TX_DESC_FLAGS1_VDEV_ID_LSB    0
#define HTT_DATA_TX_DESC_FLAGS1_EXT_TID_BITS   5
#define HTT_DATA_TX_DESC_FLAGS1_EXT_TID_MASK   0x07C0
#define HTT_DATA_TX_DESC_FLAGS1_EXT_TID_LSB    6

enum htt_data_tx_desc_flags1 {
	HTT_DATA_TX_DESC_FLAGS1_POSTPONED        = (1 << 11),
	HTT_DATA_TX_DESC_FLAGS1_MORE_IN_BATCH    = (1 << 12),
	HTT_DATA_TX_DESC_FLAGS1_CKSUM_L3_OFFLOAD = (1 << 13),
	HTT_DATA_TX_DESC_FLAGS1_CKSUM_L4_OFFLOAD = (1 << 14),
	HTT_DATA_TX_DESC_FLAGS1_RSVD1            = (1 << 15),
};

/* Extended TID values */
enum htt_data_tx_ext_tid {
	HTT_DATA_TX_EXT_TID_NON_QOS_MCAST_BCAST = 16,
	HTT_DATA_TX_EXT_TID_MGMT                = 17,
	HTT_DATA_TX_EXT_TID_INVALID             = 31,
};

#define HTT_INVALID_PEERID  0xFFFF

/*
 * Main HTT TX descriptor — used for data TX path.
 *
 * Note: vdev_id is irrelevant for pkt_type == raw and no_classify == 1.
 *       ext_tid: for QoS-data frames (0-15), see HTT_DATA_TX_EXT_TID_*
 *       postponed: only for HL hosts — indicates a resend
 *       more_in_batch: only for HL hosts — more packets pending
 *       freq: 0 means home channel of given vdev (for offchannel TX)
 */
struct htt_data_tx_desc {
	uint8_t  flags0;        /* HTT_DATA_TX_DESC_FLAGS0_* */
	uint16_t flags1;        /* HTT_DATA_TX_DESC_FLAGS1_* */
	uint16_t len;           /* Frame length */
	uint16_t id;            /* Descriptor ID (for completion tracking) */
	uint32_t frags_paddr;   /* Physical address of fragment descriptors */
	union {
		uint32_t peerid;    /* Target peer ID */
		struct {
			uint16_t peerid;
			uint16_t freq;  /* Frequency for offchannel TX */
		} __attribute__((packed)) offchan_tx;
	} __attribute__((packed));
	uint8_t  prefetch[0];   /* Start of frame, for FW classification engine */
} __attribute__((packed));

/* ==========================================================================
 * HTT RX Ring Configuration (Host → Target)
 * ========================================================================== */

struct htt_rx_ring_cfg {
	uint8_t  msg_type;      /* HTT_H2T_MSG_TYPE_RX_RING_CFG */
	uint8_t  ring_id;       /* RX ring ID */
	uint16_t num_entries;   /* Number of ring entries */
	uint32_t paddr_lo;      /* Ring buffer physical address (low) */
	uint32_t paddr_hi;      /* Ring buffer physical address (high) */
	uint16_t buf_size;      /* Buffer size per entry */
	uint16_t flags;         /* Ring flags */
} __attribute__((packed));

/* RX ring flags */
#define HTT_RX_RING_CFG_FLAG_DMA_MAP    (1 << 0)
#define HTT_RX_RING_CFG_FLAG_RXDMA      (1 << 1)
#define HTT_RX_RING_CFG_FLAG_PADDR_64   (1 << 2)

/* ==========================================================================
 * HTT RX Indication (Target → Host)
 * ========================================================================== */

/*
 * HTT RX indication — firmware notifies host of received packets.
 * The actual packet data is in a ring buffer shared via DMA.
 * This message contains metadata about the RX frames.
 */
struct htt_rx_ind {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_RX_IND */
	uint8_t  ring_id;       /* RX ring ID */
	uint16_t num_msdus;     /* Number of MSDUs */
	uint16_t num_mpdus;     /* Number of MPDUs */
	uint16_t status;        /* RX status flags */
	uint32_t paddr_lo;      /* Ring buffer paddr (low) */
	uint32_t paddr_hi;      /* Ring buffer paddr (high) */
	/* Followed by per-MSDU metadata */
} __attribute__((packed));

/* RX status flags */
#define HTT_RX_IND_STATUS_FCS_ERR       (1 << 0)
#define HTT_RX_IND_STATUS_MCAST         (1 << 1)
#define HTT_RX_IND_STATUS_UCAST         (1 << 2)
#define HTT_RX_IND_STATUS_ENCRYPTED     (1 << 3)
#define HTT_RX_IND_STATUS_DECRYPT_ERR   (1 << 4)
#define HTT_RX_IND_STATUS_MIC_ERR       (1 << 5)
#define HTT_RX_IND_STATUS_REPLAY_ERR    (1 << 6)

/* ==========================================================================
 * HTT TX Completion Indication (Target → Host)
 * ========================================================================== */

struct htt_tx_compl_ind {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_TX_COMPL_IND */
	uint8_t  num_entries;   /* Number of completion entries */
	/* Followed by completion entries, each containing: */
	/*   uint16_t desc_id;     — matches TX descriptor ID */
	/*   uint8_t  status;      — TX status */
	/*   uint8_t  ack_rssi;    — ACK RSSI (if applicable) */
} __attribute__((packed));

/* TX completion status */
#define HTT_TX_COMPL_STATUS_OK              0
#define HTT_TX_COMPL_STATUS_NOACK           1
#define HTT_TX_COMPL_STATUS_DISCARD         2
#define HTT_TX_COMPL_STATUS_FILTERED        3
#define HTT_TX_COMPL_STATUS_TIMEOUT         4

/* ==========================================================================
 * HTT Peer Map/Unmap (Target → Host)
 * ========================================================================== */

/*
 * Firmware maps a peer MAC address to a peer ID.
 * The host uses this peer ID in subsequent TX descriptors.
 */
struct htt_peer_map {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_PEER_MAP */
	uint8_t  vdev_id;       /* Virtual device ID */
	uint16_t peer_id;       /* Assigned peer ID */
	uint8_t  mac_addr[6];   /* Peer MAC address */
	uint16_t peer_type;     /* Peer type */
} __attribute__((packed));

struct htt_peer_unmap {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_PEER_UNMAP */
	uint8_t  vdev_id;
	uint16_t peer_id;
} __attribute__((packed));

/* ==========================================================================
 * HTT statistics
 * ========================================================================== */

enum htt_dbg_stats_type {
	HTT_DBG_STATS_WAL_PDEV_TXRX = (1 << 0),
	HTT_DBG_STATS_RX_REORDER    = (1 << 1),
	HTT_DBG_STATS_RX_RATE_INFO  = (1 << 2),
	HTT_DBG_STATS_TX_PPDU_LOG   = (1 << 3),
	HTT_DBG_STATS_TX_RATE_INFO  = (1 << 4),
	/* bits 5-23 currently reserved */
	HTT_DBG_NUM_STATS,
};

/* Statistics request (Host → Target) */
struct htt_stats_req {
	uint8_t  msg_type;      /* HTT_H2T_MSG_TYPE_STATS_REQ */
	uint8_t  stats_type;    /* HTT_DBG_STATS_* bitmask */
	uint16_t cookie;        /* Cookie for matching response */
	uint32_t paddr_lo;      /* Stats buffer paddr (low) */
	uint32_t paddr_hi;      /* Stats buffer paddr (high) */
} __attribute__((packed));

/* Statistics confirmation (Target → Host) */
struct htt_stats_conf {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_STATS_CONF */
	uint8_t  status;        /* Status */
	uint16_t cookie;        /* Matches request cookie */
	uint16_t length;        /* Stats data length */
	/* Followed by stats data */
} __attribute__((packed));

/* ==========================================================================
 * HTT Fragment Descriptor Bank Configuration
 * ========================================================================== */

struct htt_frag_desc_bank_cfg {
	uint8_t  msg_type;      /* HTT_H2T_MSG_TYPE_FRAG_DESC_BANK_CFG */
	uint8_t  bank_id;       /* Descriptor bank ID */
	uint16_t num_banks;     /* Number of banks */
	uint32_t paddr_lo;      /* Bank physical address (low) */
	uint32_t paddr_hi;      /* Bank physical address (high) */
	uint16_t num_descs;     /* Descriptors per bank */
	uint16_t desc_size;     /* Size of each descriptor */
} __attribute__((packed));

/* ==========================================================================
 * HTT Security Indication (Target → Host)
 * ========================================================================== */

struct htt_sec_ind {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_SEC_IND */
	uint8_t  sec_type;      /* Security event type */
	uint16_t peer_id;       /* Peer ID */
	uint32_t status;        /* Security status */
	/* Followed by security-specific data */
} __attribute__((packed));

/* Security event types */
#define HTT_SEC_IND_TYPE_MIC_FAILURE    0
#define HTT_SEC_IND_TYPE_REPLAY         1
#define HTT_SEC_IND_TYPE_DECRYPT_ERR    2

/* ==========================================================================
 * HTT Channel Change Indication (Target → Host)
 * ========================================================================== */

struct htt_chan_change {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_CHAN_CHANGE */
	uint8_t  vdev_id;       /* Virtual device ID */
	uint16_t old_freq;      /* Old channel frequency */
	uint16_t new_freq;      /* New channel frequency */
	uint16_t phymode;       /* PHY mode */
	uint16_t status;        /* Change status */
} __attribute__((packed));

/* ==========================================================================
 * HTT Packet Log (Target → Host, via CE11)
 * ========================================================================== */

struct htt_pktlog_msg {
	uint8_t  msg_type;      /* HTT_T2H_MSG_TYPE_PKTLOG */
	uint8_t  pktlog_type;   /* Packet log type */
	uint16_t length;        /* Log data length */
	/* Followed by log data */
} __attribute__((packed));

/* ==========================================================================
 * CE Pipe Assignment for HTT (WCN3990 specific)
 *
 * Derived from snoc.c host_ce_config_wlan[] and target_ce_config_wlan[]:
 *
 *   CE4:  host→target HTT TX   (256 entries, 256 bytes max, polled)
 *   CE5:  target→host HTT RX   (512 entries, 512 bytes max)
 *   CE9:  target→host HTT RX   (512 entries, 2048 bytes max)
 *   CE10: target→host HTT RX   (512 entries, 2048 bytes max)
 *   CE11: target→host PKTLOG   (512 entries, 2048 bytes max)
 *
 * ==========================================================================
 */

/* ==========================================================================
 * Firmware Source Module Cross-Reference
 *
 * The following firmware source files (identified from strings in
 * wlanmdsp.mbn) implement HTT target-side processing:
 *
 *   htt_tgt_hif_svc.c        — HTT target HIF service
 *   htt_tgt_tx.c             — HTT target TX processing
 *   htt_tgt_rx.c             — HTT target RX processing
 *   htt_tgt_rx_event.c       — HTT target RX events
 *   htt_tgt_stats.c          — HTT target statistics
 *
 *   ar_wal_tx_send.c         — WAL TX send path
 *   ar_tx_q_enque.c          — TX queue enqueue/dequeue
 *   tx_sched_wifi_ip02.c     — TX scheduler
 *   whal_xmit.c              — HAL transmit
 *   data_rx.c                — Data RX processing
 *   data_rx_reorder.c        — RX reorder buffer
 *   data_rx_pn.c             — RX packet number check
 *   ar_wal_rx.c              — WAL RX processing
 *
 * ==========================================================================
 */

#endif /* __HTT_H__ */
