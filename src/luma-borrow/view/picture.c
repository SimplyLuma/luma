/* SPDX-License-Identifier: Apache-2.0 */
#define _GNU_SOURCE
#include "view.h"

#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "viewporter-client-protocol.h"

/* Damage is remembered longer than pixels, to know what changed between two frames that were never shown. */
#define REMEMBERED 64
#define SPARE 2
/* Of all pictures together. A window of 8K has at most four of 133 MB in use; a few bytes from the other computer can
 * ask for as much as they like. */
#define MOST ((size_t) 1 << 30)

static size_t held;

Surface *
surface_get (uint32_t id, bool create)
{
  Surface *s;
  int n = 0;

  wl_list_for_each (s, &view.surfaces, link)
    {
      if (s->id == id)
        return s;
      n++;
    }
  if (!create)
    return NULL;
  if (n >= 1024)
    stop (EXIT_PROTOCOL, "too many surfaces");
  s = calloc (1, sizeof *s);
  if (!s)
    stop (1, "memory");
  s->id = id;
  wl_list_init (&s->frames);
  wl_list_init (&s->spare);
  wl_list_insert (view.surfaces.prev, &s->link);
  return s;
}

static void
frame_free (Frame *f)
{
  if (f->buffer)
    wl_buffer_destroy (f->buffer);
  if (f->pixels)
    {
      munmap (f->pixels, f->size);
      held -= f->size;
    }
  wl_list_remove (&f->link);
  free (f);
}

static void
make_room (size_t size)
{
  Surface *s;
  Frame *f, *next;

  if (size <= MOST && held <= MOST - size)
    return;
  wl_list_for_each (s, &view.surfaces, link)
    {
      wl_list_for_each_safe (f, next, &s->spare, link)
        frame_free (f);
      s->n_spare = 0;
    }
  if (size > MOST || held > MOST - size)
    stop (EXIT_PROTOCOL, "too large pictures");
}

void
surface_free (Surface *s)
{
  Frame *f, *next;

  wl_list_for_each_safe (f, next, &s->frames, link)
    frame_free (f);
  wl_list_for_each_safe (f, next, &s->spare, link)
    frame_free (f);
  if (s->sub)
    wl_subsurface_destroy (s->sub);
  if (s->sub && s->viewport)
    wp_viewport_destroy (s->viewport);
  if (s->sub && s->wl)
    wl_surface_destroy (s->wl);
  wl_list_remove (&s->link);
  free (s);
}

Frame *
surface_frame (Surface *s, uint32_t number)
{
  Frame *f;

  wl_list_for_each_reverse (f, &s->frames, link)
    if (f->number == number)
      return f;
  return NULL;
}

/* The buffer of a frame nobody needs: keep it for the next one, or give it back. */
void
frame_drop (Frame *f)
{
  Surface *s = f->surface;
  Frame *old;

  if (f->busy || !f->pixels)
    return;
  old = calloc (1, sizeof *old);
  if (!old)
    return;
  *old = *f;
  f->pixels = NULL;
  f->buffer = NULL;
  wl_buffer_set_user_data (old->buffer, old);
  wl_list_insert (&s->spare, &old->link);
  if (++s->n_spare > SPARE)
    {
      frame_free (wl_container_of (s->spare.prev, old, link));
      s->n_spare--;
    }
}

static void
buffer_release (void *data, struct wl_buffer *buffer)
{
  Frame *f = wl_buffer_get_user_data (buffer);

  (void) data;
  f->busy = false;
  surface_tidy (f->surface);
}

static const struct wl_buffer_listener buffer_listener = { buffer_release };

