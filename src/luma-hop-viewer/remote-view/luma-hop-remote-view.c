/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-hop-remote-view.h"
#include "luma-hop-remote-view-private.h"
#include "lhrv-clipfmt.h"
#include "lhrv-geometry.h"
#include "lhrv-keys.h"
#include "lhrv-session.h"

#include <math.h>
#include <string.h>

#include <freerdp/input.h>
#include <freerdp/client.h>

#define DISP_DEBOUNCE_MS 300
#define TAP_MS 250
#define PULL_OUT 24.0         /* logical px outside the picture before a drag leaves it */
#define PULL_NEAR 90.0        /* full screen: this near the lower edge the Shell is asked */
#define TAP_SLOP 8.0          /* logical px a tap may wander */
#define TOUCHPAD_GAIN 1.5     /* remote px per device px moved, before the fit factor */
#define SURFACE_PX_PER_NOTCH 10.0 /* Wayland's axis value per wheel click (mutter, grd DISCRETE_SCROLL_STEP) */

struct _LumaHopRemoteView {
  GtkWidget parent;

  LhrvSession *session;
  LumaHopViewState state;
  int desktop_w, desktop_h;
  GArray *monitors;
  int focused;
  LumaHopFit fit;
  gboolean dynres, has_touch;
  LumaHopInputMode input_mode;
  gboolean clip_shared;

  GdkTexture *texture;
  guint64 frames;
  GdkTexture *cursor_tex;
  int cursor_hx, cursor_hy;
  gboolean cursor_hidden;

  GtkAdjustment *hadj, *vadj;
  GtkScrollablePolicy hpolicy, vpolicy;

  GHashTable *held_keys; /* scancode set */
  guint held_buttons;    /* bit per GDK button */
  double wheel_v, wheel_h;
  int px, py;            /* remote pointer position */

  /* A drag past the picture's rim. LOOSE: the pointer came back from elsewhere with the button down, so no grab brings
   * its motion here any more once it leaves. PUSH: full screen there is no outside; at the lower edge the Shell waits for
   * a push past it, and the drag goes on here meanwhile. */
  enum { PULL_IDLE, PULL_ASKED, PULL_PUSH, PULL_REFUSED, PULL_LOOSE } pull;
  GdkEventSequence *pull_seq;
  gboolean pull_released;   /* let go here before the answer came */

  /* direct touch */
  GHashTable *fingers;   /* GdkEventSequence* -> finger id + 1 */
  guint finger_mask;
  GdkEventSequence *emu_seq;

  /* touchpad */
  struct {
    GHashTable *seqs;    /* GdkEventSequence* -> TpFinger* */
    guint max_fingers;
    gint64 start_us, last_tap_us;
    gboolean moved, dragging;
    double tpx, tpy;     /* precise pointer position */
  } tp;

  guint disp_source;
  guint32 disp_w, disp_h, disp_scale;
  GdkSurface *surface;
  gulong scale_handler;

  GdkClipboard *clipboard;
  gulong clip_handler;
  GdkContentProvider *remote_content;
  GArray *remote_formats; /* LhrvFormat */
  guint fetch_serial;
  GHashTable *fetches;    /* serial -> GTask */
  GdkContentFormats *mimes;
};

enum {
  PROP_0, PROP_STATE, PROP_DESKTOP_WIDTH, PROP_DESKTOP_HEIGHT, PROP_SHOWN_WIDTH, PROP_SHOWN_HEIGHT, PROP_N_MONITORS,
  PROP_FOCUSED_MONITOR, PROP_FIT, PROP_DYNAMIC_RESOLUTION, PROP_INPUT_MODE, PROP_CLIPBOARD_SHARED,
  PROP_HADJUSTMENT, PROP_VADJUSTMENT, PROP_HSCROLL_POLICY, PROP_VSCROLL_POLICY, N_PROPS
};
#define N_OWN_PROPS PROP_HADJUSTMENT
static GParamSpec *props[N_OWN_PROPS];

enum { SIG_DISCONNECTED, SIG_FILES_OFFERED, SIG_PULLED_OUT, N_SIGNALS };
static guint signals[N_SIGNALS];

G_DEFINE_FINAL_TYPE_WITH_CODE (LumaHopRemoteView, luma_hop_remote_view, GTK_TYPE_WIDGET,
                               G_IMPLEMENT_INTERFACE (GTK_TYPE_SCROLLABLE, NULL))

static void offer_local_clipboard (LumaHopRemoteView *self);
static void schedule_disp (LumaHopRemoteView *self);
static void configure_adjustments (LumaHopRemoteView *self);

/* ---------------------------------------------------------------- geometry */

static double
surface_scale (LumaHopRemoteView *self)
{
  GtkNative *native = gtk_widget_get_native (GTK_WIDGET (self));
  GdkSurface *surface = native ? gtk_native_get_surface (native) : NULL;
  return surface ? gdk_surface_get_scale (surface) : gtk_widget_get_scale_factor (GTK_WIDGET (self));
}

static void
shown_rect (LumaHopRemoteView *self, GdkRectangle *r)
{
  if (self->focused >= 0 && self->monitors && (guint) self->focused < self->monitors->len)
    {
      LhrvMonitor *m = &g_array_index (self->monitors, LhrvMonitor, self->focused);
      *r = (GdkRectangle) { m->x, m->y, m->w, m->h };
    }
  else
    *r = (GdkRectangle) { 0, 0, MAX (self->desktop_w, 1), MAX (self->desktop_h, 1) };
}

static void
fill_geom (LumaHopRemoteView *self, LhrvGeom *g)
{
  GtkWidget *w = GTK_WIDGET (self);
  GdkRectangle r;
  double s = surface_scale (self);
  GtkNative *native = gtk_widget_get_native (w);

  shown_rect (self, &r);
  memset (g, 0, sizeof *g);
  g->crop_x = r.x;
  g->crop_y = r.y;
  g->crop_w = r.width;
  g->crop_h = r.height;
  g->widget_w = gtk_widget_get_width (w);
  g->widget_h = gtk_widget_get_height (w);
  g->scale = s;
  g->actual = self->fit == LUMA_HOP_FIT_ACTUAL;
  g->scroll_x = self->hadj ? gtk_adjustment_get_value (self->hadj) : 0;
  g->scroll_y = self->vadj ? gtk_adjustment_get_value (self->vadj) : 0;
  if (native)
    {
      graphene_point_t p;
      double tx, ty;
      gtk_native_get_surface_transform (native, &tx, &ty);
      if (gtk_widget_compute_point (w, GTK_WIDGET (native), &GRAPHENE_POINT_INIT (0, 0), &p))
        {
          g->origin_x = (p.x + tx) * s;
          g->origin_y = (p.y + ty) * s;
        }
    }
}

/* ---------------------------------------------------------------- drawing */

static void
luma_hop_remote_view_snapshot (GtkWidget *widget, GtkSnapshot *snapshot)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (widget);
  LhrvGeom g;
  LhrvLayout l;
  int w = gtk_widget_get_width (widget), h = gtk_widget_get_height (widget);

  gtk_snapshot_append_color (snapshot, &(GdkRGBA) { 0, 0, 0, 1 }, &GRAPHENE_RECT_INIT (0, 0, w, h));
  if (!self->texture)
    return;
  fill_geom (self, &g);
  lhrv_geom_layout (&g, &l);

  /* The whole texture positioned so the shown area fills the layout box; clipped to it. */
  double sx = l.w / g.crop_w, sy = l.h / g.crop_h;
  graphene_rect_t box = GRAPHENE_RECT_INIT (l.x, l.y, l.w, l.h);
  graphene_rect_t all = GRAPHENE_RECT_INIT (l.x - g.crop_x * sx, l.y - g.crop_y * sy,
                                            gdk_texture_get_width (self->texture) * sx,
                                            gdk_texture_get_height (self->texture) * sy);
  gtk_snapshot_push_clip (snapshot, &box);
  gtk_snapshot_append_scaled_texture (snapshot, self->texture,
                                      g.actual || fabs (l.factor - 1.0) < 1e-9 ? GSK_SCALING_FILTER_NEAREST
                                                                               : GSK_SCALING_FILTER_LINEAR,
                                      &all);
  /* Touchpad mode moves a pointer no local cursor shows: draw the host's cursor where it is. */
  if (self->input_mode == LUMA_HOP_INPUT_TOUCHPAD && self->cursor_tex && !self->cursor_hidden)
    {
      double cx, cy;
      lhrv_geom_to_widget (&g, self->px, self->py, &cx, &cy);
      double cs = l.factor / g.scale;
      graphene_rect_t cr = GRAPHENE_RECT_INIT (cx - (self->cursor_hx + 0.5) * cs, cy - (self->cursor_hy + 0.5) * cs,
                                               gdk_texture_get_width (self->cursor_tex) * cs,
                                               gdk_texture_get_height (self->cursor_tex) * cs);
      gtk_snapshot_append_scaled_texture (snapshot, self->cursor_tex, GSK_SCALING_FILTER_LINEAR, &cr);
    }
  gtk_snapshot_pop (snapshot);
}

static void
luma_hop_remote_view_measure (GtkWidget *widget, GtkOrientation o, int for_size, int *min, int *nat, int *min_base,
                              int *nat_base)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (widget);
  GdkRectangle r;
  double s = surface_scale (self);
  (void) for_size;

  shown_rect (self, &r);
  *min = 1; /* the window decides the size (and locks the aspect); the view scales to whatever it gets */
  *nat = (int) ceil ((o == GTK_ORIENTATION_HORIZONTAL ? r.width : r.height) / s);
  *min_base = *nat_base = -1;
}

static void
luma_hop_remote_view_size_allocate (GtkWidget *widget, int width, int height, int baseline)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (widget);
  (void) width; (void) height; (void) baseline;
  configure_adjustments (self);
  schedule_disp (self);
}

/* ---------------------------------------------------------------- scrolling (GtkScrollable) */

static void
configure_adjustment (GtkAdjustment *adj, double content, double page)
{
  if (!adj)
    return;
  double upper = MAX (content, page);
  double value = CLAMP (gtk_adjustment_get_value (adj), 0, upper - page);
  gtk_adjustment_configure (adj, value, 0, upper, page * 0.1, page * 0.9, page);
}

