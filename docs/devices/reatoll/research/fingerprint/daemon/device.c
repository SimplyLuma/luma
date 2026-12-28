/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * Device Implementation — Goodix GF3626
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Implements the device abstraction with enrollment and identification
 * flows. All wire layouts and sequences are LIVE-PROVEN on device.
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>
#include <pthread.h>
#include <time.h>
#include <openssl/hmac.h>
#include <openssl/sha.h>

#include "device.h"
#include "protocol.h"
#include "transport.h"
#include "supplicant.h"

/* ================================================================ */
/* Constants                                                        */
/* ================================================================ */

#define GF_POLL_INTERVAL_MS	120	/* irq_capture poll interval */
#define GF_ENROLL_TIMEOUT_S	480	/* Enrollment window (8 min) */
#define GF_IDENTIFY_TIMEOUT_S	30	/* Identify window */
#define GF_IDENTIFY_MAX_RETRIES	5	/* Failed presses before no-match */
#define GF_VERIFY_TIMEOUT_S	30	/* Verify window */

#define GF_DEFAULT_GID		0
#define GF_DEFAULT_GROUP_PATH	"/data/vendor_de/0/fpdata"

/* ================================================================ */
/* Structures                                                       */
/* ================================================================ */

struct gf_device {
	struct gf_transport	transport;
	struct gf_supplicant	*supplicant;	/* Not owned */
	uint32_t		gid;
	bool			booted;
	pthread_mutex_t		lock;
};

struct gf_operation {
	struct gf_device	*dev;
	gf_op_type_t		type;
	gf_op_state_t		state;
	pthread_t		thread;
	volatile bool		cancel_requested;

	/* Callbacks */
	gf_op_progress_fn	progress_fn;
	gf_op_done_fn		done_fn;
	void			*user_data;

	/* Operation-specific data */
	union {
		struct {
			gf_user_id_t	user_id;
			uint64_t	challenge;
			uint8_t		hat[GF_HAT_SIZE];
			uint32_t	fid;
		} enroll;
		struct {
			uint32_t	target_fid;	/* 0 = identify (any) */
			uint32_t	matched_fid;
			uint32_t	retry_count;
			bool		match_found;
		} identify;
	} data;

	pthread_mutex_t		lock;
};

/* ================================================================ */
/* Logging                                                          */
/* ================================================================ */

#define DEV_LOG(lvl, fmt, ...) do { \
	fprintf(stderr, "[device:%d] " fmt "\n", lvl, ##__VA_ARGS__); \
} while (0)

/* ================================================================ */
/* HAT Building                                                     */
/* ================================================================ */

static void build_hat(uint8_t hat[GF_HAT_SIZE], uint64_t challenge,
		      uint64_t user_id, uint64_t auth_id,
		      const uint8_t *hmac_key, size_t hmac_key_len)
{
	uint64_t ts = (uint64_t)time(NULL);
	uint32_t auth_type = 0;	/* BE field, keep 0 */
	uint8_t *p = hat;

	memset(hat, 0, GF_HAT_SIZE);

	/* version @ 0 */
	p[0] = 0x01;

	/* challenge @ 1 (LE) */
	memcpy(p + 1, &challenge, 8);

	/* user_id @ 9 (LE) */
	memcpy(p + 9, &user_id, 8);

	/* authenticator_id @ 17 (LE) */
	memcpy(p + 17, &auth_id, 8);

	/* auth_type @ 25 (BE) */
	p[25] = (auth_type >> 24) & 0xff;
	p[26] = (auth_type >> 16) & 0xff;
	p[27] = (auth_type >> 8) & 0xff;
	p[28] = auth_type & 0xff;

	/* timestamp @ 29 (BE) */
	p[29] = (ts >> 56) & 0xff;
	p[30] = (ts >> 48) & 0xff;
	p[31] = (ts >> 40) & 0xff;
	p[32] = (ts >> 32) & 0xff;
	p[33] = (ts >> 24) & 0xff;
	p[34] = (ts >> 16) & 0xff;
	p[35] = (ts >> 8) & 0xff;
	p[36] = ts & 0xff;

	/* HMAC-SHA256 @ 37 over bytes 0..36 */
	if (hmac_key && hmac_key_len > 0) {
		unsigned int hmac_len = 32;
		HMAC(EVP_sha256(), hmac_key, (int)hmac_key_len,
		     p, 37, p + 37, &hmac_len);
	}
	/* If no key: HMAC field stays zero (challenge-only HAT) */
}

