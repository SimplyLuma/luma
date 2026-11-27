/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#define G_LOG_DOMAIN "LumaCastMiracast"

#include "lc-session.h"

#include <math.h>
#include <string.h>
#include <unistd.h>
#include <gst/gst.h>
#include <gio/gio.h>

#include "gnome-network-displays-config.h"
#include "nd-dummy-wfd-sink.h"
#include "nd-wfd-mice-sink.h"
#include "nd-wfd-p2p-sink.h"
#include "wfd/wfd-client.h"
#include "wfd/wfd-media-factory.h"
#include "wfd/wfd-server.h"

#include "lc-errors.h"
#include "lc-info.h"
#include "lc-lcf1.h"
#include "lc-wps.h"

#define CONNECT_TIMEOUT_P2P_S   90
#define CONNECT_TIMEOUT_RTSP_S  30
#define START_STREAM_TIMEOUT_S  30
#define PLAY_TIMEOUT_S          20
#define CONFIRM_PROMPT_DELAY_MS 2500
#define WATCHDOG_SILENCE_S      70

static const GDBusErrorEntry lc_error_entries[] = {
  { LC_ERROR_NOT_FOUND, "org.projectluma.Cast1.Error.NotFound" },
  { LC_ERROR_UNAVAILABLE, "org.projectluma.Cast1.Error.Unavailable" },
  { LC_ERROR_BUSY, "org.projectluma.Cast1.Error.Busy" },
  { LC_ERROR_INVALID_ARGS, "org.freedesktop.DBus.Error.InvalidArgs" },
  { LC_ERROR_ACCESS_DENIED, "org.freedesktop.DBus.Error.AccessDenied" },
  { LC_ERROR_FAILED, "org.freedesktop.DBus.Error.Failed" },
};

GQuark
lc_error_quark (void)
{
  static gsize quark = 0;

  g_dbus_error_register_error_domain ("lc-error-quark", &quark, lc_error_entries,
                                      G_N_ELEMENTS (lc_error_entries));
  return (GQuark) quark;
}

gboolean
lc_pin_mode_from_string (const gchar *text, LcPinMode *out)
{
  if (!text || g_str_equal (text, "auto"))
    *out = LC_PIN_MODE_AUTO;
  else if (g_str_equal (text, "pbc"))
    *out = LC_PIN_MODE_PBC;
  else if (g_str_equal (text, "enter"))
    *out = LC_PIN_MODE_ENTER;
  else if (g_str_equal (text, "show"))
    *out = LC_PIN_MODE_SHOW;
  else
    return FALSE;
  return TRUE;
}

void
lc_connect_options_clear (LcConnectOptions *options)
{
  g_clear_pointer (&options->purpose, g_free);
  g_clear_pointer (&options->session_id, g_free);
  g_clear_pointer (&options->device_name, g_free);
  g_clear_pointer (&options->sender_name, g_free);
}

void
lc_connect_options_from_variant (LcConnectOptions *options, GVariant *dict)
{
  const gchar *pin_mode = NULL;

  memset (options, 0, sizeof *options);
  options->want_audio = FALSE;
  if (!dict)
    return;
  g_variant_lookup (dict, "purpose", "s", &options->purpose);
  g_variant_lookup (dict, "session-id", "s", &options->session_id);
  g_variant_lookup (dict, "device-name", "s", &options->device_name);
  g_variant_lookup (dict, "sender-name", "s", &options->sender_name);
  g_variant_lookup (dict, "want-audio", "b", &options->want_audio);
  /* Luma extension within version 1: the core's allow-wifi-direct setting */
  {
    gboolean wifi_direct = TRUE;
    if (g_variant_lookup (dict, "wifi-direct", "b", &wifi_direct))
      options->wifi_direct_denied = !wifi_direct;
  }
  /* Luma extension within version 1 (dictionaries may gain keys) */
  if (g_variant_lookup (dict, "wps-method", "&s", &pin_mode))
    lc_pin_mode_from_string (pin_mode, &options->pin_mode);
}

gboolean
lc_nm_supports_wps_pin (void)
{
  g_autoptr(GTypeClass) klass = g_type_class_ref (NM_TYPE_SETTING_WIFI_P2P);

  if (g_getenv ("LUMA_CAST_MIRACAST_ASSUME_NO_WPS_PIN"))
    return FALSE;
  return g_object_class_find_property (G_OBJECT_CLASS (klass), "wps-pin") != NULL;
}

struct _LcSession
{
  GObject          parent_instance;

  gchar           *endpoint_id;
  LcEndpointKind   kind;
  NdSink          *sink;
  NMClient        *nm_client;
  NMDevice        *nm_device;
  LcConnectOptions options;

  const gchar     *state;
  GVariant        *receiver;
  LcPhase          phase;
  gboolean         ended;
  gboolean         stopping;

  /* RTSP */
  WfdServer       *server;
  WfdClient       *client;
  gboolean         teardown_requested;
  GstRTSPMedia    *media;
  gulong           pay_probe_id;
  GstPad          *pay_pad;
  gint64           sent_bytes;          /* atomic via probe thread: guarded by stats_lock */
  GMutex           stats_lock;
  gint64           last_stats_bytes;
  gint64           last_stats_time;

  /* Stream hand-off */
  gchar           *transport;
  LcLcf1Source    *lcf1;
  gint             pipewire_fd;
  guint32          pipewire_video_node;
  guint32          pipewire_audio_node;
  gboolean         have_audio_node;
  WfdStreamFormat  format;
  gchar           *audio_codec;

  /* P2P pairing */
  LcPinMode        pin_mode_used;
  gboolean         pin_supported;
  gboolean         auto_retried;
  gchar            wps_pin[LC_WPS_PIN_LENGTH + 1];
  guint            codes_submitted;
  guint            last_device_reason;
  gboolean         device_failed;
  gboolean         p2p_link_up;
  gboolean         ignore_device_until_prepare;

  /* Prompts */
  guint            prompt_serial;
  gchar           *prompt_id;
  gchar           *prompt_kind;
  LcPinReplyFunc   pin_reply;
  gpointer         pin_reply_data;

  /* Timers */
  guint            connect_timeout_id;
  guint            start_timeout_id;
  guint            play_timeout_id;
  guint            confirm_timeout_id;
  guint            stats_timeout_id;
  guint            error_idle_id;
};

G_DEFINE_TYPE (LcSession, lc_session, G_TYPE_OBJECT)

enum {
  SIGNAL_STATE_CHANGED,
  SIGNAL_CONNECTED,
  SIGNAL_AUTH_REQUESTED,
  SIGNAL_AUTH_CANCELLED,
  SIGNAL_KEYFRAME_REQUESTED,
  SIGNAL_STATS,
  SIGNAL_ENDED,
  N_SIGNALS
};

static guint signals[N_SIGNALS];

static void lc_session_teardown (LcSession *self);
static void sink_state_notify_cb (LcSession *self, GParamSpec *pspec, NdSink *sink);

/* Helpers ****************************************************************/

static void
clear_source (guint *id)
{
  if (*id)
    {
      g_source_remove (*id);
      *id = 0;
    }
}

static void
set_state (LcSession *self, const gchar *state)
{
  if (g_strcmp0 (self->state, state) == 0)
    return;
  g_debug ("session %s: state %s -> %s", self->endpoint_id, self->state, state);
  self->state = state;
  g_signal_emit (self, signals[SIGNAL_STATE_CHANGED], 0, state);
}

