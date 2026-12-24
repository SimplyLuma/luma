/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * TEE Transport Layer Implementation — Goodix GF3626
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Implements the TEE transport for the goodixfp TrustZone application
 * using the mainline TEE subsystem (qcom_qseecom, impl_id=5).
 *
 * All protocol constants and sequences are LIVE-PROVEN on the
 * Realme 6 Pro (RMX2061) device.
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
#include <fcntl.h>
#include <errno.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <linux/types.h>

#include "transport.h"
#include "protocol.h"

/* ================================================================ */
/* TEE UAPI (from <linux/tee.h>, transcribed for the running kernel) */
/* ================================================================ */

/*
 * The ioctl number encodes the argument size. A wrong size causes
 * -EINVAL before any argument is read (tee_core.c switches on the
 * whole word). All sizes below match the running kernel's uapi.
 */

#define TEE_IOC_MAGIC		0xa4

struct tee_ioctl_version_data {
	__u32 impl_id;
	__u32 impl_caps;
	__u32 gen_caps;
};

struct tee_ioctl_shm_alloc_data {
	__u64 size;
	__u32 flags;
	__s32 id;
};

struct tee_ioctl_buf_data {
	__u64 buf_ptr;
	__u64 buf_len;
};

struct tee_ioctl_param {
	__u64 attr;
	__u64 a;
	__u64 b;
	__u64 c;
};

struct tee_ioctl_open_session_arg {
	__u32 num_params;
	__u32 pad;
	__u64 session;
	__u32 ret;
	__u32 ret_origin;
	struct tee_ioctl_param params[];
};

struct tee_ioctl_invoke_arg {
	__u32 func;
	__u32 session;
	__u32 num_params;
	__u32 pad;
	__u32 ret;
	__u32 ret_origin;
	struct tee_ioctl_param params[];
};

struct tee_ioctl_close_session_arg {
	__u32 session;
};

/* Parameter attributes */
#define TEE_IOCTL_PARAM_ATTR_TYPE_NONE		0
#define TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_INPUT	1
#define TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_OUTPUT	2
#define TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_INOUT	3
#define TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INPUT	5
#define TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_OUTPUT	6
#define TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INOUT	7

/* Ioctl numbers (size field is part of the command word) */
#define TEE_IOC_VERSION		\
	((2u << 30) | (12u << 16) | (TEE_IOC_MAGIC << 8) | 0)
#define TEE_IOC_SHM_ALLOC	\
	((3u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 1)
#define TEE_IOC_OPEN_SESSION	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 2)
#define TEE_IOC_INVOKE		\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 3)
#define TEE_IOC_CLOSE_SESSION	\
	((2u << 30) | (4u << 16) | (TEE_IOC_MAGIC << 8) | 5)
#define TEE_IOC_SUPPL_RECV	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 6)
#define TEE_IOC_SUPPL_SEND	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 7)

/* Sensor ioctls (from goodix_fp_tee.h) */
#define GF_IOC_MAGIC		'g'
#define GF_IOC_RESET		_IO(GF_IOC_MAGIC, 2)
#define GF_IOC_ENABLE_IRQ	_IO(GF_IOC_MAGIC, 3)
#define GF_IOC_DISABLE_IRQ	_IO(GF_IOC_MAGIC, 4)
#define GF_IOC_ENABLE_SPI_CLK	_IOW(GF_IOC_MAGIC, 5, __u32)
#define GF_IOC_ENABLE_POWER	_IO(GF_IOC_MAGIC, 7)
#define GF_IOC_DISABLE_POWER	_IO(GF_IOC_MAGIC, 8)

/* ================================================================ */
/* Logging                                                           */
/* ================================================================ */

static int gf_log_level = 2;	/* 0=error 1=warn 2=info 3=debug */

#define GF_LOG(lvl, fmt, ...) do { \
	if (lvl <= gf_log_level) { \
		fprintf(stderr, "[transport:%d] " fmt "\n", lvl, ##__VA_ARGS__); \
	} \
} while (0)

/* ================================================================ */
/* Low-Level TEE Helpers                                            */
/* ================================================================ */

static int tee_shm_alloc(int fd, size_t size, int32_t *id_out)
{
	struct tee_ioctl_shm_alloc_data data = {
		.size = size,
		.flags = 0,
		.id = 0,
	};
	int shm_fd;

	shm_fd = ioctl(fd, TEE_IOC_SHM_ALLOC, &data);
	if (shm_fd < 0)
		return -1;

	*id_out = data.id;
	return shm_fd;
}

static void *tee_shm_mmap(int shm_fd, size_t size)
{
	void *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, shm_fd, 0);
	return (p == MAP_FAILED) ? NULL : p;
}

