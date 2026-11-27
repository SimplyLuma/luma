/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * The D-Bus face of the backend: org.projectluma.Cast1.Backend on
 * org.projectluma.Cast1.Backend.Miracast, one BackendSession object per cast.
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include "lc-service.h"

#include "lc-backend.h"
#include "lc-dbus.h"

#define BUS_NAME     "org.projectluma.Cast1.Backend.Miracast"
#define OBJECT_PATH  "/org/projectluma/Cast1/Backend"
#define CORE_NAME    "org.projectluma.Cast1"
#define IDLE_EXIT_S  30

typedef struct
{
  GMainLoop       *loop;
  GDBusConnection *connection;
  LcBackend       *backend;
  LcDBusBackend   *skeleton;
  gchar           *core_owner;
  guint            core_watch_id;
  guint            idle_id;
  guint            session_serial;
  gboolean         allow_any_caller;
  gint             exit_status;
} LcService;

typedef struct
{
  LcService            *service;
  LcSession            *session;
  LcDBusBackendSession *skeleton;
  gchar                *path;
} LcExportedSession;

static void schedule_idle_check (LcService *service);

static gboolean
check_caller (LcService *service, GDBusMethodInvocation *invocation)
{
  const gchar *sender = g_dbus_method_invocation_get_sender (invocation);

  if (service->allow_any_caller)
    return TRUE;
  if (service->core_owner && g_strcmp0 (sender, service->core_owner) == 0)
    return TRUE;

  g_warning ("rejecting a call from %s: only the luma-cast core (%s) may use this backend",
             sender, service->core_owner ? service->core_owner : "not running");
  g_dbus_method_invocation_return_error (invocation, LC_ERROR, LC_ERROR_ACCESS_DENIED,
                                         "only the luma-cast core may call this backend");
  return FALSE;
}

static void
core_appeared_cb (GDBusConnection *connection, const gchar *name, const gchar *owner, gpointer user_data)
{
  LcService *service = user_data;

  g_free (service->core_owner);
  service->core_owner = g_strdup (owner);
  g_debug ("luma-cast core is %s", owner);
}

static void
core_vanished_cb (GDBusConnection *connection, const gchar *name, gpointer user_data)
{
  LcService *service = user_data;

  g_clear_pointer (&service->core_owner, g_free);
}

/* Sessions ***************************************************************/

static void
exported_session_free (LcExportedSession *es)
{
  g_signal_handlers_disconnect_by_data (es->session, es);
  g_dbus_interface_skeleton_unexport (G_DBUS_INTERFACE_SKELETON (es->skeleton));
  g_clear_object (&es->skeleton);
  g_clear_object (&es->session);
  g_free (es->path);
  g_free (es);
}

static gboolean
unexport_later_cb (gpointer user_data)
{
  LcExportedSession *es = user_data;
  LcService *service = es->service;

  exported_session_free (es);
  schedule_idle_check (service);
  return G_SOURCE_REMOVE;
}

static void
session_state_cb (LcExportedSession *es, const gchar *state, LcSession *session)
{
  lc_dbus_backend_session_set_state (es->skeleton, state);
}

static void
session_connected_cb (LcExportedSession *es, GVariant *receiver, LcSession *session)
{
  lc_dbus_backend_session_set_receiver (es->skeleton, receiver);
  lc_dbus_backend_session_emit_connected (es->skeleton, receiver);
}

static void
session_auth_requested_cb (LcExportedSession *es, const gchar *id, const gchar *kind, GVariant *details, LcSession *session)
{
  lc_dbus_backend_session_emit_auth_requested (es->skeleton, id, kind, details);
}

static void
session_auth_cancelled_cb (LcExportedSession *es, const gchar *id, const gchar *reason, LcSession *session)
{
  lc_dbus_backend_session_emit_auth_cancelled (es->skeleton, id, reason);
}

static void
session_keyframe_cb (LcExportedSession *es, LcSession *session)
{
  lc_dbus_backend_session_emit_keyframe_requested (es->skeleton);
}

static void
session_stats_cb (LcExportedSession *es, GVariant *stats, LcSession *session)
{
  lc_dbus_backend_session_emit_stats (es->skeleton, stats);
}

static void
session_ended_cb (LcExportedSession *es, const gchar *code, const gchar *message, LcSession *session)
{
  lc_dbus_backend_session_set_state (es->skeleton, "ended");
  lc_dbus_backend_session_emit_ended (es->skeleton, code, message);
  /* "The object may be removed afterwards." */
  g_timeout_add_seconds (5, unexport_later_cb, es);
}

