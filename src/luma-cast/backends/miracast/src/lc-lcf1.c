/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#include "lc-lcf1.h"

#include <errno.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include <gst/app/gstappsrc.h>
#include <json-glib/json-glib.h>
#include "wfd/wfd-media-factory.h"

/* How far a frame's mapped time may drift from the clock before the mapping
 * is re-anchored (the core's clock and ours are both CLOCK_MONOTONIC based,
 * but encoder delay varies). */
#define RESYNC_LATE   (150 * GST_MSECOND)
#define RESYNC_EARLY  (250 * GST_MSECOND)

struct _LcLcf1Source
{
  gint             fd;
  GThread         *thread;
  gint             stopping;          /* atomic */
  GMainContext    *context;
  LcLcf1EventFunc  event_func;
  gpointer         user_data;

  GMutex           lock;
  GstElement      *video_src;         /* appsrc, ref held */
  GstElement      *audio_src;
  gboolean         need_keyframe;
  gboolean         keyframe_requested;
  gboolean         have_offset;
  GstClockTimeDiff offset;            /* running time - LCF1 pts */
  gchar           *audio_codec;
  guint            audio_rate;
  guint            audio_channels;
  GBytes          *audio_codec_data;
  guint            video_width;
  guint            video_height;
  gint             fps_n, fps_d;
  LcLcf1Stats      stats;
};

gboolean
lc_lcf1_parse_header (const guint8 *data, LcLcf1Header *out, GError **error)
{
  if (memcmp (data, "LCF1", 4) != 0)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA, "bad LCF1 magic");
      return FALSE;
    }

  out->kind = data[4];
  out->flags = data[5];
  memcpy (&out->pts, data + 8, 8);
  out->pts = GINT64_FROM_LE (out->pts);
  memcpy (&out->capture_time, data + 16, 8);
  out->capture_time = GINT64_FROM_LE (out->capture_time);
  memcpy (&out->size, data + 24, 4);
  out->size = GUINT32_FROM_LE (out->size);
  memcpy (&out->sequence, data + 28, 4);
  out->sequence = GUINT32_FROM_LE (out->sequence);

  if (out->kind < LC_LCF1_KIND_VIDEO || out->kind > LC_LCF1_KIND_EOS)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA, "unknown LCF1 kind %u", out->kind);
      return FALSE;
    }
  if (out->size > LC_LCF1_MAX_PAYLOAD)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_DATA,
                   "LCF1 payload of %u bytes exceeds 16 MiB", out->size);
      return FALSE;
    }

  return TRUE;
}

typedef struct
{
  LcLcf1Source *self;
  LcLcf1Event   event;
  gchar        *message;
} EventData;

static gboolean
dispatch_event (gpointer user_data)
{
  EventData *data = user_data;

  if (!g_atomic_int_get (&data->self->stopping) && data->self->event_func)
    data->self->event_func (data->event, data->message, data->self->user_data);

  return G_SOURCE_REMOVE;
}

static void
free_event (gpointer user_data)
{
  EventData *data = user_data;

  g_free (data->message);
  g_free (data);
}

static void
post_event (LcLcf1Source *self, LcLcf1Event event, const gchar *message)
{
  EventData *data = g_new0 (EventData, 1);

  data->self = self;
  data->event = event;
  data->message = g_strdup (message);
  g_main_context_invoke_full (self->context, G_PRIORITY_DEFAULT, dispatch_event, data, free_event);
}

/* Returns 1 when all bytes were read, 0 at end of stream, -1 on error. */
static gint
read_exact (LcLcf1Source *self, guint8 *buf, gsize size)
{
  gsize done = 0;

  while (done < size)
    {
      gssize n = read (self->fd, buf + done, size - done);

      if (n < 0)
        {
          if (errno == EINTR)
            continue;
          return g_atomic_int_get (&self->stopping) ? 0 : -1;
        }
      if (n == 0)
        return (done == 0) ? 0 : -1;
      done += n;
    }

  return 1;
}

static GstCaps *
video_caps_locked (LcLcf1Source *self)
{
  GstCaps *caps = gst_caps_new_simple ("video/x-h264",
                                       "stream-format", G_TYPE_STRING, "byte-stream",
                                       "alignment", G_TYPE_STRING, "au",
                                       NULL);
  if (self->video_width && self->video_height)
    gst_caps_set_simple (caps,
                         "width", G_TYPE_INT, (gint) self->video_width,
                         "height", G_TYPE_INT, (gint) self->video_height,
                         NULL);
  if (self->fps_n > 0 && self->fps_d > 0)
    gst_caps_set_simple (caps, "framerate", GST_TYPE_FRACTION, self->fps_n, self->fps_d, NULL);
  return caps;
}