static const gchar *
kind_name (LcSession *self)
{
  switch (self->kind)
    {
    case LC_ENDPOINT_P2P: return "miracast";
    case LC_ENDPOINT_MICE: return "ms-mice";
    case LC_ENDPOINT_DIRECT: return "direct";
    default: return "?";
    }
}

static void
close_prompt (LcSession *self, const gchar *reason)
{
  g_autofree gchar *id = NULL;

  if (!self->prompt_id)
    return;

  id = g_steal_pointer (&self->prompt_id);
  g_clear_pointer (&self->prompt_kind, g_free);
  clear_source (&self->confirm_timeout_id);

  if (self->pin_reply)
    {
      LcPinReplyFunc reply = self->pin_reply;
      gpointer data = self->pin_reply_data;

      self->pin_reply = NULL;
      self->pin_reply_data = NULL;
      reply (NULL, data);
    }

  g_signal_emit (self, signals[SIGNAL_AUTH_CANCELLED], 0, id, reason);
  if (!self->ended && g_strcmp0 (self->state, "waiting") == 0)
    set_state (self, self->phase == LC_PHASE_CONNECTING ? "connecting" : "connected");
}

static void
open_prompt (LcSession *self, const gchar *kind, GVariant *details)
{
  g_autoptr(GVariant) owned = g_variant_ref_sink (details);

  if (self->prompt_id)
    close_prompt (self, "receiver");

  self->prompt_id = g_strdup_printf ("prompt-%u", ++self->prompt_serial);
  self->prompt_kind = g_strdup (kind);
  set_state (self, "waiting");
  g_message ("session %s: asking the person (%s)", self->endpoint_id, kind);
  g_signal_emit (self, signals[SIGNAL_AUTH_REQUESTED], 0, self->prompt_id, kind, owned);
}

static void
lc_session_end (LcSession *self, const gchar *code, const gchar *message)
{
  if (self->ended)
    return;

  self->ended = TRUE;
  close_prompt (self, "receiver");
  if (code && *code)
    g_warning ("session %s (%s): ended with %s: %s", self->endpoint_id, kind_name (self), code, message);
  else
    g_message ("session %s (%s): ended cleanly%s%s", self->endpoint_id, kind_name (self),
               message && *message ? ": " : "", message ? message : "");

  set_state (self, "ended");
  lc_session_teardown (self);
  g_signal_emit (self, signals[SIGNAL_ENDED], 0, code ? code : "", message ? message : "");
}

static LcP2PContext
p2p_context (LcSession *self)
{
  LcP2PContext ctx = {
    .phase = self->phase,
    .wifi_enabled = TRUE,
    .wifi_ap_mode = FALSE,
    .pin_method = self->pin_mode_used == LC_PIN_MODE_ENTER || self->pin_mode_used == LC_PIN_MODE_SHOW,
    .codes_submitted = self->codes_submitted,
  };

  if (self->nm_client)
    {
      const GPtrArray *devices = nm_client_get_devices (self->nm_client);

      ctx.wifi_enabled = nm_client_wireless_get_enabled (self->nm_client);
      for (guint i = 0; devices && i < devices->len; i++)
        {
          NMDevice *dev = g_ptr_array_index (devices, i);

          if (NM_IS_DEVICE_WIFI (dev) &&
              nm_device_wifi_get_mode (NM_DEVICE_WIFI (dev)) == NM_802_11_MODE_AP &&
              nm_device_get_state (dev) == NM_DEVICE_STATE_ACTIVATED)
            ctx.wifi_ap_mode = TRUE;
        }
    }

  return ctx;
}

/* Stats ******************************************************************/

static GstPadProbeReturn
pay_probe_cb (GstPad *pad, GstPadProbeInfo *info, gpointer user_data)
{
  LcSession *self = user_data;
  gsize size = 0;

  if (info->type & GST_PAD_PROBE_TYPE_BUFFER)
    size = gst_buffer_get_size (GST_PAD_PROBE_INFO_BUFFER (info));
  else if (info->type & GST_PAD_PROBE_TYPE_BUFFER_LIST)
    size = gst_buffer_list_calculate_size (GST_PAD_PROBE_INFO_BUFFER_LIST (info));

  g_mutex_lock (&self->stats_lock);
  self->sent_bytes += size;
  g_mutex_unlock (&self->stats_lock);

  return GST_PAD_PROBE_OK;
}

static void
read_rtcp_stats (LcSession *self, GVariantBuilder *b)
{
  GstRTSPStream *stream;
  g_autoptr(GObject) rtpsession = NULL;
  g_autoptr(GstStructure) stats = NULL;
  const GValue *sources;

  if (!self->media)
    return;
  stream = gst_rtsp_media_get_stream (self->media, 0);
  if (!stream)
    return;
  rtpsession = gst_rtsp_stream_get_rtpsession (stream);
  if (!rtpsession)
    return;
  g_object_get (rtpsession, "stats", &stats, NULL);
  if (!stats)
    return;

  sources = gst_structure_get_value (stats, "source-stats");
  if (!sources || !G_VALUE_HOLDS (sources, G_TYPE_VALUE_ARRAY))
    return;

  G_GNUC_BEGIN_IGNORE_DEPRECATIONS
  {
    GValueArray *array = g_value_get_boxed (sources);

    for (guint i = 0; array && i < array->n_values; i++)
      {
        const GstStructure *s = g_value_get_boxed (g_value_array_get_nth (array, i));
        gboolean internal = FALSE, have_rb = FALSE;
        guint rtt = 0, fraction_lost = 0, jitter = 0;

        if (!s)
          continue;
        gst_structure_get_boolean (s, "internal", &internal);
        gst_structure_get_boolean (s, "have-rb", &have_rb);
        if (!internal || !have_rb)
          continue;
        gst_structure_get_uint (s, "rb-round-trip", &rtt);
        gst_structure_get_uint (s, "rb-fractionlost", &fraction_lost);
        gst_structure_get_uint (s, "rb-jitter", &jitter);
        g_variant_builder_add (b, "{sv}", "round-trip-ms", g_variant_new_uint32 ((guint32) ((guint64) rtt * 1000 / 65536)));
        g_variant_builder_add (b, "{sv}", "packet-loss", g_variant_new_double (fraction_lost / 256.0));
        g_variant_builder_add (b, "{sv}", "jitter-ms", g_variant_new_uint32 (jitter / 90));
        break;
      }
  }
  G_GNUC_END_IGNORE_DEPRECATIONS
}

static gboolean
stats_timeout_cb (gpointer user_data)
{
  LcSession *self = user_data;
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  gint64 now = g_get_monotonic_time ();
  gint64 bytes;
  guint32 render_latency = 0;

  /* Watchdog: a WFD sink answers the M16 keep-alive every 25 seconds. */
  if (self->client && wfd_client_is_wfd (self->client))
    {
      gint64 last = wfd_client_get_last_response_time (self->client);

      if (last > 0 && now - last > WATCHDOG_SILENCE_S * G_USEC_PER_SEC)
        {
          lc_session_end (self, LC_ENDED_LOST_CONNECTION,
                          "the receiver stopped answering RTSP keep-alive requests");
          return G_SOURCE_REMOVE;
        }
    }

  g_mutex_lock (&self->stats_lock);
  bytes = self->sent_bytes;
  g_mutex_unlock (&self->stats_lock);

  if (self->last_stats_time > 0 && now > self->last_stats_time)
    {
      guint64 bps = (guint64) (bytes - self->last_stats_bytes) * 8 * G_USEC_PER_SEC / (now - self->last_stats_time);
      g_variant_builder_add (&b, "{sv}", "sent-bitrate", g_variant_new_uint32 ((guint32) MIN (bps, G_MAXUINT32)));
    }
  self->last_stats_bytes = bytes;
  self->last_stats_time = now;

  if (self->lcf1)
    {
      LcLcf1Stats st;

      lc_lcf1_source_get_stats (self->lcf1, &st);
      g_variant_builder_add (&b, "{sv}", "frames-dropped", g_variant_new_uint64 (st.frames_dropped));
    }

  read_rtcp_stats (self, &b);

  if (self->receiver && g_variant_lookup (self->receiver, "render-latency-ms", "u", &render_latency))
    g_variant_builder_add (&b, "{sv}", "receiver-latency-ms", g_variant_new_uint32 (render_latency));

  g_signal_emit (self, signals[SIGNAL_STATS], 0, g_variant_builder_end (&b));

  return G_SOURCE_CONTINUE;
}

