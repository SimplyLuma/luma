/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-session.h"
#include "lhrv-clipfmt.h"
#include "luma-hop-remote-view.h"

#include <errno.h>
#include <fcntl.h>
#include <string.h>
#include <unistd.h>

#include <freerdp/freerdp.h>
#include <freerdp/client.h>
#include <freerdp/client/channels.h>
#include <freerdp/client/cliprdr.h>
#include <freerdp/client/disp.h>
#include <freerdp/client/rdpei.h>
#include <freerdp/client/rdpgfx.h>
#include <freerdp/crypto/certificate.h>
#include <freerdp/gdi/gdi.h>
#include <freerdp/gdi/gfx.h>
#include <freerdp/graphics.h>
#include <freerdp/channels/channels.h>
#include <freerdp/transport_io.h>
#include <freerdp/utils/cliprdr_utils.h>
#include <freerdp/error.h>
#include <winpr/synch.h>
#include <winpr/string.h>

#define MAX_POOL 4

/* ---- commands (main -> worker) ---- */

typedef enum {
  CMD_KEY, CMD_PAUSE, CMD_SYNC, CMD_MOUSE, CMD_XMOUSE, CMD_WHEEL, CMD_TOUCH, CMD_DISP,
  CMD_CLIP_ENABLE, CMD_CLIP_FORMATS, CMD_CLIP_RESPOND, CMD_CLIP_FETCH, CMD_FILES,
} CmdType;

typedef struct {
  CmdType type;
  guint32 a, b, c, d;
  int x, y;
  GBytes *bytes;
  GArray *ids;
  GPtrArray *files;
} Cmd;

static void
cmd_free (Cmd *c)
{
  g_clear_pointer (&c->bytes, g_bytes_unref);
  g_clear_pointer (&c->ids, g_array_unref);
  g_clear_pointer (&c->files, g_ptr_array_unref);
  g_free (c);
}

/* ---- frame buffers shared with the main thread ---- */

typedef struct {
  LhrvSession *s;
  guint8 *data;
  int w, h;
  gsize stride;
  guint gen;
  gboolean in_use;  /* referenced by a texture on the main thread */
  gboolean writing; /* the worker is copying into it (pending only) */
  cairo_region_t *stale; /* damage this buffer has not seen yet */
} FrameBuf;

struct _LhrvSession {
  gatomicrefcount ref;
  GMainContext *main_ctx;
  LhrvEventFunc func; /* main thread only */
  gpointer user;

  GThread *thread;
  HANDLE cmd_event;
  GAsyncQueue *cmds;
  gint stop; /* atomic */
  gint has_touch;

  /* connect parameters (worker reads once) */
  char *host;
  guint port;
  char *user_name;
  char *password;
  gsize password_len;
  char *cert_hex;
  guint32 req_w, req_h, req_scale;

  /* worker-owned */
  rdpContext *context;
  pTransportRWFkt orig_read_pdu;
  gint64 last_rx; /* atomic-ish: written by worker in ReadPdu only, read by worker */
  gboolean stalled, cert_rejected, local_stop;
  DispClientContext *disp;
  gboolean disp_ready;
  CliprdrClientContext *cliprdr;
  gboolean clip_ready, clip_enabled;
  guint32 clip_server_flags; /* the host's general capability flags */
  GArray *local_ids;
  GQueue fetches;   /* pending remote data requests: (serial << 32 | format id) as guint64* */
  gboolean fetch_outstanding;
  guint fetch_serial;
  GPtrArray *files;
  pcRdpgfxResetGraphics orig_reset_graphics;
  GArray *monitors;

  /* frames */
  GMutex ctx_lock; /* guards context for lhrv_session_stop() */
  GMutex pool_lock;
  FrameBuf *pool[MAX_POOL];
  FrameBuf *pending;
  cairo_region_t *pending_damage;
  gboolean pending_posted, repost;
  guint gen;
};

typedef struct {
  rdpClientContext common;
  LhrvSession *s;
} LhrvContext;

typedef struct {
  rdpPointer pointer;
  guint8 *bgra;
} LhrvPointer;

#define SESSION(ctx) (((LhrvContext *) (ctx))->s)

static LhrvSession *
session_ref (LhrvSession *s)
{
  g_atomic_ref_count_inc (&s->ref);
  return s;
}

static void frame_buf_free (FrameBuf *b);

static void
session_unref (LhrvSession *s)
{
  if (!g_atomic_ref_count_dec (&s->ref))
    return;
  for (int i = 0; i < MAX_POOL; i++)
    if (s->pool[i])
      frame_buf_free (s->pool[i]);
  g_clear_pointer (&s->pending_damage, cairo_region_destroy);
  g_mutex_clear (&s->pool_lock);
  g_mutex_clear (&s->ctx_lock);
  if (s->cmd_event)
    (void) CloseHandle (s->cmd_event);
  Cmd *c;
  while ((c = g_async_queue_try_pop (s->cmds)))
    cmd_free (c);
  g_async_queue_unref (s->cmds);
  g_free (s->host);
  g_free (s->user_name);
  if (s->password)
    memset (s->password, 0, s->password_len);
  g_free (s->password);
  g_free (s->cert_hex);
  g_clear_pointer (&s->local_ids, g_array_unref);
  g_clear_pointer (&s->files, g_ptr_array_unref);
  g_clear_pointer (&s->monitors, g_array_unref);
  g_queue_clear_full (&s->fetches, g_free);
  g_main_context_unref (s->main_ctx);
  g_free (s);
}

/* ---- events (worker -> main) ---- */

typedef struct {
  LhrvSession *s;
  LhrvEvent ev;
} Posted;

static void
posted_free (gpointer data)
{
  Posted *p = data;
  g_free (p->ev.detail);
  g_clear_pointer (&p->ev.monitors, g_array_unref);
  g_clear_pointer (&p->ev.formats, g_array_unref);
  g_clear_pointer (&p->ev.bytes, g_bytes_unref);
  session_unref (p->s);
  g_free (p);
}

static gboolean
posted_dispatch (gpointer data)
{
  Posted *p = data;
  if (p->s->func)
    p->s->func (p->s->user, &p->ev);
  return G_SOURCE_REMOVE;
}

static void
post (LhrvSession *s, LhrvEvent *ev)
{
  Posted *p = g_new0 (Posted, 1);
  p->s = session_ref (s);
  p->ev = *ev;
  g_main_context_invoke_full (s->main_ctx, G_PRIORITY_DEFAULT, posted_dispatch, p, posted_free);
}

static void
post_simple (LhrvSession *s, LhrvEventType type, int i1, int i2)
{
  LhrvEvent ev = { .type = type, .i1 = i1, .i2 = i2 };
  post (s, &ev);
}

static void
format_clear (gpointer data)
{
  g_free (((LhrvFormat *) data)->name);
}

/* ---- frames ---- */

static void
frame_buf_free (FrameBuf *b)
{
  g_free (b->data);
  g_clear_pointer (&b->stale, cairo_region_destroy);
  g_free (b);
}

/* GBytes free func: the texture let go of the buffer (main thread, or wherever GTK drops the last ref). */
static void
frame_buf_release (gpointer data)
{
  FrameBuf *b = data;
  LhrvSession *s = b->s;
  gboolean drop;

  g_mutex_lock (&s->pool_lock);
  b->in_use = FALSE;
  drop = b->gen != s->gen;
  if (drop)
    for (int i = 0; i < MAX_POOL; i++)
      if (s->pool[i] == b)
        s->pool[i] = NULL;
  g_mutex_unlock (&s->pool_lock);
  if (drop)
    frame_buf_free (b);
  session_unref (s);
}