static int tee_open_session(int fd, const char *name, size_t name_len,
			    int32_t name_shm_id, uint32_t *session_out)
{
	size_t arg_size = sizeof(struct tee_ioctl_open_session_arg) +
			  sizeof(struct tee_ioctl_param);
	struct tee_ioctl_open_session_arg *arg = calloc(1, arg_size);
	struct tee_ioctl_buf_data buf;
	int ret;

	if (!arg)
		return -1;

	arg->num_params = 1;
	arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INPUT;
	arg->params[0].a = 0;		/* offset in shm */
	arg->params[0].b = name_len;	/* size */
	arg->params[0].c = name_shm_id;	/* shm id */

	buf.buf_ptr = (uintptr_t)arg;
	buf.buf_len = arg_size;

	ret = ioctl(fd, TEE_IOC_OPEN_SESSION, &buf);
	if (ret < 0) {
		free(arg);
		return -1;
	}

	if (arg->ret != 0) {
		GF_LOG(0, "OPEN_SESSION failed: ret=%u origin=%u",
		       arg->ret, arg->ret_origin);
		free(arg);
		errno = EIO;
		return -1;
	}

	*session_out = (__u32)arg->session;
	free(arg);
	return 0;
}

static int tee_close_session(int fd, uint32_t session)
{
	struct tee_ioctl_close_session_arg arg = { .session = session };

	/* Bare struct, NOT a {ptr,len} buffer */
	return ioctl(fd, TEE_IOC_CLOSE_SESSION, &arg);
}

/* ================================================================ */
/* Transport Lifecycle                                              */
/* ================================================================ */

int gf_transport_open(struct gf_transport *t)
{
	struct tee_ioctl_version_data ver;
	int shm_fd;
	void *p;

	memset(t, 0, sizeof(*t));
	t->fd_client = -1;
	t->fd_priv = -1;
	t->fd_sensor = -1;

	/* Open client context */
	t->fd_client = open(GF_TEE_CLIENT_DEV, O_RDWR);
	if (t->fd_client < 0) {
		GF_LOG(0, "Failed to open %s: %s", GF_TEE_CLIENT_DEV,
		       strerror(errno));
		return -1;
	}

	/* Verify TEE implementation */
	memset(&ver, 0, sizeof(ver));
	if (ioctl(t->fd_client, TEE_IOC_VERSION, &ver) < 0) {
		GF_LOG(0, "TEE_IOC_VERSION failed: %s", strerror(errno));
		goto err;
	}
	if (ver.impl_id != GF_TEE_IMPL_ID_QSEECOM) {
		GF_LOG(0, "Unexpected TEE impl_id=%u (expected %u)",
		       ver.impl_id, GF_TEE_IMPL_ID_QSEECOM);
		errno = ENODEV;
		goto err;
	}
	GF_LOG(2, "TEE impl_id=%u gen_caps=0x%x", ver.impl_id, ver.gen_caps);

	/* Open privileged context */
	t->fd_priv = open(GF_TEE_PRIV_DEV, O_RDWR);
	if (t->fd_priv < 0) {
		GF_LOG(0, "Failed to open %s: %s", GF_TEE_PRIV_DEV,
		       strerror(errno));
		goto err;
	}

	/* Allocate shared memory window */
	shm_fd = tee_shm_alloc(t->fd_client, GF_WIN_SIZE, &t->shm_win_id);
	if (shm_fd < 0) {
		GF_LOG(0, "Failed to allocate window shm: %s", strerror(errno));
		goto err;
	}
	t->window = tee_shm_mmap(shm_fd, GF_WIN_SIZE);
	close(shm_fd);
	if (!t->window) {
		GF_LOG(0, "Failed to mmap window: %s", strerror(errno));
		goto err;
	}
	memset(t->window, 0, GF_WIN_SIZE);

	/* Allocate persistent irq_capture buffer */
	t->cap_buf = calloc(1, GF_IRQ_CAPTURE_SIZE);
	if (!t->cap_buf) {
		GF_LOG(0, "Failed to allocate capture buffer");
		goto err;
	}

	GF_LOG(2, "Transport opened (window=%zu bytes)", (size_t)GF_WIN_SIZE);
	return 0;

err:
	gf_transport_close(t);
	return -1;
}