static GstCaps *
audio_caps_locked (LcLcf1Source *self)
{
  if (g_strcmp0 (self->audio_codec, "aac") == 0)
    {
      GstCaps *caps = gst_caps_new_simple ("audio/mpeg",
                                           "mpegversion", G_TYPE_INT, 4,
                                           "stream-format", G_TYPE_STRING, "raw",
                                           "rate", G_TYPE_INT, (gint) (self->audio_rate ? self->audio_rate : 48000),
                                           "channels", G_TYPE_INT, (gint) (self->audio_channels ? self->audio_channels : 2),
                                           "framed", G_TYPE_BOOLEAN, TRUE,
                                           NULL);
      if (self->audio_codec_data && g_bytes_get_size (self->audio_codec_data) > 0)
        {
          g_autoptr(GstBuffer) cd = gst_buffer_new_wrapped_bytes (self->audio_codec_data);
          gst_caps_set_simple (caps, "codec_data", GST_TYPE_BUFFER, cd, NULL);
        }
      return caps;
    }

  return gst_caps_new_simple ("audio/x-raw",
                              "format", G_TYPE_STRING, "S16LE",
                              "layout", G_TYPE_STRING, "interleaved",
                              "rate", G_TYPE_INT, (gint) (self->audio_rate ? self->audio_rate : 48000),
                              "channels", G_TYPE_INT, (gint) (self->audio_channels ? self->audio_channels : 2),
                              NULL);
}

static void
handle_format (LcLcf1Source *self, const gchar *json, gsize len)
{
  g_autoptr(JsonParser) parser = json_parser_new ();
  g_autoptr(GError) error = NULL;
  JsonObject *obj;
  const gchar *media;

  if (!json_parser_load_from_data (parser, json, len, &error) ||
      !JSON_NODE_HOLDS_OBJECT (json_parser_get_root (parser)))
    {
      g_warning ("LCF1: ignoring an unreadable format message: %s", error ? error->message : "not an object");
      return;
    }

  obj = json_node_get_object (json_parser_get_root (parser));
  media = json_object_get_string_member_with_default (obj, "media", "");

  g_mutex_lock (&self->lock);
  if (g_str_equal (media, "video"))
    {
      g_autoptr(GstCaps) caps = NULL;

      self->video_width = json_object_get_int_member_with_default (obj, "width", 0);
      self->video_height = json_object_get_int_member_with_default (obj, "height", 0);
      if (json_object_has_member (obj, "framerate"))
        {
          JsonArray *fr = json_object_get_array_member (obj, "framerate");
          if (fr && json_array_get_length (fr) == 2)
            {
              self->fps_n = json_array_get_int_element (fr, 0);
              self->fps_d = json_array_get_int_element (fr, 1);
            }
        }
      g_debug ("LCF1: video format %ux%u@%d/%d %s", self->video_width, self->video_height,
               self->fps_n, self->fps_d, json_object_get_string_member_with_default (obj, "codec", "?"));
      caps = video_caps_locked (self);
      if (self->video_src)
        gst_app_src_set_caps (GST_APP_SRC (self->video_src), caps);
      /* The first frame in a new format is a keyframe; do not splice deltas. */
      self->need_keyframe = TRUE;
    }
  else if (g_str_equal (media, "audio"))
    {
      const gchar *codec = json_object_get_string_member_with_default (obj, "codec", "");
      const gchar *codec_data = json_object_get_string_member_with_default (obj, "codec-data", NULL);

      g_free (self->audio_codec);
      self->audio_codec = g_strdup (codec);
      self->audio_rate = json_object_get_int_member_with_default (obj, "rate", 48000);
      self->audio_channels = json_object_get_int_member_with_default (obj, "channels", 2);
      if (codec_data && *codec_data)
        {
          gsize n = 0;
          guchar *raw = g_base64_decode (codec_data, &n);
          g_clear_pointer (&self->audio_codec_data, g_bytes_unref);
          self->audio_codec_data = g_bytes_new_take (raw, n);
        }
      g_debug ("LCF1: audio format %s %u Hz %u channels", codec, self->audio_rate, self->audio_channels);
      if (self->audio_src && (g_str_equal (codec, "aac") || g_str_equal (codec, "pcm")))
        {
          g_autoptr(GstCaps) caps = audio_caps_locked (self);
          gst_app_src_set_caps (GST_APP_SRC (self->audio_src), caps);
        }
    }
  g_mutex_unlock (&self->lock);
}