static void
copy_region (FrameBuf *b, const guint8 *src, gsize src_stride, const cairo_region_t *r)
{
  int n = cairo_region_num_rectangles (r);
  for (int i = 0; i < n; i++)
    {
      cairo_rectangle_int_t rc;
      cairo_region_get_rectangle (r, i, &rc);
      for (int y = rc.y; y < rc.y + rc.height; y++)
        memcpy (b->data + y * b->stride + rc.x * 4, src + y * src_stride + rc.x * 4, (gsize) rc.width * 4);
    }
}

/* Worker: publish damage @d of the GDI primary surface. Copies only what changed (plus what a recycled buffer
 * missed) outside the lock; the main thread only ever swaps pointers under it. */
static void
publish_damage (LhrvSession *s, const guint8 *src, int width, int height, gsize src_stride, cairo_region_t *d)
{
  FrameBuf *b = NULL;
  gboolean fresh = FALSE, need_post = FALSE;
  cairo_rectangle_int_t full = { 0, 0, width, height };

  cairo_region_intersect_rectangle (d, &full);
  if (cairo_region_is_empty (d))
    return;

  g_mutex_lock (&s->pool_lock);
  if (s->pending && s->pending->gen == s->gen)
    {
      b = s->pending; /* not taken yet: update it in place */
      cairo_region_union (s->pending_damage, d);
    }
  else
    {
      for (int i = 0; i < MAX_POOL && !b; i++)
        if (s->pool[i] && !s->pool[i]->in_use && s->pool[i]->gen == s->gen)
          b = s->pool[i];
      for (int i = 0; i < MAX_POOL && !b; i++)
        if (!s->pool[i])
          {
            b = s->pool[i] = g_new0 (FrameBuf, 1);
            fresh = TRUE;
          }
      if (!b)
        {
          /* Every buffer is held by textures: the main thread is behind. Keep the damage for the next frame. */
          for (int i = 0; i < MAX_POOL; i++)
            cairo_region_union (s->pool[i]->stale, d);
          g_mutex_unlock (&s->pool_lock);
          return;
        }
      if (fresh)
        {
          b->s = s;
          b->w = width;
          b->h = height;
          b->stride = (gsize) b->w * 4;
          b->data = g_malloc (b->stride * b->h);
          b->gen = s->gen;
          b->stale = cairo_region_create_rectangle (&full);
        }
      s->pending = b;
      g_clear_pointer (&s->pending_damage, cairo_region_destroy);
      s->pending_damage = cairo_region_copy (d);
      need_post = !s->pending_posted;
      s->pending_posted = TRUE;
    }
  for (int i = 0; i < MAX_POOL; i++)
    if (s->pool[i] && s->pool[i] != b)
      cairo_region_union (s->pool[i]->stale, d);
  cairo_region_union (b->stale, d);
  b->writing = TRUE;
  g_mutex_unlock (&s->pool_lock);

  copy_region (b, src, src_stride, b->stale);

  g_mutex_lock (&s->pool_lock);
  cairo_region_destroy (b->stale);
  b->stale = cairo_region_create ();
  b->writing = FALSE;
  if (s->repost)
    {
      s->repost = FALSE;
      need_post = TRUE;
    }
  g_mutex_unlock (&s->pool_lock);

  if (need_post)
    post_simple (s, LHRV_EV_FRAME, 0, 0);
}

gboolean
lhrv_session_take_frame (LhrvSession *s, GBytes **bytes, int *w, int *h, gsize *stride, cairo_region_t **damage)
{
  FrameBuf *b;

  g_mutex_lock (&s->pool_lock);
  b = s->pending;
  if (!b || b->gen != s->gen)
    {
      s->pending_posted = FALSE;
      g_mutex_unlock (&s->pool_lock);
      return FALSE;
    }
  if (b->writing)
    {
      s->repost = TRUE; /* the worker posts again when its copy is done */
      g_mutex_unlock (&s->pool_lock);
      return FALSE;
    }
  s->pending = NULL;
  s->pending_posted = FALSE;
  b->in_use = TRUE;
  *damage = s->pending_damage;
  s->pending_damage = NULL;
  g_mutex_unlock (&s->pool_lock);

  *w = b->w;
  *h = b->h;
  *stride = b->stride;
  *bytes = g_bytes_new_with_free_func (b->data, b->stride * b->h, frame_buf_release, b);
  session_ref (s);
  return TRUE;
}

/* Worker: the desktop changed size; every buffer of the old size goes once textures let go of it. */
static void
pool_reset (LhrvSession *s)
{
  g_mutex_lock (&s->pool_lock);
  s->gen++;
  for (int i = 0; i < MAX_POOL; i++)
    {
      FrameBuf *b = s->pool[i];
      if (b && !b->in_use)
        {
          frame_buf_free (b);
          s->pool[i] = NULL;
        }
    }
  s->pending = NULL;
  s->pending_posted = FALSE;
  g_clear_pointer (&s->pending_damage, cairo_region_destroy);
  g_mutex_unlock (&s->pool_lock);
}

/* ---- GDI callbacks (worker) ---- */

static BOOL
on_begin_paint (rdpContext *context)
{
  rdpGdi *gdi = context->gdi;
  gdi->primary->hdc->hwnd->invalid->null = TRUE;
  gdi->primary->hdc->hwnd->ninvalid = 0;
  return TRUE;
}

static BOOL
on_end_paint (rdpContext *context)
{
  rdpGdi *gdi = context->gdi;
  HGDI_WND hwnd = gdi->primary->hdc->hwnd;
  cairo_region_t *d;

  if (hwnd->invalid->null)
    return TRUE;
  d = cairo_region_create ();
  if (hwnd->ninvalid > 0 && hwnd->cinvalid)
    for (INT32 i = 0; i < hwnd->ninvalid; i++)
      {
        cairo_rectangle_int_t r = { hwnd->cinvalid[i].x, hwnd->cinvalid[i].y, hwnd->cinvalid[i].w,
                                    hwnd->cinvalid[i].h };
        cairo_region_union_rectangle (d, &r);
      }
  else
    {
      cairo_rectangle_int_t r = { hwnd->invalid->x, hwnd->invalid->y, hwnd->invalid->w, hwnd->invalid->h };
      cairo_region_union_rectangle (d, &r);
    }
  publish_damage (SESSION (context), gdi->primary_buffer, (int) gdi->width, (int) gdi->height, gdi->stride, d);
  cairo_region_destroy (d);
  hwnd->invalid->null = TRUE;
  hwnd->ninvalid = 0;
  return TRUE;
}

static void
post_monitors (LhrvSession *s)
{
  rdpSettings *st = s->context->settings;
  int dw = freerdp_settings_get_uint32 (st, FreeRDP_DesktopWidth);
  int dh = freerdp_settings_get_uint32 (st, FreeRDP_DesktopHeight);
  GArray *mons = g_array_new (FALSE, TRUE, sizeof (LhrvMonitor));

  if (s->monitors)
    for (guint i = 0; i < s->monitors->len; i++)
      {
        LhrvMonitor m = g_array_index (s->monitors, LhrvMonitor, i);
        /* keep only monitors that lie inside the desktop */
        if (m.w > 0 && m.h > 0 && m.x >= 0 && m.y >= 0 && m.x + m.w <= dw && m.y + m.h <= dh)
          g_array_append_val (mons, m);
      }
  if (mons->len == 0)
    {
      LhrvMonitor m = { 0, 0, dw, dh, TRUE };
      g_array_append_val (mons, m);
    }
  LhrvEvent ev = { .type = LHRV_EV_MONITORS, .monitors = mons };
  post (s, &ev);
}

