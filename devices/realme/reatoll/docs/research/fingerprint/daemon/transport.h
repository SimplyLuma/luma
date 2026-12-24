/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * TEE Transport Layer — Goodix GF3626
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Provides the transport layer for communicating with the goodixfp
 * TrustZone application via the mainline TEE subsystem (qcom_qseecom,
 * impl_id=5). Uses /dev/tee0 (client) and /dev/teepriv0 (privileged).
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#ifndef GF_TRANSPORT_H
#define GF_TRANSPORT_H

#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

#include "protocol.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Device nodes */
#define GF_TEE_CLIENT_DEV	"/dev/tee0"
#define GF_TEE_PRIV_DEV		"/dev/teepriv0"
#define GF_SENSOR_DEV		"/dev/goodix_fp"

/* TEE implementation ID for qcom_qseecom */
#define GF_TEE_IMPL_ID_QSEECOM	5

/* Shared memory window layout */
#define GF_WIN_HDR_OFF		0x0000		/* Request header (64B) */
#define GF_WIN_RSP_OFF		0x0040		/* Response header (64B) */
#define GF_WIN_PAYLOAD_OFF	0x1000		/* Payload */
#define GF_WIN_SIZE		(0x1000 + 0xC0000)  /* Total window size */

/* TA name for session open */
#define GF_TA_NAME		"goodixfp"
#define GF_TA_NAME_LEN		9	/* includes NUL */

/* Keymaster TA name */
#define GF_KEYMASTER_TA_NAME	"keymaster64"

/* Result of a command invocation */
struct gf_cmd_result {
	uint32_t status;	/* Transport header +0x1c (TA status) */
	uint32_t result;	/* Payload +0x0c (app-level error) */
	uint32_t data_len;	/* Payload +0x10 (TA data length) */
	bool	 refused;	/* true if TA refused (hdr+4 == 0xffffffff) */
};

/* Transport context */
struct gf_transport {
	int	fd_client;	/* /dev/tee0 */
	int	fd_priv;	/* /dev/teepriv0 */
	int	fd_sensor;	/* /dev/goodix_fp */

	int32_t shm_win_id;	/* Shared memory: window */
	int32_t shm_name_p_id;	/* Shared memory: TA name (privileged) */
	int32_t shm_name_c_id;	/* Shared memory: TA name (client) */

	uint8_t *window;	/* Mapped window (GF_WIN_SIZE bytes) */
	uint8_t *cap_buf;	/* Persistent irq_capture buffer */

	uint32_t session_id;	/* Client session */
	uint32_t load_session_id; /* Privileged load session */
	uint32_t seq;		/* Sequence counter */

	bool	 cap_initialized; /* irq_capture buffer staged */
	bool	 ta_dead;	/* TA refusal latched */
};

/* ---------------------------------------------------------------- */
/* Lifecycle                                                        */
/* ---------------------------------------------------------------- */

/**
 * gf_transport_open — Open TEE devices and allocate shared memory.
 * Does NOT load the TA or open sessions. Call gf_transport_load_ta()
 * and gf_transport_boot() after the supplicant is running.
 *
 * Returns: 0 on success, -1 on failure (errno set).
 */
int gf_transport_open(struct gf_transport *t);

/**
 * gf_transport_close — Close sessions and release all resources.
 */
void gf_transport_close(struct gf_transport *t);

/**
 * gf_transport_load_ta — Load the goodixfp TA and open sessions.
 * Requires the supplicant to be running first.
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_transport_load_ta(struct gf_transport *t);

/**
 * gf_transport_sensor_open — Open the sensor device and bring it up.
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_transport_sensor_open(struct gf_transport *t);

/**
 * gf_transport_sensor_close — Close the sensor device.
 */
void gf_transport_sensor_close(struct gf_transport *t);

/* ---------------------------------------------------------------- */
/* Command Invocation                                               */
/* ---------------------------------------------------------------- */

/**
 * gf_transport_cmd — Send a Milan protocol command to the TA.
 *
 * @t:       Transport context
 * @entry:   Entry type (GF_ENTRY_INVOKE, GF_ENTRY_USER, etc.)
 * @cmd_id:  Command ID (for entry==GF_ENTRY_INVOKE)
 * @body:    Payload body (will be copied to window + GF_WIN_PAYLOAD_OFF)
 * @body_len: Payload length (padded to GF_MIN_PAYLOAD_SIZE if needed,
 *           except for IRQ family which must be exact)
 * @res:     Result output (may be NULL)
 *
 * Returns: 0 on success (check res->status for TA status),
 *          -1 on transport failure (errno set).
 */
int gf_transport_cmd(struct gf_transport *t, uint32_t entry, uint32_t cmd_id,
		     const uint8_t *body, size_t body_len,
		     struct gf_cmd_result *res);

/**
 * gf_transport_irq_capture — Poll the TA with irq_capture.
 * Uses a persistent 0x50000-byte buffer that is never cleared between
 * polls of one drain. The response is mirrored back into the buffer.
 *
 * @t:   Transport context
 * @res: Result output (may be NULL)
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_transport_irq_capture(struct gf_transport *t,
			     struct gf_cmd_result *res);

/**
 * gf_transport_read_capture_u32 — Read a u32 from the irq_capture buffer.
 *
 * @t:  Transport context
 * @off: Offset within the capture buffer
 *
 * Returns: The u32 value at the given offset.
 */