/* RTSP client ************************************************************/

static gboolean
start_timeout_cb (gpointer user_data)
{
  LcSession *self = user_data;

  self->start_timeout_id = 0;
  lc_session_end (self, LC_ENDED_BACKEND_FAILED,
                  "StartStream was not called within " G_STRINGIFY (START_STREAM_TIMEOUT_S) " seconds of Connected");
  return G_SOURCE_REMOVE;
}

static gboolean
play_timeout_cb (gpointer user_data)
{
  LcSession *self = user_data;

  self->play_timeout_id = 0;
  lc_session_end (self, LC_ENDED_NO_ANSWER,
                  "the receiver accepted the formats but did not start playing (no RTSP PLAY)");
  return G_SOURCE_REMOVE;
}

static gboolean
connect_timeout_cb (gpointer user_data)
{
  LcSession *self = user_data;

  self->connect_timeout_id = 0;

  /* A person is still reading or typing a code; NetworkManager's own
   * timeouts bound that. */
  if (g_strcmp0 (self->state, "waiting") == 0 && self->pin_reply)
    return G_SOURCE_CONTINUE;

  lc_session_end (self, LC_ENDED_NO_ANSWER,
                  self->kind == LC_ENDPOINT_P2P
                  ? "no RTSP connection from the receiver after Wi-Fi Direct pairing started"
                  : "the receiver did not open the RTSP connection to TCP port 7236");
  return G_SOURCE_REMOVE;
}

static gboolean
have_element (const gchar *name)
{
  g_autoptr(GstElementFactory) factory = gst_element_factory_find (name);

  return factory != NULL;
}

static void
client_sink_params_cb (LcSession *self, WfdClient *client)
{
  LcReceiverOptions options = {
    .have_aac_encoder = have_element ("fdkaacenc") || have_element ("avenc_aac") || have_element ("faac"),
  };
  g_autofree gchar *printed = NULL;

  if (self->ended)
    return;

  clear_source (&self->connect_timeout_id);
  g_clear_pointer (&self->receiver, g_variant_unref);
  self->receiver = lc_receiver_from_params (wfd_client_get_params (client), &options);
  self->phase = LC_PHASE_CONNECTED;
  if (self->prompt_id)
    close_prompt (self, "receiver");
  set_state (self, "connected");

  printed = g_variant_print (self->receiver, FALSE);
  g_message ("session %s (%s): receiver capabilities %s", self->endpoint_id, kind_name (self), printed);

  self->start_timeout_id = g_timeout_add_seconds (START_STREAM_TIMEOUT_S, start_timeout_cb, self);
  g_signal_emit (self, signals[SIGNAL_CONNECTED], 0, self->receiver);
}

static void
emit_keyframe_request (LcSession *self, const gchar *why)
{
  if (self->ended)
    return;

  if (g_strcmp0 (self->transport, "fd") == 0)
    {
      g_debug ("session %s: keyframe requested (%s)", self->endpoint_id, why);
      if (self->lcf1)
        lc_lcf1_source_wait_for_keyframe (self->lcf1);
      g_signal_emit (self, signals[SIGNAL_KEYFRAME_REQUESTED], 0);
    }
}

static void
lcf1_event_cb (LcLcf1Event event, const gchar *message, gpointer user_data)
{
  LcSession *self = user_data;

  switch (event)
    {
    case LC_LCF1_EVENT_KEYFRAME_NEEDED:
      if (!self->ended)
        g_signal_emit (self, signals[SIGNAL_KEYFRAME_REQUESTED], 0);
      break;
    case LC_LCF1_EVENT_END_OF_STREAM:
      g_message ("session %s: %s", self->endpoint_id, message);
      break;
    case LC_LCF1_EVENT_ERROR:
      lc_session_end (self, LC_ENDED_BACKEND_FAILED, message);
      break;
    }
}

static void
client_idr_request_cb (LcSession *self, WfdClient *client)
{
  emit_keyframe_request (self, "the receiver sent wfd_idr_request");
}

static void
client_stream_updated_cb (LcSession *self, gboolean accepted, WfdClient *client)
{
  if (!accepted)
    g_warning ("session %s: the receiver did not accept the renegotiated format", self->endpoint_id);
  emit_keyframe_request (self, "format renegotiated");
}

static void
client_play_request_cb (LcSession *self, GstRTSPContext *ctx, GstRTSPClient *client)
{
  if (self->ended)
    return;

  clear_source (&self->play_timeout_id);

  if (ctx && ctx->media && ctx->media != self->media)
    {
      GstRTSPStream *stream;

      if (self->pay_pad && self->pay_probe_id)
        gst_pad_remove_probe (self->pay_pad, self->pay_probe_id);
      g_clear_object (&self->pay_pad);
      self->pay_probe_id = 0;
      g_set_object (&self->media, ctx->media);

      stream = gst_rtsp_media_get_stream (ctx->media, 0);
      if (stream)
        {
          self->pay_pad = gst_rtsp_stream_get_srcpad (stream);
          if (self->pay_pad)
            self->pay_probe_id = gst_pad_add_probe (self->pay_pad,
                                                    GST_PAD_PROBE_TYPE_BUFFER | GST_PAD_PROBE_TYPE_BUFFER_LIST,
                                                    pay_probe_cb, self, NULL);
        }
    }

  if (self->phase != LC_PHASE_STREAMING)
    {
      g_message ("session %s (%s): the receiver is playing", self->endpoint_id, kind_name (self));
      self->phase = LC_PHASE_STREAMING;
      set_state (self, "streaming");
      if (!self->stats_timeout_id)
        self->stats_timeout_id = g_timeout_add_seconds (1, stats_timeout_cb, self);
    }

  emit_keyframe_request (self, "stream start");
}

static void
client_teardown_request_cb (LcSession *self, GstRTSPContext *ctx, GstRTSPClient *client)
{
  self->teardown_requested = TRUE;
}

/* WFD sinks send M8 TEARDOWN to the presentation URL (".../wfd1.0/streamid=0").
 * gst-rtsp-server answers 460 (aggregate operation only) and never emits
 * teardown-request, so a person pressing "disconnect" on the TV would be
 * reported as a lost connection. Any TEARDOWN from the receiver is a clean end. */
static void
client_send_message_cb (LcSession *self, GstRTSPContext *ctx, GstRTSPMessage *message, GstRTSPClient *client)
{
  GstRTSPMethod method;
  const gchar *uri = NULL;
  GstRTSPVersion version;

  if (!ctx || !ctx->request ||
      gst_rtsp_message_get_type (ctx->request) != GST_RTSP_MESSAGE_REQUEST ||
      gst_rtsp_message_parse_request (ctx->request, &method, &uri, &version) != GST_RTSP_OK ||
      method != GST_RTSP_TEARDOWN)
    return;

  if (!self->teardown_requested)
    g_message ("session %s (%s): the receiver sent TEARDOWN for %s", self->endpoint_id, kind_name (self),
               uri ? uri : "(no URI)");
  self->teardown_requested = TRUE;
}

