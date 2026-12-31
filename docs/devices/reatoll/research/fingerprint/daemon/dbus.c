/* SPDX-License-Identifier: LGPL-3.0-or-later */
/*
 * D-Bus Service Implementation — biometryd-compatible
 *
 * Copyright (C) 2026 Luma Phone Project
 *
 * Implements the D-Bus service using GDBus (GLib). Exposes the same
 * interface names as UBports biometryd for client compatibility.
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
#include <gio/gio.h>
#include <pthread.h>

#include "dbus.h"
#include "device.h"

/* ================================================================ */
/* Introspection XML                                                */
/* ================================================================ */

static const char *introspection_xml =
	"<node>"
	"  <interface name='com.ubports.biometryd.Service'>"
	"    <method name='DefaultDevice'>"
	"      <arg type='o' name='device' direction='out'/>"
	"    </method>"
	"  </interface>"
	"  <interface name='com.ubports.biometryd.Device'>"
	"    <method name='TemplateStore'>"
	"      <arg type='o' name='store' direction='out'/>"
	"    </method>"
	"    <method name='Identifier'>"
	"      <arg type='o' name='identifier' direction='out'/>"
	"    </method>"
	"  </interface>"
	"  <interface name='com.ubports.biometryd.TemplateStore'>"
	"    <method name='Enroll'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='i' name='user' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"    <method name='List'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='i' name='user' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"    <method name='Remove'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='i' name='user' direction='in'/>"
	"      <arg type='t' name='id' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"    <method name='Clear'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='i' name='user' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"    <method name='Size'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='i' name='user' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"  </interface>"
	"  <interface name='com.ubports.biometryd.Identifier'>"
	"    <method name='IdentifyUser'>"
	"      <arg type='s' name='app' direction='in'/>"
	"      <arg type='s' name='reason' direction='in'/>"
	"      <arg type='o' name='operation' direction='out'/>"
	"    </method>"
	"  </interface>"
	"  <interface name='com.ubports.biometryd.Operation'>"
	"    <method name='Cancel'>"
	"    </method>"
	"  </interface>"
	"</node>";

/* ================================================================ */
/* Service Context                                                  */
/* ================================================================ */

struct gf_dbus_operation {
	struct gf_dbus_service	*svc;
	struct gf_operation	*op;
	char			path[256];
	GDBusMethodInvocation	*invocation;
	uint32_t		counter;
};

struct gf_dbus_service {
	struct gf_device	*dev;
	GDBusConnection		*connection;
	GMainLoop		*loop;
	GDBusNodeInfo		*node_info;
	guint			owner_id;
	guint			registration_id;

	/* Operation tracking */
	GHashTable		*operations;	/* path → gf_dbus_operation */
	uint32_t		op_counter;
	pthread_mutex_t		lock;
};

/* ================================================================ */
/* Operation Callbacks                                              */
/* ================================================================ */

static void on_op_progress(struct gf_operation *op, double progress,
			   const char *status, void *user_data)
{
	struct gf_dbus_operation *dbus_op = user_data;

	/* Emit progress signal */
	if (dbus_op->svc->connection) {
		GVariant *params = g_variant_new("(ds)", progress, status);
		g_dbus_connection_emit_signal(dbus_op->svc->connection,
					      NULL, dbus_op->path,
					      "com.ubports.biometryd.Operation",
					      "OnProgress", params, NULL);
	}
}

static void on_op_done(struct gf_operation *op, gf_op_state_t state,
		       void *result, void *user_data)
{
	struct gf_dbus_operation *dbus_op = user_data;
	const char *signal_name = NULL;

	switch (state) {
	case GF_OP_STATE_SUCCEEDED:
		signal_name = "OnSucceeded";
		break;
	case GF_OP_STATE_FAILED:
		signal_name = "OnFailed";
		break;
	case GF_OP_STATE_CANCELLED:
		signal_name = "OnCancelled";
		break;
	default:
		return;
	}

	if (dbus_op->svc->connection && signal_name) {
		GVariant *params;
		if (result) {
			params = g_variant_new("(t)", (uint64_t)(uintptr_t)result);
		} else {
			params = g_variant_new("(s)", "operation failed");
		}
		g_dbus_connection_emit_signal(dbus_op->svc->connection,
					      NULL, dbus_op->path,
					      "com.ubports.biometryd.Operation",
					      signal_name, params, NULL);
	}

	/* Return the D-Bus method call */
	if (dbus_op->invocation) {
		if (state == GF_OP_STATE_SUCCEEDED && result) {
			g_dbus_method_invocation_return_value(dbus_op->invocation,
				g_variant_new("(t)", (uint64_t)(uintptr_t)result));
		} else if (state == GF_OP_STATE_SUCCEEDED) {
			g_dbus_method_invocation_return_value(dbus_op->invocation,
				g_variant_new("(t)", 0));
		} else {
			g_dbus_method_invocation_return_dbus_error(
				dbus_op->invocation,
				"com.ubports.biometryd.Error.Failed",
				"Operation did not succeed");
		}
		dbus_op->invocation = NULL;
	}
}

