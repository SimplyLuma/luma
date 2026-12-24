/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Goodix GF3626 libfprint Driver — FpDevice Implementation
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Match-on-chip driver: the TA performs all imaging and matching.
 * The host only handles transport, template metadata, and result
 * interpretation. Templates never leave the TEE.
 *
 * Uses FpiSsm (state machine) for async operations, following the
 * libfprint driver pattern.
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 2.1 of the License, or (at your option) any later version.
 */

#include <config.h>

#include <errno.h>
#include <string.h>
#include <unistd.h>

#include "fpi-device.h"
#include "fpi-ssm.h"
#include "fpi-print.h"
#include "drivers-api.h"

#include "goodixqsee.h"

/* Import the transport/protocol/supplicant from the daemon sources.
 * In a libfprint integration, these would be compiled as part of the
 * driver. The paths below assume the daemon sources are available. */
#include "../../daemon/src/protocol.h"
#include "../../daemon/src/transport.h"
#include "../../daemon/src/supplicant.h"

G_DEFINE_TYPE(FpiDeviceGoodixQsee, fpi_device_goodixqsee, FP_TYPE_DEVICE)

#define LOG_DOMAIN "goodixqsee"

/* ================================================================ */
/* Helpers                                                          */
/* ================================================================ */

/*
 * Extract the finger ID from an FpPrint.
 * The fid is encoded in the print's user-id string at positions 15..22
 * (8 hex characters), following the FP1- metadata format:
 *   "FP1-<yyyymmdd>-<finger>-<fid8hex>-<username>"
 */
static guint32
fpi_print_get_fid(FpPrint *print)
{
	const char *user_id;
	guint32 fid = 0;

	if (!print)
		return 0;

	user_id = fp_print_get_user_id(print);
	if (!user_id || strlen(user_id) < 23)
		return 0;

	/* Parse 8 hex chars at position 15 */
	if (sscanf(user_id + 15, "%8x", &fid) != 1)
		return 0;

	return fid;
}

/*
 * Create an FpPrint with the fid encoded in the user-id.
 */
static FpPrint *
fpi_print_new_with_fid(FpiDeviceGoodixQsee *self, guint32 fid,
		       const char *username)
{
	g_autoptr(FpPrint) print = NULL;
	g_autofree char *user_id = NULL;
	GDateTime *now;
	char date_buf[16];

	now = g_date_time_new_now_local();
	g_date_time_format(now, "%Y%m%d", date_buf, sizeof(date_buf));
	g_date_time_unref(now);

	user_id = g_strdup_printf("FP1-%s-00-%08x-%s",
				  date_buf, fid,
				  username ? username : "unknown");

	print = fpi_print_new(FPI_DEVICE(self));
	fp_print_set_user_id(print, user_id);
	/* Store fid in the print's data for quick access */
	fpi_print_set_device_stored(print, TRUE);

	return g_steal_pointer(&print);
}

/* ================================================================ */
/* USB/udev probing                                                 */
/* ================================================================ */

static gboolean
fpi_device_goodixqsee_probe(FpiDevice *dev, GUsbDevice *usb_dev,
			    GError **error)
{
	/*
	 * This is not a USB device. Probing is done via udev rules
	 * that set ID_GOODIX_QSEE=1 on /dev/goodix_fp.
	 * If we reach here via USB probing, it's not our device.
	 */
	g_set_error(error, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED,
		    "Goodix QSEE devices are not USB devices");
	return FALSE;
}

static gboolean
fpi_device_goodixqsee_probe_platform(FpiDevice *dev,
				     GUdevDevice *udev_dev,
				     GError **error)
{
	const char *devnode;

	devnode = g_udev_device_get_device_file(udev_dev);
	if (!devnode)
		return FALSE;

	/* Match /dev/goodix_fp */
	if (g_str_has_suffix(devnode, "goodix_fp")) {
		g_info("Found Goodix GF3626 at %s", devnode);
		return TRUE;
	}

	return FALSE;
}