Frame *
frame_new (Surface *s, int width, int height)
{
  Frame *f, *next;
  struct wl_shm_pool *pool;
  int fd;

  wl_list_for_each_safe (f, next, &s->spare, link)
    {
      wl_list_remove (&f->link);
      s->n_spare--;
      if (f->width == width && f->height == height)
        {
          wl_list_insert (s->frames.prev, &f->link);
          return f;
        }
      wl_list_init (&f->link);
      frame_free (f);
    }
  f = calloc (1, sizeof *f);
  if (!f)
    stop (1, "memory");
  f->surface = s;
  f->width = width;
  f->height = height;
  f->stride = width * 4;
  f->size = (size_t) f->stride * (size_t) height;
  make_room (f->size);
  fd = memfd_create ("borrow", MFD_CLOEXEC | MFD_ALLOW_SEALING);
  if (fd < 0 || ftruncate (fd, (off_t) f->size))
    stop (1, "buffer");
  /* The compositor need not fear that it shrinks. */
  fcntl (fd, F_ADD_SEALS, F_SEAL_SHRINK | F_SEAL_SEAL);
  f->pixels = mmap (NULL, f->size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (f->pixels == MAP_FAILED)
    stop (1, "buffer");
  held += f->size;
  pool = wl_shm_create_pool (view.shm, fd, (int32_t) f->size);
  f->buffer = wl_shm_pool_create_buffer (pool, 0, width, height, f->stride, WL_SHM_FORMAT_ARGB8888);
  wl_shm_pool_destroy (pool);
  close (fd);
  wl_buffer_add_listener (f->buffer, &buffer_listener, f);
  wl_list_insert (s->frames.prev, &f->link);
  return f;
}

/* Pixels are needed for: what is shown, what is being waited for, and what may still be a base. A frame that
 * was overtaken without being shown can never be one, because the host only builds on what was confirmed. */
void
surface_tidy (Surface *s)
{
  Frame *f, *next;
  int n = wl_list_length (&s->frames);
  uint32_t wanted = 0;

  if (s->window && s->window->has_waiting)
    for (uint32_t i = 0; i < s->window->waiting.n_surfaces; i++)
      if (s->window->waiting.surfaces[i].surface == s->id)
        wanted = s->window->waiting.surfaces[i].frame;
  wl_list_for_each_safe (f, next, &s->frames, link)
    {
      bool newer = f->number > s->shown;
      bool base = f->number >= s->newest_base && f->asked_shown;

      if (!newer && !base && f->number != s->shown && f->number != wanted)
        frame_drop (f);
      if (!f->pixels && !f->buffer && n > REMEMBERED)
        {
          frame_free (f);
          n--;
        }
    }
}

static LbpRect
join (LbpRect a, LbpRect b)
{
  int x0, y0, x1, y1;

  if (!a.width)
    return b;
  if (!b.width)
    return a;
  x0 = a.x < b.x ? a.x : b.x;
  y0 = a.y < b.y ? a.y : b.y;
  x1 = a.x + a.width > b.x + b.width ? a.x + a.width : b.x + b.width;
  y1 = a.y + a.height > b.y + b.height ? a.y + a.height : b.y + b.height;
  return (LbpRect) { x0, y0, x1 - x0, y1 - y0 };
}

/* Everything that may differ between two frames: the way back to a common base, both sides. */
static LbpRect
damage_between (Surface *s, Frame *a, Frame *b)
{
  LbpRect all = { 0, 0, b->width, b->height }, sum = { 0 };

  if (!a || a->width != b->width || a->height != b->height)
    return all;
  while (a != b)
    {
      Frame **later = a->number > b->number ? &a : &b;

      sum = join (sum, (*later)->changed);
      if (!(*later)->base || !(*later = surface_frame (s, (*later)->base)))
        return all;
      if ((*later)->width != all.width || (*later)->height != all.height)
        return all;
    }
  return sum;
}

void
surface_attach (Surface *s, struct wl_surface *wl, Frame *f)
{
  LbpRect d;

  if (s->shown == f->number)
    return;
  d = damage_between (s, s->shown ? surface_frame (s, s->shown) : NULL, f);
  if (d.width)
    {
      wl_surface_attach (wl, f->buffer, 0, 0);
      wl_surface_damage_buffer (wl, d.x, d.y, d.width, d.height);
      f->busy = true;
    }
  s->shown = f->number;
}

void
pixels_message (const PixelStream *head, const uint8_t *data)
{
  Surface *s = surface_get (head->surface, true);
  Frame *base = NULL, *f;
  LbpTarget from, to;
  int64_t start = now_us ();
  int result;

  f = wl_list_empty (&s->frames) ? NULL : wl_container_of (s->frames.prev, f, link);
  /* Overtaken on the way. */
  if (f && head->frame <= f->number)
    return;
  if (head->base)
    {
      base = surface_frame (s, head->base);
      /* It was slower than a frame with a newer base, for which its own was dropped. Another one is coming. */
      if ((!base || !base->pixels) && head->base < s->newest_base)
        return;
      if (!base || !base->pixels)
        {
          uint8_t body[4];
          Writer w = { body, 0, sizeof body };

          write_u32 (&w, s->id);
          if (!s->asked)
            send_control (MSG_REFRESH, &w);
          s->asked = true;
          return;
        }
      from = (LbpTarget) { base->pixels, base->width, base->height, base->stride };
    }
  s->asked = false;
  f = frame_new (s, (int) head->width, (int) head->height);
  f->number = head->frame;
  f->base = head->base;
  f->busy = f->asked_shown = false;
  to = (LbpTarget) { f->pixels, f->width, f->height, f->stride };
  result = lbp_decode (view.decoder, data, head->length, base ? &from : NULL, &to, &f->changed);
  if (result == LBP_ERROR_MEMORY)
    stop (1, "memory");
  if (result)
    stop (EXIT_PROTOCOL, "broken picture");
  if (base && (base->width != f->width || base->height != f->height))
    f->base = 0;
  if (head->base > s->newest_base)
    s->newest_base = head->base;
  if (view.trace)
    fprintf (stderr, "VIEW frame surface=%u frame=%u input=%u bytes=%u decode_us=%lld\n", s->id, f->number, head->input,
             head->length, (long long) (now_us () - start));
  window_frame_arrived (s);
  surface_tidy (s);
}