/* ================================================================ */
/* Method Handlers                                                  */
/* ================================================================ */

static void handle_method_call(GDBusConnection *connection,
			       const gchar *sender,
			       const gchar *object_path,
			       const gchar *interface_name,
			       const gchar *method_name,
			       GVariant *parameters,
			       GDBusMethodInvocation *invocation,
			       gpointer user_data)
{
	struct gf_dbus_service *svc = user_data;

	if (g_strcmp0(interface_name, "com.ubports.biometryd.Service") == 0) {
		if (g_strcmp0(method_name, "DefaultDevice") == 0) {
			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("(o)", GF_DBUS_DEVICE_PATH));
			return;
		}
	}

	if (g_strcmp0(interface_name, "com.ubports.biometryd.Device") == 0) {
		if (g_strcmp0(method_name, "TemplateStore") == 0) {
			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("(o)", GF_DBUS_TEMPLATE_STORE_PATH));
			return;
		}
		if (g_strcmp0(method_name, "Identifier") == 0) {
			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("(o)", GF_DBUS_IDENTIFIER_PATH));
			return;
		}
	}

	if (g_strcmp0(interface_name, "com.ubports.biometryd.TemplateStore") == 0) {
		const char *app = NULL;
		int32_t user = 0;

		if (g_strcmp0(method_name, "Enroll") == 0) {
			struct gf_dbus_operation *dbus_op;
			struct gf_operation *op;
			char path[256];

			g_variant_get(parameters, "(&si)", &app, &user);

			pthread_mutex_lock(&svc->lock);
			snprintf(path, sizeof(path), "%s/enroll/%s/%d/%u",
				 GF_DBUS_OPERATION_PATH_PREFIX, app, user,
				 svc->op_counter++);
			pthread_mutex_unlock(&svc->lock);

			dbus_op = calloc(1, sizeof(*dbus_op));
			dbus_op->svc = svc;
			strncpy(dbus_op->path, path, sizeof(dbus_op->path) - 1);
			dbus_op->invocation = invocation;

			op = gf_device_enroll(svc->dev, (gf_user_id_t)user,
					      on_op_progress, on_op_done, dbus_op);
			if (!op) {
				g_dbus_method_invocation_return_dbus_error(
					invocation,
					"com.ubports.biometryd.Error.Failed",
					"Failed to start enrollment");
				free(dbus_op);
				return;
			}
			dbus_op->op = op;

			pthread_mutex_lock(&svc->lock);
			g_hash_table_insert(svc->operations,
					    g_strdup(path), dbus_op);
			pthread_mutex_unlock(&svc->lock);

			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("(o)", path));
			return;
		}

		if (g_strcmp0(method_name, "List") == 0) {
			uint32_t *fids = NULL;
			size_t count = 0;
			GVariantBuilder *builder;
			GVariant *result;

			g_variant_get(parameters, "(&si)", &app, &user);

			if (gf_device_list_templates(svc->dev, &fids, &count) < 0) {
				g_dbus_method_invocation_return_dbus_error(
					invocation,
					"com.ubports.biometryd.Error.Failed",
					"Failed to list templates");
				return;
			}

			builder = g_variant_builder_new(G_VARIANT_TYPE("at"));
			for (size_t i = 0; i < count; i++)
				g_variant_builder_add(builder, "t",
						      (uint64_t)fids[i]);
			result = g_variant_new("(at)", builder);
			g_variant_builder_unref(builder);
			free(fids);

			g_dbus_method_invocation_return_value(invocation, result);
			return;
		}

		if (g_strcmp0(method_name, "Remove") == 0) {
			uint64_t id = 0;

			g_variant_get(parameters, "(&sit)", &app, &user, &id);

			if (gf_device_remove_template(svc->dev, (uint32_t)id, 0) < 0) {
				g_dbus_method_invocation_return_dbus_error(
					invocation,
					"com.ubports.biometryd.Error.Failed",
					"Failed to remove template");
				return;
			}
			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("()"));
			return;
		}

		if (g_strcmp0(method_name, "Clear") == 0) {
			g_variant_get(parameters, "(&si)", &app, &user);

			if (gf_device_remove_template(svc->dev, 0, 0) < 0) {
				g_dbus_method_invocation_return_dbus_error(
					invocation,
					"com.ubports.biometryd.Error.Failed",
					"Failed to clear templates");
				return;
			}
			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("()"));
			return;
		}
	}

	if (g_strcmp0(interface_name, "com.ubports.biometryd.Identifier") == 0) {
		if (g_strcmp0(method_name, "IdentifyUser") == 0) {
			const char *app = NULL, *reason = NULL;
			struct gf_dbus_operation *dbus_op;
			struct gf_operation *op;
			char path[256];

			g_variant_get(parameters, "(&s&s)", &app, &reason);

			pthread_mutex_lock(&svc->lock);
			snprintf(path, sizeof(path), "%s/identify/%s/%u",
				 GF_DBUS_OPERATION_PATH_PREFIX, app,
				 svc->op_counter++);
			pthread_mutex_unlock(&svc->lock);

			dbus_op = calloc(1, sizeof(*dbus_op));
			dbus_op->svc = svc;
			strncpy(dbus_op->path, path, sizeof(dbus_op->path) - 1);
			dbus_op->invocation = invocation;

			op = gf_device_identify(svc->dev,
						on_op_progress, on_op_done, dbus_op);
			if (!op) {
				g_dbus_method_invocation_return_dbus_error(
					invocation,
					"com.ubports.biometryd.Error.Failed",
					"Failed to start identify");
				free(dbus_op);
				return;
			}
			dbus_op->op = op;

			pthread_mutex_lock(&svc->lock);
			g_hash_table_insert(svc->operations,
					    g_strdup(path), dbus_op);
			pthread_mutex_unlock(&svc->lock);

			g_dbus_method_invocation_return_value(invocation,
				g_variant_new("(o)", path));
			return;
		}
	}

	g_dbus_method_invocation_return_dbus_error(invocation,
		"org.freedesktop.DBus.Error.UnknownMethod",
		"Unknown method");
}

