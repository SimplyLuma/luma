/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * Command-line use without the luma-cast core, for testing receivers:
 * JSON lines on stdout, diagnostics on stderr.
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include "lc-cli.h"

#include <errno.h>
#include <signal.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/types.h>
#include <sys/un.h>
#include <unistd.h>
#include <glib-unix.h>
#include <gio/gunixfdlist.h>
#include <gio/gunixinputstream.h>
#include <json-glib/json-glib.h>

#include "lc-backend.h"

typedef struct
{
  LcCliOptions  *opts;
  GMainLoop     *loop;
  LcBackend     *backend;
  LcSession     *session;
  gint           exit_status;

  /* --cast */
  GSocketService *listener;
  gint            source_fd;
  pid_t           source_pid;
  gboolean        connected;
  gboolean        started;
  guint           stop_timer_id;
  guint           discover_timeout_id;
  GDataInputStream *stdin_lines;
  gchar          *prompt_id;
} LcCli;

static void
emit_json (const gchar *event, const gchar *first_key, ...)
{
  g_autoptr(JsonBuilder) builder = json_builder_new ();
  g_autoptr(JsonGenerator) gen = json_generator_new ();
  g_autoptr(JsonNode) root = NULL;
  g_autofree gchar *text = NULL;
  const gchar *key;
  va_list ap;

  json_builder_begin_object (builder);
  json_builder_set_member_name (builder, "event");
  json_builder_add_string_value (builder, event);

  va_start (ap, first_key);
  for (key = first_key; key; key = va_arg (ap, const gchar *))
    {
      GVariant *value = va_arg (ap, GVariant *);
      g_autoptr(GVariant) owned = g_variant_ref_sink (value);

      json_builder_set_member_name (builder, key);
      json_builder_add_value (builder, json_gvariant_serialize (owned));
    }
  va_end (ap);

  json_builder_end_object (builder);
  root = json_builder_get_root (builder);
  json_generator_set_root (gen, root);
  text = json_generator_to_data (gen, NULL);
  g_print ("%s\n", text);
}

/* --list *****************************************************************/

static void
list_added_cb (LcCli *cli, const gchar *id, GVariant *info, LcBackend *backend)
{
  emit_json ("endpoint-added", "id", g_variant_new_string (id), "info", info, NULL);
}

static void
list_changed_cb (LcCli *cli, const gchar *id, GVariant *info, LcBackend *backend)
{
  emit_json ("endpoint-changed", "id", g_variant_new_string (id), "info", info, NULL);
}

static void
list_removed_cb (LcCli *cli, const gchar *id, LcBackend *backend)
{
  emit_json ("endpoint-removed", "id", g_variant_new_string (id), NULL);
}

static void
availability_cb (LcCli *cli, LcBackend *backend)
{
  const gchar *reason = "";
  gboolean available = lc_backend_get_available (backend, &reason);

  emit_json ("availability", "available", g_variant_new_boolean (available),
             "reason", g_variant_new_string (reason), NULL);
}

static gboolean
quit_cb (gpointer user_data)
{
  LcCli *cli = user_data;

  g_main_loop_quit (cli->loop);
  return G_SOURCE_REMOVE;
}

/* --cast *****************************************************************/

static void try_start_stream (LcCli *cli);

static gboolean
parse_size (const gchar *text, guint *w, guint *h)
{
  return text && sscanf (text, "%ux%u", w, h) == 2 && *w >= 320 && *h >= 180;
}

static void
session_state_cb (LcCli *cli, const gchar *state, LcSession *session)
{
  emit_json ("state", "state", g_variant_new_string (state), NULL);
}

static gboolean
stop_timer_cb (gpointer user_data)
{
  LcCli *cli = user_data;

  cli->stop_timer_id = 0;
  emit_json ("stopping", "reason", g_variant_new_string ("--seconds elapsed"), NULL);
  lc_session_stop (cli->session);
  return G_SOURCE_REMOVE;
}

static void
session_connected_cb (LcCli *cli, GVariant *receiver, LcSession *session)
{
  cli->connected = TRUE;
  emit_json ("connected", "receiver", receiver, NULL);
  try_start_stream (cli);
}

static void
stdin_line_cb (GObject *source, GAsyncResult *res, gpointer user_data)
{
  LcCli *cli = user_data;
  g_autoptr(GError) error = NULL;
  g_autofree gchar *line = g_data_input_stream_read_line_finish (G_DATA_INPUT_STREAM (source), res, NULL, &error);
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);

  if (!cli->session || !cli->prompt_id)
    return;

  if (!line || !*g_strstrip (line))
    g_variant_builder_add (&b, "{sv}", "cancel", g_variant_new_boolean (TRUE));
  else
    g_variant_builder_add (&b, "{sv}", "code", g_variant_new_string (line));

  if (!lc_session_submit_auth (cli->session, cli->prompt_id, g_variant_builder_end (&b), &error))
    g_printerr ("luma-cast-miracast: %s\n", error->message);
}

