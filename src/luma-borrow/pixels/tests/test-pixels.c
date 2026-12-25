/* SPDX-License-Identifier: Apache-2.0
 *
 * test-pixels [DIR]          all tests; golden frames in DIR
 * test-pixels --write DIR    writes the golden frames, only for a new codec number
 */
#include "../luma-borrow-pixels.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf (stderr, "%s:%d: %s\n", __FILE__, __LINE__, #x); abort (); } } while (0)

static uint32_t seed = 1;
static uint32_t
number (void)
{
  seed = seed * 1664525u + 1013904223u;
  return seed >> 8;
}

typedef struct { int w, h; uint32_t *px; } Picture;

static Picture
picture_new (int w, int h)
{
  Picture p = { w, h, malloc ((size_t) w * (size_t) h * 4) };

  CHECK (p.px);
  for (int i = 0; i < w * h; i++)
    p.px[i] = 0xfffafafa;
  return p;
}

static void
box (Picture *p, int x, int y, int w, int h, uint32_t colour)
{
  for (int j = y < 0 ? 0 : y; j < y + h && j < p->h; j++)
    for (int i = x < 0 ? 0 : x; i < x + w && i < p->w; i++)
      p->px[j * p->w + i] = colour;
}

/* Made-up letters with soft edges; the same letter looks the same everywhere. */
static void
line_of_text (Picture *p, int x, int y, int line, int width)
{
  for (int n = 0; x < width - 9; x += 9, n++)
    {
      uint32_t letter = (uint32_t) (line * 31 + n * 7) * 2654435761u >> 27;

      if (letter < 5)
        continue;
      for (int j = 0; j < 13; j++)
        for (int i = 0; i < 8; i++)
          {
            uint32_t v = (letter * 97 + (uint32_t) (j * 8 + i)) * 2246822519u >> 24;

            if (v < 110 && y + j >= 0 && y + j < p->h && x + i < p->w)
              p->px[(y + j) * p->w + x + i] = 0xff000000 | (v * 2) * 0x010101u;
          }
    }
}

static void
photo (Picture *p, int x, int y, int w, int h)
{
  uint32_t noise = 7;

  for (int j = 0; j < h; j++)
    for (int i = 0; i < w; i++)
      {
        uint32_t r, g, b;

        noise = noise * 1664525u + 1013904223u;
        r = (uint32_t) (i * 200 / w + (int) (noise >> 29));
        g = (uint32_t) (j * 200 / h + (int) (noise >> 26 & 7));
        b = (uint32_t) ((i * j / 64 & 127) + 40 + (int) (noise >> 23 & 7));
        if (y + j >= 0 && y + j < p->h && x + i < p->w)
          p->px[(y + j) * p->w + x + i] = 0xff000000 | r << 16 | g << 8 | b;
      }
}

/* A window: bar, side bar, page with text and a photo, scroll bar. `uneven`: each line rounds for itself. */
static Picture
page (int w, int h, int scroll, bool uneven, bool with_photo)
{
  Picture p = picture_new (w, h);

  for (int line = 0; line < 400; line++)
    line_of_text (&p, 150, 50 + line * 21 - scroll + (uneven ? (line * 7 + scroll * 3) % 5 % 2 : 0), line, w - 20);
  if (with_photo)
    photo (&p, 160, 200 - scroll, w / 2, h / 2);
  box (&p, 0, 0, w, 40, 0xffe8e8ec);
  box (&p, 0, 40, 140, h, 0xfff2f2f6);
  for (int line = 0; line < 12; line++)
    line_of_text (&p, 12, 60 + line * 30, line + 900, 130);
  box (&p, w - 8, 50 + scroll / 10, 5, 80, 0xff909090);
  return p;
}

typedef struct
{
  LbpEncoder *encoder;
  LbpDecoder *decoder;
  struct { uint32_t frame; Picture p; } kept[32];
  uint32_t frame;
  size_t bytes;
  Picture last;
  LbpCoded coded;
} Line;

static Line
line_new (void)
{
  LbpEncoderOptions o = { .threads = 3 };
  Line l = { .encoder = lbp_encoder_new (&o), .decoder = lbp_decoder_new (3) };

  CHECK (l.encoder && l.decoder);
  return l;
}

static void
line_free (Line *l)
{
  for (int i = 0; i < 32; i++)
    free (l->kept[i].p.px);
  lbp_encoder_free (l->encoder);
  lbp_decoder_free (l->decoder);
}