static const GDBusInterfaceVTable interface_vtable = {
	.method_call = handle_method_call,
	.get_property = NULL,
	.set_property = NULL,
};

/* ================================================================ */
/* Service Lifecycle                                                */
/* ================================================================ */

static void on_bus_acquired(GDBusConnection *connection,
			    const gchar *name, gpointer user_data)
{
	struct gf_dbus_service *svc = user_data;
	GError *error = NULL;

	svc->connection = g_object_ref(connection);

	svc->registration_id = g_dbus_connection_register_object(
		connection, GF_DBUS_SERVICE_PATH,
		svc->node_info->interfaces[0],
		&interface_vtable, svc, NULL, &error);
	if (svc->registration_id == 0) {
		fprintf(stderr, "[dbus] Failed to register object: %s\n",
			error ? error->message : "unknown");
		if (error)
			g_error_free(error);
		return;
	}

	/* Also register at device path */
	g_dbus_connection_register_object(connection, GF_DBUS_DEVICE_PATH,
		svc->node_info->interfaces[0], &interface_vtable,
		svc, NULL, NULL);
	g_dbus_connection_register_object(connection,
		GF_DBUS_TEMPLATE_STORE_PATH,
		svc->node_info->interfaces[0], &interface_vtable,
		svc, NULL, NULL);
	g_dbus_connection_register_object(connection,
		GF_DBUS_IDENTIFIER_PATH,
		svc->node_info->interfaces[0], &interface_vtable,
		svc, NULL, NULL);

	fprintf(stderr, "[dbus] Service acquired: %s\n", name);
}

static void on_name_acquired(GDBusConnection *connection,
			     const gchar *name, gpointer user_data)
{
	fprintf(stderr, "[dbus] Name acquired: %s\n", name);
}

static void on_name_lost(GDBusConnection *connection,
			 const gchar *name, gpointer user_data)
{
	struct gf_dbus_service *svc = user_data;
	fprintf(stderr, "[dbus] Name lost: %s\n", name);
	if (svc->loop)
		g_main_loop_quit(svc->loop);
}

struct gf_dbus_service *gf_dbus_service_new(struct gf_device *dev)
{
	struct gf_dbus_service *svc;
	GError *error = NULL;

	svc = calloc(1, sizeof(*svc));
	if (!svc)
		return NULL;

	svc->dev = dev;
	svc->operations = g_hash_table_new_full(g_str_hash, g_str_equal,
						 g_free, free);
	pthread_mutex_init(&svc->lock, NULL);

	svc->node_info = g_dbus_node_info_new_for_xml(introspection_xml, &error);
	if (!svc->node_info) {
		fprintf(stderr, "[dbus] Failed to parse introspection XML: %s\n",
			error ? error->message : "unknown");
		if (error)
			g_error_free(error);
		free(svc);
		return NULL;
	}

	svc->loop = g_main_loop_new(NULL, FALSE);

	svc->owner_id = g_bus_own_name(G_BUS_TYPE_SYSTEM,
		GF_DBUS_SERVICE_NAME,
		G_BUS_NAME_OWNER_FLAGS_NONE,
		on_bus_acquired,
		on_name_acquired,
		on_name_lost,
		svc, NULL);

	fprintf(stderr, "[dbus] Service created\n");
	return svc;
}

void gf_dbus_service_free(struct gf_dbus_service *svc)
{
	if (!svc)
		return;

	if (svc->owner_id)
		g_bus_unown_name(svc->owner_id);
	if (svc->connection)
		g_object_unref(svc->connection);
	if (svc->node_info)
		g_dbus_node_info_unref(svc->node_info);
	if (svc->loop)
		g_main_loop_unref(svc->loop);
	if (svc->operations)
		g_hash_table_destroy(svc->operations);

	pthread_mutex_destroy(&svc->lock);
	free(svc);
}

void gf_dbus_service_run(struct gf_dbus_service *svc)
{
	if (svc && svc->loop)
		g_main_loop_run(svc->loop);
}

void gf_dbus_service_quit(struct gf_dbus_service *svc)
{
	if (svc && svc->loop)
		g_main_loop_quit(svc->loop);
}
