/* SPDX-License-Identifier: Apache-2.0
 *
 * Decoder of codec 0. Every number in the data is hostile.
 */
#include "common.h"

#include <turbojpeg.h>
#include <zstd.h>

typedef struct
{
  ZSTD_DCtx *zstd;
  tjhandle jpeg;
  uint8_t *plain, *strip;
  size_t plain_size, strip_size;
} Worker;

typedef struct
{
  const uint8_t *zstd, *jpeg;
  size_t zstd_length, jpeg_length;
  int y0, y1, result;
  /* Changed box; empty when x1 is 0. */
  int bx0, by0, bx1, by1;
} Slice;

struct LbpDecoder
{
  Pool *pool;
  Worker *workers;
  Slice slices[MAX_SLICES];
  LbpTarget base, to;
};

/* A cursor over the plain bytes: `need` is the only way forward. */
typedef struct { const uint8_t *p; size_t left; } In;

static const uint8_t *
need (In *in, size_t n)
{
  const uint8_t *p = in->p;

  if (n > in->left)
    return NULL;
  in->p += n;
  in->left -= n;
  return p;
}

static bool
grow (uint8_t **buffer, size_t *size, size_t wanted)
{
  if (wanted > *size)
    {
      free (*buffer);
      *buffer = malloc (wanted);
      *size = *buffer ? wanted : 0;
    }
  return *buffer != NULL;
}

static inline uint8_t *
at (const LbpTarget *t, int x, int y)
{
  return (uint8_t *) t->pixels + (size_t) y * (size_t) t->stride + (size_t) x * 4;
}

static void
smooth_plane (const LbpDecoder *d, int x, int y, int width, int rows, int plane, const uint8_t *in)
{
  static const uint8_t channel[4] = { 1, 0, 2, 3 };
  int ch = channel[plane];

  /* The guesses are made from what was coded: the channel without green, which is put back after all rows. */
  for (int r = 0; r < rows; r++)
    {
      uint8_t *p = at (&d->to, x, y + r);
      const uint8_t *up = r ? p - d->to.stride : NULL;
      int left = 0;

      for (int i = 0; i < width; i++)
        {
          int guess = !up ? left : i ? (left + up[i * 4 + ch]) >> 1 : up[ch];

          left = (uint8_t) (*in++ + guess);
          p[i * 4 + ch] = (uint8_t) left;
        }
    }
}

static int
read_photos (LbpDecoder *d, Worker *w, const Slice *slice, int rows)
{
  size_t size = (size_t) rows * COLUMN * 4;

  (void) d;
  if (!slice->jpeg_length || rows > MAX_STRIP)
    return LBP_ERROR_DATA;
  if (!grow (&w->strip, &w->strip_size, size))
    return LBP_ERROR_MEMORY;
  /* A progressive JPEG can hold thousands of passes over the picture. We never write one. */
  tj3Set (w->jpeg, TJPARAM_SCANLIMIT, 4);
  tj3SetScalingFactor (w->jpeg, TJUNSCALED);
  if (tj3DecompressHeader (w->jpeg, slice->jpeg, slice->jpeg_length) ||
      tj3Get (w->jpeg, TJPARAM_JPEGWIDTH) != COLUMN || tj3Get (w->jpeg, TJPARAM_JPEGHEIGHT) != rows ||
      tj3Get (w->jpeg, TJPARAM_PRECISION) != 8 || tj3Get (w->jpeg, TJPARAM_LOSSLESS) ||
      tj3Get (w->jpeg, TJPARAM_PROGRESSIVE))
    return LBP_ERROR_DATA;
  if (tj3Decompress8 (w->jpeg, slice->jpeg, slice->jpeg_length, w->strip, COLUMN * 4, TJPF_BGRA))
    return LBP_ERROR_DATA;
  return LBP_OK;
}