static void
configure_adjustments (LumaHopRemoteView *self)
{
  LhrvGeom g;
  double cw = 0, ch = 0;
  int w = gtk_widget_get_width (GTK_WIDGET (self)), h = gtk_widget_get_height (GTK_WIDGET (self));

  fill_geom (self, &g);
  if (self->fit == LUMA_HOP_FIT_ACTUAL)
    lhrv_geom_content_size (&g, &cw, &ch);
  configure_adjustment (self->hadj, cw, w);
  configure_adjustment (self->vadj, ch, h);
}

static void
on_adjustment_changed (GtkAdjustment *adj, LumaHopRemoteView *self)
{
  (void) adj;
  gtk_widget_queue_draw (GTK_WIDGET (self));
}

static void
set_adjustment (LumaHopRemoteView *self, GtkAdjustment **slot, GtkAdjustment *adj)
{
  if (*slot == adj && adj)
    return;
  if (*slot)
    {
      g_signal_handlers_disconnect_by_func (*slot, on_adjustment_changed, self);
      g_object_unref (*slot);
    }
  *slot = g_object_ref_sink (adj ? adj : gtk_adjustment_new (0, 0, 0, 0, 0, 0));
  g_signal_connect (*slot, "value-changed", G_CALLBACK (on_adjustment_changed), self);
  configure_adjustments (self);
}

/* ---------------------------------------------------------------- dynamic resolution */

static gboolean
disp_fire (gpointer data)
{
  LumaHopRemoteView *self = data;
  guint32 w, h, sc;

  self->disp_source = 0;
  if (!self->session || !self->dynres || self->state == LUMA_HOP_VIEW_DISCONNECTED)
    return G_SOURCE_REMOVE;
  lhrv_geom_disp_request (gtk_widget_get_width (GTK_WIDGET (self)), gtk_widget_get_height (GTK_WIDGET (self)),
                          surface_scale (self), &w, &h, &sc);
  if (w == self->disp_w && h == self->disp_h && sc == self->disp_scale)
    return G_SOURCE_REMOVE;
  if (w == (guint32) self->desktop_w && h == (guint32) self->desktop_h && sc == self->disp_scale)
    return G_SOURCE_REMOVE;
  self->disp_w = w;
  self->disp_h = h;
  self->disp_scale = sc;
  lhrv_session_disp (self->session, w, h, sc);
  return G_SOURCE_REMOVE;
}

static void
schedule_disp (LumaHopRemoteView *self)
{
  /* Only a single-monitor, scale-to-fit view asks the host to follow it; 1:1 keeps the host's size. */
  if (!self->dynres || self->fit != LUMA_HOP_FIT_SCALE || self->focused >= 0 ||
      gtk_widget_get_width (GTK_WIDGET (self)) <= 1)
    return;
  g_clear_handle_id (&self->disp_source, g_source_remove);
  self->disp_source = g_timeout_add (DISP_DEBOUNCE_MS, disp_fire, self);
}

static void
on_surface_scale (GObject *surface, GParamSpec *pspec, LumaHopRemoteView *self)
{
  (void) surface; (void) pspec;
  gtk_widget_queue_resize (GTK_WIDGET (self));
  schedule_disp (self);
}

/* ---------------------------------------------------------------- session events */

static void
set_state (LumaHopRemoteView *self, LumaHopViewState state)
{
  if (self->state == state)
    return;
  self->state = state;
  gtk_accessible_update_state (GTK_ACCESSIBLE (self), GTK_ACCESSIBLE_STATE_BUSY,
                               state == LUMA_HOP_VIEW_CONNECTING || state == LUMA_HOP_VIEW_STALLED, -1);
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_STATE]);
}

static void
notify_shown (LumaHopRemoteView *self)
{
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_SHOWN_WIDTH]);
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_SHOWN_HEIGHT]);
  configure_adjustments (self);
  gtk_widget_queue_resize (GTK_WIDGET (self));
}

static void
take_frame (LumaHopRemoteView *self)
{
  GBytes *bytes;
  int w, h;
  gsize stride;
  cairo_region_t *damage;

  if (!lhrv_session_take_frame (self->session, &bytes, &w, &h, &stride, &damage))
    return;
  GdkMemoryTextureBuilder *b = gdk_memory_texture_builder_new ();
  gdk_memory_texture_builder_set_bytes (b, bytes);
  gdk_memory_texture_builder_set_width (b, w);
  gdk_memory_texture_builder_set_height (b, h);
  gdk_memory_texture_builder_set_stride (b, stride);
  gdk_memory_texture_builder_set_format (b, GDK_MEMORY_B8G8R8X8);
  /* Only the damaged part changes: the renderer re-uploads just that region of its cached copy. */
  if (self->texture && gdk_texture_get_width (self->texture) == w && gdk_texture_get_height (self->texture) == h)
    {
      gdk_memory_texture_builder_set_update_texture (b, self->texture);
      gdk_memory_texture_builder_set_update_region (b, damage);
    }
  GdkTexture *t = gdk_memory_texture_builder_build (b);
  g_object_unref (b);
  g_bytes_unref (bytes);
  cairo_region_destroy (damage);
  g_set_object (&self->texture, t);
  g_object_unref (t);
  self->frames++;
  gtk_widget_queue_draw (GTK_WIDGET (self));
}

static void
set_cursor (LumaHopRemoteView *self, const LhrvEvent *ev)
{
  g_clear_object (&self->cursor_tex);
  g_debug ("cursor %dx%d hot %d,%d image %08x", ev->i1, ev->i2, ev->hx, ev->hy,
           ev->bytes ? g_bytes_hash (ev->bytes) : 0);
  self->cursor_hidden = ev->i1 == 0 && !ev->bytes;
  if (ev->bytes)
    {
      self->cursor_tex = gdk_memory_texture_new (ev->i1, ev->i2, GDK_MEMORY_B8G8R8A8, ev->bytes, (gsize) ev->i1 * 4);
      self->cursor_hx = ev->hx;
      self->cursor_hy = ev->hy;
      GdkCursor *c = gdk_cursor_new_from_texture (self->cursor_tex, ev->hx, ev->hy, NULL);
      gtk_widget_set_cursor (GTK_WIDGET (self), c);
      g_object_unref (c);
    }
  else if (self->cursor_hidden)
    gtk_widget_set_cursor_from_name (GTK_WIDGET (self), "none");
  else
    gtk_widget_set_cursor (GTK_WIDGET (self), NULL);
  if (self->input_mode == LUMA_HOP_INPUT_TOUCHPAD)
    gtk_widget_queue_draw (GTK_WIDGET (self));
}

static void clip_remote_formats (LumaHopRemoteView *self, GArray *formats);
static void clip_local_request (LumaHopRemoteView *self, guint32 id);
static void clip_fetch_done (LumaHopRemoteView *self, guint serial, GBytes *bytes);

static void
end_session (LumaHopRemoteView *self)
{
  g_clear_handle_id (&self->disp_source, g_source_remove);
  if (self->session)
    lhrv_session_detach (g_steal_pointer (&self->session));
  /* fail any paste still waiting on the host */
  GHashTableIter it;
  gpointer task;
  g_hash_table_iter_init (&it, self->fetches);
  while (g_hash_table_iter_next (&it, NULL, &task))
    {
      g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_CLOSED, "remote session ended");
      g_hash_table_iter_remove (&it);
    }
  if (self->remote_content && self->clipboard && gdk_clipboard_get_content (self->clipboard) == self->remote_content)
    gdk_clipboard_set_content (self->clipboard, NULL);
}

static void
on_session_event (gpointer user, const LhrvEvent *ev)
{
  LumaHopRemoteView *self = user;

  /* G_MESSAGES_DEBUG=luma-hop-remote-view: session events (all but frames after the first) with a monotonic stamp */
  if (ev->type != LHRV_EV_FRAME || self->frames == 0)
    g_debug ("event %d %d %d %s at %.1f ms", ev->type, ev->i1, ev->i2, ev->detail ? ev->detail : "",
             g_get_monotonic_time () / 1000.0);

  switch (ev->type)
    {
    case LHRV_EV_STATE:
      set_state (self, ev->i1);
      if (ev->i1 == LUMA_HOP_VIEW_CONNECTED)
        {
          offer_local_clipboard (self);
          schedule_disp (self);
        }
      break;
    case LHRV_EV_ENDED:
      {
        char *detail = g_strdup (ev->detail);
        g_object_ref (self);
        end_session (self);
        self->dynres = FALSE;
        g_object_notify_by_pspec (G_OBJECT (self), props[PROP_DYNAMIC_RESOLUTION]);
        set_state (self, LUMA_HOP_VIEW_DISCONNECTED);
        g_signal_emit (self, signals[SIG_DISCONNECTED], 0, ev->i1, detail);
        g_free (detail);
        g_object_unref (self);
        break;
      }
    case LHRV_EV_FRAME:
      take_frame (self);
      break;
    case LHRV_EV_DESKTOP:
      if (self->desktop_w != ev->i1 || self->desktop_h != ev->i2)
        {
          self->desktop_w = ev->i1;
          self->desktop_h = ev->i2;
          g_object_notify_by_pspec (G_OBJECT (self), props[PROP_DESKTOP_WIDTH]);
          g_object_notify_by_pspec (G_OBJECT (self), props[PROP_DESKTOP_HEIGHT]);
          notify_shown (self);
        }
      break;
    case LHRV_EV_MONITORS:
      {
        guint old_n = self->monitors ? self->monitors->len : 0;
        g_clear_pointer (&self->monitors, g_array_unref);
        self->monitors = g_array_ref (ev->monitors);
        if (self->focused >= (int) self->monitors->len || self->monitors->len < 2)
          {
            if (self->focused != -1)
              {
                self->focused = -1;
                g_object_notify_by_pspec (G_OBJECT (self), props[PROP_FOCUSED_MONITOR]);
              }
          }
        if (old_n != self->monitors->len)
          g_object_notify_by_pspec (G_OBJECT (self), props[PROP_N_MONITORS]);
        notify_shown (self);
        break;
      }
    case LHRV_EV_DISP:
      if (self->dynres != !!ev->i1)
        {
          self->dynres = !!ev->i1;
          g_object_notify_by_pspec (G_OBJECT (self), props[PROP_DYNAMIC_RESOLUTION]);
          schedule_disp (self);
        }
      break;
    case LHRV_EV_CURSOR:
      set_cursor (self, ev);
      break;
    case LHRV_EV_TOUCH:
      self->has_touch = !!ev->i1;
      break;
    case LHRV_EV_CLIP_FORMATS:
      clip_remote_formats (self, ev->formats);
      break;
    case LHRV_EV_CLIP_REQUEST:
      clip_local_request (self, (guint32) ev->i1);
      break;
    case LHRV_EV_CLIP_DATA:
      clip_fetch_done (self, ev->serial, ev->bytes);
      break;
    }
}