static gboolean
handle_start_stream (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation,
                     GUnixFDList *fd_list, GVariant *stream, LcExportedSession *es)
{
  g_autoptr(GError) error = NULL;

  if (!check_caller (es->service, invocation))
    return TRUE;
  if (!lc_session_start_stream (es->session, stream, fd_list, &error))
    g_dbus_method_invocation_return_gerror (invocation, error);
  else
    lc_dbus_backend_session_complete_start_stream (skeleton, invocation, NULL);
  return TRUE;
}

static gboolean
handle_update_stream (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation,
                      GVariant *stream, LcExportedSession *es)
{
  g_autoptr(GError) error = NULL;

  if (!check_caller (es->service, invocation))
    return TRUE;
  if (!lc_session_update_stream (es->session, stream, &error))
    g_dbus_method_invocation_return_gerror (invocation, error);
  else
    lc_dbus_backend_session_complete_update_stream (skeleton, invocation);
  return TRUE;
}

static gboolean
handle_submit_auth (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation,
                    const gchar *prompt_id, GVariant *response, LcExportedSession *es)
{
  g_autoptr(GError) error = NULL;

  if (!check_caller (es->service, invocation))
    return TRUE;
  if (!lc_session_submit_auth (es->session, prompt_id, response, &error))
    g_dbus_method_invocation_return_gerror (invocation, error);
  else
    lc_dbus_backend_session_complete_submit_auth (skeleton, invocation);
  return TRUE;
}

static gboolean
handle_load_media (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation,
                   GVariant *media, LcExportedSession *es)
{
  if (!check_caller (es->service, invocation))
    return TRUE;
  g_dbus_method_invocation_return_error (invocation, LC_ERROR, LC_ERROR_UNAVAILABLE,
                                         "Miracast receivers cannot play a media URL");
  return TRUE;
}

static gboolean
handle_media_control (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation,
                      const gchar *action, GVariant *arguments, LcExportedSession *es)
{
  if (!check_caller (es->service, invocation))
    return TRUE;
  g_dbus_method_invocation_return_error (invocation, LC_ERROR, LC_ERROR_UNAVAILABLE,
                                         "Miracast receivers cannot play a media URL");
  return TRUE;
}

static gboolean
handle_stop (LcDBusBackendSession *skeleton, GDBusMethodInvocation *invocation, LcExportedSession *es)
{
  if (!check_caller (es->service, invocation))
    return TRUE;
  /* Reply first: Stop must return within 500 ms. */
  lc_dbus_backend_session_complete_stop (skeleton, invocation);
  lc_session_stop (es->session);
  return TRUE;
}

/* Backend ****************************************************************/

static gboolean
handle_start_discovery (LcDBusBackend *skeleton, GDBusMethodInvocation *invocation,
                        GVariant *options, LcService *service)
{
  gboolean wifi_direct = TRUE, active = TRUE;

  if (!check_caller (service, invocation))
    return TRUE;
  g_variant_lookup (options, "wifi-direct", "b", &wifi_direct);
  g_variant_lookup (options, "active", "b", &active);
  lc_dbus_backend_complete_start_discovery (skeleton, invocation);
  lc_backend_start_discovery (service->backend, wifi_direct, active);
  return TRUE;
}

static gboolean
handle_stop_discovery (LcDBusBackend *skeleton, GDBusMethodInvocation *invocation, LcService *service)
{
  if (!check_caller (service, invocation))
    return TRUE;
  lc_backend_stop_discovery (service->backend);
  lc_dbus_backend_complete_stop_discovery (skeleton, invocation);
  schedule_idle_check (service);
  return TRUE;
}

static gboolean
handle_get_endpoints (LcDBusBackend *skeleton, GDBusMethodInvocation *invocation, LcService *service)
{
  if (!check_caller (service, invocation))
    return TRUE;
  lc_dbus_backend_complete_get_endpoints (skeleton, invocation, lc_backend_get_endpoints (service->backend));
  return TRUE;
}

