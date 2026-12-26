/* SPDX-License-Identifier: Apache-2.0 */
#include "view.h"

#include <stdlib.h>
#include <string.h>

#include "fractional-scale-v1-client-protocol.h"
#include "idle-inhibit-unstable-v1-client-protocol.h"
#include "viewporter-client-protocol.h"
#include "xdg-shell-client-protocol.h"
#include "xdg-toplevel-tag-v1-client-protocol.h"

/* The states of luma_borrow_window_v1. */
enum { ACTIVATED = 1, MAXIMIZED = 2, FULLSCREEN = 4, TILED_LEFT = 8, TILED_RIGHT = 16, TILED_TOP = 32, TILED_BOTTOM = 64, RESIZING = 128 };

/* Around the window geometry a pointer still reaches the app, for its resize handles. The shadow does not. */
#define HANDLES 10
/* A window nobody sees gets no frame callbacks. The host is told now and then, so it does not think we are gone. */
#define HIDDEN_US 1000000
/* An app may refuse a size. Then the compositor is answered with what there is. */
#define ANSWER_US 3000000

static void show_if_complete (Window *w);

Window *
window_find (uint32_t id)
{
  Window *w;

  wl_list_for_each (w, &view.windows, link)
    if (w->open.window == id)
      return w;
  return NULL;
}

Window *
window_of (struct wl_surface *wl)
{
  return wl ? wl_surface_get_user_data (wl) : NULL;
}

/* Sizes and states */

static void
tell_configure (Window *w)
{
  uint8_t body[24];
  Writer m = { body, 0, sizeof body };
  int width = w->next.width, height = w->next.height;

  if (!w->toplevel || !w->configured)
    return;
  if (!width || !height)
    {
      width = w->has_state ? (int) w->state.width : (int) w->waiting.width;
      height = w->has_state ? (int) w->state.height : (int) w->waiting.height;
      if (w->bound_width && w->bound_height)
        {
          width = width < w->bound_width ? width : w->bound_width;
          height = height < w->bound_height ? height : w->bound_height;
        }
    }
  if (width == w->told.width && height == w->told.height && w->next.states == w->told.states && w->scale120 == w->told.scale120)
    return;
  w->told.width = width;
  w->told.height = height;
  w->told.states = w->next.states;
  w->told.scale120 = w->scale120;
  write_u32 (&m, w->open.window);
  write_u32 (&m, (uint32_t) width);
  write_u32 (&m, (uint32_t) height);
  write_u32 (&m, w->next.states);
  write_u32 (&m, w->scale120);
  write_u32 (&m, view.refresh_mhz);
  send_control (MSG_WINDOW_CONFIGURE, &m);
}

/* Which of the compositor's wishes does a picture of this size fulfil? */
static void
answer (Window *w, uint32_t width, uint32_t height)
{
  int found = -1;
  int64_t now = now_us ();

  for (int i = 0; i < w->n_asks; i++)
    if ((w->asks[i].width == (int) width && w->asks[i].height == (int) height) || !w->asks[i].width ||
        now - w->asks[i].at > ANSWER_US)
      found = i;
  /* The app chose a size of its own. */
  if (found < 0 && w->n_asks && w->has_state && (w->state.width != width || w->state.height != height))
    found = w->n_asks - 1;
  if (found < 0)
    return;
  xdg_surface_ack_configure (w->xdg, w->asks[found].serial);
  w->n_asks -= found + 1;
  memmove (w->asks, w->asks + found + 1, (size_t) w->n_asks * sizeof w->asks[0]);
}

static void
xdg_surface_configured (void *data, struct xdg_surface *xdg, uint32_t serial)
{
  Window *w = data;
  int n;

  (void) xdg;
  if (w->n_asks == 16)
    {
      w->n_asks--;
      memmove (w->asks, w->asks + 1, 15 * sizeof w->asks[0]);
    }
  n = w->n_asks++;
  w->asks[n].serial = serial;
  w->asks[n].width = w->toplevel ? w->next.width : 0;
  w->asks[n].height = w->toplevel ? w->next.height : 0;
  w->asks[n].at = now_us ();
  w->configured = true;
  tell_configure (w);
  if (w->has_waiting)
    show_if_complete (w);
  if (w->n_asks && w->has_state)
    {
      n = w->n_asks;
      answer (w, w->state.width, w->state.height);
      if (n != w->n_asks)
        wl_surface_commit (w->wl);
    }
}

