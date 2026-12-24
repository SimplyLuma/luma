/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * TEE Supplicant Implementation — Goodix GF3626
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Serves TA file service requests (listener 0x0a) and GPFS sealed-object
 * requests (listener 0x7000) on a dedicated thread using the TEE
 * supplicant interface (/dev/teepriv0).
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
#include <pthread.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <limits.h>

#include "supplicant.h"

/* TEE UAPI (subset — see transport.c for full definitions) */
#define TEE_IOC_MAGIC		0xa4
#define TEE_IOC_SHM_ALLOC	\
	((3u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 1)
#define TEE_IOC_OPEN_SESSION	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 2)
#define TEE_IOC_CLOSE_SESSION	\
	((2u << 30) | (4u << 16) | (TEE_IOC_MAGIC << 8) | 5)
#define TEE_IOC_SUPPL_RECV	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 6)
#define TEE_IOC_SUPPL_SEND	\
	((2u << 30) | (16u << 16) | (TEE_IOC_MAGIC << 8) | 7)

#define TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_INPUT	1
#define TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_OUTPUT	2
#define TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INOUT	7

struct tee_ioctl_shm_alloc_data {
	uint64_t size;
	uint32_t flags;
	int32_t id;
};

struct tee_ioctl_buf_data {
	uint64_t buf_ptr;
	uint64_t buf_len;
};

struct tee_ioctl_param {
	uint64_t attr;
	uint64_t a;
	uint64_t b;
	uint64_t c;
};

struct tee_ioctl_open_session_arg {
	uint32_t num_params;
	uint32_t pad;
	uint64_t session;
	uint32_t ret;
	uint32_t ret_origin;
	struct tee_ioctl_param params[];
};

struct tee_iocl_supp_recv_arg {
	uint64_t func;
	uint32_t num_params;
	uint32_t ret;
	uint32_t ret_origin;
	struct tee_ioctl_param params[];
};

struct tee_iocl_supp_send_arg {
	uint32_t ret;
	uint32_t num_params;
	struct tee_ioctl_param params[];
};

struct tee_ioctl_close_session_arg {
	uint32_t session;
};

/* ================================================================ */
/* Supplicant Context                                               */
/* ================================================================ */

struct gf_listener {
	uint32_t	id;
	size_t		buf_size;
	int32_t		shm_id;
	void		*shm;
	uint32_t	session_id;
	bool		registered;
};

struct gf_supplicant {
	int			fd_priv;
	struct gf_listener	file_listener;
	struct gf_listener	gpfs_listener;
	pthread_t		thread;
	volatile bool		running;
	volatile bool		thread_running;

	/* Path mapping */
	char			state_dir[PATH_MAX];
	char			gpfs_dir[PATH_MAX];
	char			persist_dir[PATH_MAX];
	char			misc_dir[PATH_MAX];

	/* File handle table (for file service) */
	int			fd_table[256];
	uint32_t		next_handle;
	pthread_mutex_t		fd_lock;
};

/* ================================================================ */
/* Logging                                                          */
/* ================================================================ */

#define SUPP_LOG(lvl, fmt, ...) do { \
	fprintf(stderr, "[supplicant:%d] " fmt "\n", lvl, ##__VA_ARGS__); \
} while (0)

/* ================================================================ */
/* Path Mapping (single namespace — CRITICAL)                       */
/* ================================================================ */

int gf_supplicant_map_path(struct gf_supplicant *s, const char *ta_path,
			   char *host_path, size_t host_size)
{
	if (!s || !ta_path || !host_path || host_size == 0)
		return -1;

	/*
	 * Single namespace mapping (v3.1). BOTH the file service (0x0a)
	 * and GPFS (0x7000) listeners MUST resolve to the same files.
	 *
	 * /data/vendor_de/0/fpdata/<x>  → <gpfs>/tzstorage/data/vendor_de/0/fpdata/<x>
	 * /data/vendor/fingerprint/<x>  → <gpfs>/tzstorage/data/vendor/fingerprint/<x>
	 * /persist/<x>                  → <persist_dir>/<x>
	 * other                         → <misc_dir>/<x with '/' → '_'>
	 */
	if (strncmp(ta_path, "/data/vendor_de/0/fpdata/", 25) == 0) {
		snprintf(host_path, host_size, "%s/tzstorage/data/vendor_de/0/fpdata/%s",
			 s->gpfs_dir, ta_path + 25);
	} else if (strncmp(ta_path, "/data/vendor/fingerprint/", 24) == 0) {
		snprintf(host_path, host_size, "%s/tzstorage/data/vendor/fingerprint/%s",
			 s->gpfs_dir, ta_path + 24);
	} else if (strncmp(ta_path, "/persist/", 9) == 0) {
		snprintf(host_path, host_size, "%s/%s",
			 s->persist_dir, ta_path + 9);
	} else {
		/* Flatten other paths into misc dir */
		char flat[PATH_MAX];
		size_t i, j = 0;
		for (i = 0; ta_path[i] && j < sizeof(flat) - 1; i++) {
			flat[j++] = (ta_path[i] == '/') ? '_' : ta_path[i];
		}
		flat[j] = '\0';
		snprintf(host_path, host_size, "%s/%s", s->misc_dir, flat);
	}

	return 0;
}

/* ================================================================ */
/* File Handle Table                                                */
/* ================================================================ */

static uint32_t alloc_handle(struct gf_supplicant *s, int fd)
{
	uint32_t handle;

	pthread_mutex_lock(&s->fd_lock);
	handle = s->next_handle++;
	if (s->next_handle >= 256)
		s->next_handle = 0x100;
	if (handle < 256)
		s->fd_table[handle] = fd;
	pthread_mutex_unlock(&s->fd_lock);
	return handle;
}

static int get_fd(struct gf_supplicant *s, uint32_t handle)
{
	int fd = -1;

	pthread_mutex_lock(&s->fd_lock);
	if (handle < 256)
		fd = s->fd_table[handle];
	pthread_mutex_unlock(&s->fd_lock);
	return fd;
}

static void free_handle(struct gf_supplicant *s, uint32_t handle)
{
	pthread_mutex_lock(&s->fd_lock);
	if (handle < 256) {
		if (s->fd_table[handle] >= 0)
			close(s->fd_table[handle]);
		s->fd_table[handle] = -1;
	}
	pthread_mutex_unlock(&s->fd_lock);
}

/* ================================================================ */
/* File Service Handler (Listener 0x0a)                             */
/* ================================================================ */

static void put_u32(uint8_t *buf, size_t off, uint32_t val)
{
	memcpy(buf + off, &val, sizeof(val));
}

static uint32_t get_u32(const uint8_t *buf, size_t off)
{
	uint32_t val;
	memcpy(&val, buf + off, sizeof(val));
	return val;
}

static void handle_file_service(struct gf_supplicant *s, uint8_t *buf)
{
	uint32_t op = get_u32(buf, 0);
	uint32_t result = 0;
	char path[PATH_MAX];
	char host_path[PATH_MAX];
	int fd;
	uint32_t handle;

	switch (op) {
	case GF_FS_OPEN: {
		uint32_t flags = get_u32(buf, 0x104);
		memcpy(path, buf + 4, 256);
		path[255] = '\0';
		gf_supplicant_map_path(s, path, host_path, sizeof(host_path));

		int host_flags = O_RDWR;
		if (flags & 0x1)
			host_flags = O_RDONLY;
		fd = open(host_path, host_flags);
		if (fd >= 0) {
			handle = alloc_handle(s, fd);
			put_u32(buf, 4, handle);
			result = 0;
		} else {
			put_u32(buf, 4, (uint32_t)-1);
			result = (uint32_t)-1;
		}
		SUPP_LOG(3, "OPEN %s → %s = %d", path, host_path,
			 fd >= 0 ? (int)handle : -1);
		break;
	}

	case GF_FS_READ: {
		uint32_t count = get_u32(buf, 8);
		handle = get_u32(buf, 4);
		fd = get_fd(s, handle);
		if (fd >= 0 && count <= 0x4e00) {
			ssize_t n = read(fd, buf + 4, count);
			if (n >= 0) {
				put_u32(buf, 0x4e24, (uint32_t)n);
				result = 0;
			} else {
				put_u32(buf, 0x4e24, 0);
				result = (uint32_t)-1;
			}
		} else {
			result = (uint32_t)-1;
		}
		break;
	}

	case GF_FS_WRITE: {
		uint32_t count = get_u32(buf, 0x4e28);
		handle = get_u32(buf, 4);
		fd = get_fd(s, handle);
		if (fd >= 0 && count <= 0x4e00) {
			ssize_t n = write(fd, buf + 8, count);
			put_u32(buf, 4, (n >= 0) ? (uint32_t)n : (uint32_t)-1);
			result = (n >= 0) ? 0 : (uint32_t)-1;
		} else {
			result = (uint32_t)-1;
		}
		break;
	}

	case GF_FS_CLOSE: {
		handle = get_u32(buf, 4);
		free_handle(s, handle);
		put_u32(buf, 4, 0);
		result = 0;
		break;
	}

	case GF_FS_LSEEK: {
		uint32_t offset = get_u32(buf, 8);
		uint32_t whence = get_u32(buf, 0xc);
		handle = get_u32(buf, 4);
		fd = get_fd(s, handle);
		if (fd >= 0) {
			off_t pos = lseek(fd, (off_t)offset, (int)whence);
			put_u32(buf, 4, (pos >= 0) ? (uint32_t)pos : (uint32_t)-1);
			result = (pos >= 0) ? 0 : (uint32_t)-1;
		} else {
			result = (uint32_t)-1;
		}
		break;
	}

	case GF_FS_UNLINK: {
		memcpy(path, buf + 4, 256);
		path[255] = '\0';
		gf_supplicant_map_path(s, path, host_path, sizeof(host_path));
		result = (unlink(host_path) == 0) ? 0 : (uint32_t)-1;
		put_u32(buf, 4, result);
		SUPP_LOG(3, "UNLINK %s → %s = %u", path, host_path, result);
		break;
	}

	case GF_FS_MKDIR: {
		uint32_t mode = get_u32(buf, 0x104);
		memcpy(path, buf + 4, 256);
		path[255] = '\0';
		gf_supplicant_map_path(s, path, host_path, sizeof(host_path));
		result = (mkdir(host_path, mode) == 0) ? 0 : (uint32_t)-1;
		put_u32(buf, 4, result);
		break;
	}

	case GF_FS_FSYNC: {
		handle = get_u32(buf, 4);
		fd = get_fd(s, handle);
		result = (fd >= 0 && fsync(fd) == 0) ? 0 : (uint32_t)-1;
		put_u32(buf, 4, result);
		break;
	}

	case GF_FS_FSTAT: {
		struct stat st;
		handle = get_u32(buf, 4);
		fd = get_fd(s, handle);
		if (fd >= 0 && fstat(fd, &st) == 0) {
			/* Android arm64 struct stat (0x68 bytes) */
			memset(buf + 4, 0, 0x68);
			put_u32(buf, 4 + 0x00, (uint32_t)st.st_dev);
			put_u32(buf, 4 + 0x08, (uint32_t)st.st_ino);
			put_u32(buf, 4 + 0x10, (uint32_t)st.st_mode);
			put_u32(buf, 4 + 0x14, (uint32_t)st.st_nlink);
			put_u32(buf, 4 + 0x18, (uint32_t)st.st_uid);
			put_u32(buf, 4 + 0x1c, (uint32_t)st.st_gid);
			put_u32(buf, 4 + 0x30, (uint32_t)st.st_size);
			put_u32(buf, 4 + 0x38, (uint32_t)st.st_blksize);
			put_u32(buf, 4 + 0x40, (uint32_t)st.st_blocks);
			result = 0;
		} else {
			result = (uint32_t)-1;
		}
		break;
	}

	default:
		SUPP_LOG(1, "Unknown file service op 0x%x", op);
		result = (uint32_t)-1;
		break;
	}

	/* Write result at offset 0 (op echo) */
	put_u32(buf, 0, result);
}

/* ================================================================ */
/* GPFS Handler (Listener 0x7000)                                   */
/* ================================================================ */

static void handle_gpfs(struct gf_supplicant *s, uint8_t *buf)
{
	uint32_t op = get_u32(buf, 0);
	uint32_t operation = op & 3;
	char name[256];
	char host_path[PATH_MAX];
	uint32_t offset = get_u32(buf, 260);
	uint32_t len = get_u32(buf, 264);
	uint32_t backup = get_u32(buf, 268);
	int fd;
	ssize_t n;

	memcpy(name, buf + 4, 255);
	name[255] = '\0';

	/* Map the name to a host path */
	if (name[0] == '/') {
		gf_supplicant_map_path(s, name, host_path, sizeof(host_path));
	} else {
		snprintf(host_path, sizeof(host_path), "%s/tzstorage/data/vendor_de/0/fpdata/%s",
			 s->gpfs_dir, name);
	}

	switch (operation) {
	case GF_GPFS_OP_READ:
		fd = open(host_path, O_RDONLY);
		if (fd >= 0) {
			if (offset > 0)
				lseek(fd, (off_t)offset, SEEK_SET);
			n = read(fd, buf + 12, len);
			close(fd);
			if (n >= 0) {
				put_u32(buf, 4, 0);	/* errno */
				put_u32(buf, 8, (uint32_t)n);	/* count */
			} else {
				put_u32(buf, 4, (uint32_t)errno);
				put_u32(buf, 8, 0);
			}
		} else {
			put_u32(buf, 4, (uint32_t)errno);
			put_u32(buf, 8, 0);
		}
		SUPP_LOG(3, "GPFS READ %s off=%u len=%u → %zd",
			 name, offset, len, n);
		break;

	case GF_GPFS_OP_WRITE:
		/* Backup old file if requested */
		if (backup) {
			char bak_path[PATH_MAX];
			snprintf(bak_path, sizeof(bak_path), "%s.bak", host_path);
			rename(host_path, bak_path);
		}
		fd = open(host_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
		if (fd >= 0) {
			if (offset > 0)
				lseek(fd, (off_t)offset, SEEK_SET);
			n = write(fd, buf + 272, len);
			close(fd);
			put_u32(buf, 4, (n >= 0) ? 0 : (uint32_t)errno);
			put_u32(buf, 8, (n >= 0) ? (uint32_t)n : 0);
		} else {
			put_u32(buf, 4, (uint32_t)errno);
			put_u32(buf, 8, 0);
		}
		SUPP_LOG(3, "GPFS WRITE %s off=%u len=%u → %zd",
			 name, offset, len, n);
		break;

	case GF_GPFS_OP_DELETE:
		n = unlink(host_path);
		/* Also remove backup */
		{
			char bak_path[PATH_MAX];
			snprintf(bak_path, sizeof(bak_path), "%s.bak", host_path);
			unlink(bak_path);
		}
		put_u32(buf, 4, (n == 0) ? 0 : (uint32_t)errno);
		put_u32(buf, 8, 0);
		SUPP_LOG(3, "GPFS DELETE %s → %zd", name, n);
		break;

	case GF_GPFS_OP_RENAME: {
		char new_name[256];
		char new_path[PATH_MAX];
		memcpy(new_name, buf + 260, 255);
		new_name[255] = '\0';
		if (new_name[0] == '/') {
			gf_supplicant_map_path(s, new_name, new_path,
					       sizeof(new_path));
		} else {
			snprintf(new_path, sizeof(new_path),
				 "%s/tzstorage/data/vendor_de/0/fpdata/%s",
				 s->gpfs_dir, new_name);
		}
		n = rename(host_path, new_path);
		put_u32(buf, 4, (n == 0) ? 0 : (uint32_t)errno);
		put_u32(buf, 8, 0);
		break;
	}

	default:
		put_u32(buf, 4, (uint32_t)EINVAL);
		put_u32(buf, 8, 0);
		break;
	}

	/* Echo op back at offset 0 */
	put_u32(buf, 0, op);
}

/* ================================================================ */
/* Supplicant Thread                                                */
/* ================================================================ */

static int register_listener(struct gf_supplicant *s, struct gf_listener *l)
{
	struct tee_ioctl_shm_alloc_data shm_data = {
		.size = l->buf_size,
		.flags = 0,
		.id = 0,
	};
	size_t arg_size = sizeof(struct tee_ioctl_open_session_arg) +
			  2 * sizeof(struct tee_ioctl_param);
	struct tee_ioctl_open_session_arg *arg;
	struct tee_ioctl_buf_data buf;
	int shm_fd;
	int ret = -1;

	/* Allocate shared memory */
	shm_fd = ioctl(s->fd_priv, TEE_IOC_SHM_ALLOC, &shm_data);
	if (shm_fd < 0) {
		SUPP_LOG(0, "SHM_ALLOC failed for listener 0x%x: %s",
			 l->id, strerror(errno));
		return -1;
	}
	l->shm_id = shm_data.id;
	l->shm = mmap(NULL, l->buf_size, PROT_READ | PROT_WRITE,
		      MAP_SHARED, shm_fd, 0);
	close(shm_fd);
	if (l->shm == MAP_FAILED) {
		SUPP_LOG(0, "mmap failed for listener 0x%x", l->id);
		l->shm = NULL;
		return -1;
	}
	memset(l->shm, 0, l->buf_size);

	/* Open session with listener registration */
	arg = calloc(1, arg_size);
	if (!arg)
		return -1;

	arg->num_params = 2;
	arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_INPUT;
	arg->params[0].a = l->id;
	arg->params[0].b = 0;
	arg->params[0].c = 0;
	arg->params[1].attr = TEE_IOCTL_PARAM_ATTR_TYPE_MEMREF_INOUT;
	arg->params[1].a = 0;
	arg->params[1].b = l->buf_size;
	arg->params[1].c = l->shm_id;

	buf.buf_ptr = (uintptr_t)arg;
	buf.buf_len = arg_size;

	if (ioctl(s->fd_priv, TEE_IOC_OPEN_SESSION, &buf) < 0) {
		SUPP_LOG(0, "OPEN_SESSION failed for listener 0x%x: %s",
			 l->id, strerror(errno));
		goto out;
	}
	if (arg->ret != 0) {
		SUPP_LOG(0, "Listener 0x%x registration refused: ret=%u",
			 l->id, arg->ret);
		goto out;
	}

	l->session_id = (uint32_t)arg->session;
	l->registered = true;
	ret = 0;
	SUPP_LOG(2, "Listener 0x%x registered (session=%u, buf=%zu)",
		 l->id, l->session_id, l->buf_size);

out:
	free(arg);
	return ret;
}

static void *supplicant_thread(void *arg)
{
	struct gf_supplicant *s = arg;
	struct tee_iocl_supp_recv_arg *recv_arg;
	struct tee_iocl_supp_send_arg *send_arg;
	struct tee_ioctl_buf_data buf;
	size_t recv_size = sizeof(*recv_arg) + sizeof(struct tee_ioctl_param);
	size_t send_size = sizeof(*send_arg) + sizeof(struct tee_ioctl_param);

	recv_arg = calloc(1, recv_size);
	send_arg = calloc(1, send_size);
	if (!recv_arg || !send_arg) {
		SUPP_LOG(0, "Failed to allocate supplicant args");
		goto out;
	}

	s->thread_running = true;
	SUPP_LOG(2, "Supplicant thread started");

	while (s->running) {
		uint64_t func;
		uint64_t req_gen;
		struct gf_listener *listener = NULL;

		/* Zero the buffer BEFORE recv (zeroing after destroys request) */
		memset(s->file_listener.shm, 0, s->file_listener.buf_size);
		memset(s->gpfs_listener.shm, 0, s->gpfs_listener.buf_size);

		/* Blocking receive */
		memset(recv_arg, 0, recv_size);
		recv_arg->num_params = 1;
		buf.buf_ptr = (uintptr_t)recv_arg;
		buf.buf_len = recv_size;

		if (ioctl(s->fd_priv, TEE_IOC_SUPPL_RECV, &buf) < 0) {
			if (errno == EINTR)
				continue;
			if (!s->running)
				break;
			SUPP_LOG(1, "SUPPL_RECV failed: %s", strerror(errno));
			continue;
		}

		func = recv_arg->func;
		req_gen = recv_arg->params[0].a;

		/* Dispatch to the appropriate listener */
		if (func == GF_LISTENER_FILE_SERVICE) {
			listener = &s->file_listener;
			handle_file_service(s, listener->shm);
		} else if (func == GF_LISTENER_GPFS) {
			listener = &s->gpfs_listener;
			handle_gpfs(s, listener->shm);
		} else {
			SUPP_LOG(1, "Unknown listener 0x%lx", (unsigned long)func);
			/* Fail fast: respond with error */
			memset(send_arg, 0, send_size);
			send_arg->ret = 1;
			send_arg->num_params = 1;
			send_arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_OUTPUT;
			send_arg->params[0].a = req_gen;
			buf.buf_ptr = (uintptr_t)send_arg;
			buf.buf_len = send_size;
			ioctl(s->fd_priv, TEE_IOC_SUPPL_SEND, &buf);
			continue;
		}

		/* Send response — MUST echo req_gen or reply is silently dropped */
		memset(send_arg, 0, send_size);
		send_arg->ret = 0;	/* 0 = copy whole buffer to secure world */
		send_arg->num_params = 1;
		send_arg->params[0].attr = TEE_IOCTL_PARAM_ATTR_TYPE_VALUE_OUTPUT;
		send_arg->params[0].a = req_gen;

		buf.buf_ptr = (uintptr_t)send_arg;
		buf.buf_len = send_size;

		if (ioctl(s->fd_priv, TEE_IOC_SUPPL_SEND, &buf) < 0) {
			if (errno != EINTR && s->running)
				SUPP_LOG(1, "SUPPL_SEND failed: %s",
					 strerror(errno));
		}
	}

	SUPP_LOG(2, "Supplicant thread exiting");
out:
	s->thread_running = false;
	free(recv_arg);
	free(send_arg);
	return NULL;
}

/* ================================================================ */
/* Public API                                                       */
/* ================================================================ */

struct gf_supplicant *gf_supplicant_start(
	const struct gf_supplicant_config *cfg)
{
	struct gf_supplicant *s;
	int i;

	s = calloc(1, sizeof(*s));
	if (!s)
		return NULL;

	s->fd_priv = -1;
	s->next_handle = 0x100;
	pthread_mutex_init(&s->fd_lock, NULL);
	for (i = 0; i < 256; i++)
		s->fd_table[i] = -1;

	/* Configuration */
	snprintf(s->state_dir, sizeof(s->state_dir), "%s",
		 cfg && cfg->state_dir ? cfg->state_dir : "/var/lib/goodixfp");
	snprintf(s->gpfs_dir, sizeof(s->gpfs_dir), "%s",
		 cfg && cfg->gpfs_dir ? cfg->gpfs_dir : "/var/lib/goodixfp/gpfs");
	snprintf(s->persist_dir, sizeof(s->persist_dir), "%s",
		 cfg && cfg->persist_dir ? cfg->persist_dir : "/var/lib/goodixfp-persist");
	snprintf(s->misc_dir, sizeof(s->misc_dir), "%s",
		 cfg && cfg->misc_dir ? cfg->misc_dir : "/var/lib/goodixfp-misc");

	/* Create directories */
	mkdir(s->state_dir, 0700);
	mkdir(s->gpfs_dir, 0700);
	mkdir(s->persist_dir, 0700);
	mkdir(s->misc_dir, 0700);
	{
		char p[PATH_MAX];
		snprintf(p, sizeof(p), "%s/tzstorage/data/vendor_de/0/fpdata",
			 s->gpfs_dir);
		/* mkdir -p */
		for (char *c = p + 1; *c; c++) {
			if (*c == '/') {
				*c = '\0';
				mkdir(p, 0700);
				*c = '/';
			}
		}
		mkdir(p, 0700);
	}

	/* Open privileged TEE context */
	s->fd_priv = open("/dev/teepriv0", O_RDWR);
	if (s->fd_priv < 0) {
		SUPP_LOG(0, "Failed to open /dev/teepriv0: %s", strerror(errno));
		free(s);
		return NULL;
	}

	/* Set up listeners */
	s->file_listener.id = GF_LISTENER_FILE_SERVICE;
	s->file_listener.buf_size = GF_FILE_SERVICE_BUF_SIZE;
	s->gpfs_listener.id = GF_LISTENER_GPFS;
	s->gpfs_listener.buf_size = GF_GPFS_BUF_SIZE;

	if (register_listener(s, &s->file_listener) < 0)
		goto err;
	if (register_listener(s, &s->gpfs_listener) < 0)
		goto err;

	/* Start serving thread */
	s->running = true;
	if (pthread_create(&s->thread, NULL, supplicant_thread, s) != 0) {
		SUPP_LOG(0, "Failed to create supplicant thread");
		goto err;
	}

	SUPP_LOG(2, "Supplicant started (state=%s)", s->state_dir);
	return s;

err:
	gf_supplicant_stop(s);
	return NULL;
}

void gf_supplicant_stop(struct gf_supplicant *s)
{
	if (!s)
		return;

	s->running = false;

	if (s->thread_running)
		pthread_join(s->thread, NULL);

	if (s->file_listener.registered) {
		struct tee_ioctl_close_session_arg arg = {
			.session = s->file_listener.session_id
		};
		ioctl(s->fd_priv, TEE_IOC_CLOSE_SESSION, &arg);
		if (s->file_listener.shm)
			munmap(s->file_listener.shm, s->file_listener.buf_size);
	}
	if (s->gpfs_listener.registered) {
		struct tee_ioctl_close_session_arg arg = {
			.session = s->gpfs_listener.session_id
		};
		ioctl(s->fd_priv, TEE_IOC_CLOSE_SESSION, &arg);
		if (s->gpfs_listener.shm)
			munmap(s->gpfs_listener.shm, s->gpfs_listener.buf_size);
	}

	if (s->fd_priv >= 0)
		close(s->fd_priv);

	pthread_mutex_destroy(&s->fd_lock);
	free(s);
}

bool gf_supplicant_running(struct gf_supplicant *s)
{
	return s && s->thread_running;
}