/* One frame across; true when the picture is identical. */
static bool
cross (Line *l, const Picture *p, const LbpRect *damage, unsigned n_damage, size_t budget)
{
  LbpPicture in = { .frame = ++l->frame, .damage = damage, .n_damage = n_damage, .budget = budget };
  LbpTarget base = { 0 }, to;
  Picture out;
  LbpRect changed;
  bool same;

  if (p)
    {
      in.pixels = p->px;
      in.width = p->w;
      in.height = p->h;
      in.stride = p->w * 4;
      l->last = *p;
    }
  CHECK (lbp_encoder_encode (l->encoder, &in, &l->coded) == LBP_OK);
  l->bytes = l->coded.length;
  if (!l->coded.length)
    {
      for (int i = 0; i < 32; i++)
        if (l->kept[i].frame == l->coded.frame && l->kept[i].p.px)
          return !memcmp (l->kept[i].p.px, l->last.px, (size_t) l->last.w * (size_t) l->last.h * 4);
      CHECK (!"kept");
    }
  for (int i = 0; i < 32; i++)
    if (l->coded.base && l->kept[i].frame == l->coded.base)
      base = (LbpTarget) { l->kept[i].p.px, l->kept[i].p.w, l->kept[i].p.h, l->kept[i].p.w * 4 };
  CHECK (!l->coded.base || base.pixels);
  out = picture_new (l->last.w, l->last.h);
  to = (LbpTarget) { out.px, out.w, out.h, out.w * 4 };
  CHECK (lbp_decode (l->decoder, l->coded.data, l->coded.length, base.pixels ? &base : NULL, &to, &changed) == LBP_OK);
  /* Outside of `changed` nothing differs from the base. */
  if (base.pixels && base.width == out.w && base.height == out.h)
    for (int y = 0; y < out.h; y++)
      for (int x = 0; x < out.w; x++)
        if (out.px[y * out.w + x] != ((uint32_t *) base.pixels)[y * out.w + x])
          CHECK (x >= changed.x && x < changed.x + changed.width && y >= changed.y && y < changed.y + changed.height);
  same = !memcmp (out.px, l->last.px, (size_t) out.w * (size_t) out.h * 4);
  free (l->kept[l->frame % 32].p.px);
  l->kept[l->frame % 32].p = out;
  l->kept[l->frame % 32].frame = l->frame;
  return same;
}

static void
test_scroll (bool uneven, size_t most)
{
  for (int lag = 0; lag < 5; lag += 2)
    {
      Line l = line_new ();
      size_t worst = 0, first;

      for (int i = 0; i < 24; i++)
        {
          Picture p = page (1000, 680, i * 13, uneven, false);

          CHECK (cross (&l, &p, NULL, 0, 0));
          if (i == 0)
            first = l.bytes;
          if (i > lag)
            {
              CHECK (l.coded.base == l.frame - 1 - (uint32_t) lag);
              worst = l.bytes > worst ? l.bytes : worst;
            }
          if (i >= lag)
            lbp_encoder_shown (l.encoder, l.frame - (uint32_t) lag);
          free (p.px);
        }
      printf ("scroll%s, %d frames late: first %zu, worst %zu bytes\n", uneven ? " uneven" : "", lag, first, worst);
      CHECK (worst < most * (size_t) (1 + lag));
      line_free (&l);
    }
}

static void
test_typing (void)
{
  Line l = line_new ();
  Picture p = page (1000, 680, 0, false, true);
  LbpRect none = { 0 };

  CHECK (cross (&l, &p, NULL, 0, 0));
  lbp_encoder_shown (l.encoder, 1);
  for (int i = 0; i < 40; i++)
    {
      LbpRect d = { 200 + i * 9, 300, 9, 16 };

      box (&p, d.x, d.y, 8, 14, number () | 0xff000000);
      CHECK (cross (&l, &p, &d, 1, 0));
      CHECK (l.bytes < 2500);
      if (i % 3)
        lbp_encoder_shown (l.encoder, l.frame);
    }
  CHECK (cross (&l, &p, &none, 0, 0) && !l.bytes);
  lbp_encoder_shown (l.encoder, l.frame - 1);
  CHECK (cross (&l, &p, NULL, 0, 0) && !l.bytes);
  CHECK (cross (&l, &p, NULL, 0, 0) && !l.bytes);
  /* A frame that never arrived. */
  box (&p, 10, 10, 50, 50, 0xff123456);
  CHECK (cross (&l, &p, NULL, 0, 0));
  lbp_encoder_dropped (l.encoder, l.frame);
  box (&p, 80, 10, 50, 50, 0xff123456);
  CHECK (cross (&l, &p, NULL, 0, 0));
  lbp_encoder_restart (l.encoder);
  CHECK (cross (&l, &p, NULL, 0, 0) && !l.coded.base);
  free (p.px);
  line_free (&l);
}

