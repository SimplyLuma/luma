/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * TEE Supplicant — File Service Listener for Goodix GF3626
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * The goodixfp TA has no filesystem access. It issues listener requests
 * that this supplicant serves:
 *
 *   - Listener 0x0a:  QSEE file service (libdrmfs grammar, POSIX-like)
 *   - Listener 0x7000: GPFS sealed-object store (template persistence)
 *
 * The supplicant maps TA paths to host paths under /var/lib/goodixfp/.
 * BOTH listeners MUST see the same files (single namespace) — a namespace
 * split was the root cause of the R3 enum=0/1064 authentication failure.
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#ifndef GF_SUPPLICANT_H
#define GF_SUPPLICANT_H

#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Listener IDs */
#define GF_LISTENER_FILE_SERVICE	0x0a	/* QSEE file service */
#define GF_LISTENER_GPFS		0x7000	/* GPFS sealed store */

/* Listener buffer sizes */
#define GF_FILE_SERVICE_BUF_SIZE	0x4e48	/* Fixed message size */
#define GF_GPFS_BUF_SIZE		0x7e000

/* File service operation codes (libdrmfs grammar) */
#define GF_FS_OPEN		0x202
#define GF_FS_OPENAT		0x203
#define GF_FS_CREAT		0x206
#define GF_FS_READ		0x207
#define GF_FS_WRITE		0x208
#define GF_FS_CLOSE		0x209
#define GF_FS_LSEEK		0x20a
#define GF_FS_UNLINK		0x20c
#define GF_FS_FSTAT		0x20e
#define GF_FS_STAT		0x20f
#define GF_FS_LSTAT		0x218
#define GF_FS_RENAME		0x214
#define GF_FS_FSYNC		0x216
#define GF_FS_MKDIR		0x219
#define GF_FS_ERRNO		0x21c

/* GPFS operation encoding: op%4 = operation, op/4 = type */
#define GF_GPFS_OP_READ		0
#define GF_GPFS_OP_WRITE	1
#define GF_GPFS_OP_DELETE	2
#define GF_GPFS_OP_RENAME	3
#define GF_GPFS_TYPE_AUTO	(0 << 2)
#define GF_GPFS_TYPE_DATA	(1 << 2)
#define GF_GPFS_TYPE_PERSIST	(2 << 2)

/* Supplicant configuration */
struct gf_supplicant_config {
	const char *state_dir;		/* Default: "/var/lib/goodixfp" */
	const char *gpfs_dir;		/* Default: state_dir + "/gpfs" */
	const char *persist_dir;	/* Default: "/var/lib/goodixfp-persist" */
	const char *misc_dir;		/* Default: "/var/lib/goodixfp-misc" */
};

/* Supplicant context */
struct gf_supplicant;

/**
 * gf_supplicant_start — Start the supplicant.
 * Opens its own /dev/teepriv0 context, registers both listeners,
 * and starts a serving thread. MUST be called BEFORE the TA boots.
 *
 * @cfg: Configuration (may be NULL for defaults)
 *
 * Returns: opaque context on success, NULL on failure.
 */
struct gf_supplicant *gf_supplicant_start(
	const struct gf_supplicant_config *cfg);

/**
 * gf_supplicant_stop — Stop the supplicant and release resources.
 */
void gf_supplicant_stop(struct gf_supplicant *s);

/**
 * gf_supplicant_running — Check if the supplicant thread is serving.
 */
bool gf_supplicant_running(struct gf_supplicant *s);

/**
 * gf_supplicant_map_path — Map a TA path to a host path.
 * Exposed for testing and diagnostics.
 *
 * @s:      Supplicant context
 * @ta_path: Path from the TA (e.g., "/data/vendor_de/0/fpdata/finger_0_0.so")
 * @host_path: Output buffer (must be at least 4096 bytes)
 * @host_size: Size of output buffer
 *
 * Returns: 0 on success, -1 on failure.
 */
int gf_supplicant_map_path(struct gf_supplicant *s, const char *ta_path,
			   char *host_path, size_t host_size);

#ifdef __cplusplus
}
#endif

#endif /* GF_SUPPLICANT_H */