/* ================================================================ */
/* Device Lifecycle                                                 */
/* ================================================================ */

struct gf_device *gf_device_open(struct gf_supplicant *supp,
				 const uint8_t *hmac_blob, size_t hmac_len)
{
	struct gf_device *dev;
	uint8_t key_buf[152];
	size_t key_len = 0;
	int ret;

	dev = calloc(1, sizeof(*dev));
	if (!dev)
		return NULL;

	dev->supplicant = supp;
	dev->gid = GF_DEFAULT_GID;
	pthread_mutex_init(&dev->lock, NULL);

	/* Open transport */
	ret = gf_transport_open(&dev->transport);
	if (ret < 0) {
		DEV_LOG(0, "Failed to open transport");
		goto err;
	}

	/* Open sensor */
	ret = gf_transport_sensor_open(&dev->transport);
	if (ret < 0) {
		DEV_LOG(0, "Failed to open sensor");
		goto err;
	}

	/* Load TA */
	ret = gf_transport_load_ta(&dev->transport);
	if (ret < 0) {
		DEV_LOG(0, "Failed to load TA");
		goto err;
	}

	/* Get HMAC key */
	if (hmac_blob && hmac_len > 0) {
		memcpy(key_buf, hmac_blob, hmac_len < 152 ? hmac_len : 152);
		key_len = hmac_len < 152 ? hmac_len : 152;
	} else {
		ret = gf_keymaster_get_hmac_key(&dev->transport, key_buf, &key_len);
		if (ret < 0) {
			DEV_LOG(1, "Keymaster key fetch failed, trying file");
			/* Try fallback file */
			FILE *f = fopen("/var/lib/goodixfp/hmac-key.bin", "rb");
			if (f) {
				key_len = fread(key_buf, 1, sizeof(key_buf), f);
				fclose(f);
			}
		}
	}

	/* Run boot cascade */
	ret = gf_transport_boot(&dev->transport, key_buf, key_len);
	if (ret < 0) {
		DEV_LOG(0, "Boot cascade failed");
		goto err;
	}

	dev->booted = true;
	DEV_LOG(2, "Device opened and booted");
	return dev;

err:
	gf_device_close(dev);
	return NULL;
}

void gf_device_close(struct gf_device *dev)
{
	if (!dev)
		return;

	gf_transport_sensor_close(&dev->transport);
	gf_transport_close(&dev->transport);
	pthread_mutex_destroy(&dev->lock);
	free(dev);
}

struct gf_transport *gf_device_transport(struct gf_device *dev)
{
	return dev ? &dev->transport : NULL;
}

/* ================================================================ */
/* Template Store                                                   */
/* ================================================================ */

int gf_device_list_templates(struct gf_device *dev,
			     uint32_t **fids, size_t *count)
{
	struct gf_cmd_result res;
	int ret;

	pthread_mutex_lock(&dev->lock);
	ret = gf_op_enumerate(&dev->transport, fids, NULL, count, &res);
	pthread_mutex_unlock(&dev->lock);

	if (ret < 0 || res.status != GF_ERROR_OK) {
		DEV_LOG(0, "ENUMERATE failed: status=%u", res.status);
		return -1;
	}
	return 0;
}

int gf_device_remove_template(struct gf_device *dev, uint32_t fid, uint32_t gid)
{
	struct gf_cmd_result res;
	int ret;

	pthread_mutex_lock(&dev->lock);
	ret = gf_op_remove(&dev->transport, gid, fid, &res);
	pthread_mutex_unlock(&dev->lock);

	if (ret < 0 || res.status != GF_ERROR_OK) {
		DEV_LOG(0, "REMOVE failed: status=%u", res.status);
		return -1;
	}
	return 0;
}

/* ================================================================ */
/* Operation Helpers                                                */
/* ================================================================ */

static void op_set_state(struct gf_operation *op, gf_op_state_t state)
{
	pthread_mutex_lock(&op->lock);
	op->state = state;
	pthread_mutex_unlock(&op->lock);
}

static void op_report_progress(struct gf_operation *op, double progress,
			       const char *status)
{
	if (op->progress_fn)
		op->progress_fn(op, progress, status, op->user_data);
}

static void op_report_done(struct gf_operation *op, gf_op_state_t state,
			   void *result)
{
	op_set_state(op, state);
	if (op->done_fn)
		op->done_fn(op, state, result, op->user_data);
}