static void
set_monitors (LhrvSession *s, const MONITOR_DEF *defs, UINT32 n)
{
  g_clear_pointer (&s->monitors, g_array_unref);
  s->monitors = g_array_new (FALSE, TRUE, sizeof (LhrvMonitor));
  for (UINT32 i = 0; i < n; i++)
    {
      /* MONITOR_DEF right/bottom are inclusive */
      LhrvMonitor m = { defs[i].left, defs[i].top, defs[i].right - defs[i].left + 1, defs[i].bottom - defs[i].top + 1,
                        (defs[i].flags & MONITOR_PRIMARY) != 0 };
      g_array_append_val (s->monitors, m);
    }
}

static BOOL
on_desktop_resize (rdpContext *context)
{
  LhrvSession *s = SESSION (context);
  rdpSettings *st = context->settings;
  UINT32 w = freerdp_settings_get_uint32 (st, FreeRDP_DesktopWidth);
  UINT32 h = freerdp_settings_get_uint32 (st, FreeRDP_DesktopHeight);

  pool_reset (s);
  if (!gdi_resize (context->gdi, w, h))
    return FALSE;
  post_simple (s, LHRV_EV_DESKTOP, (int) w, (int) h);
  post_monitors (s);
  return TRUE;
}

static BOOL
on_remote_monitors (rdpContext *context, UINT32 count, const MONITOR_DEF *monitors)
{
  LhrvSession *s = SESSION (context);
  set_monitors (s, monitors, count);
  post_monitors (s);
  return TRUE;
}

static UINT
on_reset_graphics (RdpgfxClientContext *gfx, const RDPGFX_RESET_GRAPHICS_PDU *pdu)
{
  rdpGdi *gdi = gfx->custom;
  LhrvSession *s = SESSION (gdi->context);

  set_monitors (s, pdu->monitorDefArray, pdu->monitorCount);
  UINT rc = s->orig_reset_graphics (gfx, pdu); /* resizes through on_desktop_resize, which posts the monitors */
  return rc;
}

/* ---- pointer (worker) ---- */

static BOOL
pointer_new (rdpContext *context, rdpPointer *pointer)
{
  LhrvPointer *p = (LhrvPointer *) pointer;
  gsize stride = (gsize) pointer->width * 4;

  if (pointer->width == 0 || pointer->height == 0)
    return TRUE;
  p->bgra = g_malloc0 (stride * pointer->height);
  if (!freerdp_image_copy_from_pointer_data (p->bgra, PIXEL_FORMAT_BGRA32, stride, 0, 0, pointer->width,
                                             pointer->height, pointer->xorMaskData, pointer->lengthXorMask,
                                             pointer->andMaskData, pointer->lengthAndMask, pointer->xorBpp,
                                             &context->gdi->palette))
    {
      g_clear_pointer (&p->bgra, g_free);
      return FALSE;
    }
  return TRUE;
}

static void
pointer_free (rdpContext *context, rdpPointer *pointer)
{
  (void) context;
  g_clear_pointer (&((LhrvPointer *) pointer)->bgra, g_free);
}

static BOOL
pointer_set (rdpContext *context, rdpPointer *pointer)
{
  LhrvPointer *p = (LhrvPointer *) pointer;
  LhrvEvent ev = { .type = LHRV_EV_CURSOR };

  if (!p->bgra)
    ev.i1 = 0;
  else
    {
      ev.i1 = pointer->width;
      ev.i2 = pointer->height;
      ev.hx = pointer->xPos;
      ev.hy = pointer->yPos;
      ev.bytes = g_bytes_new (p->bgra, (gsize) pointer->width * 4 * pointer->height);
    }
  post (SESSION (context), &ev);
  return TRUE;
}

static BOOL
pointer_set_null (rdpContext *context)
{
  post_simple (SESSION (context), LHRV_EV_CURSOR, 0, 0);
  return TRUE;
}

static BOOL
pointer_set_default (rdpContext *context)
{
  post_simple (SESSION (context), LHRV_EV_CURSOR, -1, 0);
  return TRUE;
}

static BOOL
pointer_set_position (rdpContext *context, UINT32 x, UINT32 y)
{
  (void) context; (void) x; (void) y; /* a Wayland client cannot warp the pointer */
  return TRUE;
}

/* ---- display control (worker) ---- */

static UINT
on_disp_caps (DispClientContext *disp, UINT32 max_monitors, UINT32 a, UINT32 b)
{
  LhrvSession *s = disp->custom;
  (void) a; (void) b;
  s->disp_ready = max_monitors > 0;
  post_simple (s, LHRV_EV_DISP, s->disp_ready, 0);
  return CHANNEL_RC_OK;
}

static void
send_disp (LhrvSession *s, guint32 w, guint32 h, guint32 scale)
{
  if (!s->disp || !s->disp_ready)
    return;
  DISPLAY_CONTROL_MONITOR_LAYOUT m = { 0 };
  m.Flags = DISPLAY_CONTROL_MONITOR_PRIMARY;
  m.Width = w;
  m.Height = h;
  m.Orientation = ORIENTATION_LANDSCAPE;
  m.DesktopScaleFactor = scale;
  m.DeviceScaleFactor = scale >= 180 ? 180 : scale >= 140 ? 140 : 100;
  /* physical size from 96 dpi at the desktop scale, in mm */
  m.PhysicalWidth = (UINT32) (w * 25.4 * 100 / (96.0 * scale));
  m.PhysicalHeight = (UINT32) (h * 25.4 * 100 / (96.0 * scale));
  if (s->disp->SendMonitorLayout (s->disp, 1, &m) != CHANNEL_RC_OK)
    g_debug ("display control layout %ux%u@%u%% not sent", w, h, scale);
}

/* ---- clipboard (worker) ---- */

static void
clip_send_format_list (LhrvSession *s)
{
  if (!s->cliprdr || !s->clip_ready)
    return;
  CLIPRDR_FORMAT fmts[8];
  UINT32 n = 0;
  if (s->files && s->files->len > 0)
    fmts[n++] = (CLIPRDR_FORMAT) { LHRV_CF_FILES, (char *) LHRV_NAME_FILES };
  else if (s->clip_enabled && s->local_ids)
    for (guint i = 0; i < s->local_ids->len && n < G_N_ELEMENTS (fmts); i++)
      {
        guint32 id = g_array_index (s->local_ids, guint32, i);
        const char *name = id == LHRV_CF_HTML ? LHRV_NAME_HTML : id == LHRV_CF_PNG ? LHRV_NAME_PNG
                         : id == LHRV_CF_PNG_MIME ? LHRV_NAME_PNG_MIME : NULL;
        fmts[n++] = (CLIPRDR_FORMAT) { id, (char *) name };
      }
  GString *log = g_string_new (NULL);
  for (UINT32 i = 0; i < n; i++)
    g_string_append_printf (log, " %u:%s", fmts[i].formatId, fmts[i].formatName ? fmts[i].formatName : "");
  g_debug ("clipboard: our format list%s", log->str);
  g_string_free (log, TRUE);
  CLIPRDR_FORMAT_LIST list = { 0 };
  list.common.msgType = CB_FORMAT_LIST;
  list.numFormats = n;
  list.formats = fmts;
  (void) s->cliprdr->ClientFormatList (s->cliprdr, &list);
}

