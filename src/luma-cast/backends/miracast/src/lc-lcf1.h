/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * The "fd" stream hand-off (contract section 5.1): LCF1 messages from the
 * luma-cast core, read on a thread and pushed into appsrc elements of the
 * RTSP media pipeline. Nothing is decoded or encoded here.
 */
#pragma once

#include <gio/gio.h>
#include <gst/gst.h>

G_BEGIN_DECLS

#define LC_LCF1_HEADER_SIZE 32
#define LC_LCF1_MAX_PAYLOAD (16 * 1024 * 1024)

typedef enum {
  LC_LCF1_KIND_VIDEO = 1,
  LC_LCF1_KIND_AUDIO = 2,
  LC_LCF1_KIND_FORMAT = 3,
  LC_LCF1_KIND_EOS = 4,
} LcLcf1Kind;

#define LC_LCF1_FLAG_KEYFRAME      0x01
#define LC_LCF1_FLAG_DISCONTINUITY 0x02

typedef struct
{
  guint8  kind;
  guint8  flags;
  gint64  pts;
  gint64  capture_time;
  guint32 size;
  guint32 sequence;
} LcLcf1Header;

gboolean lc_lcf1_parse_header (const guint8 *data,
                               LcLcf1Header *out,
                               GError      **error);

typedef struct _LcLcf1Source LcLcf1Source;

typedef enum {
  LC_LCF1_EVENT_KEYFRAME_NEEDED,
  LC_LCF1_EVENT_END_OF_STREAM,
  LC_LCF1_EVENT_ERROR,
} LcLcf1Event;

typedef void (*LcLcf1EventFunc) (LcLcf1Event  event,
                                 const gchar *message,
                                 gpointer     user_data);

typedef struct
{
  guint64 video_frames;
  guint64 audio_frames;
  guint64 video_bytes;
  guint64 audio_bytes;
  guint64 frames_dropped;    /* video dropped while streaming (waiting for a keyframe) */
  gint64  last_ingress_ms;   /* capture to push delay of the last video frame, -1 unknown */
} LcLcf1Stats;

/* Takes ownership of fd. Events are delivered on the thread-default main
 * context of the caller. */
LcLcf1Source *lc_lcf1_source_new (gint            fd,
                                  LcLcf1EventFunc event_func,
                                  gpointer        user_data);
void          lc_lcf1_source_start (LcLcf1Source *self);
/* Stops reading, shuts the socket down and joins the thread. */
void          lc_lcf1_source_stop (LcLcf1Source *self);
void          lc_lcf1_source_free (LcLcf1Source *self);

/* "aac" or "pcm", with AAC's AudioSpecificConfig; from StartStream. */
void          lc_lcf1_source_set_audio_format (LcLcf1Source *self,
                                               const gchar  *codec,
                                               guint         rate,
                                               guint         channels,
                                               GBytes       *codec_data);

GstElement   *lc_lcf1_source_create_video_element (LcLcf1Source *self);
GstElement   *lc_lcf1_source_create_audio_element (LcLcf1Source *self);
/* Push only from the next keyframe on (after a renegotiation). */
void          lc_lcf1_source_wait_for_keyframe (LcLcf1Source *self);
void          lc_lcf1_source_get_stats (LcLcf1Source *self,
                                        LcLcf1Stats  *stats);

G_END_DECLS