static gboolean
handle_connect (LcDBusBackend *skeleton, GDBusMethodInvocation *invocation,
                const gchar *endpoint_id, GVariant *options, LcService *service)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(GError) export_error = NULL;
  LcConnectOptions opts;
  LcExportedSession *es;
  LcSession *session;

  if (!check_caller (service, invocation))
    return TRUE;

  lc_connect_options_from_variant (&opts, options);
  session = lc_backend_connect (service->backend, endpoint_id, &opts, &error);
  lc_connect_options_clear (&opts);
  if (!session)
    {
      g_dbus_method_invocation_return_gerror (invocation, error);
      return TRUE;
    }

  es = g_new0 (LcExportedSession, 1);
  es->service = service;
  es->session = session;
  es->path = g_strdup_printf (OBJECT_PATH "/sessions/%u", ++service->session_serial);
  es->skeleton = lc_dbus_backend_session_skeleton_new ();
  lc_dbus_backend_session_set_endpoint (es->skeleton, endpoint_id);
  lc_dbus_backend_session_set_state (es->skeleton, "connecting");
  lc_dbus_backend_session_set_receiver (es->skeleton, g_variant_new_array (G_VARIANT_TYPE ("{sv}"), NULL, 0));

  g_signal_connect (es->skeleton, "handle-start-stream", G_CALLBACK (handle_start_stream), es);
  g_signal_connect (es->skeleton, "handle-update-stream", G_CALLBACK (handle_update_stream), es);
  g_signal_connect (es->skeleton, "handle-submit-auth", G_CALLBACK (handle_submit_auth), es);
  g_signal_connect (es->skeleton, "handle-load-media", G_CALLBACK (handle_load_media), es);
  g_signal_connect (es->skeleton, "handle-media-control", G_CALLBACK (handle_media_control), es);
  g_signal_connect (es->skeleton, "handle-stop", G_CALLBACK (handle_stop), es);

  g_signal_connect_swapped (session, "state-changed", G_CALLBACK (session_state_cb), es);
  g_signal_connect_swapped (session, "connected", G_CALLBACK (session_connected_cb), es);
  g_signal_connect_swapped (session, "auth-requested", G_CALLBACK (session_auth_requested_cb), es);
  g_signal_connect_swapped (session, "auth-cancelled", G_CALLBACK (session_auth_cancelled_cb), es);
  g_signal_connect_swapped (session, "keyframe-requested", G_CALLBACK (session_keyframe_cb), es);
  g_signal_connect_swapped (session, "stats", G_CALLBACK (session_stats_cb), es);
  g_signal_connect_swapped (session, "ended", G_CALLBACK (session_ended_cb), es);

  if (!g_dbus_interface_skeleton_export (G_DBUS_INTERFACE_SKELETON (es->skeleton), service->connection,
                                         es->path, &export_error))
    {
      g_dbus_method_invocation_return_gerror (invocation, export_error);
      lc_session_stop (session);
      return TRUE;
    }

  /* Reply with the path first, then start: signals follow the reply. */
  lc_dbus_backend_complete_connect (skeleton, invocation, es->path);
  lc_session_connect (session);
  return TRUE;
}

static gboolean
handle_forget_endpoint (LcDBusBackend *skeleton, GDBusMethodInvocation *invocation,
                        const gchar *endpoint_id, LcService *service)
{
  if (!check_caller (service, invocation))
    return TRUE;
  /* Nothing is stored: Wi-Fi Direct groups are volatile and codes are never kept. */
  lc_dbus_backend_complete_forget_endpoint (skeleton, invocation);
  return TRUE;
}

static void
endpoint_added_cb (LcService *service, const gchar *id, GVariant *info, LcBackend *backend)
{
  lc_dbus_backend_emit_endpoint_added (service->skeleton, id, info);
}

static void
endpoint_changed_cb (LcService *service, const gchar *id, GVariant *info, LcBackend *backend)
{
  lc_dbus_backend_emit_endpoint_changed (service->skeleton, id, info);
}

static void
endpoint_removed_cb (LcService *service, const gchar *id, LcBackend *backend)
{
  lc_dbus_backend_emit_endpoint_removed (service->skeleton, id);
}

static void
availability_cb (LcService *service, LcBackend *backend)
{
  const gchar *reason = "";
  gboolean available = lc_backend_get_available (backend, &reason);

  lc_dbus_backend_set_available (service->skeleton, available);
  lc_dbus_backend_set_unavailable_reason (service->skeleton, reason);
  /* wifi-direct-available lives in Capabilities */
  lc_dbus_backend_set_capabilities (service->skeleton, lc_backend_get_capabilities (backend));
}

static void
discovering_cb (LcService *service, LcBackend *backend)
{
  lc_dbus_backend_set_discovering (service->skeleton, lc_backend_get_discovering (backend));
  schedule_idle_check (service);
}

static void
backend_session_ended_cb (LcService *service, LcSession *session, LcBackend *backend)
{
  schedule_idle_check (service);
}

static gboolean
idle_check_cb (gpointer user_data)
{
  LcService *service = user_data;

  service->idle_id = 0;
  if (lc_backend_is_idle (service->backend))
    {
      g_message ("no discovery and no session for %d seconds; exiting", IDLE_EXIT_S);
      g_main_loop_quit (service->loop);
    }
  return G_SOURCE_REMOVE;
}

static void
schedule_idle_check (LcService *service)
{
  if (g_strcmp0 (g_getenv ("LUMA_CAST_MIRACAST_NO_IDLE_EXIT"), "1") == 0)
    return;
  if (service->idle_id)
    g_source_remove (service->idle_id);
  service->idle_id = 0;
  if (lc_backend_is_idle (service->backend))
    service->idle_id = g_timeout_add_seconds (IDLE_EXIT_S, idle_check_cb, service);
}

