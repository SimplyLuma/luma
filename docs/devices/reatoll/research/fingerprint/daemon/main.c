/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * goodixfpd — Goodix GF3626 Fingerprint Daemon
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Main entry point. Starts the supplicant, opens the device, and runs
 * the D-Bus service.
 *
 * Usage:
 *   goodixfpd [--state-dir DIR] [--no-dbus] [--debug]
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
#include <getopt.h>

#include "device.h"
#include "supplicant.h"
#include "dbus.h"

static struct gf_dbus_service *g_dbus = NULL;
static struct gf_device *g_device = NULL;
static struct gf_supplicant *g_supplicant = NULL;

static void handle_signal(int sig)
{
	fprintf(stderr, "\n[main] Received signal %d, shutting down\n", sig);
	if (g_dbus)
		gf_dbus_service_quit(g_dbus);
}

static void print_usage(const char *prog)
{
	fprintf(stderr,
		"Usage: %s [options]\n"
		"\n"
		"Options:\n"
		"  --state-dir DIR   State directory (default: /var/lib/goodixfp)\n"
		"  --no-dbus         Don't start D-Bus service (CLI only)\n"
		"  --debug           Enable debug logging\n"
		"  --help            Show this help\n"
		"\n",
		prog);
}

int main(int argc, char *argv[])
{
	struct gf_supplicant_config supp_cfg = {0};
	const char *state_dir = "/var/lib/goodixfp";
	bool no_dbus = false;
	int opt;

	static struct option long_options[] = {
		{"state-dir", required_argument, 0, 's'},
		{"no-dbus",   no_argument,       0, 'n'},
		{"debug",     no_argument,       0, 'd'},
		{"help",      no_argument,       0, 'h'},
		{0, 0, 0, 0}
	};

	while ((opt = getopt_long(argc, argv, "s:ndh", long_options, NULL)) != -1) {
		switch (opt) {
		case 's':
			state_dir = optarg;
			break;
		case 'n':
			no_dbus = true;
			break;
		case 'd':
			/* Enable debug logging */
			break;
		case 'h':
			print_usage(argv[0]);
			return 0;
		default:
			print_usage(argv[0]);
			return 1;
		}
	}

	/* Set up signal handlers */
	signal(SIGINT, handle_signal);
	signal(SIGTERM, handle_signal);

	fprintf(stderr, "[main] goodixfpd starting (state_dir=%s)\n", state_dir);

	/* Configure and start supplicant */
	supp_cfg.state_dir = state_dir;
	g_supplicant = gf_supplicant_start(&supp_cfg);
	if (!g_supplicant) {
		fprintf(stderr, "[main] Failed to start supplicant\n");
		return 1;
	}
	fprintf(stderr, "[main] Supplicant started\n");

	/* Open device (loads TA, runs boot cascade) */
	g_device = gf_device_open(g_supplicant, NULL, 0);
	if (!g_device) {
		fprintf(stderr, "[main] Failed to open device\n");
		gf_supplicant_stop(g_supplicant);
		return 1;
	}
	fprintf(stderr, "[main] Device opened and booted\n");

	if (!no_dbus) {
		/* Start D-Bus service */
		g_dbus = gf_dbus_service_new(g_device);
		if (!g_dbus) {
			fprintf(stderr, "[main] Failed to start D-Bus service\n");
			gf_device_close(g_device);
			gf_supplicant_stop(g_supplicant);
			return 1;
		}
		fprintf(stderr, "[main] D-Bus service started, entering main loop\n");

		/* Run main loop */
		gf_dbus_service_run(g_dbus);

		gf_dbus_service_free(g_dbus);
	} else {
		fprintf(stderr, "[main] D-Bus disabled, waiting for signal\n");
		/* Just wait for signal */
		while (1)
			pause();
	}

	/* Cleanup */
	fprintf(stderr, "[main] Shutting down\n");
	gf_device_close(g_device);
	gf_supplicant_stop(g_supplicant);

	fprintf(stderr, "[main] Goodbye\n");
	return 0;
}