static gint64
monotonic_ns (void)
{
  struct timespec ts;

  clock_gettime (CLOCK_MONOTONIC, &ts);
  return (gint64) ts.tv_sec * G_GINT64_CONSTANT (1000000000) + ts.tv_nsec;
}

/* Called with the lock held. Returns FALSE when the element is not running. */
static gboolean
map_timestamp_locked (LcLcf1Source *self, GstElement *element, gint64 pts, gboolean may_resync,
                      GstClockTime *out, gboolean *discont)
{
  g_autoptr(GstClock) clock = gst_element_get_clock (element);
  GstClockTime now;
  GstClockTimeDiff mapped;

  if (!clock || GST_STATE (element) != GST_STATE_PLAYING)
    return FALSE;

  now = gst_clock_get_time (clock) - gst_element_get_base_time (element);

  if (!self->have_offset)
    {
      self->offset = (GstClockTimeDiff) now - pts;
      self->have_offset = TRUE;
      *discont = TRUE;
    }

  mapped = pts + self->offset;
  if (may_resync && (mapped < (GstClockTimeDiff) now - RESYNC_LATE ||
                     mapped > (GstClockTimeDiff) now + RESYNC_EARLY))
    {
      g_debug ("LCF1: re-anchoring timestamps (drift %" G_GINT64_FORMAT " ms)",
               (mapped - (GstClockTimeDiff) now) / GST_MSECOND);
      self->offset = (GstClockTimeDiff) now - pts;
      mapped = now;
      *discont = TRUE;
    }

  *out = mapped < 0 ? 0 : (GstClockTime) mapped;
  return TRUE;
}

static void
push_video (LcLcf1Source *self, const LcLcf1Header *h, GstBuffer *buffer)
{
  GstElement *src;
  GstClockTime ts;
  gboolean discont = (h->flags & LC_LCF1_FLAG_DISCONTINUITY) != 0;
  gboolean keyframe = (h->flags & LC_LCF1_FLAG_KEYFRAME) != 0;
  gboolean request_keyframe = FALSE;

  g_mutex_lock (&self->lock);
  src = self->video_src ? gst_object_ref (self->video_src) : NULL;

  if (!src || !map_timestamp_locked (self, src, h->pts, keyframe, &ts, &discont))
    {
      /* No pipeline playing yet: keep reading, start from a keyframe later. */
      self->need_keyframe = TRUE;
      self->keyframe_requested = FALSE;
      g_mutex_unlock (&self->lock);
      g_clear_object (&src);
      gst_buffer_unref (buffer);
      return;
    }

  if (self->need_keyframe && !keyframe)
    {
      self->stats.frames_dropped++;
      if (!self->keyframe_requested)
        {
          self->keyframe_requested = TRUE;
          request_keyframe = TRUE;
        }
      g_mutex_unlock (&self->lock);
      if (request_keyframe)
        post_event (self, LC_LCF1_EVENT_KEYFRAME_NEEDED, NULL);
      gst_object_unref (src);
      gst_buffer_unref (buffer);
      return;
    }

  if (keyframe && self->need_keyframe)
    discont = TRUE;
  self->need_keyframe = FALSE;
  self->keyframe_requested = FALSE;
  self->stats.video_frames++;
  self->stats.video_bytes += h->size;
  self->stats.last_ingress_ms = h->capture_time > 0 ? (monotonic_ns () - h->capture_time) / 1000000 : -1;
  g_mutex_unlock (&self->lock);

  GST_BUFFER_PTS (buffer) = ts;
  GST_BUFFER_DTS (buffer) = ts;
  if (!keyframe)
    GST_BUFFER_FLAG_SET (buffer, GST_BUFFER_FLAG_DELTA_UNIT);
  if (discont)
    GST_BUFFER_FLAG_SET (buffer, GST_BUFFER_FLAG_DISCONT);

  gst_app_src_push_buffer (GST_APP_SRC (src), buffer);
  gst_object_unref (src);
}