/* ================================================================ */
/* Enrollment Thread                                                */
/* ================================================================ */

static void *enroll_thread(void *arg)
{
	struct gf_operation *op = arg;
	struct gf_device *dev = op->dev;
	struct gf_cmd_result res;
	uint64_t nonce = 0;
	uint32_t fid = 0;
	time_t start_time;
	int ret;

	DEV_LOG(2, "Enrollment started (user=%u)", op->data.enroll.user_id);
	op_set_state(op, GF_OP_STATE_RUNNING);
	op_report_progress(op, 0.0, "Pre-enroll");

	pthread_mutex_lock(&dev->lock);

	/* Step 1: PRE_ENROLL — get challenge */
	ret = gf_op_pre_enroll(&dev->transport, &nonce, &res);
	if (ret < 0 || nonce == 0) {
		DEV_LOG(0, "PRE_ENROLL failed: status=%u", res.status);
		pthread_mutex_unlock(&dev->lock);
		op_report_done(op, GF_OP_STATE_FAILED, NULL);
		return NULL;
	}
	op->data.enroll.challenge = nonce;
	DEV_LOG(3, "Challenge: 0x%lx", (unsigned long)nonce);

	/* Step 2: Build HAT */
	build_hat(op->data.enroll.hat, nonce, op->data.enroll.user_id, 0,
		  NULL, 0);	/* Challenge-only HAT (scenario A) */

	/* Step 3: ENROLL — arm enrollment */
	op_report_progress(op, 0.1, "Arming enrollment");
	ret = gf_op_enroll(&dev->transport, op->data.enroll.hat,
			   dev->gid, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		/* On 1057 (untrusted), retry with empty-key HMAC */
		if (res.status == GF_ERROR_UNTRUSTED_ENROLL) {
			DEV_LOG(2, "Retrying with empty-key HMAC");
			build_hat(op->data.enroll.hat, nonce,
				  op->data.enroll.user_id, 0,
				  (const uint8_t *)"", 0);
			ret = gf_op_enroll(&dev->transport, op->data.enroll.hat,
					   dev->gid, &res);
		}
		if (ret < 0 || res.status != GF_ERROR_OK) {
			DEV_LOG(0, "ENROLL failed: status=%u result=%u",
				res.status, res.result);
			pthread_mutex_unlock(&dev->lock);
			op_report_done(op, GF_OP_STATE_FAILED, NULL);
			return NULL;
		}
	}

	/* Step 4: IRQ pump loop — wait for completion flip */
	op_report_progress(op, 0.2, "Touch sensor to enroll");
	start_time = time(NULL);

	while (!op->cancel_requested &&
	       (time(NULL) - start_time) < GF_ENROLL_TIMEOUT_S) {
		uint32_t irq_op, irq_mode;

		ret = gf_transport_irq_capture(&dev->transport, &res);
		if (ret < 0) {
			DEV_LOG(1, "irq_capture failed, retrying");
			usleep(GF_POLL_INTERVAL_MS * 1000);
			continue;
		}

		irq_op = gf_transport_read_capture_u32(&dev->transport,
						       GF_CTX_OP);
		irq_mode = gf_transport_read_capture_u32(&dev->transport,
							 GF_CTX_MODE);

		/* Check for completion flip: op==52 && mode==2 */
		if (irq_op == GF_OP_COMPLETED && irq_mode == GF_MODE_ENROLL_DONE) {
			fid = gf_transport_read_capture_u32(&dev->transport,
							    GF_CTX_FID);
			DEV_LOG(2, "Enrollment flip: fid=0x%08x", fid);
			break;
		}

		/* Report progress based on step */
		{
			uint32_t step = gf_transport_read_capture_u32(
				&dev->transport, GF_CTX_STEP);
			if (step >= 2 && step <= 6)
				op_report_progress(op,
						   0.2 + (step - 2) * 0.15,
						   "Capturing");
		}

		usleep(GF_POLL_INTERVAL_MS * 1000);
	}

	if (op->cancel_requested) {
		DEV_LOG(2, "Enrollment cancelled");
		gf_op_cancel(&dev->transport, NULL, &res);
		pthread_mutex_unlock(&dev->lock);
		op_report_done(op, GF_OP_STATE_CANCELLED, NULL);
		return NULL;
	}

	if (fid == 0) {
		DEV_LOG(0, "Enrollment timed out (no flip)");
		gf_op_cancel(&dev->transport, NULL, &res);
		pthread_mutex_unlock(&dev->lock);
		op_report_done(op, GF_OP_STATE_FAILED, NULL);
		return NULL;
	}

	op->data.enroll.fid = fid;
	op_report_progress(op, 0.8, "Saving template");

	/* Step 5: SAVE — persist template */
	ret = gf_op_save(&dev->transport, dev->gid, fid, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		DEV_LOG(0, "SAVE failed: status=%u result=%u",
			res.status, res.result);
		pthread_mutex_unlock(&dev->lock);
		op_report_done(op, GF_OP_STATE_FAILED, NULL);
		return NULL;
	}
	DEV_LOG(2, "Template saved (fid=0x%08x)", fid);

	/* Step 6: POST_ENROLL — finalize */
	op_report_progress(op, 0.9, "Finalizing");
	ret = gf_op_post_enroll(&dev->transport, &res);
	if (ret < 0) {
		DEV_LOG(1, "POST_ENROLL failed (non-fatal)");
	}

	pthread_mutex_unlock(&dev->lock);

	op_report_progress(op, 1.0, "Done");
	op_report_done(op, GF_OP_STATE_SUCCEEDED, (void *)(uintptr_t)fid);
	DEV_LOG(2, "Enrollment complete (fid=0x%08x)", fid);
	return NULL;
}