void gf_transport_close(struct gf_transport *t)
{
	if (t->session_id)
		tee_close_session(t->fd_client, t->session_id);
	if (t->load_session_id)
		tee_close_session(t->fd_priv, t->load_session_id);

	if (t->window)
		munmap(t->window, GF_WIN_SIZE);
	free(t->cap_buf);

	if (t->fd_sensor >= 0)
		close(t->fd_sensor);
	if (t->fd_priv >= 0)
		close(t->fd_priv);
	if (t->fd_client >= 0)
		close(t->fd_client);

	memset(t, 0, sizeof(*t));
	t->fd_client = -1;
	t->fd_priv = -1;
	t->fd_sensor = -1;
}

int gf_transport_load_ta(struct gf_transport *t)
{
	int shm_fd;
	void *name_shm;
	char ta_name[64] = GF_TA_NAME;

	/* Allocate and fill TA name shared memory (privileged) */
	shm_fd = tee_shm_alloc(t->fd_priv, 64, &t->shm_name_p_id);
	if (shm_fd < 0)
		return -1;
	name_shm = tee_shm_mmap(shm_fd, 64);
	close(shm_fd);
	if (!name_shm)
		return -1;
	memcpy(name_shm, ta_name, GF_TA_NAME_LEN);
	munmap(name_shm, 64);

	/* Privileged load session (triggers request_firmware) */
	if (tee_open_session(t->fd_priv, ta_name, GF_TA_NAME_LEN,
			     t->shm_name_p_id, &t->load_session_id) < 0) {
		GF_LOG(0, "Failed to open privileged load session");
		return -1;
	}
	GF_LOG(2, "TA load session: %u", t->load_session_id);

	/* Allocate and fill TA name shared memory (client) */
	shm_fd = tee_shm_alloc(t->fd_client, 64, &t->shm_name_c_id);
	if (shm_fd < 0)
		return -1;
	name_shm = tee_shm_mmap(shm_fd, 64);
	close(shm_fd);
	if (!name_shm)
		return -1;
	memcpy(name_shm, ta_name, GF_TA_NAME_LEN);
	munmap(name_shm, 64);

	/* Client session */
	if (tee_open_session(t->fd_client, ta_name, GF_TA_NAME_LEN,
			     t->shm_name_c_id, &t->session_id) < 0) {
		GF_LOG(0, "Failed to open client session");
		tee_close_session(t->fd_priv, t->load_session_id);
		t->load_session_id = 0;
		return -1;
	}
	GF_LOG(2, "TA client session: %u", t->session_id);
	return 0;
}

int gf_transport_sensor_open(struct gf_transport *t)
{
	__u32 spi_clk = 1;

	t->fd_sensor = open(GF_SENSOR_DEV, O_RDWR);
	if (t->fd_sensor < 0) {
		GF_LOG(0, "Failed to open %s: %s", GF_SENSOR_DEV,
		       strerror(errno));
		return -1;
	}

	/* Bring-up sequence (single open) */
	if (ioctl(t->fd_sensor, GF_IOC_ENABLE_POWER) < 0) {
		GF_LOG(0, "ENABLE_POWER failed: %s", strerror(errno));
		goto err;
	}
	if (ioctl(t->fd_sensor, GF_IOC_RESET) < 0) {
		GF_LOG(0, "RESET failed: %s", strerror(errno));
		goto err;
	}
	usleep(20000);
	if (ioctl(t->fd_sensor, GF_IOC_ENABLE_SPI_CLK, &spi_clk) < 0) {
		GF_LOG(0, "ENABLE_SPI_CLK failed: %s", strerror(errno));
		goto err;
	}
	usleep(500000);
	if (ioctl(t->fd_sensor, GF_IOC_ENABLE_IRQ) < 0) {
		GF_LOG(0, "ENABLE_IRQ failed: %s", strerror(errno));
		goto err;
	}

	GF_LOG(2, "Sensor brought up");
	return 0;

err:
	close(t->fd_sensor);
	t->fd_sensor = -1;
	return -1;
}