static void
server_client_connected_cb (LcSession *self, GstRTSPClient *client, WfdServer *server)
{
  if (self->client || self->ended)
    return;

  g_message ("session %s (%s): the receiver opened the RTSP connection", self->endpoint_id, kind_name (self));
  self->client = g_object_ref (WFD_CLIENT (client));
  wfd_client_set_wait_for_start (self->client, TRUE);

  g_signal_connect_object (client, "sink-params", G_CALLBACK (client_sink_params_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "idr-request", G_CALLBACK (client_idr_request_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "stream-updated", G_CALLBACK (client_stream_updated_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "play-request", G_CALLBACK (client_play_request_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "teardown-request", G_CALLBACK (client_teardown_request_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (client, "send-message", G_CALLBACK (client_send_message_cb), self, G_CONNECT_SWAPPED);
}

/* Media sources **********************************************************/

static GstElement *
make_pipewire_source (LcSession *self, guint32 serial, const gchar *name)
{
  GstElement *src;
  g_autofree gchar *target = NULL;
  gint fd;

  if (self->pipewire_fd < 0)
    return NULL;

  src = gst_element_factory_make ("pipewiresrc", name);
  if (!src)
    {
      g_warning ("session %s: the GStreamer pipewiresrc element is missing", self->endpoint_id);
      return NULL;
    }

  /* pipewiresrc takes the fd over; each media gets its own duplicate. */
  fd = dup (self->pipewire_fd);
  target = g_strdup_printf ("%u", serial);
  g_object_set (src, "fd", fd, "do-timestamp", TRUE, NULL);
  if (g_object_class_find_property (G_OBJECT_GET_CLASS (src), "target-object"))
    g_object_set (src, "target-object", target, NULL);
  else
    g_object_set (src, "path", target, NULL);

  return src;
}

static GstElement *
sink_create_source_cb (LcSession *self, NdSink *sink)
{
  GstElement *src = NULL;

  if (g_strcmp0 (self->transport, "fd") == 0 && self->lcf1)
    src = lc_lcf1_source_create_video_element (self->lcf1);
  else if (g_strcmp0 (self->transport, "pipewire") == 0)
    src = make_pipewire_source (self, self->pipewire_video_node, "luma-cast-pipewire-video");

  if (!src)
    {
      /* The factory cannot build a pipeline without a source; give it a
       * black test source so the RTSP request fails softly instead of
       * aborting, and end the session. */
      g_warning ("session %s: no stream source when the receiver set up the media", self->endpoint_id);
      src = gst_element_factory_make ("videotestsrc", NULL);
      g_object_set (src, "is-live", TRUE, "pattern", 2 /* black */, NULL);
    }

  return g_object_ref_sink (src);
}

static GstElement *
sink_create_audio_source_cb (LcSession *self, NdSink *sink)
{
  GstElement *src = NULL;

  if (self->format.audio == WFD_STREAM_AUDIO_NONE)
    return NULL;

  if (g_strcmp0 (self->transport, "fd") == 0 && self->lcf1)
    src = lc_lcf1_source_create_audio_element (self->lcf1);
  else if (g_strcmp0 (self->transport, "pipewire") == 0 && self->have_audio_node)
    src = make_pipewire_source (self, self->pipewire_audio_node, "luma-cast-pipewire-audio");

  return src ? g_object_ref_sink (src) : NULL;
}

/* Sink state *************************************************************/

static WfdServer *
sink_get_server (LcSession *self)
{
  switch (self->kind)
    {
    case LC_ENDPOINT_P2P: return nd_wfd_p2p_sink_get_server (ND_WFD_P2P_SINK (self->sink));
    case LC_ENDPOINT_MICE: return nd_wfd_mice_sink_get_server (ND_WFD_MICE_SINK (self->sink));
    case LC_ENDPOINT_DIRECT: return nd_dummy_wfd_sink_get_server (ND_DUMMY_WFD_SINK (self->sink));
    default: return NULL;
    }
}

static gboolean start_p2p (LcSession *self, LcPinMode mode);

static gboolean
sink_error_idle_cb (gpointer user_data)
{
  LcSession *self = user_data;
  g_autoptr(GError) sink_error = NULL;
  g_autofree gchar *message = NULL;
  const gchar *code;

  self->error_idle_id = 0;
  if (self->ended)
    return G_SOURCE_REMOVE;

  if (g_object_class_find_property (G_OBJECT_GET_CLASS (self->sink), "error"))
    g_object_get (self->sink, "error", &sink_error, NULL);

  if (self->kind == LC_ENDPOINT_P2P)
    {
      LcP2PContext ctx = p2p_context (self);

      if (self->device_failed)
        code = lc_error_from_device_reason (self->last_device_reason, &ctx, &message);
      else if (sink_error)
        code = lc_error_from_activation (sink_error, &ctx, &message);
      else
        code = lc_error_from_device_reason (self->last_device_reason, &ctx, &message);

      /* Automatic mode: a receiver that ignores push-button pairing may want
       * a PIN. Try once with the code the receiver shows. */
      if (self->phase == LC_PHASE_CONNECTING && self->options.pin_mode == LC_PIN_MODE_AUTO &&
          self->pin_mode_used == LC_PIN_MODE_PBC && self->pin_supported && !self->auto_retried &&
          (g_str_equal (code, LC_ENDED_NO_ANSWER) || g_str_equal (code, LC_ENDED_DECLINED)))
        {
          g_message ("session %s: push-button pairing failed (%s); retrying with a PIN", self->endpoint_id, message);
          self->auto_retried = TRUE;
          self->device_failed = FALSE;
          self->ignore_device_until_prepare = TRUE;
          nd_sink_stop_stream (self->sink);
          if (start_p2p (self, LC_PIN_MODE_ENTER))
            return G_SOURCE_REMOVE;
        }
    }
  else if (self->kind == LC_ENDPOINT_MICE)
    {
      code = lc_error_from_mice (sink_error, self->phase, &message);
    }
  else
    {
      code = LC_ENDED_BACKEND_FAILED;
      message = g_strdup_printf ("the direct RTSP endpoint failed: %s", sink_error ? sink_error->message : "no details");
    }

  lc_session_end (self, code, message);
  return G_SOURCE_REMOVE;
}

static void
sink_state_notify_cb (LcSession *self, GParamSpec *pspec, NdSink *sink)
{
  NdSinkState state;

  g_object_get (sink, "state", &state, NULL);
  g_debug ("session %s: sink state 0x%x", self->endpoint_id, state);

  if (self->ended)
    return;

  switch (state)
    {
    case ND_SINK_STATE_WAIT_SOCKET:
      {
        WfdServer *server = sink_get_server (self);

        if (server && server != self->server)
          {
            g_set_object (&self->server, server);
            g_signal_connect_object (server, "client-connected",
                                     G_CALLBACK (server_client_connected_cb), self, G_CONNECT_SWAPPED);
          }
        break;
      }

    case ND_SINK_STATE_ERROR:
      /* Let NetworkManager's state change for the same failure arrive first. */
      if (!self->error_idle_id)
        self->error_idle_id = g_idle_add_full (G_PRIORITY_LOW, sink_error_idle_cb, self, NULL);
      break;

    case ND_SINK_STATE_DISCONNECTED:
      if (!self->stopping && !self->error_idle_id && self->client)
        {
          g_autofree gchar *message = NULL;
          const gchar *code;

          if (self->kind == LC_ENDPOINT_P2P && self->device_failed)
            {
              LcP2PContext ctx = p2p_context (self);
              code = lc_error_from_device_reason (self->last_device_reason, &ctx, &message);
            }
          else
            {
              code = lc_error_from_rtsp_closed (self->teardown_requested, self->phase, &message);
            }
          lc_session_end (self, code, message);
        }
      break;

    default:
      break;
    }
}

/* P2P ********************************************************************/

static gboolean
confirm_timeout_cb (gpointer user_data)
{
  LcSession *self = user_data;

  self->confirm_timeout_id = 0;
  if (!self->ended && !self->p2p_link_up && !self->prompt_id)
    open_prompt (self, "confirm", g_variant_new_array (G_VARIANT_TYPE ("{sv}"), NULL, 0));
  return G_SOURCE_REMOVE;
}

static void
device_state_changed_cb (LcSession    *self,
                         guint         new_state,
                         guint         old_state,
                         guint         reason,
                         NMDevice     *device)
{
  g_debug ("session %s: P2P device %s state %u -> %u (reason %u %s)", self->endpoint_id,
           nm_device_get_iface (device), old_state, new_state, reason, lc_nm_reason_to_string (reason));

  if (self->ended)
    return;

  if (self->ignore_device_until_prepare)
    {
      if (new_state < NM_DEVICE_STATE_PREPARE || new_state > NM_DEVICE_STATE_ACTIVATED)
        return;
      self->ignore_device_until_prepare = FALSE;
    }

  switch (new_state)
    {
    case NM_DEVICE_STATE_PREPARE:
    case NM_DEVICE_STATE_CONFIG:
      /* Push-button pairing: the receiver may be asking the person to accept.
       * Only say so when it takes longer than an automatic accept would. */
      if (self->pin_mode_used == LC_PIN_MODE_PBC && !self->confirm_timeout_id && !self->prompt_id)
        self->confirm_timeout_id = g_timeout_add (CONFIRM_PROMPT_DELAY_MS, confirm_timeout_cb, self);
      break;

    case NM_DEVICE_STATE_IP_CONFIG:
    case NM_DEVICE_STATE_IP_CHECK:
    case NM_DEVICE_STATE_SECONDARIES:
    case NM_DEVICE_STATE_ACTIVATED:
      if (!self->p2p_link_up)
        g_message ("session %s: Wi-Fi Direct link formed", self->endpoint_id);
      self->p2p_link_up = TRUE;
      clear_source (&self->confirm_timeout_id);
      if (self->prompt_id && g_strcmp0 (self->prompt_kind, "enter") != 0)
        close_prompt (self, "receiver");
      break;

    case NM_DEVICE_STATE_FAILED:
    case NM_DEVICE_STATE_DISCONNECTED:
    case NM_DEVICE_STATE_UNAVAILABLE:
    case NM_DEVICE_STATE_UNMANAGED:
      if (old_state >= NM_DEVICE_STATE_PREPARE || new_state == NM_DEVICE_STATE_FAILED ||
          new_state <= NM_DEVICE_STATE_UNAVAILABLE)
        {
          self->device_failed = TRUE;
          if (reason != NM_DEVICE_STATE_REASON_NONE || !self->last_device_reason)
            self->last_device_reason = reason;
          clear_source (&self->confirm_timeout_id);
          /* The sink notices the lost active connection and goes to ERROR,
           * but not when activation never produced one. */
          if (!self->error_idle_id && self->phase == LC_PHASE_CONNECTING)
            self->error_idle_id = g_timeout_add (300, sink_error_idle_cb, self);
          else if (!self->error_idle_id && self->phase != LC_PHASE_CONNECTING && !self->stopping)
            self->error_idle_id = g_timeout_add (300, sink_error_idle_cb, self);
        }
      break;

    default:
      break;
    }
}

static gboolean
precheck_p2p (LcSession *self)
{
  NMDeviceState state;
  LcP2PContext ctx = p2p_context (self);

  if (self->options.wifi_direct_denied)
    {
      lc_session_end (self, LC_ENDED_WIFI_DIRECT_DISABLED,
                      "casting to devices that need Wi-Fi Direct is turned off (allow-wifi-direct)");
      return FALSE;
    }

  if (!self->nm_client || !self->nm_device)
    {
      lc_session_end (self, LC_ENDED_WIFI_DIRECT_DISABLED, "NetworkManager or its Wi-Fi P2P device is not available");
      return FALSE;
    }

  if (!ctx.wifi_enabled)
    {
      lc_session_end (self, LC_ENDED_WIFI_DIRECT_DISABLED, "Wi-Fi is turned off");
      return FALSE;
    }

  if (ctx.wifi_ap_mode)
    {
      lc_session_end (self, LC_ENDED_WIFI_DIRECT_BUSY,
                      "the Wi-Fi adapter is running a hotspot, which cannot run beside a Wi-Fi Direct group");
      return FALSE;
    }

  state = nm_device_get_state (self->nm_device);
  if (state <= NM_DEVICE_STATE_UNAVAILABLE)
    {
      lc_session_end (self, LC_ENDED_WIFI_DIRECT_DISABLED, "the Wi-Fi P2P device is unavailable");
      return FALSE;
    }
  if (state >= NM_DEVICE_STATE_PREPARE && state <= NM_DEVICE_STATE_DEACTIVATING)
    {
      NMActiveConnection *ac = nm_device_get_active_connection (self->nm_device);

      lc_session_end (self, LC_ENDED_WIFI_DIRECT_BUSY,
                      ac ? "another Wi-Fi Direct connection is active on this computer"
                         : "the Wi-Fi P2P device is busy");
      return FALSE;
    }

  return TRUE;
}

static gboolean
start_p2p (LcSession *self, LcPinMode mode)
{
  guint wps_method = NM_SETTING_WIRELESS_SECURITY_WPS_METHOD_PBC;

  self->pin_mode_used = mode;
  self->p2p_link_up = FALSE;
  self->device_failed = FALSE;
  self->last_device_reason = 0;
  memset (self->wps_pin, 0, sizeof self->wps_pin);

  if ((mode == LC_PIN_MODE_ENTER || mode == LC_PIN_MODE_SHOW) && !self->pin_supported)
    {
      g_autofree gchar *message = g_strdup_printf (
        "the receiver needs WPS PIN pairing, but NetworkManager %s only supports push-button pairing for Wi-Fi Direct (PIN pairing arrives in NetworkManager 1.60)",
        self->nm_client ? nm_client_get_version (self->nm_client) : "(unknown version)");
      lc_session_end (self, LC_ENDED_BACKEND_FAILED, message);
      return FALSE;
    }

  switch (mode)
    {
    case LC_PIN_MODE_ENTER:
      wps_method = NM_SETTING_WIRELESS_SECURITY_WPS_METHOD_PIN;
      break;
    case LC_PIN_MODE_SHOW:
      /* NM_SETTING_WIRELESS_SECURITY_WPS_METHOD_PIN_DISPLAY, NetworkManager 1.60 */
      wps_method = 0x10;
      if (!lc_wps_pin_generate (self->wps_pin))
        {
          lc_session_end (self, LC_ENDED_BACKEND_FAILED, "could not generate a WPS PIN");
          return FALSE;
        }
      break;
    default:
      break;
    }

  g_object_set (self->sink,
                "wps-method", wps_method,
                "wps-pin", mode == LC_PIN_MODE_SHOW ? self->wps_pin : NULL,
                NULL);

  g_message ("session %s: starting Wi-Fi Direct pairing (%s) on %s", self->endpoint_id,
             mode == LC_PIN_MODE_ENTER ? "PIN shown by the receiver" :
             mode == LC_PIN_MODE_SHOW ? "PIN shown by Luma" : "push-button",
             nm_device_get_iface (self->nm_device));

  nd_sink_start_stream (self->sink);
  /* nd_sink_start_stream() returns a new reference to the sink */
  g_object_unref (self->sink);

  if (mode == LC_PIN_MODE_SHOW && !self->ended)
    {
      g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
      g_variant_builder_add (&b, "{sv}", "code", g_variant_new_string (self->wps_pin));
      open_prompt (self, "show", g_variant_builder_end (&b));
    }

  return TRUE;
}

/* Public API *************************************************************/

LcSession *
lc_session_new (const gchar            *endpoint_id,
                LcEndpointKind          kind,
                NdSink                 *sink,
                NMClient               *nm_client,
                const LcConnectOptions *options)
{
  LcSession *self = g_object_new (LC_TYPE_SESSION, NULL);

  self->endpoint_id = g_strdup (endpoint_id);
  self->kind = kind;
  self->sink = g_object_ref (sink);
  self->nm_client = nm_client ? g_object_ref (nm_client) : NULL;
  self->options.purpose = g_strdup (options->purpose);
  self->options.session_id = g_strdup (options->session_id);
  self->options.device_name = g_strdup (options->device_name);
  self->options.sender_name = g_strdup (options->sender_name);
  self->options.want_audio = options->want_audio;
  self->options.pin_mode = options->pin_mode;
  self->options.wifi_direct_denied = options->wifi_direct_denied;
  self->pin_supported = lc_nm_supports_wps_pin ();

  if (kind == LC_ENDPOINT_P2P)
    {
      self->nm_device = g_object_ref (nd_wfd_p2p_sink_get_device (ND_WFD_P2P_SINK (sink)));
      g_signal_connect_object (self->nm_device, "state-changed",
                               G_CALLBACK (device_state_changed_cb), self, G_CONNECT_SWAPPED);
    }

  g_signal_connect_object (sink, "notify::state", G_CALLBACK (sink_state_notify_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (sink, "create-source", G_CALLBACK (sink_create_source_cb), self, G_CONNECT_SWAPPED);
  g_signal_connect_object (sink, "create-audio-source", G_CALLBACK (sink_create_audio_source_cb), self, G_CONNECT_SWAPPED);

  return self;
}

void
lc_session_connect (LcSession *self)
{
  g_message ("session %s (%s): connecting%s%s", self->endpoint_id, kind_name (self),
             self->options.session_id ? " for core session " : "",
             self->options.session_id ? self->options.session_id : "");

  set_state (self, "connecting");
  self->phase = LC_PHASE_CONNECTING;

  if (g_strcmp0 (self->options.purpose, "media") == 0)
    {
      lc_session_end (self, LC_ENDED_UNSUPPORTED_SOURCE, "Miracast receivers cannot play a media URL");
      return;
    }

  switch (self->kind)
    {
    case LC_ENDPOINT_P2P:
      if (!precheck_p2p (self))
        return;
      self->connect_timeout_id = g_timeout_add_seconds (CONNECT_TIMEOUT_P2P_S, connect_timeout_cb, self);
      start_p2p (self, self->options.pin_mode == LC_PIN_MODE_AUTO ? LC_PIN_MODE_PBC : self->options.pin_mode);
      break;

    case LC_ENDPOINT_MICE:
      if (self->options.sender_name)
        g_object_set (self->sink, "friendly-name", self->options.sender_name, NULL);
      self->connect_timeout_id = g_timeout_add_seconds (CONNECT_TIMEOUT_RTSP_S, connect_timeout_cb, self);
      nd_sink_start_stream (self->sink);
      g_object_unref (self->sink);
      break;

    case LC_ENDPOINT_DIRECT:
      self->connect_timeout_id = g_timeout_add_seconds (CONNECT_TIMEOUT_RTSP_S, connect_timeout_cb, self);
      nd_sink_start_stream (self->sink);
      g_object_unref (self->sink);
      break;
    }
}

static gboolean
parse_format (LcSession *self, GVariant *stream, WfdStreamFormat *format, gchar **audio_codec,
              guint *audio_rate, guint *audio_channels, GBytes **codec_data, GError **error)
{
  g_autoptr(GVariant) video = g_variant_lookup_value (stream, "video", G_VARIANT_TYPE_VARDICT);
  g_autoptr(GVariant) audio = g_variant_lookup_value (stream, "audio", G_VARIANT_TYPE_VARDICT);
  const gchar *codec = "h264";
  const gchar *profile = "constrained-baseline";
  guint32 width = 0, height = 0, fps_num = 30, fps_den = 1;
  gboolean sink_aac = FALSE;
  g_autofree const gchar **receiver_audio = NULL;

  memset (format, 0, sizeof *format);

  if (!video)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "the stream has no video format");
      return FALSE;
    }
  g_variant_lookup (video, "codec", "&s", &codec);
  g_variant_lookup (video, "profile", "&s", &profile);
  g_variant_lookup (video, "width", "u", &width);
  g_variant_lookup (video, "height", "u", &height);
  g_variant_lookup (video, "framerate-num", "u", &fps_num);
  g_variant_lookup (video, "framerate-den", "u", &fps_den);

  if (!g_str_equal (codec, "h264") && !(g_str_equal (codec, "raw") && g_strcmp0 (self->transport, "pipewire") == 0))
    {
      g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "Miracast carries H.264 only, not %s", codec);
      return FALSE;
    }
  if (width < 320 || height < 180 || fps_den == 0)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "invalid video size %ux%u or frame rate", width, height);
      return FALSE;
    }

  format->width = width;
  format->height = height;
  format->refresh_rate = (gint) lround ((gdouble) fps_num / fps_den);
  format->high_profile = g_str_equal (profile, "high") || g_str_equal (profile, "main");
  format->audio = WFD_STREAM_AUDIO_NONE;

  if (self->receiver)
    {
      g_autoptr(GVariant) codecs = g_variant_lookup_value (self->receiver, "audio-codecs", G_VARIANT_TYPE_STRING_ARRAY);
      if (codecs)
        {
          receiver_audio = g_variant_get_strv (codecs, NULL);
          sink_aac = g_strv_contains ((const gchar * const *) receiver_audio, "aac");
        }
    }

  if (audio && self->options.want_audio)
    {
      const gchar *acodec = "";
      g_autoptr(GVariant) cd = NULL;

      g_variant_lookup (audio, "codec", "&s", &acodec);
      *audio_rate = 48000;
      *audio_channels = 2;
      g_variant_lookup (audio, "rate", "u", audio_rate);
      g_variant_lookup (audio, "channels", "u", audio_channels);
      cd = g_variant_lookup_value (audio, "codec-data", G_VARIANT_TYPE_BYTESTRING);
      if (cd)
        *codec_data = g_variant_get_data_as_bytes (cd);

      if (sink_aac && (g_str_equal (acodec, "aac") || g_str_equal (acodec, "pcm") ||
                       g_strcmp0 (self->transport, "pipewire") == 0))
        {
          format->audio = WFD_STREAM_AUDIO_AAC;
          *audio_codec = g_strdup (acodec);
        }
      else
        {
          g_warning ("session %s: not sending sound: the receiver takes %s, the core sends %s",
                     self->endpoint_id, sink_aac ? "AAC" : "no supported audio codec", acodec);
        }
    }

  return TRUE;
}

gboolean
lc_session_start_stream (LcSession *self, GVariant *stream, GUnixFDList *fd_list, GError **error)
{
  const gchar *transport = NULL;
  guint audio_rate = 48000, audio_channels = 2;
  g_autoptr(GBytes) codec_data = NULL;
  g_autofree gchar *audio_codec = NULL;

  if (self->ended)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_UNAVAILABLE, "the session has ended");
      return FALSE;
    }
  if (self->phase != LC_PHASE_CONNECTED || !self->client || self->transport)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_UNAVAILABLE, "StartStream is only valid once, after Connected");
      return FALSE;
    }
  if (!g_variant_lookup (stream, "transport", "&s", &transport) ||
      (!g_str_equal (transport, "fd") && !g_str_equal (transport, "pipewire")))
    {
      g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "transport must be fd or pipewire");
      return FALSE;
    }

  self->transport = g_strdup (transport);
  if (!parse_format (self, stream, &self->format, &audio_codec, &audio_rate, &audio_channels, &codec_data, error))
    {
      g_clear_pointer (&self->transport, g_free);
      return FALSE;
    }

  if (g_str_equal (transport, "fd"))
    {
      gint32 handle = -1;
      gint fd;

      if (!g_variant_lookup (stream, "fd", "h", &handle) || !fd_list)
        {
          g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "the fd transport needs an fd");
          g_clear_pointer (&self->transport, g_free);
          return FALSE;
        }
      fd = g_unix_fd_list_get (fd_list, handle, error);
      if (fd < 0)
        {
          g_clear_pointer (&self->transport, g_free);
          return FALSE;
        }
      self->lcf1 = lc_lcf1_source_new (fd, lcf1_event_cb, self);
      if (audio_codec)
        lc_lcf1_source_set_audio_format (self->lcf1, audio_codec, audio_rate, audio_channels, codec_data);
    }
  else
    {
      gint32 handle = -1;

      if (!wfd_media_factory_have_h264_encoder ())
        {
          g_set_error (error, LC_ERROR, LC_ERROR_UNAVAILABLE, "no H.264 encoder is installed for the pipewire transport");
          g_clear_pointer (&self->transport, g_free);
          return FALSE;
        }
      if (!g_variant_lookup (stream, "pipewire-fd", "h", &handle) || !fd_list ||
          !g_variant_lookup (stream, "pipewire-video-node", "u", &self->pipewire_video_node))
        {
          g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "the pipewire transport needs pipewire-fd and pipewire-video-node");
          g_clear_pointer (&self->transport, g_free);
          return FALSE;
        }
      self->have_audio_node = g_variant_lookup (stream, "pipewire-audio-node", "u", &self->pipewire_audio_node);
      if (!self->have_audio_node)
        self->format.audio = WFD_STREAM_AUDIO_NONE;
      self->pipewire_fd = g_unix_fd_list_get (fd_list, handle, error);
      if (self->pipewire_fd < 0)
        {
          g_clear_pointer (&self->transport, g_free);
          return FALSE;
        }
    }

  self->audio_codec = g_steal_pointer (&audio_codec);
  clear_source (&self->start_timeout_id);

  g_message ("session %s (%s): starting the stream: %s %dx%d@%d %s, sound %s", self->endpoint_id,
             kind_name (self), transport, self->format.width, self->format.height, self->format.refresh_rate,
             self->format.high_profile ? "high" : "constrained-baseline",
             self->format.audio == WFD_STREAM_AUDIO_AAC ? "AAC" : "none");

  if (!wfd_client_start_stream (self->client, &self->format))
    {
      g_set_error (error, LC_ERROR, LC_ERROR_FAILED, "the RTSP negotiation is not waiting for a stream");
      return FALSE;
    }

  /* The core may start writing before the receiver plays: keep reading. */
  if (self->lcf1)
    lc_lcf1_source_start (self->lcf1);

  self->play_timeout_id = g_timeout_add_seconds (PLAY_TIMEOUT_S, play_timeout_cb, self);
  return TRUE;
}