/* ---------------------------------------------------------------- input: keyboard */

static gboolean
connected (LumaHopRemoteView *self)
{
  return self->session && (self->state == LUMA_HOP_VIEW_CONNECTED || self->state == LUMA_HOP_VIEW_STALLED);
}

gboolean
lhrv_view_key (LumaHopRemoteView *self, guint keycode, gboolean down)
{
  guint32 sc = lhrv_scancode_from_keycode (keycode);

  if (!connected (self) || sc == 0)
    return FALSE;
  if (sc == LHRV_SC_PAUSE)
    {
      if (down)
        lhrv_session_pause (self->session);
      return TRUE;
    }
  gboolean held = g_hash_table_contains (self->held_keys, GUINT_TO_POINTER (sc));
  if (down)
    {
      g_hash_table_add (self->held_keys, GUINT_TO_POINTER (sc));
      lhrv_session_key (self->session, sc, TRUE, held); /* a second press while held is the key repeating */
    }
  else if (held)
    {
      g_hash_table_remove (self->held_keys, GUINT_TO_POINTER (sc));
      lhrv_session_key (self->session, sc, FALSE, FALSE);
    }
  return TRUE;
}

static gboolean
on_key_pressed (GtkEventControllerKey *c, guint keyval, guint keycode, GdkModifierType state, gpointer self)
{
  (void) c; (void) keyval; (void) state;
  return lhrv_view_key (self, keycode, TRUE);
}

static void
on_key_released (GtkEventControllerKey *c, guint keyval, guint keycode, GdkModifierType state, gpointer self)
{
  (void) c; (void) keyval; (void) state;
  lhrv_view_key (self, keycode, FALSE);
}

static void
release_all (LumaHopRemoteView *self)
{
  gboolean asked = self->pull == PULL_ASKED || self->pull == PULL_PUSH;

  if (self->session)
    {
      GHashTableIter it;
      gpointer sc;
      g_hash_table_iter_init (&it, self->held_keys);
      while (g_hash_table_iter_next (&it, &sc, NULL))
        lhrv_session_key (self->session, GPOINTER_TO_UINT (sc), FALSE, FALSE);
      static const guint16 flags[] = { 0, PTR_FLAGS_BUTTON1, PTR_FLAGS_BUTTON3, PTR_FLAGS_BUTTON2 };
      for (guint b = asked ? 2 : 1; b <= 3; b++)
        if (self->held_buttons & (1u << b))
          lhrv_session_mouse (self->session, flags[b], self->px, self->py);
      if (self->held_buttons & (1u << 8))
        lhrv_session_xmouse (self->session, PTR_XFLAGS_BUTTON1, self->px, self->py);
      if (self->held_buttons & (1u << 9))
        lhrv_session_xmouse (self->session, PTR_XFLAGS_BUTTON2, self->px, self->py);
    }
  g_hash_table_remove_all (self->held_keys);
  self->held_buttons &= self->session && asked ? 1u << 1 : 0;
  /* If the Shell did not take the pointer after all, the button comes up with its answer. */
  self->pull_released |= asked;
}

static void
sync_locks (LumaHopRemoteView *self)
{
  GdkDisplay *display = gtk_widget_get_display (GTK_WIDGET (self));
  GdkSeat *seat = display ? gdk_display_get_default_seat (display) : NULL;
  GdkDevice *kbd = seat ? gdk_seat_get_keyboard (seat) : NULL;
  guint32 flags = 0;

  if (!connected (self) || !kbd)
    return;
  if (gdk_device_get_caps_lock_state (kbd))
    flags |= KBD_SYNC_CAPS_LOCK;
  if (gdk_device_get_num_lock_state (kbd))
    flags |= KBD_SYNC_NUM_LOCK;
  if (gdk_device_get_scroll_lock_state (kbd))
    flags |= KBD_SYNC_SCROLL_LOCK;
  lhrv_session_sync_locks (self->session, flags);
}

static void
on_focus_enter (GtkEventControllerFocus *c, gpointer self)
{
  (void) c;
  sync_locks (self);
}

static void
on_focus_leave (GtkEventControllerFocus *c, gpointer self)
{
  (void) c;
  release_all (self);
}

/* ---------------------------------------------------------------- input: pointer, scroll, touch */

static void
event_point (LumaHopRemoteView *self, GdkEvent *ev, double *x, double *y)
{
  GtkNative *native = gtk_widget_get_native (GTK_WIDGET (self));
  double sx = 0, sy = 0, tx = 0, ty = 0;
  graphene_point_t p;

  gdk_event_get_position (ev, &sx, &sy);
  gtk_native_get_surface_transform (native, &tx, &ty);
  if (!gtk_widget_compute_point (GTK_WIDGET (native), GTK_WIDGET (self), &GRAPHENE_POINT_INIT (sx - tx, sy - ty), &p))
    p = GRAPHENE_POINT_INIT (sx, sy);
  *x = p.x;
  *y = p.y;
}

gboolean
lhrv_view_to_remote (LumaHopRemoteView *self, double x, double y, int *rx, int *ry)
{
  LhrvGeom g;
  fill_geom (self, &g);
  return lhrv_geom_to_remote (&g, x, y, rx, ry);
}

static void
pointer_to (LumaHopRemoteView *self, double x, double y)
{
  lhrv_view_to_remote (self, x, y, &self->px, &self->py);
}

void
lhrv_view_button (LumaHopRemoteView *self, guint button, gboolean down)
{
  guint16 f;
  if (!connected (self))
    return;
  switch (button)
    {
    case 1: f = PTR_FLAGS_BUTTON1; break;
    case 2: f = PTR_FLAGS_BUTTON3; break; /* GDK middle = RDP button 3 */
    case 3: f = PTR_FLAGS_BUTTON2; break; /* GDK right = RDP button 2 */
    case 8: lhrv_session_xmouse (self->session, PTR_XFLAGS_BUTTON1 | (down ? PTR_XFLAGS_DOWN : 0), self->px, self->py);
            goto track;
    case 9: lhrv_session_xmouse (self->session, PTR_XFLAGS_BUTTON2 | (down ? PTR_XFLAGS_DOWN : 0), self->px, self->py);
            goto track;
    default: return;
    }
  lhrv_session_mouse (self->session, f | (down ? PTR_FLAGS_DOWN : 0), self->px, self->py);
track:
  if (down)
    self->held_buttons |= 1u << button;
  else
    self->held_buttons &= ~(1u << button);
}

void
lhrv_view_scroll (LumaHopRemoteView *self, double dx, double dy, gboolean surface_units)
{
  if (!connected (self))
    return;
  double k = surface_units ? 1.0 / SURFACE_PX_PER_NOTCH : 1.0;
  /* RDP: positive vertical rotation scrolls up (away), positive horizontal scrolls right (grd's reading). */
  self->wheel_v += -dy * k * 120.0;
  self->wheel_h += dx * k * 120.0;
  int v = (int) trunc (self->wheel_v), h = (int) trunc (self->wheel_h);
  if (v)
    {
      lhrv_session_wheel (self->session, FALSE, v, self->px, self->py);
      self->wheel_v -= v;
    }
  if (h)
    {
      lhrv_session_wheel (self->session, TRUE, h, self->px, self->py);
      self->wheel_h -= h;
    }
}

static gboolean
on_scroll (GtkEventControllerScroll *c, double dx, double dy, gpointer data)
{
  LumaHopRemoteView *self = data;
  if (!connected (self))
    return FALSE;
  lhrv_view_scroll (self, dx, dy, gtk_event_controller_scroll_get_unit (c) == GDK_SCROLL_UNIT_SURFACE);
  return TRUE;
}

static void
move_pointer (LumaHopRemoteView *self)
{
  lhrv_session_mouse (self->session, PTR_FLAGS_MOVE, self->px, self->py);
}

/* How far outside the drawn picture a point is, in logical pixels; 0 inside. */
static double
beyond (LumaHopRemoteView *self, double x, double y)
{
  LhrvGeom g;
  LhrvLayout l;
  fill_geom (self, &g);
  lhrv_geom_layout (&g, &l);
  double left = MAX (l.x, 0), top = MAX (l.y, 0), right = MIN (l.x + l.w, g.widget_w), bottom = MIN (l.y + l.h, g.widget_h);
  return hypot (MAX (0, MAX (left - x, x - right)), MAX (0, MAX (top - y, y - bottom)));
}

/* Asks once for each way out. A drag that never leaves, or with other buttons down, asks nothing. */
static void
watch_pull (LumaHopRemoteView *self, double x, double y, GdkEventSequence *seq, gboolean left)
{
  gboolean held = seq ? g_hash_table_size (self->fingers) == 1 || seq == self->emu_seq : self->held_buttons == 1u << 1;
  double d = beyond (self, x, y);

  GtkRoot *root = gtk_widget_get_root (GTK_WIDGET (self));
  double low = gtk_widget_get_height (GTK_WIDGET (self)) - y;
  gboolean push = !seq && d <= 0 && low < PULL_NEAR && GTK_IS_WINDOW (root) && gtk_window_is_fullscreen (GTK_WINDOW (root));

  if (d <= 0 && low > PULL_NEAR + 24 && self->pull == PULL_REFUSED)
    self->pull = PULL_IDLE;
  if (!held || self->input_mode != LUMA_HOP_INPUT_DIRECT || (self->pull != PULL_IDLE && self->pull != PULL_LOOSE) ||
      (d < PULL_OUT && !left && !push) || !g_signal_has_handler_pending (self, signals[SIG_PULLED_OUT], 0, FALSE))
    return;
  /* No grab here any more: if there is nothing to pull after all, the release will not be seen. */
  self->pull_released = self->pull == PULL_LOOSE && !push;
  self->pull = push ? PULL_PUSH : PULL_ASKED;
  self->pull_seq = seq;
  g_signal_emit (self, signals[SIG_PULLED_OUT], 0, seq != NULL, push);
}

