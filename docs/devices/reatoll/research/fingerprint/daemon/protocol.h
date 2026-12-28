/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * Goodix GF3626 TA Protocol Definitions ("Milan" protocol)
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * This header defines the wire protocol between userspace and the goodixfp
 * TrustZone application. All layouts are LIVE-PROVEN on the Realme 6 Pro
 * (RMX2061) device. See docs/protocol.md for the full specification.
 *
 * Source authority: route2-stack/ Python (live-proven) and r4-libfprint
 * C driver (live-proven). The early src/goodixfpd/gf_ta_proto.h contained
 * systematically wrong layouts — do NOT use it as reference.
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#ifndef GF_PROTOCOL_H
#define GF_PROTOCOL_H

#include <stdint.h>
#include <stddef.h>
#include <string.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ================================================================ */
/* Transport Header (64 bytes @ shm + 0x0000)                        */
/* ================================================================ */

struct gf_transport_header {
	uint32_t payload_phys;	/* +0x00 REQ: physical addr (kernel-patched) */
	uint32_t payload_len;	/* +0x04 REQ/RSP: len; 0xffffffff = refused */
	uint32_t seq;		/* +0x08 REQ: sequence number */
	uint32_t entry_type;	/* +0x0c REQ: 1=invoke 2=user 3=test 4=dump */
	uint64_t time_ms;	/* +0x10 REQ: epoch milliseconds */
	uint32_t log_level;	/* +0x18 REQ: log level (0) */
	uint32_t result;	/* +0x1c RSP: TA status code */
	uint32_t cmd;		/* +0x20 REQ: command ID (entry_type==1) */
	uint32_t payload_len2;	/* +0x24 REQ: echo of +0x04 */
	uint8_t  _pad[64 - 0x28];
} __attribute__((packed));

_Static_assert(sizeof(struct gf_transport_header) == 64,
	       "Transport header must be 64 bytes");

/* Entry types */
#define GF_ENTRY_INVOKE		1
#define GF_ENTRY_USER		2
#define GF_ENTRY_TEST		3
#define GF_ENTRY_DUMP		4

/* TA refusal marker: payload_len == 0xffffffff means TA is dead */
#define GF_TA_REFUSED		0xFFFFFFFFu

/* ================================================================ */
/* Payload Frame Header (16 bytes @ shm + 0x1000)                    */
/* ================================================================ */

struct gf_payload_header {
	uint8_t  reset_flag;	/* +0x00 REQ: nonzero → SPI HW reset */
	uint8_t  _pad[3];
	uint32_t target;	/* +0x04 REQ: 1000=fp-core, 1002=sensor */
	uint32_t cmd;		/* +0x08 REQ: sub-command code */
	uint32_t result;	/* +0x0c RSP: final gf_error */
	uint32_t data_len;	/* +0x10 RSP: TA data length */
} __attribute__((packed));

_Static_assert(sizeof(struct gf_payload_header) == 16,
	       "Payload header must be 16 bytes");

/* Target domains */
#define GF_TARGET_FP_CORE	1000
#define GF_TARGET_SENSOR	1002

/* Minimum payload size (except IRQ family) */
#define GF_MIN_PAYLOAD_SIZE	0x60

/* IRQ/WAKEUP frames must be EXACTLY this size (0x60 crashes the TA) */
#define GF_IRQ_FRAME_SIZE	0x40

/* irq_capture buffer size (persistent image buffer) */
#define GF_IRQ_CAPTURE_SIZE	0x50000

/* ================================================================ */
/* Command IDs                                                       */
/* ================================================================ */

enum gf_cmd_id {
	GF_CMD_DETECT_SENSOR	= 1000,
	GF_CMD_INIT		= 1001,
	GF_CMD_INIT_FINISHED	= 1005,
	GF_CMD_PRE_ENROLL	= 1006,
	GF_CMD_ENROLL		= 1007,
	GF_CMD_POST_ENROLL	= 1008,
	GF_CMD_CANCEL		= 1009,
	GF_CMD_AUTHENTICATE	= 1010,
	GF_CMD_GET_AUTH_ID	= 1011,
	GF_CMD_SAVE		= 1012,
	GF_CMD_REMOVE		= 1013,
	GF_CMD_SET_ACTIVE_GROUP	= 1014,
	GF_CMD_ENUMERATE	= 1015,
	GF_CMD_IRQ		= 1016,
	GF_CMD_SCREEN_ON	= 1017,
	GF_CMD_SCREEN_OFF	= 1018,
	GF_CMD_UPDATE_STITCH	= 1085,
	GF_CMD_FEATURE_STUDY	= 1086,
	GF_CMD_ARM_KEY_MODE	= 1101,
	GF_CMD_GET_OTP_DATA	= 1104,
	/* Entry 2 (user) commands */
	GF_CMD_HMAC_KEY_RELAY	= 109,
	GF_CMD_GET_ID_LIST	= 103,
	/* Entry 4 (dump) commands */
	GF_CMD_DUMP_TEMPLATE	= 1079,
	GF_CMD_DUMP_DATA	= 1080,
};