gboolean
lc_session_update_stream (LcSession *self, GVariant *stream, GError **error)
{
  WfdStreamFormat format;
  guint rate = 48000, channels = 2;
  g_autoptr(GBytes) codec_data = NULL;
  g_autofree gchar *audio_codec = NULL;

  if (self->ended || !self->client || !self->transport)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_UNAVAILABLE, "UpdateStream is only valid after StartStream");
      return FALSE;
    }

  if (!parse_format (self, stream, &format, &audio_codec, &rate, &channels, &codec_data, error))
    return FALSE;

  /* Sound cannot be added to or removed from a set-up media. */
  format.audio = self->format.audio;
  self->format = format;

  g_message ("session %s: renegotiating %dx%d@%d", self->endpoint_id, format.width, format.height, format.refresh_rate);

  if (self->lcf1)
    lc_lcf1_source_wait_for_keyframe (self->lcf1);

  if (!wfd_client_update_stream (self->client, &self->format))
    {
      /* Not yet playing: the next M4 carries the new format anyway. */
      g_debug ("session %s: no renegotiation possible in this RTSP state", self->endpoint_id);
      emit_keyframe_request (self, "format changed");
    }

  return TRUE;
}

gboolean
lc_session_submit_auth (LcSession *self, const gchar *prompt_id, GVariant *response, GError **error)
{
  gboolean cancel = FALSE, accept = FALSE;
  const gchar *code = NULL;

  if (!self->prompt_id || g_strcmp0 (prompt_id, self->prompt_id) != 0)
    {
      g_set_error (error, LC_ERROR, LC_ERROR_INVALID_ARGS, "no open prompt %s", prompt_id);
      return FALSE;
    }

  g_variant_lookup (response, "cancel", "b", &cancel);
  g_variant_lookup (response, "accept", "b", &accept);
  g_variant_lookup (response, "code", "&s", &code);

  if (cancel)
    {
      g_message ("session %s: the person cancelled pairing", self->endpoint_id);
      g_clear_pointer (&self->prompt_id, g_free);
      g_clear_pointer (&self->prompt_kind, g_free);
      if (self->pin_reply)
        {
          LcPinReplyFunc reply = self->pin_reply;
          gpointer data = self->pin_reply_data;
          self->pin_reply = NULL;
          reply (NULL, data);
        }
      lc_session_stop (self);
      return TRUE;
    }

  if (g_strcmp0 (self->prompt_kind, "enter") == 0)
    {
      g_autofree gchar *digits = lc_wps_pin_normalize (code);
      LcPinReplyFunc reply = self->pin_reply;
      gpointer data = self->pin_reply_data;

      if (!lc_wps_pin_is_valid (digits))
        {
          g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);

          /* Keep the NetworkManager request open and ask again. */
          g_message ("session %s: the entered code is not a valid WPS PIN", self->endpoint_id);
          g_clear_pointer (&self->prompt_id, g_free);
          g_clear_pointer (&self->prompt_kind, g_free);
          self->prompt_id = g_strdup_printf ("prompt-%u", ++self->prompt_serial);
          self->prompt_kind = g_strdup ("enter");
          g_variant_builder_add (&b, "{sv}", "digits", g_variant_new_uint32 (LC_WPS_PIN_LENGTH));
          g_variant_builder_add (&b, "{sv}", "retry", g_variant_new_boolean (TRUE));
          g_signal_emit (self, signals[SIGNAL_AUTH_REQUESTED], 0, self->prompt_id, "enter", g_variant_builder_end (&b));
          return TRUE;
        }

      self->codes_submitted++;
      self->pin_reply = NULL;
      self->pin_reply_data = NULL;
      g_clear_pointer (&self->prompt_id, g_free);
      g_clear_pointer (&self->prompt_kind, g_free);
      set_state (self, "connecting");
      if (reply)
        reply (digits, data);
      /* The code is not kept (contract section 4). */
      memset (digits, 0, strlen (digits));
      return TRUE;
    }

  /* confirm and show prompts are answered on the receiver */
  g_debug ("session %s: prompt %s answered (accept=%d)", self->endpoint_id, prompt_id, accept);
  return TRUE;
}