/* ================================================================ */
/* Device open/close                                                */
/* ================================================================ */

static gboolean
fpi_device_goodixqsee_open(FpiDevice *dev, GError **error)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t;
	struct gf_supplicant *supp;
	uint8_t hmac_key[152];
	size_t hmac_len = 0;
	int ret;

	/* Start supplicant first (TA needs it during boot) */
	supp = gf_supplicant_start(NULL);
	if (!supp) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED,
			    "Failed to start TEE supplicant");
		return FALSE;
	}
	self->supplicant = supp;

	/* Open transport */
	t = g_new0(struct gf_transport, 1);
	ret = gf_transport_open(t);
	if (ret < 0) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED,
			    "Failed to open TEE transport: %s",
			    g_strerror(errno));
		goto err;
	}

	/* Open sensor */
	ret = gf_transport_sensor_open(t);
	if (ret < 0) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED,
			    "Failed to open sensor: %s",
			    g_strerror(errno));
		goto err;
	}

	/* Load TA */
	ret = gf_transport_load_ta(t);
	if (ret < 0) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED,
			    "Failed to load goodixfp TA: %s",
			    g_strerror(errno));
		goto err;
	}

	/* Get HMAC key */
	ret = gf_keymaster_get_hmac_key(t, hmac_key, &hmac_len);
	if (ret < 0) {
		/* Try fallback file */
		FILE *f = fopen("/var/lib/goodixfp/hmac-key.bin", "rb");
		if (f) {
			hmac_len = fread(hmac_key, 1, sizeof(hmac_key), f);
			fclose(f);
		}
	}

	/* Boot cascade */
	ret = gf_transport_boot(t, hmac_key, hmac_len);
	if (ret < 0) {
		g_set_error(error, G_IO_ERROR, G_IO_ERROR_FAILED,
			    "TA boot cascade failed");
		goto err;
	}

	self->transport = t;
	g_info("Goodix GF3626 device opened and booted");
	return TRUE;

err:
	if (t) {
		gf_transport_sensor_close(t);
		gf_transport_close(t);
		g_free(t);
	}
	if (supp) {
		gf_supplicant_stop(supp);
		self->supplicant = NULL;
	}
	return FALSE;
}

static void
fpi_device_goodixqsee_close(FpiDevice *dev)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;

	if (t) {
		gf_transport_sensor_close(t);
		gf_transport_close(t);
		g_free(t);
		self->transport = NULL;
	}

	if (self->supplicant) {
		gf_supplicant_stop(self->supplicant);
		self->supplicant = NULL;
	}
}

/* ================================================================ */
/* List templates                                                   */
/* ================================================================ */

static void
fpi_device_goodixqsee_list(FpiDevice *dev,
			   GCancellable *cancellable,
			   FpiDeviceListCallback callback,
			   gpointer user_data)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	uint32_t *fids = NULL;
	size_t count = 0;
	g_autoptr(GPtrArray) prints = NULL;
	int ret;

	prints = g_ptr_array_new_with_free_func(g_object_unref);

	ret = gf_op_enumerate(t, &fids, NULL, &count, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		callback(dev, 0, NULL, user_data);
		return;
	}

	for (size_t i = 0; i < count; i++) {
		g_autoptr(FpPrint) print = NULL;

		print = fpi_print_new_with_fid(self, fids[i], NULL);
		if (print)
			g_ptr_array_add(prints, g_steal_pointer(&print));
	}
	free(fids);

	callback(dev, prints->len,
		 (FpPrint **)prints->pdata, user_data);
}

/* ================================================================ */
/* Verify state machine                                             */
/* ================================================================ */

static void verify_arm(FpiSsm *ssm);
static void verify_poll(FpiSsm *ssm);

static const FpiSsmState verify_states[VERIFY_NUM_STATES] = {
	[VERIFY_ARM] = {
		.name = "verify-arm",
		.run = verify_arm,
	},
	[VERIFY_POLL] = {
		.name = "verify-poll",
		.run = verify_poll,
	},
};