/* ================================================================ */
/* Error Codes                                                       */
/* ================================================================ */

enum gf_error {
	GF_ERROR_OK		= 0,
	GF_ERROR_GENERAL	= 1001,
	GF_ERROR_BAD_PARAMS	= 1003,
	GF_ERROR_CANCELED	= 1009,
	GF_ERROR_FINGER_NOT_EXIST = 1047,
	GF_ERROR_TA_DEAD	= 1049,
	GF_ERROR_HAT_VERSION	= 1055,
	GF_ERROR_INVALID_CHALLENGE = 1056,
	GF_ERROR_UNTRUSTED_ENROLL = 1057,
	GF_ERROR_ALREADY_DETECTED = 1062,
	GF_ERROR_AUTH_RETRY	= 1064,
	GF_ERROR_UNKNOWN_CMD	= 1070,
	GF_ERROR_COLD_INSTANCE	= 1088,
};

/* ================================================================ */
/* IRQ Capture Context (in irq_capture response buffer)              */
/* ================================================================ */

#define GF_CTX_IRQ_TYPE		0x60	/* u32: IRQ bitmask */
#define GF_CTX_OP		0x64	/* u32: current operation */
#define GF_CTX_MODE		0x68	/* u32: current mode */
#define GF_CTX_DONE_FLAG	0x4ff98	/* u32: operation done flag */
#define GF_CTX_STEP		0x4ff9c	/* u32: current step */
#define GF_CTX_EVENT_ZONE	0x4fc80	/* event-info zone start */
#define GF_CTX_EVENT_ZONE_LEN	0xc0	/* event-info zone length */
#define GF_CTX_FID		0x4fcc4	/* u32: matched/enrolled fid */

#define GF_OP_COMPLETED		52	/* op value at completion flip */
#define GF_MODE_ENROLL_DONE	2	/* mode value at enroll completion */

/* IRQ bits */
#define GF_IRQ_FINGER_DOWN	0x0002
#define GF_IRQ_FINGER_UP	0x0004
#define GF_IRQ_IMAGE_READY	0x0080
#define GF_IRQ_RESET_NEEDED	0x0100
#define GF_IRQ_FRAME_DONE	0x2000
#define GF_IRQ_ESD		0x4000

/* ================================================================ */
/* HAT (Hardware Auth Token) — 69 bytes                              */
/* ================================================================ */

#define GF_HAT_SIZE		69

struct gf_hw_auth_token {
	uint8_t  version;		/* @0: version */
	uint64_t challenge;		/* @1: challenge (LE) */
	uint64_t user_id;		/* @9: user ID (LE) */
	uint64_t authenticator_id;	/* @17: auth ID (LE) */
	uint32_t auth_type;		/* @25: auth type (BE, keep 0) */
	uint64_t timestamp;		/* @29: timestamp (BE) */
	uint8_t  hmac[32];		/* @37: HMAC-SHA256 over 0..36 */
} __attribute__((packed));

_Static_assert(sizeof(struct gf_hw_auth_token) == GF_HAT_SIZE,
	       "HAT must be 69 bytes");

/* ================================================================ */
/* Command Payload Structures                                        */
/* ================================================================ */

/* DETECT_SENSOR (1000) — 0x208 bytes */
#define GF_DETECT_SENSOR_SIZE	0x208
#define GF_DETECT_CONFIG_OFF	0x60	/* RSP: 416B chip config */
#define GF_DETECT_CONFIG_LEN	0x1a0

/* INIT (1001) — 0x158 bytes */
#define GF_INIT_SIZE		0x158
#define GF_INIT_FW_INFO_OFF	0x60
#define GF_INIT_OTP_OFF		0x8c
#define GF_INIT_OTP_LEN_OFF	0x14c

/* INIT_FINISHED (1005) — 0x64 bytes */
#define GF_INIT_FINISHED_SIZE	0x64

/* PRE_ENROLL (1006) — 0x68 bytes */
#define GF_PRE_ENROLL_SIZE	0x68
#define GF_PRE_ENROLL_CHALLENGE_OFF 0x60  /* RSP: u64 nonce */

/* ENROLL (1007) — 0xb0 bytes */
#define GF_ENROLL_SIZE		0xb0
#define GF_ENROLL_GID_OFF	0x0c	/* REQ: u32 group ID */
#define GF_ENROLL_ECHO_OFF	0x69	/* REQ: version echo (= hat[0]) */
#define GF_ENROLL_HAT_OFF	0x6a	/* REQ: 69-byte HAT */

/* POST_ENROLL (1008) — 0x60 bytes */
#define GF_POST_ENROLL_SIZE	0x60

/* CANCEL (1009) — 0x64 bytes */
#define GF_CANCEL_SIZE		0x64
#define GF_CANCEL_SUB_OFF	0x08	/* REQ: sub-command (8) */
#define GF_CANCEL_CURRENT_OP_OFF 0x60	/* RSP: u32 current op */