static gboolean
teardown_idle_cb (gpointer user_data)
{
  LcSession *self = user_data;

  if (self->sink)
    nd_sink_stop_stream (self->sink);
  return G_SOURCE_REMOVE;
}

static void
lc_session_teardown (LcSession *self)
{
  self->stopping = TRUE;

  clear_source (&self->connect_timeout_id);
  clear_source (&self->start_timeout_id);
  clear_source (&self->play_timeout_id);
  clear_source (&self->confirm_timeout_id);
  clear_source (&self->stats_timeout_id);
  clear_source (&self->error_idle_id);

  if (self->pay_pad && self->pay_probe_id)
    gst_pad_remove_probe (self->pay_pad, self->pay_probe_id);
  self->pay_probe_id = 0;
  g_clear_object (&self->pay_pad);
  g_clear_object (&self->media);

  /* After Stop the backend must not read from the stream fd. */
  if (self->lcf1)
    {
      lc_lcf1_source_free (self->lcf1);
      self->lcf1 = NULL;
    }
  if (self->pipewire_fd >= 0)
    {
      close (self->pipewire_fd);
      self->pipewire_fd = -1;
    }

  if (self->nm_device)
    g_signal_handlers_disconnect_by_data (self->nm_device, self);
  if (self->client)
    g_signal_handlers_disconnect_by_data (self->client, self);
  if (self->server)
    g_signal_handlers_disconnect_by_data (self->server, self);

  /* Tearing down the RTSP server and the P2P group happens after the reply. */
  g_idle_add_full (G_PRIORITY_DEFAULT, teardown_idle_cb, g_object_ref (self), g_object_unref);
}