static UINT
clip_server_caps (CliprdrClientContext *c, const CLIPRDR_CAPABILITIES *caps)
{
  LhrvSession *s = c->custom;
  for (UINT32 i = 0; i < caps->cCapabilitiesSets; i++)
    {
      const CLIPRDR_CAPABILITY_SET *set = &caps->capabilitySets[i];
      if (set->capabilitySetType == CB_CAPSTYPE_GENERAL)
        s->clip_server_flags = ((const CLIPRDR_GENERAL_CAPABILITY_SET *) set)->generalFlags;
    }
  return CHANNEL_RC_OK;
}

static UINT
clip_monitor_ready (CliprdrClientContext *c, const CLIPRDR_MONITOR_READY *mr)
{
  LhrvSession *s = c->custom;
  (void) mr;
  CLIPRDR_GENERAL_CAPABILITY_SET gen = { 0 };
  gen.capabilitySetType = CB_CAPSTYPE_GENERAL;
  gen.capabilitySetLength = 12;
  gen.version = CB_CAPS_VERSION_2;
  gen.generalFlags = CB_USE_LONG_FORMAT_NAMES | CB_STREAM_FILECLIP_ENABLED | CB_FILECLIP_NO_FILE_PATHS |
                     CB_HUGE_FILE_SUPPORT_ENABLED;
  CLIPRDR_CAPABILITIES caps = { 0 };
  caps.cCapabilitiesSets = 1;
  caps.capabilitySets = (CLIPRDR_CAPABILITY_SET *) &gen;
  UINT rc = c->ClientCapabilities (c, &caps);
  if (rc != CHANNEL_RC_OK)
    return rc;
  s->clip_ready = TRUE;
  clip_send_format_list (s);
  return CHANNEL_RC_OK;
}

static UINT
clip_server_format_list (CliprdrClientContext *c, const CLIPRDR_FORMAT_LIST *list)
{
  LhrvSession *s = c->custom;
  CLIPRDR_FORMAT_LIST_RESPONSE resp = { 0 };
  resp.common.msgType = CB_FORMAT_LIST_RESPONSE;
  resp.common.msgFlags = CB_RESPONSE_OK;
  UINT rc = c->ClientFormatListResponse (c, &resp);

  /* The host owns the clipboard now: our offer (and any file offer) is gone there. */
  g_clear_pointer (&s->files, g_ptr_array_unref);
  if (!s->clip_enabled)
    return rc;
  GArray *fmts = g_array_new (FALSE, TRUE, sizeof (LhrvFormat));
  g_array_set_clear_func (fmts, format_clear);
  for (UINT32 i = 0; i < list->numFormats; i++)
    {
      LhrvFormat f = { list->formats[i].formatId, g_strdup (list->formats[i].formatName) };
      g_debug ("clipboard: host format %u:%s", f.id, f.name ? f.name : "");
      g_array_append_val (fmts, f);
    }
  LhrvEvent ev = { .type = LHRV_EV_CLIP_FORMATS, .formats = fmts };
  post (s, &ev);
  return rc;
}

static UINT
clip_server_format_list_response (CliprdrClientContext *c, const CLIPRDR_FORMAT_LIST_RESPONSE *r)
{
  (void) c; (void) r;
  return CHANNEL_RC_OK;
}

static void
clip_respond (LhrvSession *s, const guint8 *data, gsize len)
{
  CLIPRDR_FORMAT_DATA_RESPONSE r = { 0 };
  r.common.msgType = CB_FORMAT_DATA_RESPONSE;
  r.common.msgFlags = data ? CB_RESPONSE_OK : CB_RESPONSE_FAIL;
  r.common.dataLen = data ? (UINT32) len : 0;
  r.requestedFormatData = data;
  (void) s->cliprdr->ClientFormatDataResponse (s->cliprdr, &r);
}

static guint64
filetime (gint64 unix_s)
{
  return (guint64) (unix_s + 11644473600LL) * 10000000ULL;
}

static void
clip_respond_files (LhrvSession *s)
{
  guint n = s->files->len;
  FILEDESCRIPTORW *fd = g_new0 (FILEDESCRIPTORW, n);
  BYTE *out = NULL;
  UINT32 out_len = 0;

  for (guint i = 0; i < n; i++)
    {
      LhrvFileEntry *e = g_ptr_array_index (s->files, i);
      guint64 ft = filetime (e->mtime);
      fd[i].dwFlags = FD_ATTRIBUTES | FD_FILESIZE | FD_WRITESTIME | FD_SHOWPROGRESSUI;
      fd[i].dwFileAttributes = e->dir ? FILE_ATTRIBUTE_DIRECTORY : FILE_ATTRIBUTE_NORMAL;
      fd[i].ftLastWriteTime.dwLowDateTime = (DWORD) ft;
      fd[i].ftLastWriteTime.dwHighDateTime = (DWORD) (ft >> 32);
      fd[i].nFileSizeHigh = e->dir ? 0 : (DWORD) (e->size >> 32);
      fd[i].nFileSizeLow = e->dir ? 0 : (DWORD) e->size;
      (void) ConvertUtf8ToWChar (e->name, fd[i].cFileName, G_N_ELEMENTS (fd[i].cFileName));
    }
  UINT rc = cliprdr_serialize_file_list_ex (lhrv_clip_file_list_flags (s->clip_server_flags), fd, n, &out,
                                            &out_len);
  g_free (fd);
  clip_respond (s, rc == CHANNEL_RC_OK ? out : NULL, out_len);
  free (out);
}

static UINT
clip_server_data_request (CliprdrClientContext *c, const CLIPRDR_FORMAT_DATA_REQUEST *req)
{
  LhrvSession *s = c->custom;
  if (req->requestedFormatId == LHRV_CF_FILES && s->files && s->files->len > 0)
    clip_respond_files (s);
  else if (!s->clip_enabled)
    clip_respond (s, NULL, 0);
  else
    post_simple (s, LHRV_EV_CLIP_REQUEST, (int) req->requestedFormatId, 0); /* answered by CMD_CLIP_RESPOND */
  return CHANNEL_RC_OK;
}

static void clip_next_fetch (LhrvSession *s);

static UINT
clip_server_data_response (CliprdrClientContext *c, const CLIPRDR_FORMAT_DATA_RESPONSE *resp)
{
  LhrvSession *s = c->custom;
  LhrvEvent ev = { .type = LHRV_EV_CLIP_DATA, .serial = s->fetch_serial };

  if ((resp->common.msgFlags & CB_RESPONSE_OK) && resp->requestedFormatData)
    ev.bytes = g_bytes_new (resp->requestedFormatData, resp->common.dataLen);
  s->fetch_outstanding = FALSE;
  post (s, &ev);
  clip_next_fetch (s);
  return CHANNEL_RC_OK;
}

static void
clip_next_fetch (LhrvSession *s)
{
  guint64 *f;
  /* cliprdr data responses carry no format id: one request in flight at a time */
  while (!s->fetch_outstanding && (f = g_queue_pop_head (&s->fetches)))
    {
      s->fetch_serial = (guint) (*f >> 32);
      guint32 id = (guint32) *f;
      g_free (f);
      CLIPRDR_FORMAT_DATA_REQUEST req = { 0 };
      req.common.msgType = CB_FORMAT_DATA_REQUEST;
      req.requestedFormatId = id;
      if (s->cliprdr && s->cliprdr->ClientFormatDataRequest (s->cliprdr, &req) == CHANNEL_RC_OK)
        s->fetch_outstanding = TRUE;
      else
        {
          LhrvEvent ev = { .type = LHRV_EV_CLIP_DATA, .serial = s->fetch_serial };
          post (s, &ev);
        }
    }
}