static int
read_slice (LbpDecoder *d, Worker *w, Slice *slice)
{
  const LbpTarget *to = &d->to, *base = d->base.pixels ? &d->base : NULL;
  int columns = (to->width + COLUMN - 1) / COLUMN, slice_rows = slice->y1 - slice->y0, strip_rows = 0, strip_at = 0;
  /* Every row its own op with new colours for all its pixels is far beyond what an encoder writes. */
  size_t most = 4 + (size_t) columns * (size_t) slice_rows * (3 + 4 + COLUMN * 4), length, ops_length;
  unsigned long long said;
  /* Places without a colour are see-through. One more, so that a full table has an end to point at. */
  uint8_t colours[257][4] = { { 0 } };
  int n_colours = 0;
  In ops, body;

  said = ZSTD_getFrameContentSize (slice->zstd, slice->zstd_length);
  if (said == ZSTD_CONTENTSIZE_UNKNOWN || said == ZSTD_CONTENTSIZE_ERROR || said < 4 || said > most ||
      ZSTD_findFrameCompressedSize (slice->zstd, slice->zstd_length) != slice->zstd_length)
    return LBP_ERROR_DATA;
  if (!grow (&w->plain, &w->plain_size, (size_t) said))
    return LBP_ERROR_MEMORY;
  length = ZSTD_decompressDCtx (w->zstd, w->plain, (size_t) said, slice->zstd, slice->zstd_length);
  if (ZSTD_isError (length) || length != said)
    return LBP_ERROR_DATA;
  ops_length = get32 (w->plain);
  if (ops_length > length - 4)
    return LBP_ERROR_DATA;

  /* The height of the photo strip first: it is decoded in one piece. */
  if (slice->jpeg_length)
    {
      int result;

      ops = (In) { w->plain + 4, ops_length };
      while (ops.left)
        {
          const uint8_t *op = need (&ops, 3), *count;
          int rows;

          if (!op)
            return LBP_ERROR_DATA;
          rows = get16 (op + 1);
          switch (op[0])
            {
            case OP_SKIP: case OP_NEW: break;
            case OP_MOVE: case OP_FLAT: case OP_DELTA: if (!need (&ops, 4)) return LBP_ERROR_DATA; break;
            case OP_SMOOTH: if (!need (&ops, 1)) return LBP_ERROR_DATA; break;
            case OP_INDEX: case OP_INDEX_NEW:
              count = need (&ops, 1);
              if (!count || !need (&ops, (size_t) *count * 4))
                return LBP_ERROR_DATA;
              break;
            case OP_PHOTO:
              strip_rows += (rows + PHOTO_ROWS - 1) / PHOTO_ROWS * PHOTO_ROWS;
              if (strip_rows > MAX_STRIP)
                return LBP_ERROR_DATA;
              break;
            default: return LBP_ERROR_DATA;
            }
        }
      result = read_photos (d, w, slice, strip_rows);
      if (result)
        return result;
    }

  ops = (In) { w->plain + 4, ops_length };
  body = (In) { w->plain + 4 + ops_length, length - 4 - ops_length };
  for (int c = 0; c < columns; c++)
    {
      int x = c * COLUMN, width = min_int (COLUMN, to->width - x);
      size_t bytes = (size_t) width * 4;

      for (int y = slice->y0; y < slice->y1;)
        {
          const uint8_t *op = need (&ops, 3), *arg, *in;
          int kind, rows, dx = 0, dy = 0;

          if (!op)
            return LBP_ERROR_DATA;
          kind = op[0];
          rows = get16 (op + 1);
          if (rows < 1 || rows > slice->y1 - y)
            return LBP_ERROR_DATA;
          if (kind == OP_MOVE || kind == OP_DELTA)
            {
              if (!(arg = need (&ops, 4)))
                return LBP_ERROR_DATA;
              dx = get16s (arg);
              dy = get16s (arg + 2);
            }
          if (kind == OP_SKIP || kind == OP_MOVE || kind == OP_DELTA)
            {
              if (!base)
                return LBP_ERROR_BASE;
              if (x + dx < 0 || x + dx + width > base->width || y + dy < 0 || y + dy + rows > base->height)
                return LBP_ERROR_DATA;
            }
          switch (kind)
            {
            case OP_SKIP:
            case OP_MOVE:
              for (int r = 0; r < rows; r++)
                memcpy (at (to, x, y + r), at (base, x + dx, y + dy + r), bytes);
              break;
            case OP_FLAT:
              if (!(arg = need (&ops, 4)))
                return LBP_ERROR_DATA;
              for (int r = 0; r < rows; r++)
                for (int i = 0; i < width; i++)
                  memcpy (at (to, x + i, y + r), arg, 4);
              break;
            case OP_NEW:
              if (!(in = need (&body, bytes * (size_t) rows)))
                return LBP_ERROR_DATA;
              for (int r = 0; r < rows; r++, in += bytes)
                memcpy (at (to, x, y + r), in, bytes);
              break;
            case OP_DELTA:
              if (!(in = need (&body, bytes * (size_t) rows)))
                return LBP_ERROR_DATA;
              for (int r = 0; r < rows; r++, in += bytes)
                {
                  const uint8_t *from = at (base, x + dx, y + dy + r);
                  uint8_t *p = at (to, x, y + r);

                  for (size_t i = 0; i < bytes; i++)
                    p[i] = (uint8_t) (from[i] + in[i]);
                }
              break;
            case OP_INDEX:
            case OP_INDEX_NEW:
              {
                const uint8_t *count = need (&ops, 1);

                if (kind == OP_INDEX_NEW)
                  {
                    memset (colours, 0, sizeof colours);
                    n_colours = 0;
                  }
                if (!count || n_colours + *count > 256 || !(arg = need (&ops, (size_t) *count * 4)) ||
                    !(in = need (&body, (size_t) width * (size_t) rows)))
                  return LBP_ERROR_DATA;
                memcpy (colours[n_colours], arg, (size_t) *count * 4);
                n_colours += *count;
                for (int r = 0; r < rows; r++)
                  {
                    uint8_t *p = at (to, x, y + r);

                    for (int i = 0; i < width; i++)
                      memcpy (p + i * 4, colours[*in++], 4);
                  }
                break;
              }
            case OP_SMOOTH:
              {
                const uint8_t *planes = need (&ops, 1);

                if (!planes || (*planes != 3 && *planes != 4) ||
                    !(in = need (&body, (size_t) width * (size_t) rows * *planes)))
                  return LBP_ERROR_DATA;
                for (int i = 0; i < *planes; i++)
                  smooth_plane (d, x, y, width, rows, i, in + (size_t) i * (size_t) width * (size_t) rows);
                for (int r = 0; r < rows; r++)
                  {
                    uint8_t *p = at (to, x, y + r);

                    for (int i = 0; i < width; i++, p += 4)
                      {
                        p[0] = (uint8_t) (p[0] + p[1]);
                        p[2] = (uint8_t) (p[2] + p[1]);
                        if (*planes == 3)
                          p[3] = 255;
                      }
                  }
                break;
              }
            case OP_PHOTO:
              if (!slice->jpeg_length)
                return LBP_ERROR_DATA;
              for (int r = 0; r < rows; r++)
                memcpy (at (to, x, y + r), w->strip + (size_t) (strip_at + r) * COLUMN * 4, bytes);
              strip_at += (rows + PHOTO_ROWS - 1) / PHOTO_ROWS * PHOTO_ROWS;
              break;
            default:
              return LBP_ERROR_DATA;
            }
          if (kind != OP_SKIP)
            {
              if (!slice->bx1)
                {
                  slice->bx0 = x;
                  slice->by0 = y;
                }
              slice->by0 = min_int (slice->by0, y);
              slice->bx1 = x + width;
              slice->by1 = max_int (slice->by1, y + rows);
            }
          y += rows;
        }
    }
  return ops.left || body.left ? LBP_ERROR_DATA : LBP_OK;
}