static const struct xdg_surface_listener xdg_surface_listener = { xdg_surface_configured };

static void
toplevel_configure (void *data, struct xdg_toplevel *toplevel, int32_t width, int32_t height, struct wl_array *states)
{
  Window *w = data;
  uint32_t *s;

  (void) toplevel;
  w->next.width = width;
  w->next.height = height;
  w->next.states = 0;
  wl_array_for_each (s, states)
    switch (*s)
      {
      case XDG_TOPLEVEL_STATE_ACTIVATED: w->next.states |= ACTIVATED; break;
      case XDG_TOPLEVEL_STATE_MAXIMIZED: w->next.states |= MAXIMIZED; break;
      case XDG_TOPLEVEL_STATE_FULLSCREEN: w->next.states |= FULLSCREEN; break;
      case XDG_TOPLEVEL_STATE_TILED_LEFT: w->next.states |= TILED_LEFT; break;
      case XDG_TOPLEVEL_STATE_TILED_RIGHT: w->next.states |= TILED_RIGHT; break;
      case XDG_TOPLEVEL_STATE_TILED_TOP: w->next.states |= TILED_TOP; break;
      case XDG_TOPLEVEL_STATE_TILED_BOTTOM: w->next.states |= TILED_BOTTOM; break;
      case XDG_TOPLEVEL_STATE_RESIZING: w->next.states |= RESIZING; break;
      default: break;
      }
}

static void
toplevel_close (void *data, struct xdg_toplevel *toplevel)
{
  Window *w = data;
  uint8_t body[4];
  Writer m = { body, 0, sizeof body };

  (void) toplevel;
  write_u32 (&m, w->open.window);
  send_control (MSG_WINDOW_CLOSE, &m);
}

static void
toplevel_bounds (void *data, struct xdg_toplevel *toplevel, int32_t width, int32_t height)
{
  Window *w = data;

  (void) toplevel;
  w->bound_width = width;
  w->bound_height = height;
}

static void
toplevel_capabilities (void *data, struct xdg_toplevel *toplevel, struct wl_array *capabilities)
{
  (void) data;
  (void) toplevel;
  (void) capabilities;
}

static const struct xdg_toplevel_listener toplevel_listener = { toplevel_configure, toplevel_close, toplevel_bounds, toplevel_capabilities };

static void
popup_configure (void *data, struct xdg_popup *popup, int32_t x, int32_t y, int32_t width, int32_t height)
{
  (void) data, (void) popup, (void) x, (void) y, (void) width, (void) height;
}

static void
popup_done (void *data, struct xdg_popup *popup)
{
  uint8_t body[1];
  Writer m = { body, 0, sizeof body };

  (void) data;
  (void) popup;
  write_u8 (&m, EVENT_DISMISS);
  send_event (0, &m);
}

static void
popup_repositioned (void *data, struct xdg_popup *popup, uint32_t token)
{
  (void) data, (void) popup, (void) token;
}

static const struct xdg_popup_listener popup_listener = { popup_configure, popup_done, popup_repositioned };

static void
preferred_scale (void *data, struct wp_fractional_scale_v1 *fraction, uint32_t scale120)
{
  Window *w = data;

  (void) fraction;
  if (scale120 < 30 || scale120 > 1200)
    return;
  w->scale120 = scale120;
  tell_configure (w);
}

static const struct wp_fractional_scale_v1_listener fraction_listener = { preferred_scale };

/* Making and ending windows */

static struct xdg_positioner *
positioner_new (const WindowState *s, const Window *parent)
{
  struct xdg_positioner *p = xdg_wm_base_create_positioner (view.wm_base);
  /* Places are relative to the toplevel, xdg-shell wants them relative to the parent. */
  int x = s->x - (parent->popup ? parent->state.x : 0), y = s->y - (parent->popup ? parent->state.y : 0);

  xdg_positioner_set_size (p, s->width ? (int) s->width : 1, s->height ? (int) s->height : 1);
  xdg_positioner_set_anchor_rect (p, x, y, 1, 1);
  xdg_positioner_set_anchor (p, XDG_POSITIONER_ANCHOR_TOP_LEFT);
  xdg_positioner_set_gravity (p, XDG_POSITIONER_GRAVITY_BOTTOM_RIGHT);
  /* The host has placed it with the work area it knows; when that was wrong it still has to be on the screen. */
  xdg_positioner_set_constraint_adjustment (p, XDG_POSITIONER_CONSTRAINT_ADJUSTMENT_SLIDE_X | XDG_POSITIONER_CONSTRAINT_ADJUSTMENT_SLIDE_Y);
  return p;
}