void gf_transport_sensor_close(struct gf_transport *t)
{
	if (t->fd_sensor >= 0) {
		ioctl(t->fd_sensor, GF_IOC_DISABLE_IRQ);
		ioctl(t->fd_sensor, GF_IOC_DISABLE_POWER);
		close(t->fd_sensor);
		t->fd_sensor = -1;
	}
}

/* ================================================================ */
/* Command Invocation                                               */
/* ================================================================ */

int gf_transport_cmd(struct gf_transport *t, uint32_t entry, uint32_t cmd_id,
		     const uint8_t *body, size_t body_len,
		     struct gf_cmd_result *res)
{
	struct gf_transport_header *hdr = (void *)t->window;
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	size_t arg_size = sizeof(struct tee_ioctl_invoke_arg) +
			  4 * sizeof(struct tee_ioctl_param);
	struct tee_ioctl_invoke_arg *arg;
	struct tee_ioctl_buf_data buf;
	size_t padded_len;
	int ret;

	if (t->ta_dead) {
		errno = EIO;
		return -1;
	}

	/* Determine padded length */
	if (cmd_id == GF_CMD_IRQ && body_len == GF_IRQ_FRAME_SIZE) {
		padded_len = GF_IRQ_FRAME_SIZE;  /* IRQ: exact size */
	} else if (body_len >= GF_IRQ_CAPTURE_SIZE) {
		padded_len = body_len;  /* irq_capture: large buffer */
	} else {
		padded_len = body_len < GF_MIN_PAYLOAD_SIZE ?
			     GF_MIN_PAYLOAD_SIZE : body_len;
	}

	/* Stage request header */
	memset(t->window, 0, 64);
	t->seq++;
	hdr->payload_len = padded_len;
	hdr->seq = t->seq;
	hdr->entry_type = entry;
	hdr->cmd = cmd_id;
	hdr->payload_len2 = padded_len;

	/* Stage payload */
	memset(payload, 0, padded_len);
	if (body && body_len > 0)
		memcpy(payload, body, body_len);

	/* Build invoke argument */
	arg = calloc(1, arg_size);
	if (!arg)
		return -1;

	arg->func = 0;			/* MUST be 0 */
	arg->session = t->session_id;
	arg->num_params = 4;

	/* Param 0: request header (MEMREF_INPUT) */
	arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INPUT;
	arg->params[0].a = GF_WIN_HDR_OFF;
	arg->params[0].b = 64;
	arg->params[0].c = t->shm_win_id;

	/* Param 1: response header (MEMREF_OUTPUT) */
	arg->params[1].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_OUTPUT;
	arg->params[1].a = GF_WIN_RSP_OFF;
	arg->params[1].b = 64;
	arg->params[1].c = t->shm_win_id;

	/* Param 2: VALUE_INPUT — kernel patches payload phys into hdr+0x00 */
	arg->params[2].attr = TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_INPUT;
	arg->params[2].a = 0;
	arg->params[2].b = 4;
	arg->params[2].c = 0;

	/* Param 3: payload (MEMREF_INOUT) */
	arg->params[3].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INOUT;
	arg->params[3].a = GF_WIN_PAYLOAD_OFF;
	arg->params[3].b = padded_len;
	arg->params[3].c = t->shm_win_id;

	buf.buf_ptr = (uintptr_t)arg;
	buf.buf_len = arg_size;

	ret = ioctl(t->fd_client, TEE_IOC_INVOKE, &buf);
	if (ret < 0) {
		GF_LOG(0, "INVOKE failed (cmd=%u): %s", cmd_id, strerror(errno));
		free(arg);
		return -1;
	}

	if (arg->ret != 0) {
		GF_LOG(1, "INVOKE cmd=%u ret=%u origin=%u",
		       cmd_id, arg->ret, arg->ret_origin);
	}
	free(arg);

	/* Fold response header back over request header */
	memcpy(t->window, t->window + GF_WIN_RSP_OFF, 64);

	/* Extract results */
	if (res) {
		res->status = hdr->result;
		res->refused = (hdr->payload_len == GF_TA_REFUSED);
		res->result = gf_get_u32(payload, 0x0c);
		res->data_len = gf_get_u32(payload, 0x10);
	}

	/* Latch TA death */
	if (hdr->payload_len == GF_TA_REFUSED || hdr->result == GF_ERROR_TA_DEAD) {
		t->ta_dead = true;
		GF_LOG(0, "TA is dead (cmd=%u)", cmd_id);
	}

