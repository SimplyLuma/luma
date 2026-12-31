/* SPDX-License-Identifier: GPL-2.0 WITH Linux-syscall-note */
/*
 * Goodix GF3626 Fingerprint Sensor — Userspace API
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * This header defines the userspace interface for the Goodix GF3626
 * fingerprint sensor in TEE mode. The kernel driver handles power,
 * reset, and IRQ forwarding only — SPI communication and image data
 * are secure-world only.
 *
 * Device node: /dev/goodix_fp (misc device, mode 0600)
 * Device tree compatible: "goodix,gf3626"
 */

#ifndef _UAPI_LINUX_GOODIX_FP_TEE_H
#define _UAPI_LINUX_GOODIX_FP_TEE_H

#include <linux/ioctl.h>
#include <linux/types.h>

#define GF_IOC_MAGIC	'g'	/* 0x67 */

/*
 * Sensor control ioctls.
 *
 * Bring-up sequence (single open, closing fd power-cycles the sensor):
 *   1. GF_IOC_ENABLE_POWER   — regulator on
 *   2. GF_IOC_RESET          — reset pulse
 *   3. (20ms settle)
 *   4. GF_IOC_ENABLE_SPI_CLK — SPI clock enable (no-op in TEE mode)
 *   5. (~500ms sensor boot)
 *   6. GF_IOC_ENABLE_IRQ     — IRQ forwarding on
 */

/* Query netlink protocol number (legacy, returns 25) */
#define GF_IOC_INIT		_IOR(GF_IOC_MAGIC, 0, __u8)

/* No-op, kept for ABI compatibility */
#define GF_IOC_EXIT		_IO(GF_IOC_MAGIC, 1)

/* Pulse the sensor reset GPIO (5-6ms high, 3-4ms low) */
#define GF_IOC_RESET		_IO(GF_IOC_MAGIC, 2)

/* Enable/disable IRQ forwarding to userspace */
#define GF_IOC_ENABLE_IRQ	_IO(GF_IOC_MAGIC, 3)
#define GF_IOC_DISABLE_IRQ	_IO(GF_IOC_MAGIC, 4)

/*
 * SPI clock control. In TEE mode the SPI bus is owned by the secure
 * world; these ioctls are accepted but have no effect on the kernel side.
 * They are kept for ABI compatibility with the stock HAL.
 */
#define GF_IOC_ENABLE_SPI_CLK	_IOW(GF_IOC_MAGIC, 5, __u32)
#define GF_IOC_DISABLE_SPI_CLK	_IO(GF_IOC_MAGIC, 6)

/* Sensor power control (L18 regulator) */
#define GF_IOC_ENABLE_POWER	_IO(GF_IOC_MAGIC, 7)
#define GF_IOC_DISABLE_POWER	_IO(GF_IOC_MAGIC, 8)

/* Power-cycle the sensor (regulator off → on → reset) */
#define GF_IOC_POWER_RESET	_IO(GF_IOC_MAGIC, 17)

/*
 * read() semantics:
 *   Blocks until a new sensor IRQ arrives, then returns a __u32 IRQ count.
 *   With O_NONBLOCK, returns -EAGAIN if no new IRQ since last read.
 *
 * poll() semantics:
 *   Returns EPOLLIN when the IRQ count has changed since last read.
 */

#endif /* _UAPI_LINUX_GOODIX_FP_TEE_H */
