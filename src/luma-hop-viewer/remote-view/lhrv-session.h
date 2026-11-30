/* SPDX-License-Identifier: Apache-2.0 */
/* The protocol half of the remote view: one RDP connection (libfreerdp3) run on its own worker thread. Calls from the
 * GTK main thread are queued to the worker and never block; results come back as events on the main context. */
#pragma once

#include <gdk/gdk.h>

G_BEGIN_DECLS

typedef struct _LhrvSession LhrvSession;

typedef enum {
  LHRV_EV_STATE,        /* i1 = LumaHopViewState */
  LHRV_EV_ENDED,        /* i1 = LumaHopEndReason, detail */
  LHRV_EV_FRAME,        /* a frame is ready: lhrv_session_take_frame() */
  LHRV_EV_DESKTOP,      /* i1 x i2 = desktop size in remote pixels */
  LHRV_EV_MONITORS,     /* monitors (LhrvMonitor), never empty */
  LHRV_EV_DISP,         /* i1 = the host accepted display control (dynamic resolution) */
  LHRV_EV_CURSOR,       /* bytes = BGRA (straight alpha) i1 x i2, hotspot hx,hy; no bytes: i1 = 0 hidden, -1 default */
  LHRV_EV_TOUCH,        /* i1 = the host offers RDPEI touch input */
  LHRV_EV_CLIP_FORMATS, /* the host's clipboard changed: formats (LhrvFormat) */
  LHRV_EV_CLIP_REQUEST, /* the host wants our clipboard in format i1: answer with lhrv_session_clip_respond() */
  LHRV_EV_CLIP_DATA,    /* answer to lhrv_session_clip_fetch(serial): bytes, NULL on failure */
} LhrvEventType;

typedef struct {
  int x, y, w, h;
  gboolean primary;
} LhrvMonitor;

typedef struct {
  guint32 id;
  char *name; /* NULL for predefined formats */
} LhrvFormat;

typedef struct {
  LhrvEventType type;
  int i1, i2, hx, hy;
  guint serial;
  char *detail;
  GArray *monitors;
  GArray *formats;
  GBytes *bytes;
} LhrvEvent;

typedef struct {
  char *path;   /* local file */
  char *name;   /* relative name, '\\'-separated, as the host sees it */
  guint64 size;
  gint64 mtime; /* unix seconds */
  gboolean dir;
} LhrvFileEntry;

typedef void (*LhrvEventFunc) (gpointer user, const LhrvEvent *event);

LhrvSession *lhrv_session_new(LhrvEventFunc func, gpointer user);
/* Stops delivering events and drops the caller's reference; the worker winds down on its own. */
void lhrv_session_detach(LhrvSession *s);

typedef struct {
  const char *address;     /* "/abs/unix/socket" or "host:port" */
  const char *user;
  const char *password;    /* copied, wiped from memory once the connection is up or has failed */
  const char *cert_sha256; /* hex, colons optional */
  guint32 width, height;   /* initial desktop request, device pixels */
  guint32 desktop_scale;   /* percent */
} LhrvConnectParams;

gboolean lhrv_session_start(LhrvSession *s, const LhrvConnectParams *p, GError **error);
void lhrv_session_stop(LhrvSession *s);

/* Input: queued to the worker in order. Coordinates are remote desktop pixels. */
void lhrv_session_key(LhrvSession *s, guint32 scancode, gboolean down, gboolean repeat);
void lhrv_session_pause(LhrvSession *s);
void lhrv_session_sync_locks(LhrvSession *s, guint32 kbd_sync_flags);
void lhrv_session_mouse(LhrvSession *s, guint16 flags, int x, int y);
void lhrv_session_xmouse(LhrvSession *s, guint16 flags, int x, int y);
/* amount in 1/120 of a wheel notch; positive = up (vertical) / right (horizontal), RDP's sense. */
void lhrv_session_wheel(LhrvSession *s, gboolean horizontal, int amount, int x, int y);
void lhrv_session_touch(LhrvSession *s, guint32 freerdp_touch_flags, int finger, int x, int y);
void lhrv_session_disp(LhrvSession *s, guint32 w, guint32 h, guint32 desktop_scale);

/* The newest frame: a full BGRX image whose bytes stay valid while referenced, and the damage since the previous
 * frame taken. FALSE when none is ready. */
gboolean lhrv_session_take_frame(LhrvSession *s, GBytes **bytes, int *w, int *h, gsize *stride,
                                 cairo_region_t **damage);

/* Clipboard. */
void lhrv_session_clip_enable(LhrvSession *s, gboolean enabled);
/* What our clipboard offers now (LHRV_CF_* ids); an empty array clears the host's view of it. */
void lhrv_session_clip_local_formats(LhrvSession *s, const guint32 *ids, guint n);
void lhrv_session_clip_respond(LhrvSession *s, GBytes *data);
void lhrv_session_clip_fetch(LhrvSession *s, guint32 remote_format_id, guint serial);
/* Offer files (takes ownership of entries, a GPtrArray of LhrvFileEntry with a free func). */
void lhrv_session_offer_files(LhrvSession *s, GPtrArray *entries);
void lhrv_file_entry_free(gpointer entry);

/* Tests: feed the frame pipeline the way the worker does from the GDI surface (call from one thread). */
void lhrv_session_test_publish(LhrvSession *s, const guint8 *src, int w, int h, gsize stride,
                               const cairo_region_t *damage);

/* No data from the host for this long: STALLED. */
#define LHRV_STALL_US (2 * G_USEC_PER_SEC)

G_END_DECLS