static int
finger_id (LumaHopRemoteView *self, GdkEventSequence *seq, gboolean create)
{
  gpointer v = g_hash_table_lookup (self->fingers, seq);
  if (v)
    return GPOINTER_TO_INT (v) - 1;
  if (!create)
    return -1;
  for (int i = 0; i < 32; i++)
    if (!(self->finger_mask & (1u << i)))
      {
        self->finger_mask |= 1u << i;
        g_hash_table_insert (self->fingers, seq, GINT_TO_POINTER (i + 1));
        return i;
      }
  return -1;
}

static void
direct_touch (LumaHopRemoteView *self, GdkEvent *ev, GdkEventType type, double x, double y)
{
  GdkEventSequence *seq = gdk_event_get_event_sequence (ev);
  int rx, ry;
  gboolean begin = type == GDK_TOUCH_BEGIN;
  gboolean end = type == GDK_TOUCH_END || type == GDK_TOUCH_CANCEL;

  if (begin && self->pull != PULL_ASKED && self->pull != PULL_PUSH)
    self->pull = PULL_IDLE;
  if (self->pull == PULL_ASKED && seq == self->pull_seq)
    {
      self->pull_released |= end;
      return;
    }
  lhrv_view_to_remote (self, x, y, &rx, &ry);
  if (self->has_touch)
    {
      int id = finger_id (self, seq, begin);
      if (id < 0)
        return;
      guint32 f = begin ? FREERDP_TOUCH_DOWN : type == GDK_TOUCH_UPDATE ? FREERDP_TOUCH_MOTION
                : type == GDK_TOUCH_END ? FREERDP_TOUCH_UP : FREERDP_TOUCH_CANCEL;
      lhrv_session_touch (self->session, f, id, rx, ry);
      if (end)
        {
          self->finger_mask &= ~(1u << id);
          g_hash_table_remove (self->fingers, seq);
        }
      else
        watch_pull (self, x, y, seq, FALSE);
      return;
    }
  /* No touch channel: the first finger is the pointer with button 1 held. */
  if (begin && !self->emu_seq)
    self->emu_seq = seq;
  if (seq != self->emu_seq)
    return;
  self->px = rx;
  self->py = ry;
  move_pointer (self);
  if (begin)
    lhrv_view_button (self, 1, TRUE);
  else if (end)
    {
      lhrv_view_button (self, 1, FALSE);
      self->emu_seq = NULL;
    }
  else
    watch_pull (self, x, y, seq, FALSE);
}

/* The finger is up as far as the host knows; here its events went elsewhere. */
static void
lift_finger (LumaHopRemoteView *self, GdkEventSequence *seq)
{
  int id = finger_id (self, seq, FALSE);
  if (id >= 0)
    {
      lhrv_session_touch (self->session, FREERDP_TOUCH_UP, id, self->px, self->py);
      self->finger_mask &= ~(1u << id);
      g_hash_table_remove (self->fingers, seq);
    }
  else if (seq == self->emu_seq)
    {
      lhrv_view_button (self, 1, FALSE);
      self->emu_seq = NULL;
    }
}

typedef struct {
  double x0, y0, x, y;
} TpFinger;

static void
tp_click (LumaHopRemoteView *self, guint button)
{
  lhrv_view_button (self, button, TRUE);
  lhrv_view_button (self, button, FALSE);
}

static void
touchpad (LumaHopRemoteView *self, GdkEvent *ev, GdkEventType type, double x, double y)
{
  GdkEventSequence *seq = gdk_event_get_event_sequence (ev);
  gint64 now = g_get_monotonic_time ();
  TpFinger *f = g_hash_table_lookup (self->tp.seqs, seq);
  LhrvGeom g;
  LhrvLayout l;

  fill_geom (self, &g);
  lhrv_geom_layout (&g, &l);
  if (type == GDK_TOUCH_BEGIN)
    {
      if (g_hash_table_size (self->tp.seqs) == 0)
        {
          self->tp.start_us = now;
          self->tp.max_fingers = 0;
          self->tp.moved = FALSE;
          self->tp.tpx = self->px;
          self->tp.tpy = self->py;
          /* touch again right after a tap: drag (button held while the finger moves) */
          if (now - self->tp.last_tap_us < TAP_MS * 1000)
            {
              self->tp.dragging = TRUE;
              lhrv_view_button (self, 1, TRUE);
            }
        }
      f = g_new0 (TpFinger, 1);
      f->x0 = f->x = x;
      f->y0 = f->y = y;
      g_hash_table_insert (self->tp.seqs, seq, f);
      self->tp.max_fingers = MAX (self->tp.max_fingers, g_hash_table_size (self->tp.seqs));
      return;
    }
  if (!f)
    return;
  double dx = x - f->x, dy = y - f->y;
  f->x = x;
  f->y = y;
  if (hypot (x - f->x0, y - f->y0) > TAP_SLOP)
    self->tp.moved = TRUE;

  if (type == GDK_TOUCH_UPDATE)
    {
      guint n = g_hash_table_size (self->tp.seqs);
      if (n == 1)
        {
          double k = g.scale * TOUCHPAD_GAIN / l.factor;
          self->tp.tpx = CLAMP (self->tp.tpx + dx * k, g.crop_x, g.crop_x + g.crop_w - 1);
          self->tp.tpy = CLAMP (self->tp.tpy + dy * k, g.crop_y, g.crop_y + g.crop_h - 1);
          self->px = (int) self->tp.tpx;
          self->py = (int) self->tp.tpy;
          move_pointer (self);
          gtk_widget_queue_draw (GTK_WIDGET (self));
        }
      else if (n == 2)
        /* two fingers scroll like a touchpad: content follows the fingers; split the motion between them */
        lhrv_view_scroll (self, -dx / 2, -dy / 2, TRUE);
      return;
    }
  /* end / cancel */
  g_hash_table_remove (self->tp.seqs, seq);
  if (g_hash_table_size (self->tp.seqs) > 0)
    return;
  gboolean quick = now - self->tp.start_us < TAP_MS * 1000 && !self->tp.moved && type == GDK_TOUCH_END;
  if (self->tp.dragging)
    {
      self->tp.dragging = FALSE;
      lhrv_view_button (self, 1, FALSE);
      self->tp.last_tap_us = 0;
    }
  else if (quick && self->tp.max_fingers == 1)
    {
      tp_click (self, 1);
      self->tp.last_tap_us = now;
    }
  else if (quick && self->tp.max_fingers == 2)
    tp_click (self, 3);
}

static gboolean
on_event (GtkEventControllerLegacy *c, GdkEvent *ev, gpointer data)
{
  LumaHopRemoteView *self = data;
  GdkEventType type = gdk_event_get_event_type (ev);
  double x, y;
  (void) c;

  if (!connected (self))
    return FALSE;
  switch (type)
    {
    case GDK_MOTION_NOTIFY:
      if (gdk_event_get_pointer_emulated (ev))
        return TRUE;
      event_point (self, ev, &x, &y);
      if (self->pull == PULL_ASKED)
        return TRUE;
      pointer_to (self, x, y);
      move_pointer (self);
      watch_pull (self, x, y, NULL, FALSE);
      /* motion goes on to the containers too: the window reveals its bar from the pointer over the view */
      return FALSE;
    case GDK_BUTTON_PRESS:
    case GDK_BUTTON_RELEASE:
      if (gdk_event_get_pointer_emulated (ev))
        return TRUE;
      if (self->pull == PULL_ASKED && !self->pull_seq && gdk_button_event_get_button (ev) == 1)
        {
          self->pull_released |= type == GDK_BUTTON_RELEASE;
          return TRUE;
        }
      if (self->pull != PULL_ASKED && self->pull != PULL_PUSH)
        self->pull = PULL_IDLE;
      if (type == GDK_BUTTON_PRESS)
        gtk_widget_grab_focus (GTK_WIDGET (self));
      event_point (self, ev, &x, &y);
      pointer_to (self, x, y);
      lhrv_view_button (self, gdk_button_event_get_button (ev), type == GDK_BUTTON_PRESS);
      return TRUE;
    case GDK_TOUCH_BEGIN:
    case GDK_TOUCH_UPDATE:
    case GDK_TOUCH_END:
    case GDK_TOUCH_CANCEL:
      if (type == GDK_TOUCH_BEGIN)
        gtk_widget_grab_focus (GTK_WIDGET (self));
      event_point (self, ev, &x, &y);
      if (self->input_mode == LUMA_HOP_INPUT_TOUCHPAD)
        touchpad (self, ev, type, x, y);
      else
        direct_touch (self, ev, type, x, y);
      return TRUE;
    default:
      return FALSE;
    }
}

static void
on_pointer_left (GtkEventControllerMotion *c, gpointer data)
{
  LumaHopRemoteView *self = data;
  (void) c;
  if (connected (self) && self->pull == PULL_LOOSE)
    watch_pull (self, 0, 0, NULL, TRUE);
}

/* ---------------------------------------------------------------- clipboard: host -> here */

#define LHRV_TYPE_REMOTE_CONTENT (lhrv_remote_content_get_type ())
G_DECLARE_FINAL_TYPE (LhrvRemoteContent, lhrv_remote_content, LHRV, REMOTE_CONTENT, GdkContentProvider)

struct _LhrvRemoteContent {
  GdkContentProvider parent;
  GWeakRef view;
  GdkContentFormats *formats;
  guint32 text_id, html_id, png_id, dib_id;
};

G_DEFINE_FINAL_TYPE (LhrvRemoteContent, lhrv_remote_content, GDK_TYPE_CONTENT_PROVIDER)