static void
apply_awake (Window *w)
{
  if (!view.inhibit || !w->wl)
    return;
  if (w->awake && !w->inhibitor)
    w->inhibitor = zwp_idle_inhibit_manager_v1_create_inhibitor (view.inhibit, w->wl);
  else if (!w->awake && w->inhibitor)
    {
      zwp_idle_inhibitor_v1_destroy (w->inhibitor);
      w->inhibitor = NULL;
    }
}

static void
apply_limits (Window *w)
{
  if (!w->toplevel)
    return;
  xdg_toplevel_set_min_size (w->toplevel, (int) w->min_width, (int) w->min_height);
  xdg_toplevel_set_max_size (w->toplevel, (int) w->max_width, (int) w->max_height);
}

/* The first state brings the window into being. False: its parent is not there yet. */
static bool
realize (Window *w)
{
  Window *parent = w->open.parent ? window_find (w->open.parent) : NULL;

  if (w->xdg)
    return true;
  if (w->open.kind == KIND_POPUP && (!parent || !parent->has_state))
    return false;
  w->wl = wl_compositor_create_surface (view.compositor);
  wl_surface_set_user_data (w->wl, w);
  w->viewport = wp_viewporter_get_viewport (view.viewporter, w->wl);
  if (view.fractions)
    {
      w->fraction = wp_fractional_scale_manager_v1_get_fractional_scale (view.fractions, w->wl);
      wp_fractional_scale_v1_add_listener (w->fraction, &fraction_listener, w);
    }
  w->xdg = xdg_wm_base_get_xdg_surface (view.wm_base, w->wl);
  xdg_surface_add_listener (w->xdg, &xdg_surface_listener, w);
  if (w->open.kind == KIND_POPUP)
    {
      struct xdg_positioner *p = positioner_new (&w->waiting, parent);

      w->popup = xdg_surface_get_popup (w->xdg, parent->xdg, p);
      xdg_popup_add_listener (w->popup, &popup_listener, w);
      xdg_positioner_destroy (p);
      w->place.x = w->waiting.x;
      w->place.y = w->waiting.y;
      w->place.width = w->waiting.width;
      w->place.height = w->waiting.height;
    }
  else
    {
      w->toplevel = xdg_surface_get_toplevel (w->xdg);
      xdg_toplevel_add_listener (w->toplevel, &toplevel_listener, w);
      xdg_toplevel_set_app_id (w->toplevel, w->open.app_id);
      xdg_toplevel_set_title (w->toplevel, w->open.title);
      if (parent && parent->toplevel)
        xdg_toplevel_set_parent (w->toplevel, parent->toplevel);
      if (view.tags)
        {
          char tag[96];

          snprintf (tag, sizeof tag, "borrow:%.40s:%u", view.session, w->open.window);
          xdg_toplevel_tag_manager_v1_set_toplevel_tag (view.tags, w->toplevel, tag);
        }
      apply_limits (w);
      apply_awake (w);
    }
  wl_surface_commit (w->wl);
  return true;
}

void
window_open (const WindowOpen *open)
{
  Window *w = window_find (open->window);
  int n = wl_list_length (&view.windows);

  if (w || n >= 256 || (open->parent && !window_find (open->parent)))
    stop (EXIT_PROTOCOL, "window");
  w = calloc (1, sizeof *w);
  if (!w)
    stop (1, "memory");
  w->open = *open;
  w->scale120 = 120;
  wl_list_insert (view.windows.prev, &w->link);
}

static void
leave_tree (Surface *s)
{
  if (s->sub)
    {
      wl_subsurface_destroy (s->sub);
      wp_viewport_destroy (s->viewport);
      wl_surface_destroy (s->wl);
    }
  s->sub = NULL;
  s->viewport = NULL;
  s->wl = NULL;
  s->shown = 0;
}