/* AUTHENTICATE (1010) — 0x78 bytes */
#define GF_AUTH_SIZE		0x78
#define GF_AUTH_SUB_OFF		0x08	/* REQ: sub-command (1) */
#define GF_AUTH_GID_OFF		0x60	/* REQ: u32 group ID */
#define GF_AUTH_OP_ID_OFF	0x70	/* REQ: u32 operation ID */

/* GET_AUTH_ID (1011) — 0x48 bytes */
#define GF_GET_AUTH_ID_SIZE	0x48
#define GF_GET_AUTH_ID_OFF	0x20	/* RSP: u64 authenticator ID */

/* SAVE (1012) — 0x6c bytes */
#define GF_SAVE_SIZE		0x6c
#define GF_SAVE_TARGET_OFF	0x04	/* REQ: 1000 */
#define GF_SAVE_SUB_OFF		0x08	/* REQ: sub-command (9) */
#define GF_SAVE_GID_OFF		0x60	/* REQ: u32 group ID */
#define GF_SAVE_FID_OFF		0x64	/* REQ: u32 finger ID */
#define GF_SAVE_RSP_FID_OFF	0x50	/* RSP: echoed fid */

/* REMOVE (1013) — 0xa0 bytes */
#define GF_REMOVE_SIZE		0xa0
#define GF_REMOVE_SUB_OFF	0x08	/* REQ: sub-command (6) */
#define GF_REMOVE_GID_OFF	0x60	/* REQ: u32 group ID */
#define GF_REMOVE_FID_OFF	0x64	/* REQ: u32 finger ID (0 = purge) */

/* SET_ACTIVE_GROUP (1014) — 0x64 bytes */
#define GF_SET_GROUP_SIZE	0x64
#define GF_SET_GROUP_SUB_OFF	0x08	/* REQ: sub-command (0) */
#define GF_SET_GROUP_GID_OFF	0x20	/* REQ: u32 group ID */
#define GF_SET_GROUP_PATH_OFF	0x24	/* REQ: path string */
#define GF_SET_GROUP_PATH_MAX	0x40

/* ENUMERATE (1015) — 0xb4 bytes */
#define GF_ENUMERATE_SIZE	0xb4
#define GF_ENUM_TARGET_OFF	0x04	/* REQ: 1000 */
#define GF_ENUM_SUB_OFF		0x08	/* REQ: sub-command (7) */
#define GF_ENUM_COUNT_OFF	0x60	/* RSP: u32 count */
#define GF_ENUM_FID_OFF		0x64	/* RSP: u32 fid[10] */
#define GF_ENUM_GID_OFF		0x8c	/* RSP: u32 gid[10] */
#define GF_ENUM_MAX		10

/* IRQ (1016) — EXACTLY 0x40 bytes */
#define GF_IRQ_SIZE		GF_IRQ_FRAME_SIZE
#define GF_IRQ_TARGET_OFF	0x04	/* REQ: 1002 (sensor) */
#define GF_IRQ_SUB_OFF		0x08	/* REQ: sub-command (5) */
#define GF_IRQ_TYPE_OFF		0x1c	/* RSP: u32 IRQ type */

/* SCREEN_ON/OFF (1017/1018) — 0x60 bytes */
#define GF_SCREEN_SIZE		0x60

/* HMAC_KEY_RELAY (109, entry 2) — 0x100 bytes */
#define GF_HMAC_RELAY_SIZE	0x100
#define GF_HMAC_TARGET_OFF	0x04	/* REQ: 1000 */
#define GF_HMAC_SUB_OFF		0x08	/* REQ: sub-command (10) */
#define GF_HMAC_KEY_LEN_OFF	0x10	/* REQ: u32 key blob length */
#define GF_HMAC_KEY_BLOB_OFF	0x14	/* REQ: key blob (152 bytes) */
#define GF_HMAC_KEY_BLOB_SIZE	152

/* ARM_KEY_MODE (1101) — 0x60 bytes, ALL-ZERO payload */
#define GF_ARM_KEY_MODE_SIZE	0x60

/* GET_OTP_DATA (1104) — 0x74 bytes */
#define GF_OTP_DATA_SIZE	0x74

/* ================================================================ */
/* Helper Functions                                                  */
/* ================================================================ */

static inline void gf_put_u32(uint8_t *buf, size_t off, uint32_t val)
{
	memcpy(buf + off, &val, sizeof(val));
}

static inline uint32_t gf_get_u32(const uint8_t *buf, size_t off)
{
	uint32_t val;
	memcpy(&val, buf + off, sizeof(val));
	return val;
}

static inline void gf_put_u64(uint8_t *buf, size_t off, uint64_t val)
{
	memcpy(buf + off, &val, sizeof(val));
}

static inline uint64_t gf_get_u64(const uint8_t *buf, size_t off)
{
	uint64_t val;
	memcpy(&val, buf + off, sizeof(val));
	return val;
}

#ifdef __cplusplus
}
#endif

#endif /* GF_PROTOCOL_H */
