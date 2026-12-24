/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * goodixfpctl — Command-line tool for Goodix GF3626 fingerprint
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Usage:
 *   goodixfpctl list              List enrolled fingerprints
 *   goodixfpctl enroll <user_id>  Enroll a new fingerprint
 *   goodixfpctl identify          Identify (1:N match)
 *   goodixfpctl verify <fid>      Verify against a specific finger ID
 *   goodixfpctl remove <fid>      Remove a fingerprint
 *   goodixfpctl clear             Remove all fingerprints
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
#include <signal.h>

#include "device.h"
#include "supplicant.h"

static struct gf_device *g_dev = NULL;
static struct gf_supplicant *g_supp = NULL;
static volatile int g_done = 0;
static volatile int g_result = 1;

static void on_progress(struct gf_operation *op, double progress,
			const char *status, void *user_data)
{
	printf("\rProgress: %3.0f%% — %s                    \n",
	       progress * 100.0, status);
	fflush(stdout);
}

static void on_done(struct gf_operation *op, gf_op_state_t state,
		    void *result, void *user_data)
{
	switch (state) {
	case GF_OP_STATE_SUCCEEDED:
		if (result) {
			printf("Success: fid=0x%08lx\n", (unsigned long)(uintptr_t)result);
			g_result = 0;
		} else {
			printf("No match\n");
			g_result = 2;
		}
		break;
	case GF_OP_STATE_FAILED:
		printf("Failed\n");
		g_result = 1;
		break;
	case GF_OP_STATE_CANCELLED:
		printf("Cancelled\n");
		g_result = 130;
		break;
	default:
		break;
	}
	g_done = 1;
}

static void cleanup(void)
{
	if (g_dev) {
		gf_device_close(g_dev);
		g_dev = NULL;
	}
	if (g_supp) {
		gf_supplicant_stop(g_supp);
		g_supp = NULL;
	}
}

static int run_operation(struct gf_operation *op)
{
	if (!op) {
		fprintf(stderr, "Failed to start operation\n");
		return 1;
	}

	while (!g_done)
		usleep(100000);

	gf_operation_free(op);
	return g_result;
}

int main(int argc, char *argv[])
{
	const char *cmd;
	int ret = 0;

	if (argc < 2) {
		fprintf(stderr,
			"Usage: %s <command> [args]\n"
			"\n"
			"Commands:\n"
			"  list              List enrolled fingerprints\n"
			"  enroll <user_id>  Enroll a new fingerprint\n"
			"  identify          Identify (1:N match)\n"
			"  verify <fid>      Verify against a specific finger ID (hex)\n"
			"  remove <fid>      Remove a fingerprint (hex)\n"
			"  clear             Remove all fingerprints\n",
			argv[0]);
		return 1;
	}

	cmd = argv[1];

	/* Start supplicant */
	g_supp = gf_supplicant_start(NULL);
	if (!g_supp) {
		fprintf(stderr, "Failed to start supplicant\n");
		return 1;
	}

	/* Open device */
	g_dev = gf_device_open(g_supp, NULL, 0);
	if (!g_dev) {
		fprintf(stderr, "Failed to open device\n");
		cleanup();
		return 1;
	}

	atexit(cleanup);

	if (strcmp(cmd, "list") == 0) {
		uint32_t *fids = NULL;
		size_t count = 0;

		if (gf_device_list_templates(g_dev, &fids, &count) < 0) {
			fprintf(stderr, "Failed to list templates\n");
			ret = 1;
		} else {
			printf("Enrolled fingerprints: %zu\n", count);
			for (size_t i = 0; i < count; i++)
				printf("  [%zu] fid=0x%08x\n", i, fids[i]);
			free(fids);
		}
	} else if (strcmp(cmd, "enroll") == 0) {
		uint32_t user_id = 0;
		struct gf_operation *op;

		if (argc > 2)
			user_id = (uint32_t)strtoul(argv[2], NULL, 0);

		printf("Enrolling (user_id=%u)... Touch the sensor.\n", user_id);
		op = gf_device_enroll(g_dev, user_id, on_progress, on_done, NULL);
		ret = run_operation(op);
	} else if (strcmp(cmd, "identify") == 0) {
		struct gf_operation *op;

		printf("Identifying... Touch the sensor.\n");
		op = gf_device_identify(g_dev, on_progress, on_done, NULL);
		ret = run_operation(op);
	} else if (strcmp(cmd, "verify") == 0) {
		uint32_t fid;
		struct gf_operation *op;

		if (argc < 3) {
			fprintf(stderr, "Usage: %s verify <fid>\n", argv[0]);
			ret = 1;
		} else {
			fid = (uint32_t)strtoul(argv[2], NULL, 16);
			printf("Verifying fid=0x%08x... Touch the sensor.\n", fid);
			op = gf_device_verify(g_dev, fid, on_progress, on_done, NULL);
			ret = run_operation(op);
		}
	} else if (strcmp(cmd, "remove") == 0) {
		uint32_t fid;

		if (argc < 3) {
			fprintf(stderr, "Usage: %s remove <fid>\n", argv[0]);
			ret = 1;
		} else {
			fid = (uint32_t)strtoul(argv[2], NULL, 16);
			if (gf_device_remove_template(g_dev, fid, 0) < 0) {
				fprintf(stderr, "Failed to remove fid=0x%08x\n", fid);
				ret = 1;
			} else {
				printf("Removed fid=0x%08x\n", fid);
			}
		}
	} else if (strcmp(cmd, "clear") == 0) {
		if (gf_device_remove_template(g_dev, 0, 0) < 0) {
			fprintf(stderr, "Failed to clear templates\n");
			ret = 1;
		} else {
			printf("All templates cleared\n");
		}
	} else {
		fprintf(stderr, "Unknown command: %s\n", cmd);
		ret = 1;
	}

	cleanup();
	return ret;
}