static void
session_auth_requested_cb (LcCli *cli, const gchar *id, const gchar *kind, GVariant *details, LcSession *session)
{
  emit_json ("auth-requested", "prompt", g_variant_new_string (id), "kind", g_variant_new_string (kind),
             "details", details, NULL);
  g_free (cli->prompt_id);
  cli->prompt_id = g_strdup (id);

  if (g_str_equal (kind, "enter"))
    {
      g_printerr ("Type the code the receiver shows and press Enter (empty line cancels): ");
      if (!cli->stdin_lines)
        {
          g_autoptr(GInputStream) in = g_unix_input_stream_new (STDIN_FILENO, FALSE);
          cli->stdin_lines = g_data_input_stream_new (in);
        }
      g_data_input_stream_read_line_async (cli->stdin_lines, G_PRIORITY_DEFAULT, NULL, stdin_line_cb, cli);
    }
  else if (g_str_equal (kind, "show"))
    {
      const gchar *code = "";
      g_variant_lookup (details, "code", "&s", &code);
      g_printerr ("Enter this code on the receiver: %s\n", code);
    }
  else if (g_str_equal (kind, "confirm"))
    {
      g_printerr ("Accept the connection on the receiver.\n");
    }
}

static void
session_auth_cancelled_cb (LcCli *cli, const gchar *id, const gchar *reason, LcSession *session)
{
  emit_json ("auth-cancelled", "prompt", g_variant_new_string (id), "reason", g_variant_new_string (reason), NULL);
}

static void
session_keyframe_cb (LcCli *cli, LcSession *session)
{
  emit_json ("keyframe-requested", NULL);
  if (cli->opts->signal_source && cli->source_pid > 0)
    kill (cli->source_pid, SIGUSR1);
}

static void
session_stats_cb (LcCli *cli, GVariant *stats, LcSession *session)
{
  if (cli->opts->print_stats)
    emit_json ("stats", "stats", stats, NULL);
}

static void
session_ended_cb (LcCli *cli, const gchar *code, const gchar *message, LcSession *session)
{
  emit_json ("ended", "code", g_variant_new_string (code), "message", g_variant_new_string (message), NULL);
  cli->exit_status = *code ? 2 : 0;
  g_timeout_add (500, quit_cb, cli);
}