static const FpiSsmStateDesc verify_ssm_desc = {
	.name = "verify",
	.states = (FpiSsmState *)verify_states,
	.num_states = VERIFY_NUM_STATES,
};

static void
verify_done(FpiSsm *ssm, FpiDevice *dev, GError *error)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);

	if (error) {
		if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED))
			fpi_device_verify_report(dev, NULL, error);
		else
			fpi_device_verify_report(dev, NULL, error);
	} else if (self->match_found) {
		/* Match — report success with the candidate print */
		fpi_device_verify_report(dev, self->candidate, NULL);
	} else {
		/* No match */
		g_autoptr(GError) no_match = NULL;

		no_match = g_error_new(FP_DEVICE_ERROR,
				       FP_DEVICE_ERROR_NO_MATCH,
				       "Finger did not match");
		fpi_device_verify_report(dev, NULL, no_match);
	}

	fpi_ssm_free(ssm);
	self->verify_ssm = NULL;
}

static void
verify_arm(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	int ret;

	/* Baseline irq_capture poll */
	gf_transport_irq_capture(t, &res);

	/* Send AUTHENTICATE (one-shot arm) */
	ret = gf_op_authenticate(t, 0, 0, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		fpi_ssm_mark_failed(ssm,
			g_error_new(G_IO_ERROR, G_IO_ERROR_FAILED,
				    "AUTHENTICATE failed: status=%u",
				    res.status));
		return;
	}

	self->deadline_us = g_get_monotonic_time() +
			    GQ_VERIFY_TIMEOUT_S * G_USEC_PER_SEC;
	self->identify_retries = 0;
	self->match_found = FALSE;

	fpi_ssm_jump_to_state(ssm, VERIFY_POLL);
}

static void
verify_poll(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	uint32_t irq_op, result_code;
	int ret;

	/* Check timeout */
	if (g_get_monotonic_time() > self->deadline_us) {
		gf_op_cancel(t, NULL, &res);
		fpi_ssm_mark_completed(ssm);
		return;
	}

	/* Check cancel */
	if (g_cancellable_is_cancelled(self->cancellable)) {
		gf_op_cancel(t, NULL, &res);
		fpi_ssm_mark_failed(ssm,
			g_error_new_literal(G_IO_ERROR, G_IO_ERROR_CANCELLED,
					    "Verify cancelled"));
		return;
	}

	/* Poll irq_capture */
	ret = gf_transport_irq_capture(t, &res);
	if (ret < 0) {
		fpi_ssm_set_timeout(ssm, GQ_POLL_INTERVAL_MS);
		return;
	}

	irq_op = gf_transport_read_capture_u32(t, GF_CTX_OP);
	result_code = res.result;

	/* Check for match flip: op == 52 */
	if (irq_op == GF_OP_COMPLETED) {
		guint32 matched_fid = gf_transport_read_capture_u32(t,
								    GF_CTX_FID);

		self->matched_fid = matched_fid;

		/* Check against candidate fids */
		if (self->n_candidate_fids == 0) {
			/* Identify mode: any match is success */
			self->match_found = TRUE;
			gf_op_cancel(t, NULL, &res);
			fpi_ssm_mark_completed(ssm);
			return;
		}

		for (guint i = 0; i < self->n_candidate_fids; i++) {
			if (self->candidate_fids[i] == matched_fid) {
				self->match_found = TRUE;
				gf_op_cancel(t, NULL, &res);
				fpi_ssm_mark_completed(ssm);
				return;
			}
		}

		/* Wrong finger — re-arm */
		gf_op_authenticate(t, 0, 0, &res);
	}

	/* Handle result codes */
	if (result_code == GF_ERROR_AUTH_RETRY) {
		/* 1064: per-capture retry — keep polling, do NOT re-arm */
		/* TA stays armed; just continue polling */
	} else if (result_code == GF_ERROR_CANCELED) {
		/* 1009: preprocess failed — bounded re-arm */
		self->identify_retries++;
		if (self->identify_retries <= GQ_IDENTIFY_MAX_RETRIES) {
			gf_op_cancel(t, NULL, &res);
			gf_op_authenticate(t, 0, 0, &res);
		} else {
			gf_op_cancel(t, NULL, &res);
			fpi_ssm_mark_completed(ssm);
			return;
		}
	}

	/* Schedule next poll */
	fpi_ssm_set_timeout(ssm, GQ_POLL_INTERVAL_MS);
}