	GF_LOG(3, "cmd=%u entry=%u status=%u result=%u",
	       cmd_id, entry, hdr->result,
	       res ? res->result : 0);
	return 0;
}

int gf_transport_irq_capture(struct gf_transport *t,
			     struct gf_cmd_result *res)
{
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	int ret;

	/*
	 * Stage the persistent capture buffer into the window.
	 * The buffer is NEVER cleared between polls of one drain.
	 * First call: zero + set framing. Subsequent: mirror previous
	 * response back (IN/OUT pump).
	 */
	if (!t->cap_initialized) {
		memset(t->cap_buf, 0, GF_IRQ_CAPTURE_SIZE);
		gf_put_u32(t->cap_buf, GF_IRQ_TARGET_OFF, GF_TARGET_SENSOR);
		gf_put_u32(t->cap_buf, GF_IRQ_SUB_OFF, 5);
		t->cap_initialized = true;
	}

	memcpy(payload, t->cap_buf, GF_IRQ_CAPTURE_SIZE);

	ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_IRQ,
			       NULL, GF_IRQ_CAPTURE_SIZE, res);
	if (ret < 0)
		return ret;

	/* Mirror response back into persistent buffer */
	memcpy(t->cap_buf, payload, GF_IRQ_CAPTURE_SIZE);

	return 0;
}

uint32_t gf_transport_read_capture_u32(struct gf_transport *t, size_t off)
{
	return gf_get_u32(t->cap_buf, off);
}

/* ================================================================ */
/* High-Level Operations                                            */
/* ================================================================ */

int gf_op_detect_sensor(struct gf_transport *t, struct gf_cmd_result *res)
{
	uint8_t body[GF_DETECT_SENSOR_SIZE] = {0};

	gf_put_u32(body, 0x04, GF_TARGET_FP_CORE);
	gf_put_u32(body, 0x08, 0);
	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_DETECT_SENSOR,
				body, sizeof(body), res);
}

int gf_op_init(struct gf_transport *t, struct gf_cmd_result *res)
{
	uint8_t body[GF_INIT_SIZE] = {0};

	gf_put_u32(body, 0x04, GF_TARGET_FP_CORE);
	gf_put_u32(body, 0x08, 1);
	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_INIT,
				body, sizeof(body), res);
}

int gf_op_init_finished(struct gf_transport *t, struct gf_cmd_result *res)
{
	uint8_t body[GF_INIT_FINISHED_SIZE] = {0};

	gf_put_u32(body, 0x04, GF_TARGET_FP_CORE);
	gf_put_u32(body, 0x08, 5);
	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_INIT_FINISHED,
				body, sizeof(body), res);
}

int gf_op_screen_on(struct gf_transport *t, struct gf_cmd_result *res)
{
	uint8_t body[GF_SCREEN_SIZE] = {0};

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_SCREEN_ON,
				body, sizeof(body), res);
}

int gf_op_set_active_group(struct gf_transport *t, uint32_t gid,
			   const char *path, struct gf_cmd_result *res)
{
	uint8_t body[GF_SET_GROUP_SIZE] = {0};

	gf_put_u32(body, GF_SET_GROUP_SUB_OFF, 0);
	gf_put_u32(body, GF_SET_GROUP_GID_OFF, gid);
	if (path)
		strncpy((char *)body + GF_SET_GROUP_PATH_OFF, path,
			GF_SET_GROUP_PATH_MAX - 1);

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_SET_ACTIVE_GROUP,
				body, sizeof(body), res);
}

int gf_op_pre_enroll(struct gf_transport *t, uint64_t *nonce,
		     struct gf_cmd_result *res)
{
	uint8_t body[GF_PRE_ENROLL_SIZE] = {0};
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	int ret;

	ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_PRE_ENROLL,
			       body, sizeof(body), res);
	if (ret < 0)
		return ret;

	/* Challenge at +0x60 (authoritative), fallback +0x20 */
	*nonce = gf_get_u64(payload, GF_PRE_ENROLL_CHALLENGE_OFF);
	if (*nonce == 0)
		*nonce = gf_get_u64(payload, 0x20);

	return (*nonce == 0) ? -1 : 0;
}