static void
test_photo (void)
{
  Line l = line_new ();
  int rounds = 0;

  for (int i = 0; i < 12; i++)
    {
      Picture p = page (900, 700, i * 17, false, true);
      size_t text_wrong = 0;

      if (i == 6)
        photo (&p, 300, 60, 400, 500);
      CHECK (!cross (&l, &p, NULL, 0, 20000));
      CHECK (l.coded.inexact && lbp_encoder_inexact (l.encoder));
      /* Everything beside the photo is exact. */
      for (int y = 0; y < p.h; y++)
        for (int x = 0; x < 160; x++)
          text_wrong += p.px[y * p.w + x] != l.kept[l.frame % 32].p.px[y * p.w + x];
      CHECK (!text_wrong);
      lbp_encoder_shown (l.encoder, l.frame);
      if (i < 11)
        free (p.px);
    }
  /* At rest: exact, in steps. */
  while (lbp_encoder_inexact (l.encoder))
    {
      cross (&l, NULL, NULL, 0, 60000);
      CHECK (l.bytes < 200000 && ++rounds < 40);
      lbp_encoder_shown (l.encoder, l.frame);
    }
  CHECK (rounds > 1);
  CHECK (cross (&l, NULL, NULL, 0, 60000));
  free (l.last.px);
  line_free (&l);
}

/* Pictures of all kinds and sizes, late and lost frames. */
static void
test_random (int rounds)
{
  Line l = line_new ();
  Picture p = page (333, 222, 0, false, true);

  for (int i = 0; i < rounds; i++)
    {
      LbpRect d[4];
      unsigned n = number () % 4;
      bool all = number () % 5 == 0;

      if (number () % 40 == 0)
        {
          free (p.px);
          p = page (1 + (int) (number () % 700), 1 + (int) (number () % 500), (int) (number () % 300), number () % 2, number () % 2);
          all = true;
        }
      for (unsigned k = 0; k < n; k++)
        {
          d[k] = (LbpRect) { (int) (number () % (uint32_t) p.w), (int) (number () % (uint32_t) p.h), 1 + (int) (number () % 300), 1 + (int) (number () % 200) };
          switch (number () % 4)
            {
            case 0: box (&p, d[k].x, d[k].y, d[k].width, d[k].height, number () | 0xff000000); break;
            case 1:
              for (int y = d[k].y; y < d[k].y + d[k].height && y < p.h; y++)
                for (int x = d[k].x; x < d[k].x + d[k].width && x < p.w; x++)
                  p.px[y * p.w + x] = number () * (number () % 3);
              break;
            case 2:
              {
                int by = 1 + (int) (number () % 40);

                for (int y = d[k].y; y < d[k].y + d[k].height && y + by < p.h; y++)
                  for (int x = d[k].x; x < d[k].x + d[k].width && x < p.w; x++)
                    p.px[y * p.w + x] = p.px[(y + by) * p.w + x];
                break;
              }
            default: p.px[d[k].y * p.w + d[k].x] ^= 1; break;
            }
        }
      CHECK (cross (&l, &p, all ? NULL : d, n, 0));
      if (number () % 3 == 0)
        lbp_encoder_shown (l.encoder, l.frame - number () % 6);
      if (number () % 29 == 0)
        lbp_encoder_dropped (l.encoder, l.frame);
      if (number () % 97 == 0)
        lbp_encoder_restart (l.encoder);
    }
  free (p.px);
  line_free (&l);
}

/* Broken data: an error or a picture, nothing else. Run with the sanitizers. */
static void
test_hostile (int rounds)
{
  LbpEncoder *e = lbp_encoder_new (NULL);
  LbpDecoder *d = lbp_decoder_new (2);
  Picture a = page (500, 400, 0, false, true), b = page (500, 400, 30, true, true), out = picture_new (500, 400);
  LbpTarget base = { a.px, a.w, a.h, a.w * 4 }, to = { out.px, out.w, out.h, out.w * 4 };
  LbpCoded c;
  uint8_t *data[2], *broken;
  size_t length[2];
  int fine = 0;

  for (int i = 0; i < 2; i++)
    {
      Picture *p = i ? &b : &a;
      LbpPicture in = { .frame = (uint32_t) i + 1, .pixels = p->px, .width = p->w, .height = p->h, .stride = p->w * 4, .budget = 1000 };

      CHECK (lbp_encoder_encode (e, &in, &c) == LBP_OK && c.length);
      data[i] = malloc (c.length);
      memcpy (data[i], c.data, c.length);
      length[i] = c.length;
      lbp_encoder_shown (e, (uint32_t) i + 1);
    }
  CHECK (lbp_decode (d, data[1], length[1], NULL, &to, NULL) == LBP_ERROR_BASE);
  to.width = 484;
  CHECK (lbp_decode (d, data[1], length[1], &base, &to, NULL) != LBP_ERROR_MEMORY);
  to.width = 500;
  for (size_t n = 0; n < length[1]; n += 1 + n / 50)
    CHECK (lbp_decode (d, data[1], n, &base, &to, NULL) == LBP_ERROR_DATA);
  for (int i = 0; i < rounds; i++)
    {
      int k = (int) (number () % 2), result;
      size_t n = length[k] - (number () % 4 ? 0 : number () % length[k]);

      broken = malloc (n + 1);
      memcpy (broken, data[k], n);
      for (uint32_t j = 0; n && j <= number () % 4; j++)
        broken[number () % (number () % 2 ? n : n < 60 ? n : 60)] = (uint8_t) number ();
      result = lbp_decode (d, broken, n, &base, &to, NULL);
      CHECK (result == LBP_OK || result == LBP_ERROR_DATA || result == LBP_ERROR_BASE);
      fine += result == LBP_OK;
      free (broken);
    }
  printf ("hostile: %d of %d still a picture\n", fine, rounds);
  free (data[0]);
  free (data[1]);
  free (a.px);
  free (b.px);
  free (out.px);
  lbp_encoder_free (e);
  lbp_decoder_free (d);
}

