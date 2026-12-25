/* SPDX-License-Identifier: Apache-2.0 */
#include "wire.h"

#include <string.h>

#define SIDE_MAX 32768

const uint8_t *
read_bytes (Reader *r, size_t n)
{
  const uint8_t *p = r->p;

  if (r->bad || n > r->left)
    {
      r->bad = true;
      return NULL;
    }
  r->p += n;
  r->left -= n;
  return p;
}

uint8_t
read_u8 (Reader *r)
{
  const uint8_t *p = read_bytes (r, 1);

  return p ? *p : 0;
}

uint16_t
read_u16 (Reader *r)
{
  const uint8_t *p = read_bytes (r, 2);

  return p ? (uint16_t) (p[0] | p[1] << 8) : 0;
}

uint32_t
read_u32 (Reader *r)
{
  const uint8_t *p = read_bytes (r, 4);

  return p ? p[0] | (uint32_t) p[1] << 8 | (uint32_t) p[2] << 16 | (uint32_t) p[3] << 24 : 0;
}

uint64_t
read_u64 (Reader *r)
{
  uint64_t low = read_u32 (r);

  return low | (uint64_t) read_u32 (r) << 32;
}

uint8_t
read_enum (Reader *r, uint8_t values)
{
  uint8_t v = read_u8 (r);

  if (v < values)
    return v;
  r->bad = true;
  return 0;
}

bool
read_bool (Reader *r)
{
  return read_enum (r, 2);
}

bool
valid_utf8 (const uint8_t *p, size_t n)
{
  for (size_t i = 0; i < n;)
    {
      uint32_t c = p[i], least;
      int more;

      if (c && c < 0x80) { i++; continue; }
      else if (c >= 0xc2 && c < 0xe0) { more = 1; c &= 0x1f; least = 0x80; }
      else if (c >= 0xe0 && c < 0xf0) { more = 2; c &= 0x0f; least = 0x800; }
      else if (c >= 0xf0 && c < 0xf5) { more = 3; c &= 0x07; least = 0x10000; }
      else return false;
      if (n - i <= (size_t) more)
        return false;
      for (int k = 1; k <= more; k++)
        {
          if ((p[i + (size_t) k] & 0xc0) != 0x80)
            return false;
          c = c << 6 | (p[i + (size_t) k] & 0x3f);
        }
      if (c < least || c > 0x10ffff || (c >= 0xd800 && c < 0xe000))
        return false;
      i += (size_t) more + 1;
    }
  return true;
}

void
read_text (Reader *r, char *out, size_t limit)
{
  uint32_t n = read_u32 (r);
  const uint8_t *p = NULL;

  if (n > limit)
    r->bad = true;
  p = read_bytes (r, n);
  if (p && !valid_utf8 (p, n))
    r->bad = true;
  if (r->bad)
    n = 0;
  else
    memcpy (out, p, n);
  out[n] = 0;
}

static uint8_t *
room (Writer *w, size_t n)
{
  uint8_t *p = w->p + w->n;

  if (w->size - w->n < n)
    return NULL;
  w->n += n;
  return p;
}

void
write_u8 (Writer *w, uint8_t v)
{
  uint8_t *p = room (w, 1);

  if (p)
    *p = v;
}

void
write_u16 (Writer *w, uint16_t v)
{
  write_u8 (w, (uint8_t) v);
  write_u8 (w, (uint8_t) (v >> 8));
}

void
write_u32 (Writer *w, uint32_t v)
{
  write_u16 (w, (uint16_t) v);
  write_u16 (w, (uint16_t) (v >> 16));
}

void
write_text (Writer *w, const char *text, size_t limit)
{
  size_t n = strlen (text);
  uint8_t *p;

  if (n > limit)
    {
      n = limit;
      while (n && ((uint8_t) text[n] & 0xc0) == 0x80)
        n--;
    }
  write_u32 (w, (uint32_t) n);
  if ((p = room (w, n)))
    memcpy (p, text, n);
}

bool
read_window_open (Reader *r, WindowOpen *o)
{
  read_bytes (r, 16);
  read_u16 (r);
  o->window = read_u32 (r);
  o->kind = read_enum (r, 3);
  o->parent = read_u32 (r);
  read_text (r, o->app_id, 255);
  read_text (r, o->title, 512);
  return !r->bad && o->window && o->parent != o->window && (o->kind == KIND_TOPLEVEL || o->parent);
}

bool
read_window_state (Reader *r, WindowState *s)
{
  s->window = read_u32 (r);
  s->frame = read_u32 (r);
  s->x = read_i32 (r);
  s->y = read_i32 (r);
  s->width = read_u32 (r);
  s->height = read_u32 (r);
  s->geometry_x = read_i32 (r);
  s->geometry_y = read_i32 (r);
  s->n_surfaces = read_u32 (r);
  if (r->bad || s->n_surfaces > SURFACES_MAX || s->width > SIDE_MAX || s->height > SIDE_MAX)
    return false;
  for (uint32_t i = 0; i < s->n_surfaces; i++)
    {
      SurfaceState *q = &s->surfaces[i];

      q->surface = read_u32 (r);
      q->lane = read_enum (r, 3);
      q->frame = read_u32 (r);
      q->x = read_i32 (r);
      q->y = read_i32 (r);
      q->width = read_u32 (r);
      q->height = read_u32 (r);
      if (q->width > SIDE_MAX || q->height > SIDE_MAX || q->x < -SIDE_MAX || q->x > SIDE_MAX || q->y < -SIDE_MAX || q->y > SIDE_MAX)
        return false;
      for (uint32_t k = 0; k < i; k++)
        if (s->surfaces[k].surface == q->surface)
          return false;
    }
  return !r->bad && s->x >= -SIDE_MAX && s->x <= SIDE_MAX && s->y >= -SIDE_MAX && s->y <= SIDE_MAX &&
         s->geometry_x >= -SIDE_MAX && s->geometry_x <= SIDE_MAX && s->geometry_y >= -SIDE_MAX && s->geometry_y <= SIDE_MAX;
}

bool
read_pixel_stream (Reader *r, PixelStream *s)
{
  s->surface = read_u32 (r);
  s->frame = read_u32 (r);
  s->base = read_u32 (r);
  s->input = read_u32 (r);
  s->width = read_u32 (r);
  s->height = read_u32 (r);
  read_enum (r, 1);
  s->length = read_u32 (r);
  return !r->bad && s->frame && s->base < s->frame && s->width && s->height && s->width <= 16384 && s->height <= 16384 && s->length;
}

bool
read_video_part (Reader *r, VideoPart *v)
{
  v->surface = read_u32 (r);
  v->frame = read_u32 (r);
  v->part = read_u16 (r);
  v->parts = read_u16 (r);
  v->key = read_bool (r);
  v->codec = read_u8 (r);
  v->time_us = read_u64 (r);
  v->length = read_u32 (r);
  if (v->length > 1100)
    return false;
  v->data = read_bytes (r, v->length);
  return !r->bad && v->part < v->parts;
}