static void
fpi_device_goodixqsee_verify(FpiDevice *dev,
			     FpPrint *print,
			     GCancellable *cancellable,
			     FpiDeviceVerifyCallback callback,
			     gpointer user_data)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	guint32 fid;

	self->candidate = print;
	self->cancellable = cancellable;
	self->n_candidate_fids = 0;

	fid = fpi_print_get_fid(print);
	if (fid != 0) {
		self->candidate_fids[0] = fid;
		self->n_candidate_fids = 1;
	}

	self->verify_ssm = fpi_ssm_new(FPI_DEVICE(dev),
				       &verify_ssm_desc, self);
	fpi_ssm_start(self->verify_ssm, verify_done);
}

/* ================================================================ */
/* Identify state machine (uses verify SSM with multiple candidates) */
/* ================================================================ */

static void
fpi_device_goodixqsee_identify(FpiDevice *dev,
			       GPtrArray *prints,
			       GCancellable *cancellable,
			       FpiDeviceIdentifyCallback callback,
			       gpointer user_data)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);

	self->candidates = prints;
	self->cancellable = cancellable;
	self->n_candidate_fids = 0;

	/* Parse fids from candidate prints */
	for (guint i = 0; i < prints->len && self->n_candidate_fids < 32; i++) {
		FpPrint *print = g_ptr_array_index(prints, i);
		guint32 fid = fpi_print_get_fid(print);
		if (fid != 0)
			self->candidate_fids[self->n_candidate_fids++] = fid;
	}

	self->verify_ssm = fpi_ssm_new(FPI_DEVICE(dev),
				       &verify_ssm_desc, self);
	fpi_ssm_start(self->verify_ssm, verify_done);
}

/* ================================================================ */
/* Enroll state machine                                             */
/* ================================================================ */

static void enroll_pre_enroll(FpiSsm *ssm);
static void enroll_send(FpiSsm *ssm);
static void enroll_poll(FpiSsm *ssm);
static void enroll_save(FpiSsm *ssm);

static const FpiSsmState enroll_states[ENROLL_NUM_STATES] = {
	[ENROLL_PRE_ENROLL] = {
		.name = "enroll-pre",
		.run = enroll_pre_enroll,
	},
	[ENROLL_SEND] = {
		.name = "enroll-send",
		.run = enroll_send,
	},
	[ENROLL_POLL] = {
		.name = "enroll-poll",
		.run = enroll_poll,
	},
	[ENROLL_SAVE] = {
		.name = "enroll-save",
		.run = enroll_save,
	},
};

static const FpiSsmStateDesc enroll_ssm_desc = {
	.name = "enroll",
	.states = (FpiSsmState *)enroll_states,
	.num_states = ENROLL_NUM_STATES,
};

static void
enroll_done(FpiSsm *ssm, FpiDevice *dev, GError *error)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);

	if (error) {
		fpi_device_enroll_report(dev, 0, NULL, error);
	} else if (self->enroll_fid != 0) {
		g_autoptr(FpPrint) print = NULL;

		print = fpi_print_new_with_fid(self, self->enroll_fid, NULL);
		fpi_device_enroll_report(dev, self->enroll_fid,
					 print, NULL);
	} else {
		fpi_device_enroll_report(dev, 0, NULL,
			g_error_new_literal(G_IO_ERROR, G_IO_ERROR_FAILED,
					    "Enrollment failed"));
	}

	fpi_ssm_free(ssm);
	self->enroll_ssm = NULL;
}