static UINT
clip_server_file_contents_request (CliprdrClientContext *c, const CLIPRDR_FILE_CONTENTS_REQUEST *req)
{
  LhrvSession *s = c->custom;
  CLIPRDR_FILE_CONTENTS_RESPONSE r = { 0 };
  guint8 *buf = NULL;
  guint8 size8[8];
  gboolean ok = FALSE;

  r.common.msgType = CB_FILECONTENTS_RESPONSE;
  r.streamId = req->streamId;
  if (s->files && req->listIndex < s->files->len)
    {
      LhrvFileEntry *e = g_ptr_array_index (s->files, req->listIndex);
      if (req->dwFlags & FILECONTENTS_SIZE)
        {
          for (int i = 0; i < 8; i++)
            size8[i] = (guint8) (e->size >> (8 * i));
          r.requestedData = size8;
          r.cbRequested = 8;
          ok = TRUE;
        }
      else if ((req->dwFlags & FILECONTENTS_RANGE) && !e->dir)
        {
          guint64 off = ((guint64) req->nPositionHigh << 32) | req->nPositionLow;
          guint32 want = MIN (req->cbRequested, 8u * 1024 * 1024);
          int fd = open (e->path, O_RDONLY | O_CLOEXEC);
          if (fd >= 0)
            {
              buf = g_malloc (want ? want : 1);
              gssize got = 0;
              while ((guint32) got < want)
                {
                  ssize_t n = pread (fd, buf + got, want - got, (off_t) (off + got));
                  if (n < 0 && errno == EINTR)
                    continue;
                  if (n <= 0)
                    break;
                  got += n;
                }
              close (fd);
              r.requestedData = buf;
              r.cbRequested = (UINT32) got;
              ok = TRUE;
            }
        }
    }
  r.common.msgFlags = ok ? CB_RESPONSE_OK : CB_RESPONSE_FAIL;
  r.common.dataLen = ok ? 4 + r.cbRequested : 0;
  UINT rc = c->ClientFileContentsResponse (c, &r);
  g_free (buf);
  return rc;
}

static void
clip_setup (LhrvSession *s, CliprdrClientContext *c)
{
  s->cliprdr = c;
  c->custom = s;
  c->ServerCapabilities = clip_server_caps;
  c->MonitorReady = clip_monitor_ready;
  c->ServerFormatList = clip_server_format_list;
  c->ServerFormatListResponse = clip_server_format_list_response;
  c->ServerFormatDataRequest = clip_server_data_request;
  c->ServerFormatDataResponse = clip_server_data_response;
  c->ServerFileContentsRequest = clip_server_file_contents_request;
}

/* ---- channels (worker) ---- */

static void
on_channel_connected (void *ctx, const ChannelConnectedEventArgs *e)
{
  rdpContext *context = ctx;
  LhrvSession *s = SESSION (context);

  freerdp_client_OnChannelConnectedEventHandler (ctx, e);
  if (strcmp (e->name, DISP_DVC_CHANNEL_NAME) == 0)
    {
      s->disp = e->pInterface;
      s->disp->custom = s;
      s->disp->DisplayControlCaps = on_disp_caps;
    }
  else if (strcmp (e->name, CLIPRDR_SVC_CHANNEL_NAME) == 0)
    clip_setup (s, e->pInterface);
  else if (strcmp (e->name, RDPGFX_DVC_CHANNEL_NAME) == 0)
    {
      RdpgfxClientContext *gfx = e->pInterface;
      s->orig_reset_graphics = gfx->ResetGraphics;
      gfx->ResetGraphics = on_reset_graphics;
    }
  else if (strcmp (e->name, RDPEI_DVC_CHANNEL_NAME) == 0)
    {
      g_atomic_int_set (&s->has_touch, 1);
      post_simple (s, LHRV_EV_TOUCH, 1, 0);
    }
}

static void
on_channel_disconnected (void *ctx, const ChannelDisconnectedEventArgs *e)
{
  rdpContext *context = ctx;
  LhrvSession *s = SESSION (context);

  if (strcmp (e->name, DISP_DVC_CHANNEL_NAME) == 0)
    {
      s->disp = NULL;
      s->disp_ready = FALSE;
      post_simple (s, LHRV_EV_DISP, 0, 0);
    }
  else if (strcmp (e->name, CLIPRDR_SVC_CHANNEL_NAME) == 0)
    {
      s->cliprdr = NULL;
      s->clip_ready = FALSE;
    }
  else if (strcmp (e->name, RDPEI_DVC_CHANNEL_NAME) == 0)
    {
      g_atomic_int_set (&s->has_touch, 0);
      post_simple (s, LHRV_EV_TOUCH, 0, 0);
    }
  freerdp_client_OnChannelDisconnectedEventHandler (ctx, e);
}

/* ---- transport: last receive time for the stall detector ---- */

static int
read_pdu (rdpTransport *transport, wStream *st)
{
  rdpContext *context = transport_get_context (transport);
  LhrvSession *s = SESSION (context);
  int rc = s->orig_read_pdu (transport, st);
  if (rc > 0)
    s->last_rx = g_get_monotonic_time ();
  return rc;
}

/* ---- connection callbacks (worker) ---- */

static BOOL
pre_connect (freerdp *instance)
{
  rdpContext *context = instance->context;
  LhrvSession *s = SESSION (context);

  if (PubSub_SubscribeChannelConnected (context->pubSub, on_channel_connected) < 0 ||
      PubSub_SubscribeChannelDisconnected (context->pubSub, on_channel_disconnected) < 0)
    return FALSE;
  const rdpTransportIo *io = freerdp_get_io_callbacks (context);
  if (!io)
    return FALSE;
  rdpTransportIo mine = *io;
  s->orig_read_pdu = io->ReadPdu;
  mine.ReadPdu = read_pdu;
  return freerdp_set_io_callbacks (context, &mine);
}

static BOOL
post_connect (freerdp *instance)
{
  rdpContext *context = instance->context;
  LhrvSession *s = SESSION (context);
  rdpPointer pointer = { 0 };

  if (!gdi_init (instance, PIXEL_FORMAT_BGRX32))
    return FALSE;
  context->update->BeginPaint = on_begin_paint;
  context->update->EndPaint = on_end_paint;
  context->update->DesktopResize = on_desktop_resize;
  context->update->RemoteMonitors = on_remote_monitors;

  pointer.size = sizeof (LhrvPointer);
  pointer.New = pointer_new;
  pointer.Free = pointer_free;
  pointer.Set = pointer_set;
  pointer.SetNull = pointer_set_null;
  pointer.SetDefault = pointer_set_default;
  pointer.SetPosition = pointer_set_position;
  graphics_register_pointer (context->graphics, &pointer);

  post_simple (s, LHRV_EV_DESKTOP, (int) context->gdi->width, (int) context->gdi->height);
  post_monitors (s);
  return TRUE;
}

static void
post_disconnect (freerdp *instance)
{
  gdi_free (instance);
}

static int
verify_x509 (freerdp *instance, const BYTE *pem, size_t length, const char *host, UINT16 port, DWORD flags)
{
  LhrvSession *s = SESSION (instance->context);
  rdpCertificate *cert = freerdp_certificate_new_from_pem ((const char *) pem);
  char *fp = cert ? freerdp_certificate_get_fingerprint_by_hash_ex (cert, "sha256", FALSE) : NULL;
  gboolean ok = fp && s->cert_hex && g_ascii_strcasecmp (fp, s->cert_hex) == 0;
  (void) length; (void) host; (void) port; (void) flags;

  if (!ok)
    s->cert_rejected = TRUE;
  free (fp);
  freerdp_certificate_free (cert);
  return ok ? 2 : 0; /* accept for this session only; never stored */
}

