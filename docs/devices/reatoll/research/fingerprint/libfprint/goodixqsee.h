/* SPDX-License-Identifier: LGPL-2.1-or-later */
/*
 * Goodix GF3626 libfprint Driver (match-on-chip TEE variant)
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * FpDevice subclass for the Goodix GF3626 fingerprint sensor operating
 * in TEE mode via the goodixfp TrustZone application. Templates are
 * stored on-chip (GPFS sealed objects); the host only keeps numeric
 * finger IDs (fids).
 *
 * Integration: drop this directory into libfprint/drivers/goodixqsee/
 * and add to libfprint/drivers/meson.build:
 *   subdir('goodixqsee')
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 2.1 of the License, or (at your option) any later version.
 */

#pragma once

#include "fpi-device.h"
#include "fpi-ssm.h"

G_DECLARE_FINAL_TYPE(FpiDeviceGoodixQsee, fpi_device_goodixqsee,
		     FPI, DEVICE_GOODIXQSEE, FpDevice)

/* Verify state machine states */
typedef enum {
	VERIFY_ARM,		/* Send AUTHENTICATE (1010) */
	VERIFY_POLL,		/* irq_capture poll loop */
	VERIFY_NUM_STATES,
} FpiDeviceGoodixQseeVerifyState;

/* Enroll state machine states */
typedef enum {
	ENROLL_PRE_ENROLL,	/* Send PRE_ENROLL (1006), get challenge */
	ENROLL_SEND,		/* Build HAT, send ENROLL (1007) */
	ENROLL_POLL,		/* irq_capture poll until flip */
	ENROLL_SAVE,		/* Send SAVE (1012) + POST_ENROLL (1008) */
	ENROLL_NUM_STATES,
} FpiDeviceGoodixQseeEnrollState;

/* Timing constants (live-proven values) */
#define GQ_POLL_INTERVAL_MS	120	/* irq_capture poll interval */
#define GQ_ENROLL_TIMEOUT_S	480	/* Enrollment window */
#define GQ_VERIFY_TIMEOUT_S	30	/* Verify window */
#define GQ_IDENTIFY_MAX_RETRIES	5	/* Failed presses before no-match */

struct _FpiDeviceGoodixQsee {
	FpDevice	 parent;

	/* Transport (owned, opened in dev_open) */
	gpointer	 transport;	/* struct gf_transport* */
	gpointer	 supplicant;	/* struct gf_supplicant* */

	/* Verify/identify state */
	FpiSsm		*verify_ssm;
	GCancellable	*cancellable;
	gint64		 deadline_us;
	FPPrint		*candidate;	/* Verify target (unowned) */
	GPtrArray	*candidates;	/* Identify list (unowned) */
	guint32		 candidate_fids[32];
	guint		 n_candidate_fids;
	guint		 identify_retries;
	gboolean	 match_found;
	guint32		 matched_fid;

	/* Enroll state */
	FpiSsm		*enroll_ssm;
	guint32		 enroll_fid;
	guint8		 enroll_hat[69];
	guint64		 enroll_challenge;
	gboolean	 enroll_hat_retried;
};