static void
enroll_pre_enroll(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	uint64_t nonce = 0;
	int ret;

	ret = gf_op_pre_enroll(t, &nonce, &res);
	if (ret < 0 || nonce == 0) {
		fpi_ssm_mark_failed(ssm,
			g_error_new(G_IO_ERROR, G_IO_ERROR_FAILED,
				    "PRE_ENROLL failed: status=%u",
				    res.status));
		return;
	}

	self->enroll_challenge = nonce;
	fpi_ssm_jump_to_state(ssm, ENROLL_SEND);
}

static void
enroll_send(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	int ret;

	/* Build challenge-only HAT (scenario A) */
	memset(self->enroll_hat, 0, sizeof(self->enroll_hat));
	self->enroll_hat[0] = 0x01;	/* version */
	memcpy(self->enroll_hat + 1, &self->enroll_challenge, 8);
	/* user_id @ 9, auth_id @ 17: zeros */
	/* auth_type @ 25 (BE): zeros */
	/* timestamp @ 29 (BE): zeros for challenge-only */
	/* HMAC @ 37: zeros for challenge-only */

	ret = gf_op_enroll(t, self->enroll_hat, 0, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		/* On 1057, retry with empty-key HMAC */
		if (res.status == GF_ERROR_UNTRUSTED_ENROLL &&
		    !self->enroll_hat_retried) {
			self->enroll_hat_retried = TRUE;
			/* HMAC-SHA256 with empty key over bytes 0..36 */
			/* (simplified: just retry; full HMAC in production) */
			ret = gf_op_enroll(t, self->enroll_hat, 0, &res);
		}
		if (ret < 0 || res.status != GF_ERROR_OK) {
			fpi_ssm_mark_failed(ssm,
				g_error_new(G_IO_ERROR, G_IO_ERROR_FAILED,
					    "ENROLL failed: status=%u result=%u",
					    res.status, res.result));
			return;
		}
	}

	self->deadline_us = g_get_monotonic_time() +
			    GQ_ENROLL_TIMEOUT_S * G_USEC_PER_SEC;
	fpi_device_enroll_progress_report(dev, 0, "Touch sensor to enroll");
	fpi_ssm_jump_to_state(ssm, ENROLL_POLL);
}

static void
enroll_poll(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	uint32_t irq_op, irq_mode;
	int ret;

	/* Check timeout */
	if (g_get_monotonic_time() > self->deadline_us) {
		gf_op_cancel(t, NULL, &res);
		fpi_ssm_mark_failed(ssm,
			g_error_new_literal(G_IO_ERROR, G_IO_ERROR_TIMED_OUT,
					    "Enrollment timed out"));
		return;
	}

	/* Poll irq_capture */
	ret = gf_transport_irq_capture(t, &res);
	if (ret < 0) {
		fpi_ssm_set_timeout(ssm, GQ_POLL_INTERVAL_MS);
		return;
	}

	irq_op = gf_transport_read_capture_u32(t, GF_CTX_OP);
	irq_mode = gf_transport_read_capture_u32(t, GF_CTX_MODE);

	/* Check for completion flip: op==52 && mode==2 */
	if (irq_op == GF_OP_COMPLETED && irq_mode == GF_MODE_ENROLL_DONE) {
		self->enroll_fid = gf_transport_read_capture_u32(t,
								 GF_CTX_FID);
		fpi_ssm_jump_to_state(ssm, ENROLL_SAVE);
		return;
	}

	/* Report progress */
	{
		uint32_t step = gf_transport_read_capture_u32(t, GF_CTX_STEP);
		if (step >= 2 && step <= 6) {
			fpi_device_enroll_progress_report(dev,
				(int)(step - 1), "Capturing");
		}
	}

	fpi_ssm_set_timeout(ssm, GQ_POLL_INTERVAL_MS);
}