uint32_t gf_transport_read_capture_u32(struct gf_transport *t, size_t off);

/* ---------------------------------------------------------------- */
/* High-Level Operations                                            */
/* ---------------------------------------------------------------- */

/**
 * gf_transport_boot — Run the stock TA boot cascade.
 * MUST be called once per TA instance, after load_ta and before any
 * other commands. Order: HMAC relay → DETECT → INIT → 1104 →
 * INIT_FINISHED → SCREEN_ON → 2×irq_capture → SET_ACTIVE_GROUP.
 *
 * @t:          Transport context
 * @hmac_blob:  HMAC key blob from keymaster (152 bytes), or NULL
 * @hmac_len:   Length of hmac_blob
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_transport_boot(struct gf_transport *t,
		      const uint8_t *hmac_blob, size_t hmac_len);

/**
 * gf_op_detect_sensor — Send DETECT_SENSOR (1000).
 */
int gf_op_detect_sensor(struct gf_transport *t, struct gf_cmd_result *res);

/**
 * gf_op_init — Send INIT (1001).
 */
int gf_op_init(struct gf_transport *t, struct gf_cmd_result *res);

/**
 * gf_op_init_finished — Send INIT_FINISHED (1005).
 */
int gf_op_init_finished(struct gf_transport *t, struct gf_cmd_result *res);

/**
 * gf_op_screen_on — Send SCREEN_ON (1017).
 */
int gf_op_screen_on(struct gf_transport *t, struct gf_cmd_result *res);

/**
 * gf_op_set_active_group — Send SET_ACTIVE_GROUP (1014).
 * WARNING: This triggers a loader pass that clears the TA's slot table.
 * Only call when the table is known to be empty.
 */
int gf_op_set_active_group(struct gf_transport *t, uint32_t gid,
			   const char *path, struct gf_cmd_result *res);

/**
 * gf_op_pre_enroll — Send PRE_ENROLL (1006), get challenge nonce.
 *
 * @nonce: Output: 64-bit challenge from TA
 */
int gf_op_pre_enroll(struct gf_transport *t, uint64_t *nonce,
		     struct gf_cmd_result *res);

/**
 * gf_op_enroll — Send ENROLL (1007) with HAT.
 *
 * @hat: 69-byte Hardware Auth Token
 * @gid: Group ID
 */
int gf_op_enroll(struct gf_transport *t, const uint8_t hat[GF_HAT_SIZE],
		 uint32_t gid, struct gf_cmd_result *res);

/**
 * gf_op_post_enroll — Send POST_ENROLL (1008).
 * Only call after a successful SAVE.
 */
int gf_op_post_enroll(struct gf_transport *t, struct gf_cmd_result *res);

/**
 * gf_op_save — Send SAVE (1012) to persist a template.
 *
 * @gid: Group ID
 * @fid: Finger ID (from enrollment completion flip)
 */
int gf_op_save(struct gf_transport *t, uint32_t gid, uint32_t fid,
	       struct gf_cmd_result *res);

/**
 * gf_op_remove — Send REMOVE (1013).
 *
 * @gid: Group ID
 * @fid: Finger ID (0 = purge entire group)
 */
int gf_op_remove(struct gf_transport *t, uint32_t gid, uint32_t fid,
		 struct gf_cmd_result *res);

/**
 * gf_op_authenticate — Send AUTHENTICATE (1010) to arm matching.
 * One-shot: a fresh authenticate is needed per attempt.
 *
 * @gid:    Group ID
 * @op_id:  Operation ID
 */
int gf_op_authenticate(struct gf_transport *t, uint32_t gid, uint32_t op_id,
		       struct gf_cmd_result *res);

/**
 * gf_op_cancel — Send CANCEL (1009).
 *
 * @current_op: Output: current operation code (may be NULL)
 */
int gf_op_cancel(struct gf_transport *t, uint32_t *current_op,
		 struct gf_cmd_result *res);

/**
 * gf_op_enumerate — Send ENUMERATE (1015) to list enrolled fingers.
 *
 * @fids:   Output: array of finger IDs (caller frees)
 * @gids:   Output: array of group IDs (caller frees, may be NULL)
 * @count:  Output: number of fingers
 */
int gf_op_enumerate(struct gf_transport *t, uint32_t **fids,
		    uint32_t **gids, size_t *count,
		    struct gf_cmd_result *res);

/**
 * gf_op_get_auth_id — Send GET_AUTH_ID (1011).
 *
 * @auth_id: Output: 64-bit authenticator ID
 */
int gf_op_get_auth_id(struct gf_transport *t, uint64_t *auth_id,
		      struct gf_cmd_result *res);

/**
 * gf_op_hmac_relay — Send HMAC key relay (cmd 109, entry 2).
 *
 * @blob: HMAC key blob from keymaster (152 bytes)
 * @len:  Length of blob
 */
int gf_op_hmac_relay(struct gf_transport *t, const uint8_t *blob, size_t len,
		     struct gf_cmd_result *res);

/**
 * gf_keymaster_get_hmac_key — Fetch HMAC key blob from keymaster TA.
 *
 * @blob: Output buffer (must be at least 152 bytes)
 * @len:  Output: actual blob length
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_keymaster_get_hmac_key(struct gf_transport *t,
			      uint8_t *blob, size_t *len);

#ifdef __cplusplus
}
#endif

#endif /* GF_TRANSPORT_H */