int gf_op_enroll(struct gf_transport *t, const uint8_t hat[GF_HAT_SIZE],
		 uint32_t gid, struct gf_cmd_result *res)
{
	uint8_t body[GF_ENROLL_SIZE] = {0};

	gf_put_u32(body, 0x04, GF_TARGET_FP_CORE);
	gf_put_u32(body, 0x08, 3);
	gf_put_u32(body, GF_ENROLL_GID_OFF, gid);
	body[GF_ENROLL_ECHO_OFF] = hat[0];	/* version echo */
	memcpy(body + GF_ENROLL_HAT_OFF, hat, GF_HAT_SIZE);

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_ENROLL,
				body, sizeof(body), res);
}

int gf_op_post_enroll(struct gf_transport *t, struct gf_cmd_result *res)
{
	uint8_t body[GF_POST_ENROLL_SIZE] = {0};

	gf_put_u32(body, 0x04, GF_TARGET_FP_CORE);
	gf_put_u32(body, 0x08, 4);
	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_POST_ENROLL,
				body, sizeof(body), res);
}

int gf_op_save(struct gf_transport *t, uint32_t gid, uint32_t fid,
	       struct gf_cmd_result *res)
{
	uint8_t body[GF_SAVE_SIZE] = {0};

	gf_put_u32(body, GF_SAVE_TARGET_OFF, GF_TARGET_FP_CORE);
	gf_put_u32(body, GF_SAVE_SUB_OFF, 9);
	gf_put_u32(body, GF_SAVE_GID_OFF, gid);
	gf_put_u32(body, GF_SAVE_FID_OFF, fid);

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_SAVE,
				body, sizeof(body), res);
}

int gf_op_remove(struct gf_transport *t, uint32_t gid, uint32_t fid,
		 struct gf_cmd_result *res)
{
	uint8_t body[GF_REMOVE_SIZE] = {0};

	gf_put_u32(body, GF_REMOVE_SUB_OFF, 6);
	gf_put_u32(body, GF_REMOVE_GID_OFF, gid);
	gf_put_u32(body, GF_REMOVE_FID_OFF, fid);

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_REMOVE,
				body, sizeof(body), res);
}

int gf_op_authenticate(struct gf_transport *t, uint32_t gid, uint32_t op_id,
		       struct gf_cmd_result *res)
{
	uint8_t body[GF_AUTH_SIZE] = {0};

	gf_put_u32(body, GF_AUTH_SUB_OFF, 1);
	gf_put_u32(body, GF_AUTH_GID_OFF, gid);
	/* +0x68: 8 bytes zeros (TA global) */
	gf_put_u32(body, GF_AUTH_OP_ID_OFF, op_id);

	return gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_AUTHENTICATE,
				body, sizeof(body), res);
}

int gf_op_cancel(struct gf_transport *t, uint32_t *current_op,
		 struct gf_cmd_result *res)
{
	uint8_t body[GF_CANCEL_SIZE] = {0};
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	int ret;

	gf_put_u32(body, GF_CANCEL_SUB_OFF, 8);
	ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_CANCEL,
			       body, sizeof(body), res);
	if (ret == 0 && current_op)
		*current_op = gf_get_u32(payload, GF_CANCEL_CURRENT_OP_OFF);
	return ret;
}

int gf_op_enumerate(struct gf_transport *t, uint32_t **fids,
		    uint32_t **gids, size_t *count,
		    struct gf_cmd_result *res)
{
	uint8_t body[GF_ENUMERATE_SIZE] = {0};
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	uint32_t n, i;
	int ret;

	gf_put_u32(body, GF_ENUM_TARGET_OFF, GF_TARGET_FP_CORE);
	gf_put_u32(body, GF_ENUM_SUB_OFF, 7);

	ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_ENUMERATE,
			       body, sizeof(body), res);
	if (ret < 0)
		return ret;

	n = gf_get_u32(payload, GF_ENUM_COUNT_OFF);
	if (n > GF_ENUM_MAX)
		n = GF_ENUM_MAX;

	*fids = calloc(n ? n : 1, sizeof(uint32_t));
	if (!*fids)
		return -1;

	if (gids) {
		*gids = calloc(n ? n : 1, sizeof(uint32_t));
		if (!*gids) {
			free(*fids);
			*fids = NULL;
			return -1;
		}
	}

	for (i = 0; i < n; i++) {
		(*fids)[i] = gf_get_u32(payload, GF_ENUM_FID_OFF + 4 * i);
		if (gids)
			(*gids)[i] = gf_get_u32(payload, GF_ENUM_GID_OFF + 4 * i);
	}
	*count = n;
	return 0;
}