void
lc_session_stop (LcSession *self)
{
  if (self->ended)
    return;

  /* Ask the receiver to stop playing first when the RTSP session is up. */
  if (self->client && self->phase != LC_PHASE_CONNECTING && wfd_client_is_wfd (self->client))
    wfd_client_trigger_method (self->client, "TEARDOWN");

  lc_session_end (self, LC_ENDED_CLEAN, "");
}

const gchar *
lc_session_get_endpoint (LcSession *self)
{
  return self->endpoint_id;
}

const gchar *
lc_session_get_state (LcSession *self)
{
  return self->state;
}

GVariant *
lc_session_get_receiver (LcSession *self)
{
  return self->receiver;
}

gboolean
lc_session_is_ended (LcSession *self)
{
  return self->ended;
}

NdSink *
lc_session_get_sink (LcSession *self)
{
  return self->sink;
}

gboolean
lc_session_wants_pin (LcSession *self, const gchar *peer_address)
{
  NMWifiP2PPeer *peer;

  if (self->ended || self->kind != LC_ENDPOINT_P2P || self->pin_mode_used != LC_PIN_MODE_ENTER)
    return FALSE;

  peer = nd_wfd_p2p_sink_get_peer (ND_WFD_P2P_SINK (self->sink));
  if (peer_address && peer && nm_wifi_p2p_peer_get_hw_address (peer))
    return g_ascii_strcasecmp (peer_address, nm_wifi_p2p_peer_get_hw_address (peer)) == 0;

  return TRUE;
}