typedef struct {
  char *mime;
  GOutputStream *stream;
  guint32 id;
} FetchData;

static void
fetch_data_free (gpointer p)
{
  FetchData *d = p;
  g_free (d->mime);
  g_clear_object (&d->stream);
  g_free (d);
}

static GdkContentFormats *
remote_ref_formats (GdkContentProvider *p)
{
  return gdk_content_formats_ref (LHRV_REMOTE_CONTENT (p)->formats);
}

static void
remote_write_mime_type_async (GdkContentProvider *p, const char *mime, GOutputStream *stream, int prio,
                              GCancellable *cancellable, GAsyncReadyCallback cb, gpointer data)
{
  LhrvRemoteContent *rc = LHRV_REMOTE_CONTENT (p);
  LumaHopRemoteView *self = g_weak_ref_get (&rc->view);
  GTask *task = g_task_new (p, cancellable, cb, data);
  FetchData *d = g_new0 (FetchData, 1);
  (void) prio;

  g_task_set_source_tag (task, remote_write_mime_type_async);
  d->mime = g_strdup (mime);
  d->stream = g_object_ref (stream);
  if (g_str_has_prefix (mime, "text/plain"))
    d->id = rc->text_id;
  else if (g_str_equal (mime, "text/html"))
    d->id = rc->html_id;
  else if (g_str_equal (mime, "image/png"))
    d->id = rc->png_id ? rc->png_id : rc->dib_id;
  g_task_set_task_data (task, d, fetch_data_free);
  if (!self || !self->session || !d->id || !self->clip_shared)
    {
      g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_NOT_SUPPORTED, "remote clipboard unavailable");
      g_object_unref (task);
      g_clear_object (&self);
      return;
    }
  guint serial = ++self->fetch_serial;
  g_hash_table_insert (self->fetches, GUINT_TO_POINTER (serial), task);
  lhrv_session_clip_fetch (self->session, d->id, serial);
  g_object_unref (self);
}

static gboolean
remote_write_mime_type_finish (GdkContentProvider *p, GAsyncResult *res, GError **error)
{
  (void) p;
  return g_task_propagate_boolean (G_TASK (res), error);
}

static void
lhrv_remote_content_finalize (GObject *o)
{
  LhrvRemoteContent *rc = LHRV_REMOTE_CONTENT (o);
  g_weak_ref_clear (&rc->view);
  gdk_content_formats_unref (rc->formats);
  G_OBJECT_CLASS (lhrv_remote_content_parent_class)->finalize (o);
}

static void
lhrv_remote_content_class_init (LhrvRemoteContentClass *k)
{
  GdkContentProviderClass *pc = GDK_CONTENT_PROVIDER_CLASS (k);
  G_OBJECT_CLASS (k)->finalize = lhrv_remote_content_finalize;
  pc->ref_formats = remote_ref_formats;
  pc->write_mime_type_async = remote_write_mime_type_async;
  pc->write_mime_type_finish = remote_write_mime_type_finish;
}

static void
lhrv_remote_content_init (LhrvRemoteContent *rc)
{
  g_weak_ref_init (&rc->view, NULL);
}

static void
clip_remote_formats (LumaHopRemoteView *self, GArray *formats)
{
  guint32 text = 0, html = 0, png = 0, dib = 0;

  for (guint i = 0; i < formats->len; i++)
    {
      LhrvFormat *f = &g_array_index (formats, LhrvFormat, i);
      if (f->name && g_str_equal (f->name, LHRV_NAME_HTML))
        html = f->id;
      else if (f->name && (g_str_equal (f->name, LHRV_NAME_PNG) || g_str_equal (f->name, "image/png")))
        png = f->id;
      else if (!f->name || !*f->name)
        {
          if (f->id == LHRV_CF_UNICODETEXT)
            text = f->id;
          else if ((f->id == LHRV_CF_DIB || f->id == LHRV_CF_DIBV5) && !dib)
            dib = f->id;
        }
    }
  /* prefer CF_DIB over CF_DIBV5 when both exist */
  for (guint i = 0; i < formats->len; i++)
    if (g_array_index (formats, LhrvFormat, i).id == LHRV_CF_DIB)
      dib = LHRV_CF_DIB;

  if (!self->clipboard || !self->clip_shared)
    return;
  if (!text && !html && !png && !dib)
    {
      /* nothing we can carry (e.g. files from the host): leave our clipboard alone */
      return;
    }
  GdkContentFormatsBuilder *b = gdk_content_formats_builder_new ();
  if (html)
    gdk_content_formats_builder_add_mime_type (b, "text/html");
  if (text)
    {
      gdk_content_formats_builder_add_mime_type (b, "text/plain;charset=utf-8");
      gdk_content_formats_builder_add_mime_type (b, "text/plain");
    }
  if (png || dib)
    gdk_content_formats_builder_add_mime_type (b, "image/png");
  LhrvRemoteContent *rc = g_object_new (LHRV_TYPE_REMOTE_CONTENT, NULL);
  g_weak_ref_set (&rc->view, self);
  rc->formats = gdk_content_formats_builder_free_to_formats (b);
  rc->text_id = text;
  rc->html_id = html;
  rc->png_id = png;
  rc->dib_id = dib;
  g_clear_object (&self->remote_content);
  self->remote_content = GDK_CONTENT_PROVIDER (rc);
  gdk_clipboard_set_content (self->clipboard, self->remote_content);
}

static void
fetch_written (GObject *stream, GAsyncResult *res, gpointer data)
{
  GTask *task = data;
  GError *error = NULL;
  if (g_output_stream_write_all_finish (G_OUTPUT_STREAM (stream), res, NULL, &error))
    g_task_return_boolean (task, TRUE);
  else
    g_task_return_error (task, error);
  g_object_unref (task);
}

static void
clip_fetch_done (LumaHopRemoteView *self, guint serial, GBytes *bytes)
{
  GTask *task = g_hash_table_lookup (self->fetches, GUINT_TO_POINTER (serial));
  GBytes *out = NULL;

  if (!task)
    return;
  g_hash_table_steal (self->fetches, GUINT_TO_POINTER (serial));
  FetchData *d = g_task_get_task_data (task);
  gsize n = 0;
  const guint8 *data = bytes ? g_bytes_get_data (bytes, &n) : NULL;
  if (data)
    {
      if (d->id == LHRV_CF_UNICODETEXT)
        {
          char *t = lhrv_clip_utf8_from_utf16 (data, n);
          if (t)
            out = g_bytes_new_take (t, strlen (t));
        }
      else if (g_str_equal (d->mime, "text/html"))
        {
          char *t = lhrv_clip_html_from_cfhtml (data, n);
          if (t)
            out = g_bytes_new_take (t, strlen (t));
        }
      else if (d->id == LHRV_CF_DIB || d->id == LHRV_CF_DIBV5)
        {
          GdkTexture *t = lhrv_clip_texture_from_dib (data, n);
          if (t)
            {
              out = gdk_texture_save_to_png_bytes (t);
              g_object_unref (t);
            }
        }
      else
        out = g_bytes_ref (bytes); /* PNG as is */
    }
  if (!out)
    {
      g_task_return_new_error (task, G_IO_ERROR, G_IO_ERROR_FAILED, "the host sent no usable clipboard data");
      g_object_unref (task);
      return;
    }
  g_output_stream_write_all_async (d->stream, g_bytes_get_data (out, NULL), g_bytes_get_size (out),
                                   G_PRIORITY_DEFAULT, g_task_get_cancellable (task), fetch_written, task);
  /* keep the data alive until the write finishes */
  g_object_set_data_full (G_OBJECT (task), "lhrv-out", out, (GDestroyNotify) g_bytes_unref);
}

/* ---------------------------------------------------------------- clipboard: here -> host */

static gboolean
clipboard_is_ours (LumaHopRemoteView *self)
{
  return self->remote_content && gdk_clipboard_get_content (self->clipboard) == self->remote_content;
}

static void offer_entries (LumaHopRemoteView *self, GPtrArray *files, guint n_items);
static void enumerate_files_async (LumaHopRemoteView *self, GList *files, gboolean announce);

static void
offer_local_clipboard (LumaHopRemoteView *self)
{
  GdkContentFormats *f;
  guint32 ids[5];
  guint n = 0;

  if (!connected (self) || !self->clipboard || !self->clip_shared || clipboard_is_ours (self))
    return;
  f = gdk_clipboard_get_formats (self->clipboard);
  if (g_log_writer_default_would_drop (G_LOG_LEVEL_DEBUG, G_LOG_DOMAIN) == FALSE)
    {
      char *str = gdk_content_formats_to_string (f);
      g_debug ("clipboard: local formats %s", str);
      g_free (str);
    }
  if (gdk_content_formats_contain_gtype (f, GDK_TYPE_FILE_LIST))
    {
      /* files copied here paste on the host as files */
      enumerate_files_async (self, NULL, FALSE);
      return;
    }
  if (gdk_content_formats_contain_mime_type (f, "text/plain;charset=utf-8") ||
      gdk_content_formats_contain_mime_type (f, "text/plain") || gdk_content_formats_contain_gtype (f, G_TYPE_STRING))
    ids[n++] = LHRV_CF_UNICODETEXT;
  if (gdk_content_formats_contain_mime_type (f, "text/html"))
    ids[n++] = LHRV_CF_HTML;
  if (gdk_content_formats_contain_gtype (f, GDK_TYPE_TEXTURE) || gdk_content_formats_contain_mime_type (f, "image/png"))
    {
      ids[n++] = LHRV_CF_PNG;
      ids[n++] = LHRV_CF_PNG_MIME;
      ids[n++] = LHRV_CF_DIB;
    }
  lhrv_session_clip_local_formats (self->session, ids, n);
}

static void
on_clipboard_changed (GdkClipboard *clipboard, LumaHopRemoteView *self)
{
  (void) clipboard;
  offer_local_clipboard (self);
}

static void
respond (LumaHopRemoteView *self, GBytes *data)
{
  if (self->session)
    lhrv_session_clip_respond (self->session, data);
}