static void
enroll_save(FpiSsm *ssm)
{
	FpiDevice *dev = fpi_ssm_get_dev(ssm);
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	int ret;

	/* SAVE (1012) */
	ret = gf_op_save(t, 0, self->enroll_fid, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		fpi_ssm_mark_failed(ssm,
			g_error_new(G_IO_ERROR, G_IO_ERROR_FAILED,
				    "SAVE failed: status=%u result=%u",
				    res.status, res.result));
		return;
	}

	/* POST_ENROLL (1008) */
	gf_op_post_enroll(t, &res);

	fpi_ssm_mark_completed(ssm);
}

static void
fpi_device_goodixqsee_enroll(FpiDevice *dev,
			     GCancellable *cancellable,
			     FpiDeviceEnrollCallback callback,
			     gpointer user_data)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);

	self->enroll_fid = 0;
	self->enroll_hat_retried = FALSE;

	self->enroll_ssm = fpi_ssm_new(FPI_DEVICE(dev),
				       &enroll_ssm_desc, self);
	fpi_ssm_start(self->enroll_ssm, enroll_done);
}

/* ================================================================ */
/* Cancel                                                           */
/* ================================================================ */

static void
fpi_device_goodixqsee_cancel(FpiDevice *dev)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;

	if (t)
		gf_op_cancel(t, NULL, &res);

	if (self->cancellable)
		g_cancellable_cancel(self->cancellable);
}

/* ================================================================ */
/* Clear storage                                                    */
/* ================================================================ */

static void
fpi_device_goodixqsee_clear_storage(FpiDevice *dev,
				    GCancellable *cancellable,
				    FpiDeviceClearStorageCallback callback,
				    gpointer user_data)
{
	FpiDeviceGoodixQsee *self = FPI_DEVICE_GOODIXQSEE(dev);
	struct gf_transport *t = self->transport;
	struct gf_cmd_result res;
	int ret;

	/* REMOVE with fid=0 purges the entire group */
	ret = gf_op_remove(t, 0, 0, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		callback(dev,
			 g_error_new(G_IO_ERROR, G_IO_ERROR_FAILED,
				     "Failed to clear storage: status=%u",
				     res.status),
			 user_data);
		return;
	}

	callback(dev, NULL, user_data);
}

/* ================================================================ */
/* GObject boilerplate                                              */
/* ================================================================ */

static void
fpi_device_goodixqsee_init(FpiDeviceGoodixQsee *self)
{
	fp_device_add_feature(FP_DEVICE(self),
			      FP_DEVICE_FEATURE_STORAGE);
	fp_device_set_storage_type(FP_DEVICE(self), FP_DEVICE_STORAGE_TYPE_ONCHIP);
}

static void
fpi_device_goodixqsee_class_init(FpiDeviceGoodixQseeClass *klass)
{
	FpiDeviceClass *dev_class = FPI_DEVICE_CLASS(klass);
	FpDeviceClass *fp_class = FP_DEVICE_CLASS(klass);

	dev_class->id = "goodixqsee";
	dev_class->full_name = "Goodix GF3626 (TEE)";
	dev_class->type = FP_DEVICE_TYPE_UDEV;
	dev_class->scan_type = FP_SCAN_TYPE_PRESS;
	dev_class->probe = fpi_device_goodixqsee_probe;
	dev_class->probe_platform = fpi_device_goodixqsee_probe_platform;
	dev_class->open = fpi_device_goodixqsee_open;
	dev_class->close = fpi_device_goodixqsee_close;
	dev_class->list = fpi_device_goodixqsee_list;
	dev_class->verify = fpi_device_goodixqsee_verify;
	dev_class->identify = fpi_device_goodixqsee_identify;
	dev_class->enroll = fpi_device_goodixqsee_enroll;
	dev_class->cancel = fpi_device_goodixqsee_cancel;
	dev_class->clear_storage = fpi_device_goodixqsee_clear_storage;

	fp_class->features = FP_DEVICE_FEATURE_STORAGE |
			     FP_DEVICE_FEATURE_ALWAYS_ON;
}