/* ================================================================ */
/* Identify/Verify Thread                                           */
/* ================================================================ */

static void *identify_thread(void *arg)
{
	struct gf_operation *op = arg;
	struct gf_device *dev = op->dev;
	struct gf_cmd_result res;
	uint32_t target_fid = op->data.identify.target_fid;
	time_t start_time;
	int ret;

	DEV_LOG(2, "Identify started (target_fid=0x%08x)", target_fid);
	op_set_state(op, GF_OP_STATE_RUNNING);
	op_report_progress(op, 0.0, "Arming authentication");

	pthread_mutex_lock(&dev->lock);

	/* Step 1: Baseline irq_capture poll */
	gf_transport_irq_capture(&dev->transport, &res);

	/* Step 2: AUTHENTICATE — one-shot arm */
	ret = gf_op_authenticate(&dev->transport, dev->gid, 0, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		DEV_LOG(0, "AUTHENTICATE failed: status=%u", res.status);
		pthread_mutex_unlock(&dev->lock);
		op_report_done(op, GF_OP_STATE_FAILED, NULL);
		return NULL;
	}

	/* Step 3: IRQ pump loop */
	op_report_progress(op, 0.1, "Touch sensor");
	start_time = time(NULL);
	op->data.identify.retry_count = 0;
	op->data.identify.match_found = false;

	while (!op->cancel_requested &&
	       (time(NULL) - start_time) < GF_IDENTIFY_TIMEOUT_S) {
		uint32_t irq_op, result_code;

		ret = gf_transport_irq_capture(&dev->transport, &res);
		if (ret < 0) {
			usleep(GF_POLL_INTERVAL_MS * 1000);
			continue;
		}

		irq_op = gf_transport_read_capture_u32(&dev->transport,
						       GF_CTX_OP);
		result_code = res.result;

		/* Check for match: op==52 */
		if (irq_op == GF_OP_COMPLETED) {
			uint32_t matched_fid = gf_transport_read_capture_u32(
				&dev->transport, GF_CTX_FID);

			DEV_LOG(2, "Auth flip: fid=0x%08x", matched_fid);

			if (target_fid == 0 || matched_fid == target_fid) {
				/* Match! */
				op->data.identify.matched_fid = matched_fid;
				op->data.identify.match_found = true;
				pthread_mutex_unlock(&dev->lock);
				op_report_progress(op, 1.0, "Match");
				op_report_done(op, GF_OP_STATE_SUCCEEDED,
					       (void *)(uintptr_t)matched_fid);
				return NULL;
			} else {
				/* Wrong finger — re-arm */
				DEV_LOG(2, "Wrong finger (got 0x%08x, want 0x%08x)",
					matched_fid, target_fid);
				gf_op_authenticate(&dev->transport, dev->gid,
						   0, &res);
			}
		}

		/* Handle result codes */
		if (result_code == GF_ERROR_AUTH_RETRY) {
			/* 1064: per-capture retry — KEEP POLLING, do NOT re-arm */
			DEV_LOG(3, "Auth retry (1064), keeping session");
		} else if (result_code == GF_ERROR_CANCELED) {
			/* 1009: preprocess failed — bounded re-arm */
			op->data.identify.retry_count++;
			if (op->data.identify.retry_count <=
			    GF_IDENTIFY_MAX_RETRIES) {
				DEV_LOG(3, "Preprocess failed (1009), re-arming");
				gf_op_cancel(&dev->transport, NULL, &res);
				gf_op_authenticate(&dev->transport, dev->gid,
						   0, &res);
			} else {
				DEV_LOG(2, "Max retries reached");
				break;
			}
		}

		usleep(GF_POLL_INTERVAL_MS * 1000);
	}

	/* Cleanup */
	gf_op_cancel(&dev->transport, NULL, &res);
	pthread_mutex_unlock(&dev->lock);

	if (op->cancel_requested) {
		op_report_done(op, GF_OP_STATE_CANCELLED, NULL);
	} else {
		DEV_LOG(2, "Identify: no match");
		op_report_done(op, GF_OP_STATE_SUCCEEDED, NULL); /* No match */
	}
	return NULL;
}

