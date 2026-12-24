/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * D-Bus Interface — biometryd-compatible service
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Exposes the fingerprint device via D-Bus using the same interface
 * names as UBports biometryd (com.ubports.biometryd.*), enabling
 * reuse of existing client libraries.
 *
 * Interfaces:
 *   com.ubports.biometryd.Service       → DefaultDevice()
 *   com.ubports.biometryd.Device        → TemplateStore(), Identifier()
 *   com.ubports.biometryd.TemplateStore → Enroll(), List(), Remove(), Clear()
 *   com.ubports.biometryd.Identifier    → IdentifyUser()
 *   com.ubports.biometryd.Operation     → Cancel()
 *   com.ubports.biometryd.Operation.Observer → OnProgress(), OnSucceeded()...
 *
 * This library is free software; you can redistribute it and/or
 * modify it under the terms of the GNU Lesser General Public
 * License as published by the Free Software Foundation; either
 * version 3 of the License, or (at your option) any later version.
 */

#ifndef GF_DBUS_H
#define GF_DBUS_H

#include <stdbool.h>

#include "device.h"

#ifdef __cplusplus
extern "C" {
#endif

/* D-Bus service names (biometryd-compatible) */
#define GF_DBUS_SERVICE_NAME	"com.ubports.biometryd"
#define GF_DBUS_SERVICE_PATH	"/"
#define GF_DBUS_DEVICE_PATH	"/default_device"
#define GF_DBUS_TEMPLATE_STORE_PATH "/default_device/template_store"
#define GF_DBUS_IDENTIFIER_PATH "/default_device/identifier"
#define GF_DBUS_OPERATION_PATH_PREFIX "/default_device/operation"

/* Opaque D-Bus service context */
struct gf_dbus_service;

/**
 * gf_dbus_service_new — Create and start the D-Bus service.
 *
 * @dev: Device context (owned by caller, must outlive the service)
 *
 * Returns: Service context on success, NULL on failure.
 */
struct gf_dbus_service *gf_dbus_service_new(struct gf_device *dev);

/**
 * gf_dbus_service_free — Stop and free the D-Bus service.
 */
void gf_dbus_service_free(struct gf_dbus_service *svc);

/**
 * gf_dbus_service_run — Run the D-Bus main loop (blocking).
 */
void gf_dbus_service_run(struct gf_dbus_service *svc);

/**
 * gf_dbus_service_quit — Quit the main loop.
 */
void gf_dbus_service_quit(struct gf_dbus_service *svc);

#ifdef __cplusplus
}
#endif

#endif /* GF_DBUS_H */