void
window_closed (uint32_t id)
{
  Window *w = window_find (id), *child;
  Surface *s, *next;

  if (!w)
    return;
  /* The newest first, as xdg-shell wants it for popups. */
again:
  wl_list_for_each_reverse (child, &view.windows, link)
    if (child->open.parent == id)
      {
        window_closed (child->open.window);
        goto again;
      }
  seat_window_gone (w);
  wl_list_for_each_safe (s, next, &view.surfaces, link)
    if (s->window == w)
      surface_free (s);
  if (w->callback)
    wl_callback_destroy (w->callback);
  if (w->inhibitor)
    zwp_idle_inhibitor_v1_destroy (w->inhibitor);
  if (w->fraction)
    wp_fractional_scale_v1_destroy (w->fraction);
  if (w->viewport)
    wp_viewport_destroy (w->viewport);
  if (w->popup)
    xdg_popup_destroy (w->popup);
  if (w->toplevel)
    xdg_toplevel_destroy (w->toplevel);
  if (w->xdg)
    xdg_surface_destroy (w->xdg);
  if (w->wl)
    wl_surface_destroy (w->wl);
  wl_list_remove (&w->link);
  free (w);
}

/* Showing */

static void
tell_shown (Window *w)
{
  uint8_t body[8];
  Writer m = { body, 0, sizeof body };

  if (!w->shown)
    return;
  for (uint32_t i = 0; i < w->state.n_surfaces; i++)
    {
      Surface *s = surface_get (w->state.surfaces[i].surface, false);
      Frame *f = s ? surface_frame (s, w->state.surfaces[i].frame) : NULL;

      if (f)
        f->asked_shown = true;
    }
  write_u32 (&m, w->open.window);
  write_u32 (&m, w->shown);
  w->shown = 0;
  send_control (MSG_FRAME_SHOWN, &m);
}

static void
frame_done (void *data, struct wl_callback *callback, uint32_t time)
{
  Window *w = data;

  (void) time;
  wl_callback_destroy (callback);
  w->callback = NULL;
  tell_shown (w);
}

static const struct wl_callback_listener callback_listener = { frame_done };

/* The surface that carries the window. Everything else is relative to it: the largest at the origin. */
static const SurfaceState *
root_of (const WindowState *s)
{
  const SurfaceState *best = NULL;

  for (uint32_t i = 0; i < s->n_surfaces; i++)
    {
      const SurfaceState *q = &s->surfaces[i];

      if (!q->x && !q->y && q->width && q->height &&
          (!best || (uint64_t) q->width * q->height >= (uint64_t) best->width * best->height))
        best = q;
    }
  return best;
}

static bool
complete (const WindowState *s)
{
  for (uint32_t i = 0; i < s->n_surfaces; i++)
    {
      Surface *surface = surface_get (s->surfaces[i].surface, false);
      Frame *f;

      if (!s->surfaces[i].width || !s->surfaces[i].height)
        continue;
      if (!surface)
        return false;
      if (surface->shown == s->surfaces[i].frame)
        continue;
      f = surface_frame (surface, s->surfaces[i].frame);
      if (!f || !f->pixels)
        return false;
    }
  return true;
}

static void
place_subsurface (Window *w, Surface *s, const SurfaceState *q, struct wl_surface **above, bool below_root)
{
  if (!s->sub)
    {
      struct wl_region *none = wl_compositor_create_region (view.compositor);

      s->wl = wl_compositor_create_surface (view.compositor);
      wl_surface_set_user_data (s->wl, w);
      /* All input goes to the root; the host finds the surface under it. */
      wl_surface_set_input_region (s->wl, none);
      wl_region_destroy (none);
      s->sub = wl_subcompositor_get_subsurface (view.subcompositor, s->wl, w->wl);
      s->viewport = wp_viewporter_get_viewport (view.viewporter, s->wl);
      s->shown = 0;
    }
  wl_subsurface_set_position (s->sub, q->x, q->y);
  if (below_root)
    wl_subsurface_place_below (s->sub, w->wl);
  else
    wl_subsurface_place_above (s->sub, *above);
  *above = s->wl;
}