static void
got_text (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = data;
  char *text = gdk_clipboard_read_text_finish (GDK_CLIPBOARD (src), res, NULL);
  GBytes *b = text ? lhrv_clip_utf16_from_utf8 (text, -1) : NULL;
  respond (self, b);
  g_clear_pointer (&b, g_bytes_unref);
  g_free (text);
  g_object_unref (self);
}

static void
got_texture (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = data;
  GdkTexture *t = gdk_clipboard_read_texture_finish (GDK_CLIPBOARD (src), res, NULL);
  guint32 id = GPOINTER_TO_UINT (g_object_get_data (G_OBJECT (self), "lhrv-want"));
  GBytes *b = !t ? NULL : id == LHRV_CF_DIB ? lhrv_clip_dib_from_texture (t) : gdk_texture_save_to_png_bytes (t);
  respond (self, b);
  g_clear_pointer (&b, g_bytes_unref);
  g_clear_object (&t);
  g_object_unref (self);
}

static void
got_html_spliced (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = data;
  GOutputStream *mem = G_OUTPUT_STREAM (src);
  GBytes *b = NULL;
  if (g_output_stream_splice_finish (mem, res, NULL) >= 0)
    {
      GBytes *html = g_memory_output_stream_steal_as_bytes (G_MEMORY_OUTPUT_STREAM (mem));
      gsize n;
      const char *h = g_bytes_get_data (html, &n);
      b = lhrv_clip_cfhtml_from_html (h ? h : "", n);
      g_bytes_unref (html);
    }
  respond (self, b);
  g_clear_pointer (&b, g_bytes_unref);
  g_object_unref (self);
}

static void
got_html_stream (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = data;
  GInputStream *in = gdk_clipboard_read_finish (GDK_CLIPBOARD (src), res, NULL, NULL);
  if (!in)
    {
      respond (self, NULL);
      g_object_unref (self);
      return;
    }
  GOutputStream *mem = g_memory_output_stream_new_resizable ();
  g_output_stream_splice_async (mem, in, G_OUTPUT_STREAM_SPLICE_CLOSE_SOURCE | G_OUTPUT_STREAM_SPLICE_CLOSE_TARGET,
                                G_PRIORITY_DEFAULT, NULL, got_html_spliced, self);
  g_object_unref (mem);
  g_object_unref (in);
}

static void
clip_local_request (LumaHopRemoteView *self, guint32 id)
{
  if (!self->clipboard || !self->clip_shared || clipboard_is_ours (self))
    {
      respond (self, NULL);
      return;
    }
  switch (id)
    {
    case LHRV_CF_UNICODETEXT:
      gdk_clipboard_read_text_async (self->clipboard, NULL, got_text, g_object_ref (self));
      break;
    case LHRV_CF_HTML:
      {
        static const char *mimes[] = { "text/html", NULL };
        gdk_clipboard_read_async (self->clipboard, mimes, G_PRIORITY_DEFAULT, NULL, got_html_stream,
                                  g_object_ref (self));
        break;
      }
    case LHRV_CF_PNG:
    case LHRV_CF_PNG_MIME:
    case LHRV_CF_DIB:
      g_object_set_data (G_OBJECT (self), "lhrv-want", GUINT_TO_POINTER (id));
      gdk_clipboard_read_texture_async (self->clipboard, NULL, got_texture, g_object_ref (self));
      break;
    default:
      respond (self, NULL);
    }
}

/* ---------------------------------------------------------------- files */

typedef struct {
  GList *files;       /* GFile, owned */
  gboolean announce;  /* emit files-offered */
  guint n_items;
} EnumData;

static void
enum_data_free (gpointer p)
{
  EnumData *d = p;
  g_list_free_full (d->files, g_object_unref);
  g_free (d);
}

static void
add_file (GPtrArray *out, GFile *file, const char *rel, GCancellable *c, int depth)
{
  GFileInfo *info = g_file_query_info (file, G_FILE_ATTRIBUTE_STANDARD_TYPE "," G_FILE_ATTRIBUTE_STANDARD_SIZE ","
                                       G_FILE_ATTRIBUTE_TIME_MODIFIED, G_FILE_QUERY_INFO_NONE, c, NULL);
  char *path = g_file_get_path (file);
  if (!info || !path || depth > 32)
    {
      g_clear_object (&info);
      g_free (path);
      return;
    }
  LhrvFileEntry *e = g_new0 (LhrvFileEntry, 1);
  e->path = path;
  e->name = g_strdup (rel);
  e->dir = g_file_info_get_file_type (info) == G_FILE_TYPE_DIRECTORY;
  e->size = e->dir ? 0 : (guint64) g_file_info_get_size (info);
  GDateTime *mt = g_file_info_get_modification_date_time (info);
  e->mtime = mt ? g_date_time_to_unix (mt) : 0;
  g_clear_pointer (&mt, g_date_time_unref);
  g_ptr_array_add (out, e);
  if (e->dir)
    {
      GFileEnumerator *en = g_file_enumerate_children (file, G_FILE_ATTRIBUTE_STANDARD_NAME,
                                                       G_FILE_QUERY_INFO_NOFOLLOW_SYMLINKS, c, NULL);
      GFileInfo *ci;
      while (en && (ci = g_file_enumerator_next_file (en, c, NULL)))
        {
          char *child_rel = g_strconcat (rel, "\\", g_file_info_get_name (ci), NULL);
          GFile *child = g_file_get_child (file, g_file_info_get_name (ci));
          add_file (out, child, child_rel, c, depth + 1);
          g_object_unref (child);
          g_free (child_rel);
          g_object_unref (ci);
        }
      g_clear_object (&en);
    }
  g_object_unref (info);
}

static void
enumerate_thread (GTask *task, gpointer src, gpointer data, GCancellable *c)
{
  EnumData *d = data;
  GPtrArray *out = g_ptr_array_new_with_free_func (lhrv_file_entry_free);
  (void) src;
  for (GList *l = d->files; l; l = l->next)
    {
      char *base = g_file_get_basename (l->data);
      add_file (out, l->data, base, c, 0);
      g_free (base);
    }
  g_task_return_pointer (task, out, (GDestroyNotify) g_ptr_array_unref);
}

static void
enumerated (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (src);
  EnumData *d = g_task_get_task_data (G_TASK (res));
  GPtrArray *entries = g_task_propagate_pointer (G_TASK (res), NULL);
  (void) data;
  if (entries)
    offer_entries (self, entries, d->announce ? d->n_items : 0);
}

static void
start_enumeration (LumaHopRemoteView *self, GList *files, gboolean announce)
{
  EnumData *d = g_new0 (EnumData, 1);
  d->files = files;
  d->announce = announce;
  d->n_items = g_list_length (files);
  GTask *task = g_task_new (self, NULL, enumerated, NULL);
  g_task_set_task_data (task, d, enum_data_free);
  g_task_run_in_thread (task, enumerate_thread);
  g_object_unref (task);
}

static void
got_file_list (GObject *src, GAsyncResult *res, gpointer data)
{
  LumaHopRemoteView *self = data;
  const GValue *v = gdk_clipboard_read_value_finish (GDK_CLIPBOARD (src), res, NULL);
  if (v && G_VALUE_HOLDS (v, GDK_TYPE_FILE_LIST))
    {
      GSList *files = gdk_file_list_get_files (g_value_get_boxed (v));
      GList *list = NULL;
      for (GSList *l = files; l; l = l->next)
        list = g_list_prepend (list, g_object_ref (l->data));
      g_slist_free (files);
      start_enumeration (self, g_list_reverse (list), FALSE);
    }
  g_object_unref (self);
}

static void
enumerate_files_async (LumaHopRemoteView *self, GList *files, gboolean announce)
{
  if (files)
    start_enumeration (self, files, announce);
  else
    gdk_clipboard_read_value_async (self->clipboard, GDK_TYPE_FILE_LIST, G_PRIORITY_DEFAULT, NULL, got_file_list,
                                    g_object_ref (self));
}

static void
offer_entries (LumaHopRemoteView *self, GPtrArray *entries, guint n_items)
{
  if (!self->session || entries->len == 0)
    {
      g_ptr_array_unref (entries);
      return;
    }
  lhrv_session_offer_files (self->session, entries);
  if (n_items)
    g_signal_emit (self, signals[SIG_FILES_OFFERED], 0, n_items);
}

void
luma_hop_remote_view_send_files (LumaHopRemoteView *self, GListModel *files)
{
  GList *list = NULL;
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  if (!connected (self) || !files)
    return;
  for (guint i = g_list_model_get_n_items (files); i > 0; i--)
    {
      GFile *f = g_list_model_get_item (files, i - 1);
      if (G_IS_FILE (f))
        list = g_list_prepend (list, f);
      else
        g_clear_object (&f);
    }
  if (list)
    enumerate_files_async (self, list, TRUE);
}

static gboolean
on_drop (GtkDropTarget *t, const GValue *value, double x, double y, gpointer data)
{
  LumaHopRemoteView *self = data;
  (void) t; (void) x; (void) y;
  if (!connected (self) || !G_VALUE_HOLDS (value, GDK_TYPE_FILE_LIST))
    return FALSE;
  GSList *files = gdk_file_list_get_files (g_value_get_boxed (value));
  GListStore *store = g_list_store_new (G_TYPE_FILE);
  for (GSList *l = files; l; l = l->next)
    g_list_store_append (store, l->data);
  g_slist_free (files);
  luma_hop_remote_view_send_files (self, G_LIST_MODEL (store));
  g_object_unref (store);
  return TRUE;
}

/* ---------------------------------------------------------------- realize / lifecycle */

static void
luma_hop_remote_view_realize (GtkWidget *widget)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (widget);
  GTK_WIDGET_CLASS (luma_hop_remote_view_parent_class)->realize (widget);
  self->surface = gtk_native_get_surface (gtk_widget_get_native (widget));
  if (self->surface)
    self->scale_handler = g_signal_connect (self->surface, "notify::scale", G_CALLBACK (on_surface_scale), self);
  self->clipboard = gtk_widget_get_clipboard (widget);
  self->clip_handler = g_signal_connect (self->clipboard, "changed", G_CALLBACK (on_clipboard_changed), self);
  offer_local_clipboard (self);
}