static void
push_audio (LcLcf1Source *self, const LcLcf1Header *h, GstBuffer *buffer)
{
  GstElement *src;
  GstClockTime ts;
  gboolean discont = (h->flags & LC_LCF1_FLAG_DISCONTINUITY) != 0;

  g_mutex_lock (&self->lock);
  src = self->audio_src ? gst_object_ref (self->audio_src) : NULL;
  if (!src || !map_timestamp_locked (self, src, h->pts, FALSE, &ts, &discont) ||
      (g_strcmp0 (self->audio_codec, "aac") != 0 && g_strcmp0 (self->audio_codec, "pcm") != 0))
    {
      g_mutex_unlock (&self->lock);
      g_clear_object (&src);
      gst_buffer_unref (buffer);
      return;
    }
  self->stats.audio_frames++;
  self->stats.audio_bytes += h->size;
  g_mutex_unlock (&self->lock);

  GST_BUFFER_PTS (buffer) = ts;
  GST_BUFFER_DTS (buffer) = ts;
  if (discont)
    GST_BUFFER_FLAG_SET (buffer, GST_BUFFER_FLAG_DISCONT);
  gst_app_src_push_buffer (GST_APP_SRC (src), buffer);
  gst_object_unref (src);
}

static gpointer
reader_thread (gpointer user_data)
{
  LcLcf1Source *self = user_data;
  guint8 header[LC_LCF1_HEADER_SIZE];

  while (!g_atomic_int_get (&self->stopping))
    {
      g_autoptr(GError) error = NULL;
      LcLcf1Header h;
      GstBuffer *buffer = NULL;
      GstMapInfo map;
      gint r;

      r = read_exact (self, header, sizeof header);
      if (r == 0)
        {
          post_event (self, LC_LCF1_EVENT_END_OF_STREAM, "the stream socket was closed");
          break;
        }
      if (r < 0)
        {
          post_event (self, LC_LCF1_EVENT_ERROR, "reading the stream socket failed");
          break;
        }

      if (!lc_lcf1_parse_header (header, &h, &error))
        {
          post_event (self, LC_LCF1_EVENT_ERROR, error->message);
          break;
        }

      buffer = gst_buffer_new_allocate (NULL, h.size, NULL);
      if (h.size > 0)
        {
          gst_buffer_map (buffer, &map, GST_MAP_WRITE);
          r = read_exact (self, map.data, h.size);
          gst_buffer_unmap (buffer, &map);
          if (r <= 0)
            {
              gst_buffer_unref (buffer);
              if (!g_atomic_int_get (&self->stopping))
                post_event (self, LC_LCF1_EVENT_ERROR, "the stream socket ended inside a message");
              break;
            }
        }

      switch (h.kind)
        {
        case LC_LCF1_KIND_VIDEO:
          push_video (self, &h, buffer);
          break;

        case LC_LCF1_KIND_AUDIO:
          push_audio (self, &h, buffer);
          break;

        case LC_LCF1_KIND_FORMAT:
          gst_buffer_map (buffer, &map, GST_MAP_READ);
          handle_format (self, (const gchar *) map.data, map.size);
          gst_buffer_unmap (buffer, &map);
          gst_buffer_unref (buffer);
          break;

        case LC_LCF1_KIND_EOS:
          gst_buffer_unref (buffer);
          post_event (self, LC_LCF1_EVENT_END_OF_STREAM, "the core ended the stream");
          goto done;
        }
    }

done:
  return NULL;
}

LcLcf1Source *
lc_lcf1_source_new (gint fd, LcLcf1EventFunc event_func, gpointer user_data)
{
  LcLcf1Source *self = g_new0 (LcLcf1Source, 1);

  self->fd = fd;
  self->event_func = event_func;
  self->user_data = user_data;
  self->context = g_main_context_ref_thread_default ();
  self->need_keyframe = TRUE;
  self->stats.last_ingress_ms = -1;
  g_mutex_init (&self->lock);

  return self;
}

void
lc_lcf1_source_start (LcLcf1Source *self)
{
  g_return_if_fail (self->thread == NULL);
  self->thread = g_thread_new ("lcf1-reader", reader_thread, self);
}

void
lc_lcf1_source_stop (LcLcf1Source *self)
{
  g_atomic_int_set (&self->stopping, TRUE);
  if (self->fd >= 0)
    shutdown (self->fd, SHUT_RDWR);
  if (self->thread)
    {
      g_thread_join (self->thread);
      self->thread = NULL;
    }
  if (self->fd >= 0)
    {
      close (self->fd);
      self->fd = -1;
    }
  g_mutex_lock (&self->lock);
  if (self->video_src)
    gst_app_src_end_of_stream (GST_APP_SRC (self->video_src));
  if (self->audio_src)
    gst_app_src_end_of_stream (GST_APP_SRC (self->audio_src));
  g_mutex_unlock (&self->lock);
}