static void
show (Window *w)
{
  const WindowState *s = &w->waiting;
  const SurfaceState *root = root_of (s);
  Surface *surface, *old;
  Window *child;
  bool below = true, first = !w->has_state;
  struct wl_surface *above = w->wl;
  struct wl_region *region;

  if (!root)
    return;
  old = w->root;
  w->root = surface_get (root->surface, false);
  if (w->root->sub)
    leave_tree (w->root);
  if (old != w->root)
    w->root->shown = 0;
  wl_list_for_each (surface, &view.surfaces, link)
    surface->seen = false;
  for (uint32_t i = 0; i < s->n_surfaces; i++)
    {
      const SurfaceState *q = &s->surfaces[i];
      Frame *f;

      surface = surface_get (q->surface, false);
      if (!surface || !q->width || !q->height)
        continue;
      surface->seen = true;
      f = surface_frame (surface, q->frame);
      if (surface == w->root)
        {
          below = false;
          above = w->wl;
          wp_viewport_set_destination (w->viewport, (int) q->width, (int) q->height);
          if (f && f->pixels)
            surface_attach (surface, w->wl, f);
          continue;
        }
      place_subsurface (w, surface, q, &above, below);
      wp_viewport_set_destination (surface->viewport, (int) q->width, (int) q->height);
      if (f && f->pixels)
        surface_attach (surface, surface->wl, f);
      wl_surface_commit (surface->wl);
    }
  wl_list_for_each (surface, &view.surfaces, link)
    if (surface->window == w && !surface->seen)
      {
        if (surface == old)
          surface->shown = 0;
        leave_tree (surface);
      }

  if (w->popup && (w->place.x != s->x || w->place.y != s->y || w->place.width != s->width || w->place.height != s->height) &&
      xdg_popup_get_version (w->popup) >= XDG_POPUP_REPOSITION_SINCE_VERSION)
    {
      Window *parent = window_find (w->open.parent);
      struct xdg_positioner *p = positioner_new (s, parent);

      xdg_popup_reposition (w->popup, p, s->frame);
      xdg_positioner_destroy (p);
      w->place.x = s->x;
      w->place.y = s->y;
      w->place.width = s->width;
      w->place.height = s->height;
    }
  if (first || s->width != w->state.width || s->height != w->state.height || s->geometry_x != w->state.geometry_x ||
      s->geometry_y != w->state.geometry_y)
    {
      int width = s->width ? (int) s->width : (int) root->width, height = s->height ? (int) s->height : (int) root->height;

      xdg_surface_set_window_geometry (w->xdg, s->geometry_x, s->geometry_y, width, height);
      region = wl_compositor_create_region (view.compositor);
      wl_region_add (region, s->geometry_x - HANDLES, s->geometry_y - HANDLES, width + 2 * HANDLES, height + 2 * HANDLES);
      wl_surface_set_input_region (w->wl, region);
      wl_region_destroy (region);
    }
  answer (w, s->width, s->height);
  if (!w->callback)
    {
      w->callback = wl_surface_frame (w->wl);
      wl_callback_add_listener (w->callback, &callback_listener, w);
      w->shown_at = now_us ();
    }
  wl_surface_commit (w->wl);
  w->state = *s;
  w->has_state = true;
  w->has_waiting = false;
  w->shown = s->frame;
  if (view.trace)
    {
      const Frame *f = surface_frame (w->root, root->frame);

      fprintf (stderr, "VIEW shown window=%u frame=%u t=%lld size %ux%u surface %ux%u picture %u %dx%d\n", w->open.window, s->frame,
               (long long) now_us (), s->width, s->height, root->width, root->height, root->frame, f ? f->width : 0, f ? f->height : 0);
    }
  wl_list_for_each (surface, &view.surfaces, link)
    if (surface->window == w)
      surface_tidy (surface);
  if (first)
    wl_list_for_each (child, &view.windows, link)
      if (child->open.parent == w->open.window && child->has_waiting)
        show_if_complete (child);
}

static void
show_if_complete (Window *w)
{
  if (!w->has_waiting || !realize (w) || !w->configured || !complete (&w->waiting))
    return;
  show (w);
}