static DWORD
verify_cert_ex (freerdp *instance, const char *host, UINT16 port, const char *cn, const char *subject,
                const char *issuer, const char *fp, DWORD flags)
{
  (void) host; (void) port; (void) cn; (void) subject; (void) issuer; (void) fp; (void) flags;
  SESSION (instance->context)->cert_rejected = TRUE;
  return 0; /* only the pinned fingerprint (verify_x509) is ever accepted */
}

static DWORD
verify_changed_cert_ex (freerdp *instance, const char *host, UINT16 port, const char *cn, const char *subject,
                        const char *issuer, const char *fp, const char *old_subject, const char *old_issuer,
                        const char *old_fp, DWORD flags)
{
  (void) host; (void) port; (void) cn; (void) subject; (void) issuer; (void) fp; (void) old_subject;
  (void) old_issuer; (void) old_fp; (void) flags;
  SESSION (instance->context)->cert_rejected = TRUE;
  return 0;
}

static BOOL
authenticate_ex (freerdp *instance, char **user, char **password, char **domain, rdp_auth_reason reason)
{
  (void) instance; (void) user; (void) password; (void) domain; (void) reason;
  return FALSE; /* never prompt: the credentials given to connect are the only ones */
}

static BOOL
client_new (freerdp *instance, rdpContext *context)
{
  (void) context;
  instance->PreConnect = pre_connect;
  instance->PostConnect = post_connect;
  instance->PostDisconnect = post_disconnect;
  instance->VerifyX509Certificate = verify_x509;
  instance->VerifyCertificateEx = verify_cert_ex;
  instance->VerifyChangedCertificateEx = verify_changed_cert_ex;
  instance->AuthenticateEx = authenticate_ex;
  return TRUE;
}

static int
client_start (rdpContext *context)
{
  (void) context;
  return 0;
}

/* ---- worker ---- */

static void
wipe_password (LhrvSession *s)
{
  if (s->context)
    (void) freerdp_settings_set_string (s->context->settings, FreeRDP_Password, NULL);
  if (s->password)
    {
      memset (s->password, 0, s->password_len);
      g_clear_pointer (&s->password, g_free);
    }
}

static gboolean
configure (LhrvSession *s, rdpSettings *st)
{
  gboolean ok = TRUE;
#define B(k, v) ok = ok && freerdp_settings_set_bool (st, k, v)
#define U(k, v) ok = ok && freerdp_settings_set_uint32 (st, k, v)
#define S(k, v) ok = ok && freerdp_settings_set_string (st, k, v)
  S (FreeRDP_ServerHostname, s->host);
  U (FreeRDP_ServerPort, s->port);
  S (FreeRDP_Username, s->user_name);
  S (FreeRDP_Domain, "");
  S (FreeRDP_Password, s->password);
  B (FreeRDP_NlaSecurity, TRUE);
  B (FreeRDP_TlsSecurity, TRUE);
  B (FreeRDP_RdpSecurity, FALSE);
  B (FreeRDP_ExtSecurity, FALSE);
  B (FreeRDP_ExternalCertificateManagement, TRUE);
  B (FreeRDP_AutoReconnectionEnabled, FALSE);
  U (FreeRDP_ColorDepth, 32);
  U (FreeRDP_DesktopWidth, s->req_w);
  U (FreeRDP_DesktopHeight, s->req_h);
  U (FreeRDP_DesktopScaleFactor, s->req_scale);
  U (FreeRDP_DeviceScaleFactor, s->req_scale >= 180 ? 180 : s->req_scale >= 140 ? 140 : 100);
  B (FreeRDP_SupportGraphicsPipeline, TRUE);
  B (FreeRDP_GfxH264, TRUE);
  B (FreeRDP_GfxAVC444, TRUE);
  B (FreeRDP_GfxAVC444v2, TRUE);
  B (FreeRDP_GfxProgressive, TRUE);
  B (FreeRDP_GfxProgressiveV2, TRUE);
  B (FreeRDP_GfxPlanar, TRUE);
  B (FreeRDP_RemoteFxCodec, TRUE);
  B (FreeRDP_SupportDynamicChannels, TRUE);
  B (FreeRDP_SupportDisplayControl, TRUE);
  B (FreeRDP_DynamicResolutionUpdate, TRUE);
  B (FreeRDP_SupportMonitorLayoutPdu, TRUE);
  B (FreeRDP_RedirectClipboard, TRUE);
  B (FreeRDP_MultiTouchInput, TRUE);
  B (FreeRDP_HasExtendedMouseEvent, TRUE);
  B (FreeRDP_HasHorizontalWheel, TRUE);
  B (FreeRDP_SupportHeartbeatPdu, TRUE);
  B (FreeRDP_AudioPlayback, FALSE);
  B (FreeRDP_AudioCapture, FALSE);
  B (FreeRDP_RemoteConsoleAudio, FALSE);
  /* Network auto-detection: with it, gnome-remote-desktop sends RTT measure requests every 700 ms (70 ms while
   * frames are in flight) as long as the graphics pipeline is active, so silence on the transport means the link
   * stalled, not that the screen is static. */
  B (FreeRDP_NetworkAutoDetect, TRUE);
  ok = ok && freerdp_set_connection_type (st, CONNECTION_TYPE_AUTODETECT);
#undef B
#undef U
#undef S
  return ok;
}

static LumaHopEndReason
end_reason (LhrvSession *s, char **detail)
{
  UINT32 err = freerdp_get_last_error (s->context);
  UINT32 info = freerdp_error_info (s->context->instance);

  if (err != FREERDP_ERROR_SUCCESS)
    *detail = g_strdup_printf ("%s: %s", freerdp_get_last_error_name (err), freerdp_get_last_error_string (err));
  else if (info != 0)
    *detail = g_strdup_printf ("%s: %s", freerdp_get_error_info_name (info), freerdp_get_error_info_string (info));
  else
    *detail = g_strdup ("closed");

  if (s->local_stop)
    return LUMA_HOP_END_LOCAL;
  if (s->cert_rejected)
    {
      g_free (*detail);
      *detail = g_strdup ("certificate does not match the pinned fingerprint");
      return LUMA_HOP_END_REFUSED;
    }
  switch (err)
    {
    case FREERDP_ERROR_SUCCESS:
      return LUMA_HOP_END_CLOSED;
    case FREERDP_ERROR_AUTHENTICATION_FAILED:
    case FREERDP_ERROR_CONNECT_LOGON_FAILURE:
    case FREERDP_ERROR_CONNECT_WRONG_PASSWORD:
    case FREERDP_ERROR_CONNECT_ACCESS_DENIED:
    case FREERDP_ERROR_CONNECT_ACCOUNT_RESTRICTION:
    case FREERDP_ERROR_CONNECT_ACCOUNT_LOCKED_OUT:
    case FREERDP_ERROR_CONNECT_ACCOUNT_EXPIRED:
    case FREERDP_ERROR_CONNECT_ACCOUNT_DISABLED:
    case FREERDP_ERROR_CONNECT_PASSWORD_EXPIRED:
    case FREERDP_ERROR_CONNECT_PASSWORD_CERTAINLY_EXPIRED:
    case FREERDP_ERROR_CONNECT_PASSWORD_MUST_CHANGE:
    case FREERDP_ERROR_CONNECT_NO_OR_MISSING_CREDENTIALS:
    case FREERDP_ERROR_INSUFFICIENT_PRIVILEGES:
    case FREERDP_ERROR_SERVER_DENIED_CONNECTION:
    case FREERDP_ERROR_CONNECT_CLIENT_REVOKED:
    case FREERDP_ERROR_CONNECT_KDC_UNREACHABLE:
      return LUMA_HOP_END_REFUSED;
    default:
      break;
    }
  /* The host ending the session sets an error info (logoff, disconnect by the server or another session). */
  switch (info)
    {
    case ERRINFO_RPC_INITIATED_DISCONNECT:
    case ERRINFO_RPC_INITIATED_LOGOFF:
    case ERRINFO_RPC_INITIATED_DISCONNECT_BY_USER:
    case ERRINFO_LOGOFF_BY_USER:
    case ERRINFO_DISCONNECTED_BY_OTHER_CONNECTION:
    case ERRINFO_SERVER_INSUFFICIENT_PRIVILEGES:
      return LUMA_HOP_END_CLOSED;
    default:
      return LUMA_HOP_END_LOST;
    }
}