/* ================================================================ */
/* Public Operation API                                             */
/* ================================================================ */

static struct gf_operation *op_alloc(struct gf_device *dev, gf_op_type_t type,
				     gf_op_progress_fn progress,
				     gf_op_done_fn done, void *user_data)
{
	struct gf_operation *op = calloc(1, sizeof(*op));
	if (!op)
		return NULL;

	op->dev = dev;
	op->type = type;
	op->state = GF_OP_STATE_PENDING;
	op->progress_fn = progress;
	op->done_fn = done;
	op->user_data = user_data;
	pthread_mutex_init(&op->lock, NULL);
	return op;
}

struct gf_operation *gf_device_enroll(struct gf_device *dev,
				      gf_user_id_t user_id,
				      gf_op_progress_fn progress,
				      gf_op_done_fn done,
				      void *user_data)
{
	struct gf_operation *op;

	if (!dev || !dev->booted)
		return NULL;

	op = op_alloc(dev, GF_OP_TYPE_ENROLL, progress, done, user_data);
	if (!op)
		return NULL;

	op->data.enroll.user_id = user_id;

	if (pthread_create(&op->thread, NULL, enroll_thread, op) != 0) {
		gf_operation_free(op);
		return NULL;
	}
	return op;
}

struct gf_operation *gf_device_identify(struct gf_device *dev,
					gf_op_progress_fn progress,
					gf_op_done_fn done,
					void *user_data)
{
	struct gf_operation *op;

	if (!dev || !dev->booted)
		return NULL;

	op = op_alloc(dev, GF_OP_TYPE_IDENTIFY, progress, done, user_data);
	if (!op)
		return NULL;

	op->data.identify.target_fid = 0;	/* Any finger */

	if (pthread_create(&op->thread, NULL, identify_thread, op) != 0) {
		gf_operation_free(op);
		return NULL;
	}
	return op;
}

struct gf_operation *gf_device_verify(struct gf_device *dev,
				      uint32_t fid,
				      gf_op_progress_fn progress,
				      gf_op_done_fn done,
				      void *user_data)
{
	struct gf_operation *op;

	if (!dev || !dev->booted)
		return NULL;

	op = op_alloc(dev, GF_OP_TYPE_VERIFY, progress, done, user_data);
	if (!op)
		return NULL;

	op->data.identify.target_fid = fid;

	if (pthread_create(&op->thread, NULL, identify_thread, op) != 0) {
		gf_operation_free(op);
		return NULL;
	}
	return op;
}

void gf_operation_cancel(struct gf_operation *op)
{
	if (!op)
		return;
	op->cancel_requested = true;
}

gf_op_state_t gf_operation_get_state(struct gf_operation *op)
{
	gf_op_state_t state;

	if (!op)
		return GF_OP_STATE_FAILED;

	pthread_mutex_lock(&op->lock);
	state = op->state;
	pthread_mutex_unlock(&op->lock);
	return state;
}

void gf_operation_free(struct gf_operation *op)
{
	if (!op)
		return;

	if (op->state == GF_OP_STATE_RUNNING ||
	    op->state == GF_OP_STATE_PENDING) {
		op->cancel_requested = true;
		pthread_join(op->thread, NULL);
	}

	pthread_mutex_destroy(&op->lock);
	free(op);
}