static void
bus_acquired_cb (GDBusConnection *connection, const gchar *name, gpointer user_data)
{
  LcService *service = user_data;
  g_autoptr(GError) error = NULL;
  const gchar *protocols[] = { "miracast", "ms-mice", NULL };
  const gchar *reason = "";

  service->connection = g_object_ref (connection);
  service->skeleton = lc_dbus_backend_skeleton_new ();
  lc_dbus_backend_set_version (service->skeleton, 1);
  lc_dbus_backend_set_protocols (service->skeleton, protocols);
  lc_dbus_backend_set_capabilities (service->skeleton, lc_backend_get_capabilities (service->backend));
  lc_dbus_backend_set_discovering (service->skeleton, FALSE);
  lc_dbus_backend_set_available (service->skeleton, lc_backend_get_available (service->backend, &reason));
  lc_dbus_backend_set_unavailable_reason (service->skeleton, reason);

  g_signal_connect (service->skeleton, "handle-start-discovery", G_CALLBACK (handle_start_discovery), service);
  g_signal_connect (service->skeleton, "handle-stop-discovery", G_CALLBACK (handle_stop_discovery), service);
  g_signal_connect (service->skeleton, "handle-get-endpoints", G_CALLBACK (handle_get_endpoints), service);
  g_signal_connect (service->skeleton, "handle-connect", G_CALLBACK (handle_connect), service);
  g_signal_connect (service->skeleton, "handle-forget-endpoint", G_CALLBACK (handle_forget_endpoint), service);

  g_signal_connect_swapped (service->backend, "endpoint-added", G_CALLBACK (endpoint_added_cb), service);
  g_signal_connect_swapped (service->backend, "endpoint-changed", G_CALLBACK (endpoint_changed_cb), service);
  g_signal_connect_swapped (service->backend, "endpoint-removed", G_CALLBACK (endpoint_removed_cb), service);
  g_signal_connect_swapped (service->backend, "availability-changed", G_CALLBACK (availability_cb), service);
  g_signal_connect_swapped (service->backend, "discovering-changed", G_CALLBACK (discovering_cb), service);
  g_signal_connect_swapped (service->backend, "session-ended", G_CALLBACK (backend_session_ended_cb), service);

  if (!g_dbus_interface_skeleton_export (G_DBUS_INTERFACE_SKELETON (service->skeleton), connection, OBJECT_PATH, &error))
    {
      g_critical ("could not export %s: %s", OBJECT_PATH, error->message);
      service->exit_status = 1;
      g_main_loop_quit (service->loop);
      return;
    }

  service->core_watch_id = g_bus_watch_name_on_connection (connection, CORE_NAME, G_BUS_NAME_WATCHER_FLAGS_NONE,
                                                           core_appeared_cb, core_vanished_cb, service, NULL);
}

static void
name_acquired_cb (GDBusConnection *connection, const gchar *name, gpointer user_data)
{
  g_message ("serving %s", name);
  schedule_idle_check (user_data);
}

static void
name_lost_cb (GDBusConnection *connection, const gchar *name, gpointer user_data)
{
  LcService *service = user_data;

  g_warning ("could not own %s (another instance, or no session bus)", name);
  service->exit_status = 1;
  g_main_loop_quit (service->loop);
}

static gboolean
signal_quit_cb (gpointer user_data)
{
  LcService *service = user_data;

  g_message ("terminating");
  g_main_loop_quit (service->loop);
  return G_SOURCE_REMOVE;
}

int
lc_service_run (void)
{
  LcService service = { 0 };
  guint owner_id;

  service.loop = g_main_loop_new (NULL, FALSE);
  service.backend = lc_backend_new ();
  service.allow_any_caller = g_strcmp0 (g_getenv ("LUMA_CAST_MIRACAST_ALLOW_ANY_CALLER"), "1") == 0;
  if (service.allow_any_caller)
    g_warning ("LUMA_CAST_MIRACAST_ALLOW_ANY_CALLER=1: accepting calls from any process (testing only)");

  owner_id = g_bus_own_name (G_BUS_TYPE_SESSION, BUS_NAME, G_BUS_NAME_OWNER_FLAGS_DO_NOT_QUEUE,
                             bus_acquired_cb, name_acquired_cb, name_lost_cb, &service, NULL);

  g_unix_signal_add (SIGTERM, signal_quit_cb, &service);
  g_unix_signal_add (SIGINT, signal_quit_cb, &service);

  g_main_loop_run (service.loop);

  g_bus_unown_name (owner_id);
  if (service.core_watch_id)
    g_bus_unwatch_name (service.core_watch_id);
  g_clear_object (&service.backend);
  g_clear_object (&service.skeleton);
  g_clear_object (&service.connection);
  g_free (service.core_owner);
  g_main_loop_unref (service.loop);

  return service.exit_status;
}