static gboolean
free_later (gpointer user_data)
{
  LcLcf1Source *self = user_data;
  GMainContext *context = self->context;

  g_clear_object (&self->video_src);
  g_clear_object (&self->audio_src);
  g_clear_pointer (&self->audio_codec, g_free);
  g_clear_pointer (&self->audio_codec_data, g_bytes_unref);
  g_mutex_clear (&self->lock);
  g_free (self);
  g_main_context_unref (context);

  return G_SOURCE_REMOVE;
}

void
lc_lcf1_source_free (LcLcf1Source *self)
{
  g_autoptr(GSource) idle = NULL;

  if (!self)
    return;
  lc_lcf1_source_stop (self);

  /* Events already queued on the main context still point at us; they run at
   * default priority and see the stopping flag, so free after them. */
  idle = g_idle_source_new ();
  g_source_set_priority (idle, G_PRIORITY_LOW);
  g_source_set_callback (idle, free_later, self, NULL);
  g_source_attach (idle, self->context);
}

void
lc_lcf1_source_set_audio_format (LcLcf1Source *self, const gchar *codec, guint rate,
                                 guint channels, GBytes *codec_data)
{
  g_mutex_lock (&self->lock);
  g_free (self->audio_codec);
  self->audio_codec = g_strdup (codec);
  self->audio_rate = rate;
  self->audio_channels = channels;
  g_clear_pointer (&self->audio_codec_data, g_bytes_unref);
  if (codec_data)
    self->audio_codec_data = g_bytes_ref (codec_data);
  g_mutex_unlock (&self->lock);
}

static GstElement *
make_appsrc (const gchar *name, GstCaps *caps)
{
  GstElement *src = gst_element_factory_make ("appsrc", name);

  g_object_set (src,
                "is-live", TRUE,
                "format", GST_FORMAT_TIME,
                "do-timestamp", FALSE,
                "min-latency", (gint64) 0,
                "max-buffers", (guint64) 120,
                "leaky-type", 2, /* GST_APP_LEAKY_TYPE_DOWNSTREAM: drop the oldest */
                "caps", caps,
                NULL);
  return src;
}

GstElement *
lc_lcf1_source_create_video_element (LcLcf1Source *self)
{
  g_autoptr(GstCaps) caps = NULL;
  GstElement *src;

  g_mutex_lock (&self->lock);
  caps = video_caps_locked (self);
  src = make_appsrc ("lcf1-video", caps);
  g_clear_object (&self->video_src);
  self->video_src = gst_object_ref (src);
  self->have_offset = FALSE;
  self->need_keyframe = TRUE;
  self->keyframe_requested = FALSE;
  g_mutex_unlock (&self->lock);

  g_object_set_data (G_OBJECT (src), WFD_ENCODED_INPUT, GINT_TO_POINTER (TRUE));
  return src;
}

GstElement *
lc_lcf1_source_create_audio_element (LcLcf1Source *self)
{
  g_autoptr(GstCaps) caps = NULL;
  GstElement *src;
  gboolean aac;

  g_mutex_lock (&self->lock);
  aac = g_strcmp0 (self->audio_codec, "aac") == 0;
  if (!aac && g_strcmp0 (self->audio_codec, "pcm") != 0)
    {
      g_mutex_unlock (&self->lock);
      return NULL;
    }
  caps = audio_caps_locked (self);
  src = make_appsrc ("lcf1-audio", caps);
  g_clear_object (&self->audio_src);
  self->audio_src = gst_object_ref (src);
  g_mutex_unlock (&self->lock);

  /* AAC is only parsed; PCM goes through the factory's AAC encoder. */
  if (aac)
    g_object_set_data (G_OBJECT (src), WFD_ENCODED_INPUT, (gpointer) "aac");
  return src;
}

void
lc_lcf1_source_wait_for_keyframe (LcLcf1Source *self)
{
  g_mutex_lock (&self->lock);
  self->need_keyframe = TRUE;
  self->keyframe_requested = FALSE;
  g_mutex_unlock (&self->lock);
}

void
lc_lcf1_source_get_stats (LcLcf1Source *self, LcLcf1Stats *stats)
{
  g_mutex_lock (&self->lock);
  *stats = self->stats;
  g_mutex_unlock (&self->lock);
}