void
lc_session_request_pin (LcSession *self, gboolean retry, LcPinReplyFunc reply, gpointer user_data)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);

  self->pin_reply = reply;
  self->pin_reply_data = user_data;
  clear_source (&self->confirm_timeout_id);

  g_variant_builder_add (&b, "{sv}", "digits", g_variant_new_uint32 (LC_WPS_PIN_LENGTH));
  g_variant_builder_add (&b, "{sv}", "retry", g_variant_new_boolean (retry || self->codes_submitted > 0));

  if (self->prompt_id)
    {
      g_clear_pointer (&self->prompt_id, g_free);
      g_clear_pointer (&self->prompt_kind, g_free);
    }
  self->prompt_id = g_strdup_printf ("prompt-%u", ++self->prompt_serial);
  self->prompt_kind = g_strdup ("enter");
  set_state (self, "waiting");
  g_message ("session %s: asking for the code the receiver shows%s", self->endpoint_id, retry ? " again" : "");
  g_signal_emit (self, signals[SIGNAL_AUTH_REQUESTED], 0, self->prompt_id, "enter", g_variant_builder_end (&b));
}

void
lc_session_cancel_pin_request (LcSession *self)
{
  if (self->pin_reply)
    {
      self->pin_reply = NULL;
      self->pin_reply_data = NULL;
      close_prompt (self, "timeout");
    }
}

/* GObject ****************************************************************/

static void
lc_session_dispose (GObject *object)
{
  LcSession *self = LC_SESSION (object);

  if (!self->ended)
    {
      self->ended = TRUE;
      lc_session_teardown (self);
    }
  if (self->sink)
    g_signal_handlers_disconnect_by_data (self->sink, self);

  G_OBJECT_CLASS (lc_session_parent_class)->dispose (object);
}

static void
lc_session_finalize (GObject *object)
{
  LcSession *self = LC_SESSION (object);

  g_clear_object (&self->client);
  g_clear_object (&self->server);
  g_clear_object (&self->sink);
  g_clear_object (&self->nm_device);
  g_clear_object (&self->nm_client);
  g_clear_pointer (&self->receiver, g_variant_unref);
  g_clear_pointer (&self->endpoint_id, g_free);
  g_clear_pointer (&self->transport, g_free);
  g_clear_pointer (&self->audio_codec, g_free);
  g_clear_pointer (&self->prompt_id, g_free);
  g_clear_pointer (&self->prompt_kind, g_free);
  lc_connect_options_clear (&self->options);
  g_mutex_clear (&self->stats_lock);

  G_OBJECT_CLASS (lc_session_parent_class)->finalize (object);
}

static void
lc_session_class_init (LcSessionClass *klass)
{
  GObjectClass *object_class = G_OBJECT_CLASS (klass);

  object_class->dispose = lc_session_dispose;
  object_class->finalize = lc_session_finalize;

  signals[SIGNAL_STATE_CHANGED] =
    g_signal_new ("state-changed", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 1, G_TYPE_STRING);
  signals[SIGNAL_CONNECTED] =
    g_signal_new ("connected", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 1, G_TYPE_VARIANT);
  signals[SIGNAL_AUTH_REQUESTED] =
    g_signal_new ("auth-requested", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 3, G_TYPE_STRING, G_TYPE_STRING, G_TYPE_VARIANT);
  signals[SIGNAL_AUTH_CANCELLED] =
    g_signal_new ("auth-cancelled", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 2, G_TYPE_STRING, G_TYPE_STRING);
  signals[SIGNAL_KEYFRAME_REQUESTED] =
    g_signal_new ("keyframe-requested", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 0);
  signals[SIGNAL_STATS] =
    g_signal_new ("stats", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 1, G_TYPE_VARIANT);
  signals[SIGNAL_ENDED] =
    g_signal_new ("ended", LC_TYPE_SESSION, G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                  G_TYPE_NONE, 2, G_TYPE_STRING, G_TYPE_STRING);
}

static void
lc_session_init (LcSession *self)
{
  self->state = "connecting";
  self->pipewire_fd = -1;
  g_mutex_init (&self->stats_lock);
}