static gint
connect_pipewire (const gchar *path, GError **error)
{
  struct sockaddr_un addr = { .sun_family = AF_UNIX };
  g_autofree gchar *fallback = NULL;
  gint fd;

  if (!path)
    path = fallback = g_build_filename (g_get_user_runtime_dir (), "pipewire-0", NULL);

  fd = socket (AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
  g_strlcpy (addr.sun_path, path, sizeof addr.sun_path);
  if (fd < 0 || connect (fd, (struct sockaddr *) &addr, sizeof addr) < 0)
    {
      g_set_error (error, G_IO_ERROR, g_io_error_from_errno (errno), "cannot connect to PipeWire at %s: %s",
                   path, g_strerror (errno));
      if (fd >= 0)
        close (fd);
      return -1;
    }
  return fd;
}

static void
try_start_stream (LcCli *cli)
{
  g_autoptr(GError) error = NULL;
  g_autoptr(GUnixFDList) fds = g_unix_fd_list_new ();
  g_auto(GVariantBuilder) stream = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  g_auto(GVariantBuilder) video = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  guint w = 1920, h = 1080;

  if (cli->started || !cli->connected)
    return;
  if (cli->opts->lcf1_socket && cli->source_fd < 0)
    {
      emit_json ("waiting-for-source", "socket", g_variant_new_string (cli->opts->lcf1_socket), NULL);
      return;
    }

  parse_size (cli->opts->size, &w, &h);
  g_variant_builder_add (&video, "{sv}", "codec", g_variant_new_string (cli->opts->lcf1_socket ? "h264" : "raw"));
  g_variant_builder_add (&video, "{sv}", "profile", g_variant_new_string (cli->opts->profile ? cli->opts->profile : "constrained-baseline"));
  g_variant_builder_add (&video, "{sv}", "width", g_variant_new_uint32 (w));
  g_variant_builder_add (&video, "{sv}", "height", g_variant_new_uint32 (h));
  g_variant_builder_add (&video, "{sv}", "framerate-num", g_variant_new_uint32 (cli->opts->fps > 0 ? cli->opts->fps : 30));
  g_variant_builder_add (&video, "{sv}", "framerate-den", g_variant_new_uint32 (1));
  g_variant_builder_add (&stream, "{sv}", "video", g_variant_builder_end (&video));

  if (cli->opts->audio)
    {
      g_auto(GVariantBuilder) audio = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      g_variant_builder_add (&audio, "{sv}", "codec", g_variant_new_string (cli->opts->audio));
      g_variant_builder_add (&audio, "{sv}", "rate", g_variant_new_uint32 (48000));
      g_variant_builder_add (&audio, "{sv}", "channels", g_variant_new_uint32 (2));
      g_variant_builder_add (&stream, "{sv}", "audio", g_variant_builder_end (&audio));
    }

  if (cli->opts->lcf1_socket)
    {
      g_variant_builder_add (&stream, "{sv}", "transport", g_variant_new_string ("fd"));
      g_variant_builder_add (&stream, "{sv}", "fd", g_variant_new_handle (g_unix_fd_list_append (fds, cli->source_fd, NULL)));
    }
  else
    {
      gint pw = connect_pipewire (cli->opts->pipewire_remote, &error);

      if (pw < 0)
        {
          emit_json ("error", "message", g_variant_new_string (error->message), NULL);
          lc_session_stop (cli->session);
          return;
        }
      g_variant_builder_add (&stream, "{sv}", "transport", g_variant_new_string ("pipewire"));
      g_variant_builder_add (&stream, "{sv}", "pipewire-fd", g_variant_new_handle (g_unix_fd_list_append (fds, pw, NULL)));
      g_variant_builder_add (&stream, "{sv}", "pipewire-video-node", g_variant_new_uint32 (cli->opts->pipewire_node));
      if (cli->opts->pipewire_audio_node > 0)
        g_variant_builder_add (&stream, "{sv}", "pipewire-audio-node", g_variant_new_uint32 (cli->opts->pipewire_audio_node));
      close (pw);
    }

  cli->started = TRUE;
  if (!lc_session_start_stream (cli->session, g_variant_builder_end (&stream), fds, &error))
    {
      emit_json ("error", "message", g_variant_new_string (error->message), NULL);
      lc_session_stop (cli->session);
      return;
    }
  emit_json ("stream-started", "size", g_variant_new_printf ("%ux%u@%d", w, h, cli->opts->fps > 0 ? cli->opts->fps : 30), NULL);

  if (cli->opts->seconds > 0)
    cli->stop_timer_id = g_timeout_add_seconds (cli->opts->seconds, stop_timer_cb, cli);
}

static gboolean
source_incoming_cb (GSocketService *service, GSocketConnection *connection, GObject *source_object, gpointer user_data)
{
  LcCli *cli = user_data;
  GSocket *socket = g_socket_connection_get_socket (connection);
  g_autoptr(GCredentials) creds = g_socket_get_credentials (socket, NULL);

  if (cli->source_fd >= 0)
    {
      g_printerr ("luma-cast-miracast: ignoring a second source connection\n");
      return FALSE;
    }

  cli->source_fd = dup (g_socket_get_fd (socket));
  if (creds)
    cli->source_pid = g_credentials_get_unix_pid (creds, NULL);
  emit_json ("source-connected", "pid", g_variant_new_int32 (cli->source_pid), NULL);
  g_socket_service_stop (service);
  try_start_stream (cli);
  return FALSE;
}

static void
cast_endpoint_found (LcCli *cli)
{
  g_autoptr(GError) error = NULL;
  LcConnectOptions options = { 0 };

  if (cli->session)
    return;
  g_clear_handle_id (&cli->discover_timeout_id, g_source_remove);

  options.purpose = g_strdup ("stream");
  options.sender_name = g_strdup (cli->opts->sender_name);
  options.want_audio = cli->opts->audio != NULL;
  if (!lc_pin_mode_from_string (cli->opts->pin_mode, &options.pin_mode))
    options.pin_mode = LC_PIN_MODE_AUTO;

  cli->session = lc_backend_connect (cli->backend, cli->opts->cast, &options, &error);
  lc_connect_options_clear (&options);
  if (!cli->session)
    {
      emit_json ("error", "message", g_variant_new_string (error->message), NULL);
      cli->exit_status = 1;
      g_main_loop_quit (cli->loop);
      return;
    }

  g_signal_connect_swapped (cli->session, "state-changed", G_CALLBACK (session_state_cb), cli);
  g_signal_connect_swapped (cli->session, "connected", G_CALLBACK (session_connected_cb), cli);
  g_signal_connect_swapped (cli->session, "auth-requested", G_CALLBACK (session_auth_requested_cb), cli);
  g_signal_connect_swapped (cli->session, "auth-cancelled", G_CALLBACK (session_auth_cancelled_cb), cli);
  g_signal_connect_swapped (cli->session, "keyframe-requested", G_CALLBACK (session_keyframe_cb), cli);
  g_signal_connect_swapped (cli->session, "stats", G_CALLBACK (session_stats_cb), cli);
  g_signal_connect_swapped (cli->session, "ended", G_CALLBACK (session_ended_cb), cli);

  emit_json ("connecting", "id", g_variant_new_string (cli->opts->cast), NULL);
  lc_session_connect (cli->session);
}

static void
cast_added_cb (LcCli *cli, const gchar *id, GVariant *info, LcBackend *backend)
{
  emit_json ("endpoint-added", "id", g_variant_new_string (id), "info", info, NULL);
  if (g_str_equal (id, cli->opts->cast))
    cast_endpoint_found (cli);
}

static gboolean
discover_timeout_cb (gpointer user_data)
{
  LcCli *cli = user_data;

  cli->discover_timeout_id = 0;
  emit_json ("error", "message", g_variant_new_printf ("endpoint %s was not found", cli->opts->cast), NULL);
  cli->exit_status = 1;
  g_main_loop_quit (cli->loop);
  return G_SOURCE_REMOVE;
}

static gboolean
signal_cb (gpointer user_data)
{
  LcCli *cli = user_data;

  if (cli->session && !lc_session_is_ended (cli->session))
    lc_session_stop (cli->session);
  else
    g_main_loop_quit (cli->loop);
  return G_SOURCE_CONTINUE;
}

int
lc_cli_run (LcCliOptions *opts)
{
  LcCli cli = { .opts = opts, .source_fd = -1, .source_pid = -1 };

  cli.loop = g_main_loop_new (NULL, FALSE);

  if (opts->cast && !opts->lcf1_socket && opts->pipewire_node == 0)
    {
      g_printerr ("luma-cast-miracast: --cast needs --lcf1-socket PATH or --pipewire-node SERIAL\n");
      return 1;
    }

  if (opts->lcf1_socket)
    {
      g_autoptr(GError) error = NULL;
      g_autoptr(GSocketAddress) address = NULL;

      unlink (opts->lcf1_socket);
      cli.listener = g_socket_service_new ();
      address = g_unix_socket_address_new (opts->lcf1_socket);
      if (!g_socket_listener_add_address (G_SOCKET_LISTENER (cli.listener), address, G_SOCKET_TYPE_STREAM,
                                          G_SOCKET_PROTOCOL_DEFAULT, NULL, NULL, &error))
        {
          g_printerr ("luma-cast-miracast: cannot listen on %s: %s\n", opts->lcf1_socket, error->message);
          return 1;
        }
      g_signal_connect (cli.listener, "incoming", G_CALLBACK (source_incoming_cb), &cli);
      g_socket_service_start (cli.listener);
      emit_json ("listening", "socket", g_variant_new_string (opts->lcf1_socket), NULL);
    }

  cli.backend = lc_backend_new ();
  g_signal_connect_swapped (cli.backend, "availability-changed", G_CALLBACK (availability_cb), &cli);

  if (opts->cast)
    {
      g_signal_connect_swapped (cli.backend, "endpoint-added", G_CALLBACK (cast_added_cb), &cli);
      cli.discover_timeout_id = g_timeout_add_seconds (opts->discover_seconds > 0 ? opts->discover_seconds : 30,
                                                       discover_timeout_cb, &cli);
    }
  else
    {
      g_signal_connect_swapped (cli.backend, "endpoint-added", G_CALLBACK (list_added_cb), &cli);
      g_signal_connect_swapped (cli.backend, "endpoint-changed", G_CALLBACK (list_changed_cb), &cli);
      g_signal_connect_swapped (cli.backend, "endpoint-removed", G_CALLBACK (list_removed_cb), &cli);
      g_timeout_add_seconds (opts->seconds > 0 ? opts->seconds : 15, quit_cb, &cli);
    }

  lc_backend_start_discovery (cli.backend, !opts->no_wifi_direct, TRUE);

  g_unix_signal_add (SIGINT, signal_cb, &cli);
  g_unix_signal_add (SIGTERM, signal_cb, &cli);
  g_main_loop_run (cli.loop);

  if (!opts->cast)
    {
      g_autoptr(GVariant) endpoints = g_variant_ref_sink (lc_backend_get_endpoints (cli.backend));
      emit_json ("summary", "endpoints", g_variant_ref (endpoints), NULL);
    }

  if (cli.session)
    {
      g_signal_handlers_disconnect_by_data (cli.session, &cli);
      g_clear_object (&cli.session);
    }
  lc_backend_stop_discovery (cli.backend);
  g_clear_object (&cli.backend);
  if (cli.listener)
    {
      g_socket_service_stop (cli.listener);
      g_clear_object (&cli.listener);
      unlink (opts->lcf1_socket);
    }
  if (cli.source_fd >= 0)
    close (cli.source_fd);
  g_clear_object (&cli.stdin_lines);
  g_free (cli.prompt_id);
  g_main_loop_unref (cli.loop);

  return cli.exit_status;
}