static void
job_slice (void *data, int item, int worker)
{
  LbpDecoder *d = data;

  d->slices[item].result = read_slice (d, &d->workers[worker], &d->slices[item]);
}

static bool
sane (const LbpTarget *t)
{
  return t->pixels && t->width > 0 && t->height > 0 && t->width <= LBP_MAX_SIDE && t->height <= LBP_MAX_SIDE &&
         (int64_t) t->width * t->height <= LBP_MAX_PIXELS && t->stride >= t->width * 4;
}

int
lbp_decode (LbpDecoder *d, const uint8_t *data, size_t length, const LbpTarget *base, const LbpTarget *picture,
            LbpRect *changed)
{
  int n, block_rows, x0 = 0, y0 = 0, x1 = 0, y1 = 0;
  const uint8_t *p;
  size_t left;

  if (!d || !data || !picture || !sane (picture) || (base && !sane (base)))
    return LBP_ERROR_ARGUMENT;
  if (changed)
    *changed = (LbpRect) { 0 };
  if (length < 1 || length > LBP_MAX_CODED)
    return LBP_ERROR_DATA;
  n = data[0];
  block_rows = (picture->height + 15) / 16;
  if (n < 1 || n > MAX_SLICES || n > block_rows || length < 1 + (size_t) n * 8)
    return LBP_ERROR_DATA;
  p = data + 1 + (size_t) n * 8;
  left = length - 1 - (size_t) n * 8;
  for (int i = 0; i < n; i++)
    {
      Slice *slice = &d->slices[i];

      *slice = (Slice) { .zstd_length = get32 (data + 1 + i * 8), .jpeg_length = get32 (data + 5 + i * 8) };
      if (slice->zstd_length > left || slice->jpeg_length > left - slice->zstd_length)
        return LBP_ERROR_DATA;
      slice->zstd = p;
      slice->jpeg = p + slice->zstd_length;
      p += slice->zstd_length + slice->jpeg_length;
      left -= slice->zstd_length + slice->jpeg_length;
      slice->y0 = (int) ((int64_t) block_rows * i / n) * 16;
      slice->y1 = min_int (picture->height, (int) ((int64_t) block_rows * (i + 1) / n) * 16);
    }
  if (left)
    return LBP_ERROR_DATA;
  d->to = *picture;
  d->base = base ? *base : (LbpTarget) { 0 };
  pool_run (d->pool, job_slice, d, n);
  for (int i = 0; i < n; i++)
    {
      const Slice *s = &d->slices[i];

      if (s->result)
        return s->result;
      if (!s->bx1)
        continue;
      x0 = x1 ? min_int (x0, s->bx0) : s->bx0;
      y0 = x1 ? min_int (y0, s->by0) : s->by0;
      x1 = max_int (x1, s->bx1);
      y1 = max_int (y1, s->by1);
    }
  if (changed)
    *changed = (LbpRect) { x0, y0, x1 - x0, y1 - y0 };
  return LBP_OK;
}

LbpDecoder *
lbp_decoder_new (int threads)
{
  LbpDecoder *d = calloc (1, sizeof *d);

  if (!d)
    return NULL;
  d->pool = pool_new (threads);
  if (d->pool)
    d->workers = calloc ((size_t) pool_size (d->pool), sizeof *d->workers);
  if (!d->workers)
    goto failed;
  for (int i = 0; i < pool_size (d->pool); i++)
    {
      d->workers[i].zstd = ZSTD_createDCtx ();
      d->workers[i].jpeg = tj3Init (TJINIT_DECOMPRESS);
      if (!d->workers[i].zstd || !d->workers[i].jpeg)
        goto failed;
    }
  /* Now: the caller may lock itself in later. */
  pool_start (d->pool);
  return d;
failed:
  lbp_decoder_free (d);
  return NULL;
}

void
lbp_decoder_free (LbpDecoder *d)
{
  if (!d)
    return;
  for (int i = 0; d->workers && i < pool_size (d->pool); i++)
    {
      ZSTD_freeDCtx (d->workers[i].zstd);
      tj3Destroy (d->workers[i].jpeg);
      free (d->workers[i].plain);
      free (d->workers[i].strip);
    }
  free (d->workers);
  pool_free (d->pool);
  free (d);
}