int gf_op_get_auth_id(struct gf_transport *t, uint64_t *auth_id,
		      struct gf_cmd_result *res)
{
	uint8_t body[GF_GET_AUTH_ID_SIZE] = {0};
	uint8_t *payload = t->window + GF_WIN_PAYLOAD_OFF;
	int ret;

	gf_put_u32(body, GF_GET_AUTH_ID_OFF - 0x18, 5);	/* sub @ +0x08 */
	ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_GET_AUTH_ID,
			       body, sizeof(body), res);
	if (ret == 0)
		*auth_id = gf_get_u64(payload, GF_GET_AUTH_ID_OFF);
	return ret;
}

int gf_op_hmac_relay(struct gf_transport *t, const uint8_t *blob, size_t len,
		     struct gf_cmd_result *res)
{
	uint8_t body[GF_HMAC_RELAY_SIZE] = {0};

	if (len > GF_HMAC_KEY_BLOB_SIZE)
		len = GF_HMAC_KEY_BLOB_SIZE;

	gf_put_u32(body, GF_HMAC_TARGET_OFF, GF_TARGET_FP_CORE);
	gf_put_u32(body, GF_HMAC_SUB_OFF, 10);
	gf_put_u32(body, GF_HMAC_KEY_LEN_OFF, (uint32_t)len);
	memcpy(body + GF_HMAC_KEY_BLOB_OFF, blob, len);

	return gf_transport_cmd(t, GF_ENTRY_USER, GF_CMD_HMAC_KEY_RELAY,
				body, sizeof(body), res);
}

int gf_transport_boot(struct gf_transport *t,
		      const uint8_t *hmac_blob, size_t hmac_len)
{
	struct gf_cmd_result res;
	int ret;

	GF_LOG(2, "Running TA boot cascade...");

	/* 1. HMAC key relay (entry 2, cmd 109) */
	if (hmac_blob && hmac_len > 0) {
		ret = gf_op_hmac_relay(t, hmac_blob, hmac_len, &res);
		if (ret < 0 || res.status != GF_ERROR_OK) {
			GF_LOG(0, "HMAC relay failed: status=%u", res.status);
			return -1;
		}
		GF_LOG(3, "HMAC relay OK");
	}

	/* 2. DETECT_SENSOR (1000) */
	ret = gf_op_detect_sensor(t, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		if (res.status == GF_ERROR_ALREADY_DETECTED) {
			GF_LOG(0, "Sensor already detected — reboot required");
			errno = EBUSY;
		} else {
			GF_LOG(0, "DETECT_SENSOR failed: status=%u", res.status);
		}
		return -1;
	}
	GF_LOG(3, "DETECT_SENSOR OK");

	/* 3. INIT (1001) */
	ret = gf_op_init(t, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		GF_LOG(0, "INIT failed: status=%u", res.status);
		return -1;
	}
	GF_LOG(3, "INIT OK");

	/* 4. GET_OTP_DATA (1104) */
	{
		uint8_t body[GF_OTP_DATA_SIZE] = {0};
		ret = gf_transport_cmd(t, GF_ENTRY_INVOKE, GF_CMD_GET_OTP_DATA,
					body, sizeof(body), &res);
		if (ret < 0) {
			GF_LOG(1, "GET_OTP_DATA failed (non-fatal)");
		}
	}

	/* 5. INIT_FINISHED (1005) */
	ret = gf_op_init_finished(t, &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		GF_LOG(0, "INIT_FINISHED failed: status=%u", res.status);
		return -1;
	}
	GF_LOG(3, "INIT_FINISHED OK");

	/* 6. SCREEN_ON (1017) */
	ret = gf_op_screen_on(t, &res);
	if (ret < 0) {
		GF_LOG(1, "SCREEN_ON failed (non-fatal)");
	}

	/* 7. irq_capture × 2 (baseline polls) */
	for (int i = 0; i < 2; i++) {
		ret = gf_transport_irq_capture(t, &res);
		if (ret < 0)
			GF_LOG(1, "Baseline irq_capture %d failed", i);
	}

	/* 8. SET_ACTIVE_GROUP (1014, gid=0) */
	ret = gf_op_set_active_group(t, 0, "/data/vendor_de/0/fpdata", &res);
	if (ret < 0 || res.status != GF_ERROR_OK) {
		GF_LOG(0, "SET_ACTIVE_GROUP failed: status=%u", res.status);
		return -1;
	}
	GF_LOG(3, "SET_ACTIVE_GROUP OK");

	GF_LOG(2, "Boot cascade complete");
	return 0;
}