static void
run_cmd (LhrvSession *s, Cmd *c)
{
  rdpInput *input = s->context->input;
  rdpClientContext *cctx = (rdpClientContext *) s->context;

  switch (c->type)
    {
    case CMD_KEY:
      (void) freerdp_input_send_keyboard_event_ex (input, c->a, c->b, c->c);
      break;
    case CMD_PAUSE:
      (void) freerdp_input_send_keyboard_pause_event (input);
      break;
    case CMD_SYNC:
      (void) freerdp_input_send_synchronize_event (input, c->a);
      break;
    case CMD_MOUSE:
      (void) freerdp_input_send_mouse_event (input, (UINT16) c->a, (UINT16) c->x, (UINT16) c->y);
      break;
    case CMD_XMOUSE:
      (void) freerdp_input_send_extended_mouse_event (input, (UINT16) c->a, (UINT16) c->x, (UINT16) c->y);
      break;
    case CMD_WHEEL:
      {
        /* 9-bit two's complement rotation, |value| <= 255 per event */
        int left = (int) (gint32) c->b;
        while (left != 0)
          {
            int v = CLAMP (left, -255, 255);
            UINT16 flags = c->a ? PTR_FLAGS_HWHEEL : PTR_FLAGS_WHEEL;
            if (v < 0)
              flags |= PTR_FLAGS_WHEEL_NEGATIVE | ((0x200 + v) & 0xFF);
            else
              flags |= v & 0xFF;
            (void) freerdp_input_send_mouse_event (input, flags, (UINT16) c->x, (UINT16) c->y);
            left -= v;
          }
        break;
      }
    case CMD_TOUCH:
      (void) freerdp_client_handle_touch (cctx, c->a, (INT32) c->b, 0, c->x, c->y);
      break;
    case CMD_DISP:
      send_disp (s, c->a, c->b, c->c);
      break;
    case CMD_CLIP_ENABLE:
      s->clip_enabled = c->a;
      if (!s->clip_enabled)
        {
          /* off: an empty list, so the host stops pasting from us; what we offered before is gone */
          g_clear_pointer (&s->local_ids, g_array_unref);
          clip_send_format_list (s);
        }
      /* on: the view offers what its clipboard holds now (a stale list would have the host ask for formats we no
       * longer hold) */
      break;
    case CMD_CLIP_FORMATS:
      g_clear_pointer (&s->local_ids, g_array_unref);
      s->local_ids = g_steal_pointer (&c->ids);
      g_clear_pointer (&s->files, g_ptr_array_unref);
      clip_send_format_list (s);
      break;
    case CMD_CLIP_RESPOND:
      if (s->cliprdr)
        {
          gsize n = 0;
          const guint8 *d = c->bytes ? g_bytes_get_data (c->bytes, &n) : NULL;
          clip_respond (s, d, n);
        }
      break;
    case CMD_CLIP_FETCH:
      {
        guint64 *f = g_new (guint64, 1);
        *f = ((guint64) c->b << 32) | c->a;
        g_queue_push_tail (&s->fetches, f);
        clip_next_fetch (s);
        break;
      }
    case CMD_FILES:
      g_clear_pointer (&s->files, g_ptr_array_unref);
      s->files = g_steal_pointer (&c->files);
      clip_send_format_list (s);
      break;
    }
}

static gpointer
worker (gpointer data)
{
  LhrvSession *s = data;
  RDP_CLIENT_ENTRY_POINTS ep = { 0 };
  LumaHopEndReason reason;
  char *detail = NULL;

  ep.Version = RDP_CLIENT_INTERFACE_VERSION;
  ep.Size = sizeof (RDP_CLIENT_ENTRY_POINTS_V1);
  ep.ContextSize = sizeof (LhrvContext);
  ep.ClientNew = client_new;
  ep.ClientStart = client_start;
  ep.ClientStop = freerdp_client_common_stop;

  rdpContext *context = freerdp_client_context_new (&ep);
  if (context)
    ((LhrvContext *) context)->s = s;
  g_mutex_lock (&s->ctx_lock);
  s->context = context;
  g_mutex_unlock (&s->ctx_lock);
  if (!s->context)
    {
      wipe_password (s);
      LhrvEvent ev = { .type = LHRV_EV_ENDED, .i1 = LUMA_HOP_END_LOST, .detail = g_strdup ("no RDP context") };
      post (s, &ev);
      session_unref (s);
      return NULL;
    }
  if (!configure (s, s->context->settings) || g_atomic_int_get (&s->stop))
    {
      s->local_stop = g_atomic_int_get (&s->stop);
      wipe_password (s);
      goto ended;
    }

  gboolean up = freerdp_connect (s->context->instance);
  wipe_password (s);
  if (!up)
    {
      s->local_stop = g_atomic_int_get (&s->stop);
      goto ended;
    }
  s->last_rx = g_get_monotonic_time ();
  post_simple (s, LHRV_EV_STATE, LUMA_HOP_VIEW_CONNECTED, 0);

  while (!g_atomic_int_get (&s->stop))
    {
      HANDLE handles[MAXIMUM_WAIT_OBJECTS];
      DWORD n = freerdp_get_event_handles (s->context, handles, MAXIMUM_WAIT_OBJECTS - 1);
      if (n == 0)
        break;
      handles[n++] = s->cmd_event;
      DWORD st = WaitForMultipleObjects (n, handles, FALSE, 250);
      if (st == WAIT_FAILED)
        break;
      if (!freerdp_check_event_handles (s->context))
        break;
      if (freerdp_shall_disconnect_context (s->context))
        break;

      (void) ResetEvent (s->cmd_event);
      Cmd *c;
      while ((c = g_async_queue_try_pop (s->cmds)))
        {
          run_cmd (s, c);
          cmd_free (c);
        }

      gint64 quiet = g_get_monotonic_time () - s->last_rx;
      if (!s->stalled && quiet > LHRV_STALL_US)
        {
          s->stalled = TRUE;
          post_simple (s, LHRV_EV_STATE, LUMA_HOP_VIEW_STALLED, 0);
        }
      else if (s->stalled && quiet <= LHRV_STALL_US)
        {
          s->stalled = FALSE;
          post_simple (s, LHRV_EV_STATE, LUMA_HOP_VIEW_CONNECTED, 0);
        }
    }
  s->local_stop = g_atomic_int_get (&s->stop);
  (void) freerdp_disconnect (s->context->instance);

ended:
  reason = end_reason (s, &detail);
  {
    LhrvEvent ev = { .type = LHRV_EV_ENDED, .i1 = reason, .detail = detail };
    post (s, &ev);
  }
  g_mutex_lock (&s->ctx_lock);
  context = s->context;
  s->context = NULL;
  g_mutex_unlock (&s->ctx_lock);
  freerdp_client_context_free (context);
  session_unref (s);
  return NULL;
}