/* Golden frames: what version 1 wrote stays readable, on every CPU. */
static uint64_t
sum (const Picture *p)
{
  uint64_t h = 0xcbf29ce484222325u;

  for (int i = 0; i < p->w * p->h; i++)
    h = (h ^ p->px[i]) * 0x100000001b3u;
  return h;
}

static void
golden (const char *dir, bool write)
{
  char path[512];
  Line l = line_new ();
  Picture shown = { 0 };
  FILE *list;

  snprintf (path, sizeof path, "%s/frames.txt", dir);
  CHECK ((list = fopen (path, write ? "w" : "r")));
  for (int i = 0; i < 6; i++)
    {
      unsigned w = 420, h = 300, base = i ? 1 : 0;
      unsigned long long want = 0;
      static uint8_t data[1 << 20];
      size_t n;
      FILE *f;
      Picture out;
      LbpTarget from = { shown.px, shown.w, shown.h, shown.w * 4 }, to;

      snprintf (path, sizeof path, "%s/%d.lbp", dir, i);
      if (write)
        {
          Picture p = page ((int) w, (int) h, i * 13, i % 2, true);

          /* 0 first, 1 and 2 moved, 3 lossy, 4 the same exact, 5 see-through. */
          if (i == 5)
            for (int k = 0; k < p.w * 60; k++)
              p.px[k] = p.px[k] / 2 & 0x7f7f7f7f;
          cross (&l, i == 4 ? NULL : &p, NULL, 0, i == 3 ? 2000 : 0);
          lbp_encoder_shown (l.encoder, l.frame);
          CHECK ((f = fopen (path, "wb")));
          fwrite (l.coded.data, 1, l.coded.length, f);
          fclose (f);
          fprintf (list, "%u %u %u %016llx\n", w, h, base, (unsigned long long) sum (&l.kept[l.frame % 32].p));
          l.last = (Picture) { p.w, p.h, l.last.px };
          if (i != 3 && i != 4)
            free (p.px);
          continue;
        }
      CHECK (fscanf (list, "%u %u %u %llx", &w, &h, &base, &want) == 4);
      CHECK ((f = fopen (path, "rb")));
      n = fread (data, 1, sizeof data, f);
      fclose (f);
      out = picture_new ((int) w, (int) h);
      to = (LbpTarget) { out.px, out.w, out.h, out.w * 4 };
      CHECK (lbp_decode (l.decoder, data, n, base ? &from : NULL, &to, NULL) == LBP_OK);
      if (sum (&out) != want)
        {
          fprintf (stderr, "golden %d: %016llx, not %016llx\n", i, (unsigned long long) sum (&out), want);
          abort ();
        }
      free (shown.px);
      shown = out;
    }
  fclose (list);
  if (!write)
    free (shown.px);
  line_free (&l);
}

int
main (int argc, char **argv)
{
  if (argc == 3 && !strcmp (argv[1], "--write"))
    {
      golden (argv[2], true);
      return 0;
    }
  test_scroll (false, 6000);
  test_scroll (true, 9000);
  test_typing ();
  test_photo ();
  test_random (getenv ("LBP_ROUNDS") ? atoi (getenv ("LBP_ROUNDS")) : 400);
  test_hostile (getenv ("LBP_ROUNDS") ? atoi (getenv ("LBP_ROUNDS")) : 2000);
  if (argc > 1)
    golden (argv[1], false);
  puts ("ok");
  return 0;
}