/* ================================================================ */
/* Keymaster HMAC Key Fetch                                         */
/* ================================================================ */

#define KEYMASTER_CMD_GET_AUTH_TOKEN_KEY	0x205
#define KEYMASTER_AUTH_TYPE_FINGERPRINT	2

int gf_keymaster_get_hmac_key(struct gf_transport *t,
			      uint8_t *blob, size_t *len)
{
	int shm_fd;
	int32_t shm_id;
	void *shm;
	uint32_t km_session;
	char km_name[64] = GF_KEYMASTER_TA_NAME;
	size_t arg_size = sizeof(struct tee_ioctl_invoke_arg) +
			  2 * sizeof(struct tee_ioctl_param);
	struct tee_ioctl_invoke_arg *arg;
	struct tee_ioctl_buf_data buf;
	uint32_t *req;
	int32_t *rsp;
	int ret = -1;

	/* Allocate shared memory for keymaster communication */
	shm_fd = tee_shm_alloc(t->fd_client, 0x200, &shm_id);
	if (shm_fd < 0)
		return -1;
	shm = tee_shm_mmap(shm_fd, 0x200);
	close(shm_fd);
	if (!shm)
		return -1;
	memset(shm, 0, 0x200);

	/* Open session to keymaster TA (already loaded by TZ) */
	{
		int name_fd;
		int32_t name_id;
		void *name_shm;

		name_fd = tee_shm_alloc(t->fd_client, 64, &name_id);
		if (name_fd < 0)
			goto out;
		name_shm = tee_shm_mmap(name_fd, 64);
		close(name_fd);
		if (!name_shm)
			goto out;
		memcpy(name_shm, km_name, sizeof(GF_KEYMASTER_TA_NAME));
		munmap(name_shm, 64);

		if (tee_open_session(t->fd_client, km_name,
				     sizeof(GF_KEYMASTER_TA_NAME),
				     name_id, &km_session) < 0) {
			GF_LOG(0, "Failed to open keymaster session");
			goto out;
		}
	}

	/* Build request: {u32 0x205, u32 auth_type=2} */
	req = (uint32_t *)shm;
	req[0] = KEYMASTER_CMD_GET_AUTH_TOKEN_KEY;
	req[1] = KEYMASTER_AUTH_TYPE_FINGERPRINT;

	/* Invoke */
	arg = calloc(1, arg_size);
	if (!arg)
		goto out_sess;

	arg->func = 0;
	arg->session = km_session;
	arg->num_params = 2;
	arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INPUT;
	arg->params[0].a = 0;
	arg->params[0].b = 0x40;
	arg->params[0].c = shm_id;
	arg->params[1].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_OUTPUT;
	arg->params[1].a = 0x40;
	arg->params[1].b = 0x100;
	arg->params[1].c = shm_id;

	buf.buf_ptr = (uintptr_t)arg;
	buf.buf_len = arg_size;

	if (ioctl(t->fd_client, TEE_IOC_INVOKE, &buf) < 0) {
		GF_LOG(0, "Keymaster INVOKE failed: %s", strerror(errno));
		free(arg);
		goto out_sess;
	}
	free(arg);

	/* Parse response: {i32 status, u32 key_off, u32 key_len} @ shm+0x40 */
	rsp = (int32_t *)((uint8_t *)shm + 0x40);
	if (rsp[0] != 0) {
		GF_LOG(0, "Keymaster returned status %d", rsp[0]);
		goto out_sess;
	}

	{
		uint32_t key_off = (uint32_t)rsp[1];
		uint32_t key_len = (uint32_t)rsp[2];

		if (key_len > 152)
			key_len = 152;
		memcpy(blob, (uint8_t *)shm + 0x40 + key_off, key_len);
		*len = key_len;
		ret = 0;
		GF_LOG(2, "Got HMAC key blob (%u bytes)", key_len);
	}

out_sess:
	tee_close_session(t->fd_client, km_session);
out:
	munmap(shm, 0x200);
	return ret;
}
