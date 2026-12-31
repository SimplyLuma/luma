/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * Device Abstraction — Goodix GF3626 Fingerprint Device
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Device abstraction modeled after biometryd's biometry::Device interface.
 * Provides TemplateStore, Identifier, and Verifier interfaces.
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#ifndef GF_DEVICE_H
#define GF_DEVICE_H

#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

#include "transport.h"
#include "supplicant.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Forward declarations */
struct gf_device;
struct gf_operation;

/* Template ID type */
typedef uint64_t gf_template_id_t;

/* User ID type */
typedef uint32_t gf_user_id_t;

/* Operation types */
typedef enum {
	GF_OP_TYPE_ENROLL,
	GF_OP_TYPE_IDENTIFY,
	GF_OP_TYPE_VERIFY,
	GF_OP_TYPE_REMOVE,
	GF_OP_TYPE_CLEAR,
	GF_OP_TYPE_LIST,
} gf_op_type_t;

/* Operation states (biometryd-style state machine) */
typedef enum {
	GF_OP_STATE_PENDING,	/* Created, not yet started */
	GF_OP_STATE_RUNNING,	/* actively executing */
	GF_OP_STATE_CANCELLING,	/* Cancel requested */
	GF_OP_STATE_CANCELLED,	/* Cancelled */
	GF_OP_STATE_FAILED,	/* Failed with error */
	GF_OP_STATE_SUCCEEDED,	/* Completed successfully */
} gf_op_state_t;

/* Operation progress callback */
typedef void (*gf_op_progress_fn)(struct gf_operation *op,
				  double progress,
				  const char *status,
				  void *user_data);

/* Operation completion callback */
typedef void (*gf_op_done_fn)(struct gf_operation *op,
			      gf_op_state_t final_state,
			      void *result,
			      void *user_data);

/* ================================================================ */
/* Device                                                           */
/* ================================================================ */

/**
 * gf_device_open — Open the fingerprint device.
 * Starts the supplicant, opens the transport, loads the TA, and runs
 * the boot cascade.
 *
 * @supp:      Running supplicant (owned by caller)
 * @hmac_blob: HMAC key blob (152 bytes), or NULL to fetch from keymaster
 * @hmac_len:  Length of hmac_blob
 *
 * Returns: Device context on success, NULL on failure.
 */
struct gf_device *gf_device_open(struct gf_supplicant *supp,
				 const uint8_t *hmac_blob, size_t hmac_len);

/**
 * gf_device_close — Close the device and release resources.
 */
void gf_device_close(struct gf_device *dev);

/**
 * gf_device_transport — Get the transport context (for advanced use).
 */
struct gf_transport *gf_device_transport(struct gf_device *dev);

/* ================================================================ */
/* Template Store                                                   */
/* ================================================================ */

/**
 * gf_device_list_templates — List enrolled templates.
 *
 * @dev:    Device context
 * @fids:   Output: array of finger IDs (caller frees)
 * @count:  Output: number of templates
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_device_list_templates(struct gf_device *dev,
			     uint32_t **fids, size_t *count);

/**
 * gf_device_remove_template — Remove a template.
 *
 * @dev: Device context
 * @fid: Finger ID to remove (0 = clear all)
 * @gid: Group ID
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_device_remove_template(struct gf_device *dev, uint32_t fid, uint32_t gid);

/* ================================================================ */
/* Operations (async, biometryd-style)                              */
/* ================================================================ */

/**
 * gf_device_enroll — Start an enrollment operation.
 *
 * @dev:       Device context
 * @user_id:   User ID (for HAT)
 * @progress:  Progress callback (may be NULL)
 * @done:      Completion callback
 * @user_data: User data for callbacks
 *
 * Returns: Operation context on success, NULL on failure.
 */
struct gf_operation *gf_device_enroll(struct gf_device *dev,
				      gf_user_id_t user_id,
				      gf_op_progress_fn progress,
				      gf_op_done_fn done,
				      void *user_data);

/**
 * gf_device_identify — Start an identify operation.
 *
 * @dev:       Device context
 * @progress:  Progress callback (may be NULL)
 * @done:      Completion callback (result = matched fid or NULL)
 * @user_data: User data for callbacks
 *
 * Returns: Operation context on success, NULL on failure.
 */
struct gf_operation *gf_device_identify(struct gf_device *dev,
					gf_op_progress_fn progress,
					gf_op_done_fn done,
					void *user_data);

/**
 * gf_device_verify — Start a verify operation (1:1 match).
 *
 * @dev:       Device context
 * @fid:       Finger ID to verify against
 * @progress:  Progress callback (may be NULL)
 * @done:      Completion callback (result = (void*)1 on match, NULL on no-match)
 * @user_data: User data for callbacks
 *
 * Returns: Operation context on success, NULL on failure.
 */
struct gf_operation *gf_device_verify(struct gf_device *dev,
				      uint32_t fid,
				      gf_op_progress_fn progress,
				      gf_op_done_fn done,
				      void *user_data);

/**
 * gf_operation_cancel — Cancel a running operation.
 */
void gf_operation_cancel(struct gf_operation *op);

/**
 * gf_operation_get_state — Get the current operation state.
 */
gf_op_state_t gf_operation_get_state(struct gf_operation *op);

/**
 * gf_operation_free — Free an operation (after completion).
 */
void gf_operation_free(struct gf_operation *op);

#ifdef __cplusplus
}
#endif

#endif /* GF_DEVICE_H */