static void
luma_hop_remote_view_unrealize (GtkWidget *widget)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (widget);
  if (self->surface)
    g_clear_signal_handler (&self->scale_handler, self->surface);
  self->surface = NULL;
  if (self->clipboard)
    {
      g_clear_signal_handler (&self->clip_handler, self->clipboard);
      if (clipboard_is_ours (self))
        gdk_clipboard_set_content (self->clipboard, NULL);
      self->clipboard = NULL;
    }
  GTK_WIDGET_CLASS (luma_hop_remote_view_parent_class)->unrealize (widget);
}

static void
luma_hop_remote_view_dispose (GObject *o)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (o);
  end_session (self);
  g_clear_object (&self->texture);
  g_clear_object (&self->cursor_tex);
  g_clear_object (&self->remote_content);
  if (self->hadj)
    g_signal_handlers_disconnect_by_func (self->hadj, on_adjustment_changed, self);
  if (self->vadj)
    g_signal_handlers_disconnect_by_func (self->vadj, on_adjustment_changed, self);
  g_clear_object (&self->hadj);
  g_clear_object (&self->vadj);
  G_OBJECT_CLASS (luma_hop_remote_view_parent_class)->dispose (o);
}

static void
luma_hop_remote_view_finalize (GObject *o)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (o);
  g_clear_pointer (&self->monitors, g_array_unref);
  g_hash_table_unref (self->held_keys);
  g_hash_table_unref (self->fingers);
  g_hash_table_unref (self->tp.seqs);
  g_hash_table_unref (self->fetches);
  G_OBJECT_CLASS (luma_hop_remote_view_parent_class)->finalize (o);
}

static void
luma_hop_remote_view_get_property (GObject *o, guint id, GValue *v, GParamSpec *pspec)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (o);
  switch (id)
    {
    case PROP_STATE: g_value_set_int (v, self->state); break;
    case PROP_DESKTOP_WIDTH: g_value_set_int (v, self->desktop_w); break;
    case PROP_DESKTOP_HEIGHT: g_value_set_int (v, self->desktop_h); break;
    case PROP_SHOWN_WIDTH: g_value_set_int (v, luma_hop_remote_view_get_shown_width (self)); break;
    case PROP_SHOWN_HEIGHT: g_value_set_int (v, luma_hop_remote_view_get_shown_height (self)); break;
    case PROP_N_MONITORS: g_value_set_uint (v, luma_hop_remote_view_get_n_monitors (self)); break;
    case PROP_FOCUSED_MONITOR: g_value_set_int (v, self->focused); break;
    case PROP_FIT: g_value_set_int (v, self->fit); break;
    case PROP_DYNAMIC_RESOLUTION: g_value_set_boolean (v, self->dynres); break;
    case PROP_INPUT_MODE: g_value_set_int (v, self->input_mode); break;
    case PROP_CLIPBOARD_SHARED: g_value_set_boolean (v, self->clip_shared); break;
    case PROP_HADJUSTMENT: g_value_set_object (v, self->hadj); break;
    case PROP_VADJUSTMENT: g_value_set_object (v, self->vadj); break;
    case PROP_HSCROLL_POLICY: g_value_set_enum (v, self->hpolicy); break;
    case PROP_VSCROLL_POLICY: g_value_set_enum (v, self->vpolicy); break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID (o, id, pspec);
    }
}

static void
luma_hop_remote_view_set_property (GObject *o, guint id, const GValue *v, GParamSpec *pspec)
{
  LumaHopRemoteView *self = LUMA_HOP_REMOTE_VIEW (o);
  switch (id)
    {
    case PROP_FOCUSED_MONITOR: luma_hop_remote_view_set_focused_monitor (self, g_value_get_int (v)); break;
    case PROP_FIT: luma_hop_remote_view_set_fit (self, g_value_get_int (v)); break;
    case PROP_INPUT_MODE: luma_hop_remote_view_set_input_mode (self, g_value_get_int (v)); break;
    case PROP_CLIPBOARD_SHARED: luma_hop_remote_view_set_clipboard_shared (self, g_value_get_boolean (v)); break;
    case PROP_HADJUSTMENT: set_adjustment (self, &self->hadj, g_value_get_object (v)); break;
    case PROP_VADJUSTMENT: set_adjustment (self, &self->vadj, g_value_get_object (v)); break;
    case PROP_HSCROLL_POLICY:
      self->hpolicy = g_value_get_enum (v);
      gtk_widget_queue_resize (GTK_WIDGET (self));
      break;
    case PROP_VSCROLL_POLICY:
      self->vpolicy = g_value_get_enum (v);
      gtk_widget_queue_resize (GTK_WIDGET (self));
      break;
    default: G_OBJECT_WARN_INVALID_PROPERTY_ID (o, id, pspec);
    }
}

static void
luma_hop_remote_view_class_init (LumaHopRemoteViewClass *k)
{
  GObjectClass *oc = G_OBJECT_CLASS (k);
  GtkWidgetClass *wc = GTK_WIDGET_CLASS (k);
  GParamFlags ro = G_PARAM_READABLE | G_PARAM_STATIC_STRINGS | G_PARAM_EXPLICIT_NOTIFY;
  GParamFlags rw = G_PARAM_READWRITE | G_PARAM_STATIC_STRINGS | G_PARAM_EXPLICIT_NOTIFY;

  oc->dispose = luma_hop_remote_view_dispose;
  oc->finalize = luma_hop_remote_view_finalize;
  oc->get_property = luma_hop_remote_view_get_property;
  oc->set_property = luma_hop_remote_view_set_property;
  wc->snapshot = luma_hop_remote_view_snapshot;
  wc->measure = luma_hop_remote_view_measure;
  wc->size_allocate = luma_hop_remote_view_size_allocate;
  wc->realize = luma_hop_remote_view_realize;
  wc->unrealize = luma_hop_remote_view_unrealize;

  /* Enums travel as ints (LumaHopViewState, LumaHopFit, LumaHopInputMode). */
  props[PROP_STATE] = g_param_spec_int ("state", NULL, NULL, 0, LUMA_HOP_VIEW_DISCONNECTED, 0, ro);
  props[PROP_DESKTOP_WIDTH] = g_param_spec_int ("desktop-width", NULL, NULL, 0, G_MAXINT, 0, ro);
  props[PROP_DESKTOP_HEIGHT] = g_param_spec_int ("desktop-height", NULL, NULL, 0, G_MAXINT, 0, ro);
  props[PROP_SHOWN_WIDTH] = g_param_spec_int ("shown-width", NULL, NULL, 0, G_MAXINT, 0, ro);
  props[PROP_SHOWN_HEIGHT] = g_param_spec_int ("shown-height", NULL, NULL, 0, G_MAXINT, 0, ro);
  props[PROP_N_MONITORS] = g_param_spec_uint ("n-monitors", NULL, NULL, 0, G_MAXUINT, 0, ro);
  props[PROP_FOCUSED_MONITOR] = g_param_spec_int ("focused-monitor", NULL, NULL, -1, G_MAXINT, -1, rw);
  props[PROP_FIT] = g_param_spec_int ("fit", NULL, NULL, 0, LUMA_HOP_FIT_ACTUAL, 0, rw);
  props[PROP_DYNAMIC_RESOLUTION] = g_param_spec_boolean ("dynamic-resolution", NULL, NULL, FALSE, ro);
  props[PROP_INPUT_MODE] = g_param_spec_int ("input-mode", NULL, NULL, 0, LUMA_HOP_INPUT_TOUCHPAD, 0, rw);
  props[PROP_CLIPBOARD_SHARED] = g_param_spec_boolean ("clipboard-shared", NULL, NULL, TRUE, rw);
  g_object_class_install_properties (oc, N_OWN_PROPS, props);
  g_object_class_override_property (oc, PROP_HADJUSTMENT, "hadjustment");
  g_object_class_override_property (oc, PROP_VADJUSTMENT, "vadjustment");
  g_object_class_override_property (oc, PROP_HSCROLL_POLICY, "hscroll-policy");
  g_object_class_override_property (oc, PROP_VSCROLL_POLICY, "vscroll-policy");

  signals[SIG_DISCONNECTED] = g_signal_new ("disconnected", G_TYPE_FROM_CLASS (k), G_SIGNAL_RUN_LAST, 0, NULL, NULL,
                                            NULL, G_TYPE_NONE, 2, G_TYPE_INT, G_TYPE_STRING);
  signals[SIG_FILES_OFFERED] = g_signal_new ("files-offered", G_TYPE_FROM_CLASS (k), G_SIGNAL_RUN_LAST, 0, NULL, NULL,
                                             NULL, G_TYPE_NONE, 1, G_TYPE_UINT);

  signals[SIG_PULLED_OUT] = g_signal_new ("pulled-out", G_TYPE_FROM_CLASS (k), G_SIGNAL_RUN_LAST, 0, NULL, NULL,
                                          NULL, G_TYPE_NONE, 2, G_TYPE_BOOLEAN, G_TYPE_BOOLEAN);

  gtk_widget_class_set_accessible_role (wc, GTK_ACCESSIBLE_ROLE_APPLICATION);
  gtk_widget_class_set_css_name (wc, "luma-hop-remote-view");
}