void
window_state (const WindowState *s)
{
  Window *w = window_find (s->window);

  if (!w)
    stop (EXIT_PROTOCOL, "state of no window");
  if (w->has_state && (int32_t) (s->frame - w->state.frame) <= 0)
    return;
  w->waiting = *s;
  w->has_waiting = true;
  for (uint32_t i = 0; i < s->n_surfaces; i++)
    {
      Surface *surface;

      if (s->surfaces[i].lane == LANE_SCENE)
        stop (EXIT_PROTOCOL, "scene");
      surface = surface_get (s->surfaces[i].surface, true);
      if (surface->window && surface->window != w)
        stop (EXIT_PROTOCOL, "surface of two windows");
      surface->window = w;
    }
  show_if_complete (w);
}

void
window_frame_arrived (Surface *surface)
{
  if (surface->window && surface->window->has_waiting)
    show_if_complete (surface->window);
}

void
window_title (uint32_t id, const char *title)
{
  Window *w = window_find (id);

  if (!w)
    return;
  snprintf (w->open.title, sizeof w->open.title, "%s", title);
  if (w->toplevel)
    xdg_toplevel_set_title (w->toplevel, title);
}

void
window_limits (uint32_t id, const uint32_t limits[4])
{
  Window *w = window_find (id);

  for (int i = 0; i < 4; i++)
    if (limits[i] > 32768)
      stop (EXIT_PROTOCOL, "limits");
  if (!w || (limits[2] && limits[2] < limits[0]) || (limits[3] && limits[3] < limits[1]))
    return;
  w->min_width = limits[0];
  w->min_height = limits[1];
  w->max_width = limits[2];
  w->max_height = limits[3];
  apply_limits (w);
}

void
window_awake (uint32_t id, bool awake)
{
  Window *w = window_find (id);

  if (!w)
    return;
  w->awake = awake;
  apply_awake (w);
}

void
window_ask (uint32_t id, uint32_t ask, uint32_t value)
{
  Window *w = window_find (id);
  uint32_t serial = seat_serial ();

  if (!w || !w->toplevel || !w->has_state)
    return;
  switch (ask)
    {
    case ASK_MOVE: if (serial) xdg_toplevel_move (w->toplevel, view.seat, serial); break;
    case ASK_RESIZE: if (serial && value <= 10 && (value & 3) != 3) xdg_toplevel_resize (w->toplevel, view.seat, serial, value); break;
    case ASK_MENU: if (serial) xdg_toplevel_show_window_menu (w->toplevel, view.seat, serial, w->state.geometry_x, w->state.geometry_y); break;
    case ASK_MINIMIZE: xdg_toplevel_set_minimized (w->toplevel); break;
    case ASK_MAXIMIZE: xdg_toplevel_set_maximized (w->toplevel); break;
    case ASK_UNMAXIMIZE: xdg_toplevel_unset_maximized (w->toplevel); break;
    case ASK_FULLSCREEN: xdg_toplevel_set_fullscreen (w->toplevel, NULL); break;
    case ASK_UNFULLSCREEN: xdg_toplevel_unset_fullscreen (w->toplevel); break;
    case ASK_TOGGLE_MAXIMIZE:
      if (w->next.states & MAXIMIZED)
        xdg_toplevel_unset_maximized (w->toplevel);
      else
        xdg_toplevel_set_maximized (w->toplevel);
      break;
    default: break;
    }
}

int
windows_timeout (void)
{
  int64_t now = now_us (), next = INT64_MAX;
  Window *w;

  wl_list_for_each (w, &view.windows, link)
    {
      if (w->shown && w->shown_at + HIDDEN_US < next)
        next = w->shown_at + HIDDEN_US;
      if (w->n_asks && w->has_state && w->asks[0].at + ANSWER_US < next)
        next = w->asks[0].at + ANSWER_US;
    }
  if (next == INT64_MAX)
    return -1;
  return next <= now ? 0 : (int) ((next - now) / 1000 + 1);
}

void
windows_tick (void)
{
  int64_t now = now_us ();
  Window *w;

  wl_list_for_each (w, &view.windows, link)
    {
      if (w->shown && now - w->shown_at > HIDDEN_US)
        {
          tell_shown (w);
          w->shown_at = now;
        }
      if (w->n_asks && w->has_state && now - w->asks[0].at > ANSWER_US)
        {
          answer (w, w->state.width, w->state.height);
          wl_surface_commit (w->wl);
        }
    }
}