/* ---- public (main thread) ---- */

LhrvSession *
lhrv_session_new (LhrvEventFunc func, gpointer user)
{
  LhrvSession *s = g_new0 (LhrvSession, 1);
  g_atomic_ref_count_init (&s->ref);
  s->main_ctx = g_main_context_ref_thread_default ();
  s->func = func;
  s->user = user;
  s->cmds = g_async_queue_new ();
  s->cmd_event = CreateEventA (NULL, TRUE, FALSE, NULL);
  s->clip_enabled = TRUE;
  g_mutex_init (&s->pool_lock);
  g_mutex_init (&s->ctx_lock);
  g_queue_init (&s->fetches);
  return s;
}

static void
push (LhrvSession *s, Cmd *c)
{
  g_async_queue_push (s->cmds, c);
  (void) SetEvent (s->cmd_event);
}

void
lhrv_session_stop (LhrvSession *s)
{
  g_atomic_int_set (&s->stop, 1);
  (void) SetEvent (s->cmd_event);
  /* Interrupts a connect in progress; the worker loop exits on the stop flag. */
  g_mutex_lock (&s->ctx_lock);
  if (s->context)
    (void) freerdp_abort_connect_context (s->context);
  g_mutex_unlock (&s->ctx_lock);
}

void
lhrv_session_detach (LhrvSession *s)
{
  s->func = NULL;
  lhrv_session_stop (s);
  if (s->thread)
    g_thread_unref (s->thread);
  s->thread = NULL;
  session_unref (s);
}

static gboolean
parse_address (const char *address, char **host, guint *port, GError **error)
{
  if (address[0] == '/')
    {
      *host = g_strdup (address);
      *port = 3389;
      return TRUE;
    }
  const char *colon = strrchr (address, ':');
  if (!colon || colon == address)
    {
      *host = g_strdup (address);
      *port = 3389;
      return TRUE;
    }
  char *end = NULL;
  guint64 p = g_ascii_strtoull (colon + 1, &end, 10);
  if (!end || *end || p == 0 || p > 65535)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_ARGUMENT, "bad address %s", address);
      return FALSE;
    }
  const char *h = address;
  gsize hl = colon - address;
  if (h[0] == '[' && hl > 2 && h[hl - 1] == ']')
    {
      h++;
      hl -= 2;
    }
  *host = g_strndup (h, hl);
  *port = (guint) p;
  return TRUE;
}

gboolean
lhrv_session_start (LhrvSession *s, const LhrvConnectParams *p, GError **error)
{
  GString *hex = g_string_new (NULL);

  if (s->thread)
    {
      g_string_free (hex, TRUE);
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_BUSY, "already connecting");
      return FALSE;
    }
  for (const char *c = p->cert_sha256 ? p->cert_sha256 : ""; *c; c++)
    if (g_ascii_isxdigit (*c))
      g_string_append_c (hex, g_ascii_tolower (*c));
    else if (*c != ':')
      break;
  if (hex->len != 64)
    {
      g_string_free (hex, TRUE);
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_INVALID_ARGUMENT, "certificate fingerprint must be SHA-256 hex");
      return FALSE;
    }
  if (!parse_address (p->address, &s->host, &s->port, error))
    {
      g_string_free (hex, TRUE);
      return FALSE;
    }
  s->cert_hex = g_string_free (hex, FALSE);
  s->user_name = g_strdup (p->user);
  s->password_len = p->password ? strlen (p->password) + 1 : 1;
  s->password = g_malloc (s->password_len);
  memcpy (s->password, p->password ? p->password : "", s->password_len);
  s->req_w = p->width;
  s->req_h = p->height;
  s->req_scale = p->desktop_scale ? p->desktop_scale : 100;

  s->thread = g_thread_new ("luma-hop-rdp", worker, session_ref (s));
  return TRUE;
}

#define NEW_CMD(t) Cmd *c = g_new0 (Cmd, 1); c->type = (t)

void
lhrv_session_key (LhrvSession *s, guint32 scancode, gboolean down, gboolean repeat)
{
  NEW_CMD (CMD_KEY);
  c->a = down;
  c->b = repeat;
  c->c = scancode;
  push (s, c);
}

void
lhrv_session_pause (LhrvSession *s)
{
  NEW_CMD (CMD_PAUSE);
  push (s, c);
}

void
lhrv_session_sync_locks (LhrvSession *s, guint32 flags)
{
  NEW_CMD (CMD_SYNC);
  c->a = flags;
  push (s, c);
}

void
lhrv_session_mouse (LhrvSession *s, guint16 flags, int x, int y)
{
  NEW_CMD (CMD_MOUSE);
  c->a = flags;
  c->x = x;
  c->y = y;
  push (s, c);
}

void
lhrv_session_xmouse (LhrvSession *s, guint16 flags, int x, int y)
{
  NEW_CMD (CMD_XMOUSE);
  c->a = flags;
  c->x = x;
  c->y = y;
  push (s, c);
}

void
lhrv_session_wheel (LhrvSession *s, gboolean horizontal, int amount, int x, int y)
{
  NEW_CMD (CMD_WHEEL);
  c->a = horizontal;
  c->b = (guint32) amount;
  c->x = x;
  c->y = y;
  push (s, c);
}

void
lhrv_session_touch (LhrvSession *s, guint32 flags, int finger, int x, int y)
{
  NEW_CMD (CMD_TOUCH);
  c->a = flags;
  c->b = (guint32) finger;
  c->x = x;
  c->y = y;
  push (s, c);
}

void
lhrv_session_disp (LhrvSession *s, guint32 w, guint32 h, guint32 scale)
{
  NEW_CMD (CMD_DISP);
  c->a = w;
  c->b = h;
  c->c = scale;
  push (s, c);
}

void
lhrv_session_clip_enable (LhrvSession *s, gboolean enabled)
{
  NEW_CMD (CMD_CLIP_ENABLE);
  c->a = enabled;
  push (s, c);
}

void
lhrv_session_clip_local_formats (LhrvSession *s, const guint32 *ids, guint n)
{
  NEW_CMD (CMD_CLIP_FORMATS);
  c->ids = g_array_sized_new (FALSE, FALSE, sizeof (guint32), n);
  g_array_append_vals (c->ids, ids, n);
  push (s, c);
}

void
lhrv_session_clip_respond (LhrvSession *s, GBytes *data)
{
  NEW_CMD (CMD_CLIP_RESPOND);
  c->bytes = data ? g_bytes_ref (data) : NULL;
  push (s, c);
}

void
lhrv_session_clip_fetch (LhrvSession *s, guint32 id, guint serial)
{
  NEW_CMD (CMD_CLIP_FETCH);
  c->a = id;
  c->b = serial;
  push (s, c);
}

void
lhrv_file_entry_free (gpointer data)
{
  LhrvFileEntry *e = data;
  g_free (e->path);
  g_free (e->name);
  g_free (e);
}

void
lhrv_session_offer_files (LhrvSession *s, GPtrArray *entries)
{
  NEW_CMD (CMD_FILES);
  c->files = entries;
  push (s, c);
}

void
lhrv_session_test_publish (LhrvSession *s, const guint8 *src, int w, int h, gsize stride, const cairo_region_t *damage)
{
  cairo_region_t *d = cairo_region_copy (damage);
  publish_damage (s, src, w, h, stride, d);
  cairo_region_destroy (d);
}