static void
luma_hop_remote_view_init (LumaHopRemoteView *self)
{
  GtkWidget *w = GTK_WIDGET (self);
  GtkEventController *c;

  self->focused = -1;
  self->clip_shared = TRUE;
  self->held_keys = g_hash_table_new (NULL, NULL);
  self->fingers = g_hash_table_new (NULL, NULL);
  self->tp.seqs = g_hash_table_new_full (NULL, NULL, NULL, g_free);
  self->fetches = g_hash_table_new_full (NULL, NULL, NULL, g_object_unref);
  set_adjustment (self, &self->hadj, NULL);
  set_adjustment (self, &self->vadj, NULL);

  gtk_widget_set_focusable (w, TRUE);
  gtk_widget_set_focus_on_click (w, TRUE);
  gtk_widget_set_overflow (w, GTK_OVERFLOW_HIDDEN);
  gtk_accessible_update_property (GTK_ACCESSIBLE (self), GTK_ACCESSIBLE_PROPERTY_LABEL, "Remote screen",
                                  GTK_ACCESSIBLE_PROPERTY_DESCRIPTION,
                                  "Keyboard, pointer and touch go to the remote computer", -1);

  c = gtk_event_controller_key_new ();
  g_signal_connect (c, "key-pressed", G_CALLBACK (on_key_pressed), self);
  g_signal_connect (c, "key-released", G_CALLBACK (on_key_released), self);
  gtk_widget_add_controller (w, c);

  c = gtk_event_controller_focus_new ();
  g_signal_connect (c, "enter", G_CALLBACK (on_focus_enter), self);
  g_signal_connect (c, "leave", G_CALLBACK (on_focus_leave), self);
  gtk_widget_add_controller (w, c);

  c = gtk_event_controller_scroll_new (GTK_EVENT_CONTROLLER_SCROLL_BOTH_AXES);
  g_signal_connect (c, "scroll", G_CALLBACK (on_scroll), self);
  gtk_widget_add_controller (w, c);

  c = gtk_event_controller_motion_new ();
  g_signal_connect (c, "leave", G_CALLBACK (on_pointer_left), self);
  gtk_widget_add_controller (w, c);

  c = gtk_event_controller_legacy_new ();
  g_signal_connect (c, "event", G_CALLBACK (on_event), self);
  gtk_widget_add_controller (w, c);

  GtkDropTarget *drop = gtk_drop_target_new (GDK_TYPE_FILE_LIST, GDK_ACTION_COPY);
  g_signal_connect (drop, "drop", G_CALLBACK (on_drop), self);
  gtk_widget_add_controller (w, GTK_EVENT_CONTROLLER (drop));
}

/* ---------------------------------------------------------------- public API */

void
luma_hop_remote_view_pull_ended (LumaHopRemoteView *self, LumaHopPullEnd end)
{
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  if (self->pull != PULL_ASKED && self->pull != PULL_PUSH)
    return;
  GdkEventSequence *seq = self->pull_seq;
  self->pull_seq = NULL;
  self->pull = end == LUMA_HOP_PULL_NOTHING ? PULL_REFUSED : end == LUMA_HOP_PULL_BACK && !seq ? PULL_LOOSE : PULL_IDLE;
  if (!connected (self) || (end == LUMA_HOP_PULL_NOTHING && !self->pull_released) || self->pull == PULL_LOOSE)
    return;
  if (seq)
    lift_finger (self, seq);
  else if (self->held_buttons & (1u << 1))
    lhrv_view_button (self, 1, FALSE);
}

void
luma_hop_remote_view_get_picture (LumaHopRemoteView *self, graphene_rect_t *drawn, GdkRectangle *shown)
{
  LhrvGeom g;
  LhrvLayout l;
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  fill_geom (self, &g);
  lhrv_geom_layout (&g, &l);
  *drawn = GRAPHENE_RECT_INIT (l.x, l.y, l.w, l.h);
  shown_rect (self, shown);
}

LumaHopRemoteView *
luma_hop_remote_view_new (void)
{
  return g_object_new (LUMA_HOP_TYPE_REMOTE_VIEW, NULL);
}

gboolean
luma_hop_remote_view_connect (LumaHopRemoteView *self, const char *address, const char *user, const char *password,
                              const char *cert_sha256, GError **error)
{
  g_return_val_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self), FALSE);
  g_return_val_if_fail (address && user, FALSE);

  if (self->session)
    {
      g_set_error (error, G_IO_ERROR, G_IO_ERROR_BUSY, "already connected");
      return FALSE;
    }
  LhrvConnectParams p = { .address = address, .user = user, .password = password, .cert_sha256 = cert_sha256 };
  int w = gtk_widget_get_width (GTK_WIDGET (self)), h = gtk_widget_get_height (GTK_WIDGET (self));
  lhrv_geom_disp_request (w > 1 ? w : 1280, h > 1 ? h : 800, surface_scale (self), &p.width, &p.height,
                          &p.desktop_scale);
  self->session = lhrv_session_new (on_session_event, self);
  if (!lhrv_session_start (self->session, &p, error))
    {
      lhrv_session_detach (g_steal_pointer (&self->session));
      return FALSE;
    }
  self->disp_w = self->disp_h = self->disp_scale = 0;
  if (!self->clip_shared)
    lhrv_session_clip_enable (self->session, FALSE);
  set_state (self, LUMA_HOP_VIEW_CONNECTING);
  return TRUE;
}

void
luma_hop_remote_view_disconnect (LumaHopRemoteView *self)
{
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  if (self->session)
    {
      release_all (self);
      lhrv_session_stop (self->session); /* the worker reports LOCAL through "disconnected" */
    }
}

LumaHopViewState luma_hop_remote_view_get_state (LumaHopRemoteView *self) { return self->state; }
int luma_hop_remote_view_get_desktop_width (LumaHopRemoteView *self) { return self->desktop_w; }
int luma_hop_remote_view_get_desktop_height (LumaHopRemoteView *self) { return self->desktop_h; }

guint
luma_hop_remote_view_get_n_monitors (LumaHopRemoteView *self)
{
  return self->monitors ? self->monitors->len : 0;
}

gboolean
luma_hop_remote_view_get_monitor (LumaHopRemoteView *self, guint index, GdkRectangle *rect, gboolean *primary)
{
  if (!self->monitors || index >= self->monitors->len)
    return FALSE;
  LhrvMonitor *m = &g_array_index (self->monitors, LhrvMonitor, index);
  if (rect)
    *rect = (GdkRectangle) { m->x, m->y, m->w, m->h };
  if (primary)
    *primary = m->primary;
  return TRUE;
}

void
luma_hop_remote_view_set_focused_monitor (LumaHopRemoteView *self, int index)
{
  if (index < -1 || (index >= 0 && (guint) index >= luma_hop_remote_view_get_n_monitors (self)))
    index = -1;
  if (self->focused == index)
    return;
  self->focused = index;
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_FOCUSED_MONITOR]);
  notify_shown (self);
  gtk_widget_queue_draw (GTK_WIDGET (self));
}

int luma_hop_remote_view_get_focused_monitor (LumaHopRemoteView *self) { return self->focused; }

int
luma_hop_remote_view_get_shown_width (LumaHopRemoteView *self)
{
  GdkRectangle r;
  shown_rect (self, &r);
  return self->desktop_w ? r.width : 0;
}

int
luma_hop_remote_view_get_shown_height (LumaHopRemoteView *self)
{
  GdkRectangle r;
  shown_rect (self, &r);
  return self->desktop_h ? r.height : 0;
}

void
luma_hop_remote_view_set_fit (LumaHopRemoteView *self, LumaHopFit fit)
{
  if (self->fit == fit)
    return;
  self->fit = fit;
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_FIT]);
  configure_adjustments (self);
  gtk_widget_queue_resize (GTK_WIDGET (self));
  schedule_disp (self);
}

LumaHopFit luma_hop_remote_view_get_fit (LumaHopRemoteView *self) { return self->fit; }
gboolean luma_hop_remote_view_get_dynamic_resolution (LumaHopRemoteView *self) { return self->dynres; }

void
luma_hop_remote_view_set_input_mode (LumaHopRemoteView *self, LumaHopInputMode mode)
{
  if (self->input_mode == mode)
    return;
  self->input_mode = mode;
  g_hash_table_remove_all (self->tp.seqs);
  self->tp.dragging = FALSE;
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_INPUT_MODE]);
  gtk_widget_queue_draw (GTK_WIDGET (self));
}

LumaHopInputMode luma_hop_remote_view_get_input_mode (LumaHopRemoteView *self) { return self->input_mode; }

void
luma_hop_remote_view_set_clipboard_shared (LumaHopRemoteView *self, gboolean shared)
{
  shared = !!shared;
  if (self->clip_shared == shared)
    return;
  self->clip_shared = shared;
  if (self->session)
    lhrv_session_clip_enable (self->session, shared);
  if (!shared && self->clipboard && clipboard_is_ours (self))
    gdk_clipboard_set_content (self->clipboard, NULL);
  if (shared)
    offer_local_clipboard (self);
  g_object_notify_by_pspec (G_OBJECT (self), props[PROP_CLIPBOARD_SHARED]);
}

gboolean luma_hop_remote_view_get_clipboard_shared (LumaHopRemoteView *self) { return self->clip_shared; }

void
luma_hop_remote_view_send_keys (LumaHopRemoteView *self, LumaHopSpecialKeys keys)
{
  gsize n;
  const guint32 *seq = lhrv_special_keys (keys, &n);
  if (!connected (self) || !seq)
    return;
  for (gsize i = 0; i < n; i++)
    lhrv_session_key (self->session, seq[i], TRUE, FALSE);
  for (gsize i = n; i > 0; i--)
    lhrv_session_key (self->session, seq[i - 1], FALSE, FALSE);
}

void
luma_hop_remote_view_move_pointer (LumaHopRemoteView *self, double x, double y)
{
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  if (!connected (self))
    return;
  pointer_to (self, x, y);
  move_pointer (self);
  gtk_widget_queue_draw (GTK_WIDGET (self));
}

void
luma_hop_remote_view_press_button (LumaHopRemoteView *self, guint button, gboolean pressed)
{
  g_return_if_fail (LUMA_HOP_IS_REMOTE_VIEW (self));
  lhrv_view_button (self, button, pressed);
}

/* ---------------------------------------------------------------- test hooks */

guint64 lhrv_view_get_frame_count (LumaHopRemoteView *self) { return self->frames; }
GdkTexture *lhrv_view_get_texture (LumaHopRemoteView *self) { return self->texture; }
int lhrv_view_get_pointer_x (LumaHopRemoteView *self) { return self->px; }
int lhrv_view_get_pointer_y (LumaHopRemoteView *self) { return self->py; }
guint lhrv_view_get_held_key_count (LumaHopRemoteView *self) { return g_hash_table_size (self->held_keys); }
void lhrv_view_release_all (LumaHopRemoteView *self) { release_all (self); }
void lhrv_view_motion (LumaHopRemoteView *self, double x, double y)
{
  if (!connected (self))
    return;
  pointer_to (self, x, y);
  move_pointer (self);
}
