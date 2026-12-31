/* SPDX-License-Identifier: Apache-2.0
 *
 * Encoder of codec 0. A picture is cut into columns of 32 pixels; what happened is described for
 * runs of rows in each column. A row of a column is a cell. Cells that moved are found as LZ77 does it:
 * a table of the cells of the base by hash, then the longest run from there. Lines of text that moved by
 * one pixel more than their neighbours are therefore just another run.
 */
#include "common.h"

#include <turbojpeg.h>
#include <zstd.h>

#define BLOCK 16
#define HISTORY 32
#define MAX_RECTS 32
#define MAX_STORED 17

enum { CELL_FLAT = 1, CELL_LOSSY = 2, CELL_SAME = 4, CELL_EXACT = 8 };
enum { MARK_DIRTY = 1, MARK_STALE = 2 };

typedef struct
{
  uint32_t frame;
  uint64_t order; /* counts pictures; 0: empty */
  bool sent, shown;
  uint8_t *pixels;
  uint64_t *hash;
  uint8_t *cell;
  size_t inexact;
} Stored;

typedef struct { uint64_t order; int n; LbpRect rects[MAX_RECTS]; } Damage;

typedef struct { int32_t y, rows; int16_t dx, dy; uint8_t op; } Run;
typedef struct { Run *runs; int n, size; } Column;

typedef struct { uint8_t *data; size_t n, size; bool failed; } Bytes;

typedef struct
{
  ZSTD_CCtx *zstd;
  tjhandle jpeg;
  int32_t *head, *next;
  uint8_t *strip;
  size_t strip_size;
  Bytes ops, body;
  uint32_t colour_keys[1024], colours[256];
  uint16_t colour_index[1024];
  int n_colours;
  bool no_index;
} Worker;

typedef struct { int y0, y1; Bytes out; size_t zstd_length, jpeg_length; uint32_t photo, moved, fresh; } Slice;

struct LbpEncoder
{
  Pool *pool;
  int max_waiting;
  int width, height, columns, block_rows;
  size_t stride;
  uint64_t order;
  Stored stored[MAX_STORED];
  Damage history[HISTORY];
  uint8_t *marks;
  Column *column;
  Worker *workers;
  Slice slices[MAX_SLICES];
  int n_slices;
  Bytes out;

  /* The frame being coded. */
  const LbpPicture *picture;
  const uint8_t *source;
  size_t source_stride;
  Stored *cur, *base;
  bool refine, lossy;
  int quality;
  int last_dy;
  size_t *row_lossy;
  size_t *column_dirty;
  size_t *column_photo;
  size_t *column_new;
};

static bool
bytes_room (Bytes *b, size_t more)
{
  size_t size = b->size ? b->size : 4096;
  uint8_t *data;

  if (b->failed)
    return false;
  if (b->n + more <= b->size)
    return true;
  while (size < b->n + more)
    size *= 2;
  data = realloc (b->data, size);
  if (!data)
    {
      b->failed = true;
      return false;
    }
  b->data = data;
  b->size = size;
  return true;
}

static void
bytes_add (Bytes *b, const void *data, size_t n)
{
  if (bytes_room (b, n))
    {
      memcpy (b->data + b->n, data, n);
      b->n += n;
    }
}

static inline uint8_t *
pixel (const LbpEncoder *e, const Stored *s, int x, int y)
{
  return s->pixels + (size_t) y * e->stride + (size_t) x * 4;
}

static inline int
column_width (const LbpEncoder *e, int c)
{
  return min_int (COLUMN, e->width - c * COLUMN);
}

static inline uint64_t
mix (uint64_t h)
{
  h ^= h >> 32;
  h *= 0x9e3779b97f4a7c15u;
  return h ^ h >> 29;
}

/* Collisions only cost a comparison: every match is compared pixel by pixel. */
static inline uint64_t
hash_cell (const uint8_t *p, int width, bool *flat)
{
  uint64_t a = 0x243f6a8885a308d3u, b = 0x13198a2e03707344u, c = 0xa4093822299f31d0u, d = 0x082efa98ec4e6c89u;
  uint64_t first, differs = 0;
  uint64_t v[4];
  int i = 0, n = width * 4;

  first = get32 (p);
  first |= first << 32;
  for (; i + 32 <= n; i += 32)
    {
      memcpy (v, p + i, 32);
      differs |= (v[0] ^ first) | (v[1] ^ first) | (v[2] ^ first) | (v[3] ^ first);
      a = (a ^ v[0]) * 0x9e3779b97f4a7c15u;
      b = (b ^ v[1]) * 0xc2b2ae3d27d4eb4fu;
      c = (c ^ v[2]) * 0x165667b19e3779f9u;
      d = (d ^ v[3]) * 0xff51afd7ed558ccdu;
      a ^= a >> 31; b ^= b >> 31; c ^= c >> 31; d ^= d >> 31;
    }
  for (; i < n; i += 4)
    {
      uint64_t q = get32 (p + i);

      differs |= (q ^ first) & 0xffffffffu;
      a = mix (a ^ q);
    }
  *flat = !differs;
  return mix (mix (mix (mix (a) + b) + c) + d);
}

/* Sizes and storage */

static void
free_picture (LbpEncoder *e)
{
  for (int i = 0; i < MAX_STORED; i++)
    {
      free (e->stored[i].pixels);
      free (e->stored[i].hash);
      free (e->stored[i].cell);
      e->stored[i] = (Stored) { 0 };
    }
  for (int c = 0; e->column && c < e->columns; c++)
    free (e->column[c].runs);
  free (e->column);
  free (e->marks);
  free (e->row_lossy);
  free (e->column_dirty);
  free (e->column_photo);
  free (e->column_new);
  e->column = NULL;
  e->marks = NULL;
  e->row_lossy = e->column_dirty = e->column_photo = e->column_new = NULL;
  for (int i = 0; i < pool_size (e->pool); i++)
    {
      free (e->workers[i].head);
      free (e->workers[i].next);
      e->workers[i].head = e->workers[i].next = NULL;
    }
  e->width = e->height = 0;
}

static unsigned
table_size (int height)
{
  unsigned n = 64;

  while (n < (unsigned) height)
    n *= 2;
  return n;
}

static bool
set_size (LbpEncoder *e, int width, int height)
{
  if (e->width == width && e->height == height)
    return true;
  free_picture (e);
  e->width = width;
  e->height = height;
  e->stride = ((size_t) width * 4 + 63) & ~(size_t) 63;
  e->columns = (width + COLUMN - 1) / COLUMN;
  e->block_rows = (height + BLOCK - 1) / BLOCK;
  e->column = calloc ((size_t) e->columns, sizeof *e->column);
  e->marks = malloc ((size_t) e->columns * (size_t) e->block_rows);
  e->row_lossy = calloc ((size_t) height, sizeof (size_t));
  e->column_dirty = calloc ((size_t) e->columns, sizeof (size_t));
  e->column_photo = calloc ((size_t) e->columns, sizeof (size_t));
  e->column_new = calloc ((size_t) e->columns, sizeof (size_t));
  if (!e->column_new || !e->column || !e->marks || !e->row_lossy || !e->column_dirty || !e->column_photo)
    goto failed;
  for (int i = 0; i < pool_size (e->pool); i++)
    {
      e->workers[i].head = malloc (table_size (height) * sizeof (int32_t));
      e->workers[i].next = malloc ((size_t) height * sizeof (int32_t));
      if (!e->workers[i].head || !e->workers[i].next)
        goto failed;
    }
  for (int i = 0; i < HISTORY; i++)
    e->history[i].order = 0;
  return true;
failed:
  free_picture (e);
  return false;
}

/* The slot of the new picture: the base and what may become one stay. */
static Stored *
take_slot (LbpEncoder *e)
{
  Stored *oldest = NULL, *best = NULL;
  int waiting = 0;

  for (int i = 0; i < MAX_STORED; i++)
    {
      Stored *s = &e->stored[i];

      if (s == e->base || !s->sent)
        continue;
      waiting++;
      if (!oldest || s->order < oldest->order)
        oldest = s;
    }
  if (waiting >= e->max_waiting)
    oldest->sent = false;
  /* The newest picture is the cheapest to bring up to date, but `source` may be it. */
  for (int i = 0; i < MAX_STORED; i++)
    {
      Stored *s = &e->stored[i];

      if (s == e->base || s->sent || !s->pixels || s->pixels == e->source)
        continue;
      if (!best || s->order > best->order)
        best = s;
    }
  for (int i = 0; !best && i < MAX_STORED; i++)
    if (!e->stored[i].pixels)
      best = &e->stored[i];
  if (!best)
    return NULL;
  if (!best->pixels)
    {
      size_t cells = (size_t) e->columns * (size_t) e->height;

      best->pixels = aligned_alloc (64, e->stride * (size_t) e->height);
      best->hash = malloc (cells * sizeof (uint64_t));
      best->cell = malloc (cells);
      best->order = 0;
      if (!best->pixels || !best->hash || !best->cell)
        {
          free (best->pixels);
          free (best->hash);
          free (best->cell);
          *best = (Stored) { 0 };
          return NULL;
        }
    }
  return best;
}

static void
mark (LbpEncoder *e, uint64_t since, uint8_t bit)
{
  size_t blocks = (size_t) e->columns * (size_t) e->block_rows;

  for (uint64_t order = since + 1; since && order <= e->order; order++)
    {
      const Damage *d = &e->history[order % HISTORY];

      if (d->order != order || d->n < 0)
        since = 0;
    }
  if (!since)
    {
      for (size_t i = 0; i < blocks; i++)
        e->marks[i] |= bit;
      return;
    }
  for (uint64_t order = since + 1; order <= e->order; order++)
    {
      const Damage *d = &e->history[order % HISTORY];

      for (int i = 0; i < d->n; i++)
        for (int by = d->rects[i].y / BLOCK; by <= (d->rects[i].y + d->rects[i].height - 1) / BLOCK; by++)
          for (int c = d->rects[i].x / COLUMN; c <= (d->rects[i].x + d->rects[i].width - 1) / COLUMN; c++)
            e->marks[by * e->columns + c] |= bit;
    }
}

static void
remember_damage (LbpEncoder *e, const LbpPicture *p)
{
  Damage *d = &e->history[e->order % HISTORY];

  d->order = e->order;
  d->n = 0;
  if (e->refine)
    return;
  if (!p->damage || p->n_damage > MAX_RECTS)
    {
      d->n = -1;
      return;
    }
  for (unsigned i = 0; i < p->n_damage; i++)
    {
      int64_t x0 = p->damage[i].x, y0 = p->damage[i].y;
      int64_t x1 = x0 + p->damage[i].width, y1 = y0 + p->damage[i].height;

      x0 = x0 < 0 ? 0 : x0;
      y0 = y0 < 0 ? 0 : y0;
      x1 = x1 > e->width ? e->width : x1;
      y1 = y1 > e->height ? e->height : y1;
      if (x0 < x1 && y0 < y1)
        d->rects[d->n++] = (LbpRect) { (int32_t) x0, (int32_t) y0, (int32_t) (x1 - x0), (int32_t) (y1 - y0) };
    }
}

/* Pass 1, rows: take the new pixels, compare them with the base, hash what is different. */
static void
job_rows (void *data, int item, int worker)
{
  LbpEncoder *e = data;
  Stored *cur = e->cur, *base = e->base;
  int columns = e->columns;
  const uint8_t *marks = e->marks + item * columns;

  (void) worker;
  for (int y = item * BLOCK; y < min_int (e->height, (item + 1) * BLOCK); y++)
    {
      uint8_t *row = cur->pixels + (size_t) y * e->stride;
      const uint8_t *src = e->source + (size_t) y * e->source_stride;
      const uint8_t *old = base ? base->pixels + (size_t) y * e->stride : NULL;
      uint64_t *hash = cur->hash + (size_t) y * (size_t) columns;
      uint8_t *cell = cur->cell + (size_t) y * (size_t) columns;
      const uint64_t *old_hash = base ? base->hash + (size_t) y * (size_t) columns : NULL;
      const uint8_t *old_cell = base ? base->cell + (size_t) y * (size_t) columns : NULL;

      for (int c = 0; c < columns; c++)
        {
          int width = column_width (e, c);
          size_t at = (size_t) c * COLUMN * 4, n = (size_t) width * 4;
          bool flat;

          if (marks[c] & MARK_STALE)
            {
              memcpy (row + at, src + at, n);
              if (e->picture->opaque && !e->refine)
                for (int x = 0; x < width; x++)
                  row[at + (size_t) x * 4 + 3] = 255;
            }
          if (base && (!(marks[c] & MARK_DIRTY) || !memcmp (row + at, old + at, n)))
            {
              hash[c] = old_hash[c];
              cell[c] = (old_cell[c] & (CELL_FLAT | CELL_LOSSY)) | CELL_SAME;
              continue;
            }
          hash[c] = hash_cell (row + at, width, &flat);
          cell[c] = flat ? CELL_FLAT : 0;
        }
    }
}

static void
add_run (Column *column, Run run)
{
  if (column->n == column->size)
    {
      int size = column->size ? column->size * 2 : 64;
      Run *runs = realloc (column->runs, (size_t) size * sizeof *runs);

      if (!runs)
        {
          column->size = -1;
          return;
        }
      column->runs = runs;
      column->size = size;
    }
  column->runs[column->n++] = run;
}

/* How many cells from y on are those of the base dy rows further down. */
static int
match_length (const LbpEncoder *e, int c, int y, int dy)
{
  const Stored *cur = e->cur, *base = e->base;
  size_t columns = (size_t) e->columns, n = (size_t) column_width (e, c) * 4;
  int end = min_int (e->height, e->height - dy), from = y;

  if (y + dy < 0)
    return 0;
  /* Through cells that did not change as well: the gaps between lines of text are no reason to stop. */
  while (y < end &&
         cur->hash[(size_t) y * columns + (size_t) c] == base->hash[(size_t) (y + dy) * columns + (size_t) c] &&
         !memcmp (pixel (e, cur, c * COLUMN, y), pixel (e, base, c * COLUMN, y + dy), n))
    y++;
  while (y > from && (cur->cell[(size_t) (y - 1) * columns + (size_t) c] & CELL_SAME))
    y--;
  return y - from;
}

/* Many colours and no ground: a photo. Text has a ground, so it never is one. */
static bool
is_photo (const LbpEncoder *e, int c, int y, int rows)
{
  uint32_t set[1024];
  uint16_t count[1024];
  int n = 0, width = column_width (e, c), total = width * rows, most = total / 8;

  if (width < 8 || rows < 8)
    return false;
  memset (set, 0, sizeof set);
  memset (count, 0, sizeof count);
  for (int r = 0; r < rows; r++)
    {
      const uint8_t *p = pixel (e, e->cur, c * COLUMN, y + r);

      for (int x = 0; x < width; x++, p += 4)
        {
          uint32_t v = get32 (p), k;

          if (p[3] != 255)
            return false;
          for (k = (v * 2654435761u) >> 22; set[k] && set[k] != v; k = (k + 1) & 1023)
            ;
          if (!set[k])
            {
              set[k] = v;
              n++;
            }
          if (++count[k] > most)
            return false;
        }
    }
  return n > total / 4;
}

/* Pass 2, columns: what each cell is. */
static void
job_column (void *data, int c, int worker_index)
{
  LbpEncoder *e = data;
  Worker *w = &e->workers[worker_index];
  Stored *cur = e->cur, *base = e->base;
  Column *column = &e->column[c];
  size_t columns = (size_t) e->columns;
  int height = e->height, dirty = 0, last = e->last_dy, unmatched = -1;
  unsigned mask = table_size (height) - 1;
  uint8_t *cell = cur->cell + c;

#define CELL(y) cell[(size_t) (y) * columns]
#define HASH(s, y) (s)->hash[(size_t) (y) * columns + (size_t) c]
  column->n = 0;
  e->column_photo[c] = e->column_new[c] = 0;
  for (int y = 0; y < height; y++)
    dirty += !(CELL (y) & CELL_SAME);
  e->column_dirty[c] = (size_t) dirty;
  if (dirty && base)
    {
      memset (w->head, 0xff, (mask + 1) * sizeof *w->head);
      for (int y = height - 1; y >= 0; y--)
        if (!(base->cell[(size_t) y * columns + (size_t) c] & CELL_FLAT))
          {
            unsigned slot = (unsigned) HASH (base, y) & mask;

            w->next[y] = w->head[slot];
            w->head[slot] = y;
          }
    }
  for (int y = 0; y < height;)
    {
      int from = y;
      Run run = { .y = y };

      if (CELL (y) & CELL_SAME)
        {
          while (y < height && (CELL (y) & CELL_SAME))
            y++;
          run.op = OP_SKIP;
        }
      else if (dirty && base && (run.rows = match_length (e, c, y, last)) > 0 && last)
        {
          run.op = OP_MOVE;
          run.dy = (int16_t) last;
          y += run.rows;
        }
      else if (CELL (y) & CELL_FLAT)
        {
          while (y < height && (CELL (y) & (CELL_SAME | CELL_FLAT)) == CELL_FLAT && HASH (cur, y) == HASH (cur, from) &&
                 !memcmp (pixel (e, cur, c * COLUMN, y), pixel (e, cur, c * COLUMN, from), 4))
            y++;
          run.op = OP_FLAT;
        }
      else
        {
          int best = 0, tries = 0;

          run.op = OP_NEW;
          if (base)
            for (int32_t at = w->head[(unsigned) HASH (cur, y) & mask]; at >= 0 && tries < 12; at = w->next[at])
              {
                int n = HASH (base, at) == HASH (cur, y) ? match_length (e, c, y, at - y) : 0;

                tries++;
                if (n > best)
                  {
                    best = n;
                    run.dy = (int16_t) (at - y);
                  }
              }
          if (best)
            {
              run.op = OP_MOVE;
              last = run.dy;
              y += best;
            }
          else
            y++;
        }
      run.rows = y - from;
      if (run.op == OP_MOVE)
        for (int i = from; i < y; i++)
          CELL (i) = (CELL (i) & ~CELL_LOSSY) | (base->cell[(size_t) (i + run.dy) * columns + (size_t) c] & CELL_LOSSY);
      /* New rows in one run; a few flat rows among them are not worth their own. */
      if (run.op == OP_NEW)
        e->column_new[c] += (size_t) run.rows;
      if (run.op == OP_NEW || (run.op == OP_FLAT && run.rows < 4 && unmatched >= 0))
        {
          if (unmatched >= 0)
            {
              column->runs[unmatched].rows += run.rows;
              continue;
            }
          unmatched = column->n;
          run.op = OP_NEW;
        }
      else
        unmatched = -1;
      add_run (column, run);
      if (column->size < 0)
        return;
    }
  if (e->picture->budget && !e->refine)
    for (int i = 0; i < column->n; i++)
      if (column->runs[i].op == OP_NEW)
        for (int y = column->runs[i].y, end = y + column->runs[i].rows; y < end; y += PHOTO_ROWS)
          if (is_photo (e, c, y, min_int (PHOTO_ROWS, end - y)))
            e->column_photo[c] += (size_t) min_int (PHOTO_ROWS, end - y);
#undef CELL
#undef HASH
}

/* Where most of it moved, as the first guess for the rest and for the next frame. */
static int
usual_move (const LbpEncoder *e)
{
  struct { int dy; size_t rows; } seen[16] = { { 0 } };
  int best = 0;

  for (int c = 0; c < e->columns; c++)
    for (int i = 0, k; i < e->column[c].n; i++)
      if (e->column[c].runs[i].op == OP_MOVE && e->column[c].runs[i].dy)
        {
          for (k = 0; k < 15 && seen[k].rows && seen[k].dy != e->column[c].runs[i].dy; k++)
            ;
          if (!seen[k].rows)
            seen[k].dy = e->column[c].runs[i].dy;
          seen[k].rows += (size_t) e->column[c].runs[i].rows;
        }
  for (int k = 1; k < 16; k++)
    if (seen[k].rows > seen[best].rows)
      best = k;
  return seen[best].rows ? seen[best].dy : e->last_dy;
}

/* Pass 3, slices: write it down. */

static void
forget_colours (Worker *w)
{
  memset (w->colour_index, 0xff, sizeof w->colour_index);
  w->n_colours = 0;
}

/* Place of a colour in the table of the slice; new ones go to its end. */
static int
colour_of (Worker *w, uint32_t v)
{
  uint32_t k = (v * 2654435761u) >> 22;

  while (w->colour_index[k] != 0xffff && w->colour_keys[k] != v)
    k = (k + 1) & 1023;
  if (w->colour_index[k] != 0xffff)
    return w->colour_index[k];
  if (w->n_colours == 256)
    return -1;
  w->colour_keys[k] = v;
  w->colour_index[k] = (uint16_t) w->n_colours;
  w->colours[w->n_colours] = v;
  return w->n_colours++;
}

static void
restore_colours (Worker *w, const uint32_t *colours, int n)
{
  forget_colours (w);
  for (int i = 0; i < n; i++)
    colour_of (w, colours[i]);
}

/* The rows as places in the table. False, and nothing happened, when they have too many colours. */
static bool
write_index (LbpEncoder *e, Worker *w, int c, int y, int rows, uint8_t *out)
{
  int width = column_width (e, c), before = w->n_colours, most = 64 + width * rows / 4, op = OP_INDEX;
  uint32_t old[256];
  uint8_t added;

  memcpy (old, w->colours, (size_t) before * 4);

retry:
  for (int r = 0; r < rows; r++)
    {
      const uint8_t *p = pixel (e, e->cur, c * COLUMN, y + r);

      for (int x = 0; x < width; x++, p += 4)
        {
          int k = colour_of (w, get32 (p));

          if (k < 0 && op == OP_INDEX)
            {
              /* Full: once more with an empty table. */
              op = OP_INDEX_NEW;
              forget_colours (w);
              goto retry;
            }
          if (k < 0 || w->n_colours - (op == OP_INDEX ? before : 0) > most)
            {
              restore_colours (w, old, before);
              return false;
            }
          out[r * width + x] = (uint8_t) k;
        }
    }
  if (w->n_colours - (op == OP_INDEX ? before : 0) == 256)
    {
      restore_colours (w, old, before);
      return false;
    }
  if (op == OP_INDEX_NEW)
    before = 0;
  added = (uint8_t) (w->n_colours - before);
  w->ops.data[w->ops.n - 3] = (uint8_t) op;
  bytes_add (&w->ops, &added, 1);
  for (int i = before; i < w->n_colours; i++)
    {
      uint8_t b[4];

      put32 (b, w->colours[i]);
      bytes_add (&w->ops, b, 4);
    }
  w->body.n += (size_t) (width * rows);
  return true;
}

static void
put_op (Bytes *ops, int op, int rows)
{
  if (bytes_room (ops, 3))
    {
      ops->data[ops->n] = (uint8_t) op;
      put16 (ops->data + ops->n + 1, rows);
      ops->n += 3;
    }
}

static void
put_move (Bytes *ops, int dx, int dy)
{
  uint8_t b[4];

  put16 (b, dx);
  put16 (b + 2, dy);
  bytes_add (ops, b, 4);
}

/* Is the base moved by dy a good guess for these rows? Counts pixels that are wrong. */
static int
count_wrong (const LbpEncoder *e, int c, int y, int rows, int dy, int stop)
{
  int width = column_width (e, c), wrong = 0;

  if (y + dy < 0 || y + rows + dy > e->height)
    return stop;
  for (int r = 0; r < rows && wrong < stop; r++)
    {
      const uint8_t *a = pixel (e, e->cur, c * COLUMN, y + r), *b = pixel (e, e->base, c * COLUMN, y + r + dy);

      if (e->base->cell[(size_t) (y + r + dy) * (size_t) e->columns + (size_t) c] & CELL_LOSSY)
        return stop;
      for (int x = 0; x < width; x++)
        wrong += memcmp (a + x * 4, b + x * 4, 4) != 0;
    }
  return wrong;
}

static void
write_new (LbpEncoder *e, Worker *w, Slice *slice, int c, int y, int rows, int near_dy)
{
  int width = column_width (e, c), total = width * rows, edges = 0, wrong, dy = 0;
  uint8_t *out;
  bool opaque = true;

  slice->fresh += (uint32_t) rows;
  put_op (&w->ops, OP_NEW, rows);
  if (!bytes_room (&w->body, (size_t) total * 4) || w->ops.failed)
    return;
  for (int r = 0; r < rows; r++)
    {
      const uint8_t *p = pixel (e, e->cur, c * COLUMN, y + r);
      uint32_t left = r ? get32 (p - e->stride) : 0;

      for (int x = 0; x < width; x++, p += 4)
        {
          uint32_t v = get32 (p);

          edges += v != left;
          opaque &= p[3] == 255;
          left = v;
        }
    }
  if (e->base && !e->refine)
    {
      wrong = count_wrong (e, c, y, rows, 0, edges / 2);
      if (near_dy)
        {
          int n = count_wrong (e, c, y, rows, near_dy, min_int (wrong, edges / 2));

          if (n < wrong)
            {
              wrong = n;
              dy = near_dy;
            }
        }
      if (wrong < edges / 2)
        {
          w->ops.data[w->ops.n - 3] = OP_DELTA;
          put_move (&w->ops, 0, dy);
          out = w->body.data + w->body.n;
          for (int r = 0; r < rows; r++)
            {
              const uint8_t *a = pixel (e, e->cur, c * COLUMN, y + r), *b = pixel (e, e->base, c * COLUMN, y + r + dy);

              for (int x = 0; x < width * 4; x++)
                *out++ = (uint8_t) (a[x] - b[x]);
            }
          w->body.n += (size_t) total * 4;
          return;
        }
    }
  out = w->body.data + w->body.n;
  if (!w->no_index && write_index (e, w, c, y, rows, out))
    return;
  if (edges > total * 2 / 3)
    {
      uint8_t planes = opaque ? 3 : 4;

      w->ops.data[w->ops.n - 3] = OP_SMOOTH;
      bytes_add (&w->ops, &planes, 1);
      for (int plane = 0; plane < planes; plane++)
        {
          /* Green, then blue and red without it, then alpha. */
          static const uint8_t channel[4] = { 1, 0, 2, 3 };
          int ch = channel[plane], sub = plane == 1 || plane == 2;

          for (int r = 0; r < rows; r++)
            {
              const uint8_t *p = pixel (e, e->cur, c * COLUMN, y + r);
              int left = 0;

              for (int x = 0; x < width; x++, p += 4)
                {
                  int v = (uint8_t) (p[ch] - (sub ? p[1] : 0)), guess = left;

                  if (r)
                    {
                      const uint8_t *up = p - e->stride;
                      int above = (uint8_t) (up[ch] - (sub ? up[1] : 0));

                      guess = x ? (left + above) >> 1 : above;
                    }
                  *out++ = (uint8_t) (v - guess);
                  left = v;
                }
            }
        }
      w->body.n += (size_t) total * planes;
      return;
    }
  for (int r = 0; r < rows; r++, out += width * 4)
    memcpy (out, pixel (e, e->cur, c * COLUMN, y + r), (size_t) width * 4);
  w->body.n += (size_t) total * 4;
}

static bool
add_photo (LbpEncoder *e, Worker *w, Slice *slice, int c, int y, int rows, int *strip)
{
  int width = column_width (e, c), padded = (rows + PHOTO_ROWS - 1) / PHOTO_ROWS * PHOTO_ROWS;
  size_t need = (size_t) (*strip + padded) * COLUMN * 4;
  uint8_t *to;

  if (*strip + padded > MAX_STRIP)
    return false;
  if (need > w->strip_size)
    {
      size_t size = need * 2;
      uint8_t *p = realloc (w->strip, size);

      if (!p)
        return false;
      w->strip = p;
      w->strip_size = size;
    }
  to = w->strip + (size_t) *strip * COLUMN * 4;
  for (int r = 0; r < padded; r++, to += COLUMN * 4)
    {
      memcpy (to, pixel (e, e->cur, c * COLUMN, y + min_int (r, rows - 1)), (size_t) width * 4);
      for (int x = width; x < COLUMN; x++)
        memcpy (to + x * 4, to + (width - 1) * 4, 4);
    }
  for (int r = 0; r < rows; r++)
    e->cur->cell[(size_t) (y + r) * (size_t) e->columns + (size_t) c] |= CELL_LOSSY;
  *strip += padded;
  slice->photo += (uint32_t) rows;
  put_op (&w->ops, OP_PHOTO, rows);
  return true;
}

static void
write_run (LbpEncoder *e, Worker *w, Slice *slice, int c, const Run *run, int y, int rows, int near_dy, int *strip)
{
  switch (run->op)
    {
    case OP_SKIP:
      put_op (&w->ops, OP_SKIP, rows);
      break;
    case OP_MOVE:
      put_op (&w->ops, OP_MOVE, rows);
      put_move (&w->ops, run->dx, run->dy);
      slice->moved += (uint32_t) rows;
      break;
    case OP_FLAT:
      put_op (&w->ops, OP_FLAT, rows);
      bytes_add (&w->ops, pixel (e, e->cur, c * COLUMN, y), 4);
      break;
    default:
      if (e->lossy)
        for (int from = y, end = y + rows;;)
          {
            /* Blocks of 16 rows from the top of the run, so that a photo that moves is cut the same way. */
            int photo = 0;

            while (y + photo < end && is_photo (e, c, y + photo, min_int (PHOTO_ROWS, end - y - photo)))
              photo += PHOTO_ROWS;
            photo = min_int (photo, end - y);
            if (photo && y > from)
              write_new (e, w, slice, c, from, y - from, near_dy);
            if (photo && !add_photo (e, w, slice, c, y, photo, strip))
              write_new (e, w, slice, c, y, photo, near_dy);
            y += photo;
            if (photo)
              from = y;
            else
              y = min_int (y + PHOTO_ROWS, end);
            if (y >= end)
              {
                if (from < end)
                  write_new (e, w, slice, c, from, end - from, near_dy);
                break;
              }
          }
      else
        write_new (e, w, slice, c, y, rows, near_dy);
    }
}

/* Cells of the base that are the same but lossy there: once more, exact. */
static void
write_exact (LbpEncoder *e, Worker *w, Slice *slice, int c, int y, int rows)
{
  uint8_t *cell = e->cur->cell + c;

  for (int end = y + rows, from; y < end;)
    {
      bool exact = cell[(size_t) y * (size_t) e->columns] & CELL_EXACT;

      for (from = y; y < end && !!(cell[(size_t) y * (size_t) e->columns] & CELL_EXACT) == exact; y++)
        if (exact)
          cell[(size_t) y * (size_t) e->columns] &= ~(CELL_EXACT | CELL_LOSSY);
      if (exact)
        write_new (e, w, slice, c, from, y - from, 0);
      else
        put_op (&w->ops, OP_SKIP, y - from);
    }
}

/* The commands of a slice into ops, what they need into body. */
static void
write_slice (LbpEncoder *e, Worker *w, Slice *slice, int *strip)
{
  uint8_t head[4] = { 0 };

  *strip = 0;
  slice->photo = slice->moved = slice->fresh = 0;
  w->ops.n = w->body.n = 0;
  forget_colours (w);
  bytes_add (&w->ops, head, 4);
  for (int c = 0; c < e->columns; c++)
    {
      const Column *column = &e->column[c];
      int near_dy = e->last_dy, i = 0;

      /* First run that reaches into the slice. */
      for (int low = 0, high = column->n - 1; low <= high;)
        {
          int mid = (low + high) / 2;

          if (column->runs[mid].y + column->runs[mid].rows > slice->y0)
            {
              i = mid;
              high = mid - 1;
            }
          else
            low = mid + 1;
        }
      for (; i < column->n && column->runs[i].y < slice->y1; i++)
        {
          const Run *run = &column->runs[i];
          int y = max_int (run->y, slice->y0), rows = min_int (run->y + run->rows, slice->y1) - y;

          if (run->op == OP_MOVE)
            near_dy = run->dy;
          if (run->op == OP_SKIP && e->refine)
            write_exact (e, w, slice, c, y, rows);
          else
            write_run (e, w, slice, c, run, y, rows, near_dy, strip);
        }
    }
  if (!w->ops.failed)
    put32 (w->ops.data, (uint32_t) (w->ops.n - 4));
}

/* ops and body, packed to the end of `out`. The new length of `out`; 0: no memory. */
static size_t
pack (Worker *w, Bytes *out)
{
  size_t length = w->ops.n + w->body.n, bound = ZSTD_compressBound (length);
  int level = length < 128 * 1024 ? 6 : length < 1024 * 1024 ? 3 : 1;

  bytes_add (&w->ops, w->body.data, w->body.n);
  if (w->ops.failed || w->body.failed || !bytes_room (out, bound))
    {
      w->ops.failed = w->body.failed = false;
      return 0;
    }
  length = ZSTD_compressCCtx (w->zstd, out->data + out->n, out->size - out->n, w->ops.data, length, level);
  return ZSTD_isError (length) ? 0 : out->n + length;
}

static void
job_slice (void *data, int item, int worker_index)
{
  LbpEncoder *e = data;
  Worker *w = &e->workers[worker_index];
  Slice *slice = &e->slices[item];
  int strip = 0;
  size_t length;
  bool small;

  slice->out.n = 0;
  slice->zstd_length = slice->jpeg_length = 0;
  w->no_index = false;
  write_slice (e, w, slice, &strip);
  small = w->body.n && w->ops.n + w->body.n < 128 * 1024 && !e->refine && !e->lossy;
  length = pack (w, &slice->out);
  if (length && small)
    {
      /* Packing is quick here: colour table or plain pixels, whichever is shorter. */
      size_t first = length;

      w->no_index = true;
      write_slice (e, w, slice, &strip);
      slice->out.n = first;
      length = pack (w, &slice->out);
      if (length && length - first < first)
        {
          memmove (slice->out.data, slice->out.data + first, length - first);
          length -= first;
        }
      else
        length = length ? first : 0;
    }
  if (!length)
    {
      slice->out.failed = true;
      return;
    }
  slice->out.n = slice->zstd_length = length;
  if (strip)
    {
      unsigned char *jpeg = NULL;
      size_t jpeg_size = 0;

      tj3Set (w->jpeg, TJPARAM_QUALITY, e->quality);
      tj3Set (w->jpeg, TJPARAM_SUBSAMP, TJSAMP_420);
      if (tj3Compress8 (w->jpeg, w->strip, COLUMN, COLUMN * 4, strip, TJPF_BGRX, &jpeg, &jpeg_size))
        slice->out.failed = true;
      else
        bytes_add (&slice->out, jpeg, jpeg_size);
      slice->jpeg_length = jpeg_size;
      tj3Free (jpeg);
    }
}

/* The lossy cells to repair now: whole blocks from the top, about as much as the budget allows. */
static size_t
choose_exact (LbpEncoder *e, size_t budget)
{
  size_t cells = 0, limit = budget ? budget / (COLUMN * 2) + BLOCK : (size_t) -1;

  for (int by = 0; by < e->block_rows; by++)
    for (int c = 0; c < e->columns; c++)
      for (int y = by * BLOCK; y < min_int (e->height, (by + 1) * BLOCK); y++)
        {
          uint8_t *cell = &e->cur->cell[(size_t) y * (size_t) e->columns + (size_t) c];

          if ((*cell & (CELL_SAME | CELL_LOSSY)) == (CELL_SAME | CELL_LOSSY) && cells < limit)
            {
              *cell |= CELL_EXACT;
              cells++;
            }
        }
  return cells;
}

int
lbp_encoder_encode (LbpEncoder *e, const LbpPicture *p, LbpCoded *out)
{
  Stored *newest = NULL, *newest_sent = NULL;
  size_t dirty = 0, photo = 0, fresh = 0, exact = 0, total, lossy = 0;
  uint8_t *head;

  if (!e || !p || !out || !p->frame || p->quality < 0 || p->quality > 100)
    return LBP_ERROR_ARGUMENT;
  *out = (LbpCoded) { .frame = p->frame };
  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].order && (!newest || e->stored[i].order > newest->order))
      newest = &e->stored[i];
  e->refine = !p->pixels;
  if (e->refine)
    {
      if (!newest)
        return LBP_ERROR_ARGUMENT;
      e->source = newest->pixels;
      e->source_stride = e->stride;
    }
  else
    {
      if (p->width < 1 || p->height < 1 || p->width > LBP_MAX_SIDE || p->height > LBP_MAX_SIDE ||
          (int64_t) p->width * p->height > LBP_MAX_PIXELS || p->stride < p->width * 4)
        return LBP_ERROR_ARGUMENT;
      if (p->width != e->width || p->height != e->height)
        newest = NULL;
      if (!set_size (e, p->width, p->height))
        return LBP_ERROR_MEMORY;
      e->source = p->pixels;
      e->source_stride = (size_t) p->stride;
    }
  if (newest && p->frame <= newest->frame)
    return LBP_ERROR_ARGUMENT;
  e->base = NULL;
  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].sent && (!newest_sent || e->stored[i].order > newest_sent->order))
      newest_sent = &e->stored[i];
  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].shown && (!e->base || e->stored[i].order > e->base->order))
      e->base = &e->stored[i];
  if (p->pixels && p->damage && !p->n_damage && newest && newest_sent == newest)
    {
      out->frame = newest_sent->frame;
      out->base = e->base ? e->base->frame : 0;
      out->inexact = newest_sent->inexact > 0;
      return LBP_OK;
    }
  e->picture = p;
  e->quality = p->quality ? p->quality : 80;
  if (!(e->cur = take_slot (e)))
    return LBP_ERROR_MEMORY;
  e->order++;
  remember_damage (e, p);
  memset (e->marks, 0, (size_t) e->columns * (size_t) e->block_rows);
  mark (e, e->cur->order, MARK_STALE);
  mark (e, e->base ? e->base->order : 0, MARK_DIRTY);
  *e->cur = (Stored) { p->frame, e->order, true, false, e->cur->pixels, e->cur->hash, e->cur->cell, 0 };
  pool_run (e->pool, job_rows, e, e->block_rows);
  pool_run (e->pool, job_column, e, e->columns);
  for (int c = 0; c < e->columns; c++)
    {
      dirty += e->column_dirty[c];
      photo += e->column_photo[c];
      fresh += e->column_new[c];
      if (e->column[c].size < 0)
        {
          e->column[c].size = e->column[c].n;
          e->cur->order = 0;
          e->cur->sent = false;
          return LBP_ERROR_MEMORY;
        }
    }
  e->last_dy = usual_move (e);
  if (e->refine && e->base)
    exact = choose_exact (e, p->budget);
  /* Photos need about 2 bytes a pixel exact, everything else next to nothing. */
  e->lossy = p->budget && !e->refine && photo * COLUMN * 2 > p->budget;

  /* Small frames in one piece: they are quick anyway and pack better. */
  total = (fresh + exact + dirty / 16) * COLUMN * 4;
  e->n_slices = max_int (1, min_int (min_int (pool_size (e->pool) * 4, MAX_SLICES), (int) (total / (192 * 1024))));
  e->n_slices = min_int (e->n_slices, max_int (1, e->block_rows / 4));
  for (int i = 0; i < e->n_slices; i++)
    {
      e->slices[i].y0 = (int) ((int64_t) e->block_rows * i / e->n_slices) * BLOCK;
      e->slices[i].y1 = min_int (e->height, (int) ((int64_t) e->block_rows * (i + 1) / e->n_slices) * BLOCK);
      e->slices[i].out.failed = false;
    }
  pool_run (e->pool, job_slice, e, e->n_slices);

  e->out.n = 0;
  e->out.failed = false;
  total = 1 + (size_t) e->n_slices * 8;
  if (bytes_room (&e->out, total))
    {
      head = e->out.data;
      e->out.n = total;
      *head++ = (uint8_t) e->n_slices;
      for (int i = 0; i < e->n_slices; i++, head += 8)
        {
          put32 (head, (uint32_t) e->slices[i].zstd_length);
          put32 (head + 4, (uint32_t) e->slices[i].jpeg_length);
        }
    }
  for (int i = 0; i < e->n_slices; i++)
    {
      e->out.failed |= e->slices[i].out.failed;
      bytes_add (&e->out, e->slices[i].out.data, e->slices[i].out.n);
      out->photo_blocks += e->slices[i].photo / BLOCK;
      out->moved_blocks += e->slices[i].moved / BLOCK;
      out->new_blocks += e->slices[i].fresh / BLOCK;
    }
  if (e->out.failed)
    {
      e->cur->order = 0;
      e->cur->sent = false;
      return LBP_ERROR_MEMORY;
    }
  if (e->base || e->lossy)
    for (size_t i = 0, n = (size_t) e->columns * (size_t) e->height; i < n; i++)
      lossy += e->cur->cell[i] & CELL_LOSSY;
  e->cur->inexact = lossy;
  out->inexact = lossy > 0;
  out->base = e->base ? e->base->frame : 0;
  /* The base is what the viewer shows last anyway. */
  if (e->base && !dirty && !exact && newest_sent == e->base)
    {
      e->cur->sent = false;
      out->frame = e->base->frame;
      return LBP_OK;
    }
  out->data = e->out.data;
  out->length = e->out.n;
  return LBP_OK;
}

void
lbp_encoder_shown (LbpEncoder *e, uint32_t frame)
{
  Stored *shown = NULL;

  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].sent && e->stored[i].frame == frame)
      shown = &e->stored[i];
  if (!shown)
    return;
  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].order < shown->order)
      e->stored[i].sent = e->stored[i].shown = false;
  shown->shown = true;
}

void
lbp_encoder_dropped (LbpEncoder *e, uint32_t frame)
{
  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].sent && !e->stored[i].shown && e->stored[i].frame == frame)
      e->stored[i].sent = false;
}

void
lbp_encoder_restart (LbpEncoder *e)
{
  for (int i = 0; i < MAX_STORED; i++)
    e->stored[i].sent = e->stored[i].shown = false;
}

bool
lbp_encoder_inexact (const LbpEncoder *e)
{
  const Stored *newest = NULL;

  for (int i = 0; i < MAX_STORED; i++)
    if (e->stored[i].order && (!newest || e->stored[i].order > newest->order))
      newest = &e->stored[i];
  return newest && newest->inexact;
}

LbpEncoder *
lbp_encoder_new (const LbpEncoderOptions *options)
{
  LbpEncoder *e = calloc (1, sizeof *e);

  if (!e)
    return NULL;
  e->max_waiting = options && options->max_waiting > 0 ? min_int (options->max_waiting, MAX_STORED - 2) : 8;
  e->pool = pool_new (options ? options->threads : 0);
  if (e->pool)
    e->workers = calloc ((size_t) pool_size (e->pool), sizeof *e->workers);
  if (!e->workers)
    goto failed;
  for (int i = 0; i < pool_size (e->pool); i++)
    {
      e->workers[i].zstd = ZSTD_createCCtx ();
      e->workers[i].jpeg = tj3Init (TJINIT_COMPRESS);
      if (!e->workers[i].zstd || !e->workers[i].jpeg)
        goto failed;
    }
  return e;
failed:
  lbp_encoder_free (e);
  return NULL;
}

void
lbp_encoder_free (LbpEncoder *e)
{
  if (!e)
    return;
  if (e->workers)
    {
      free_picture (e);
      for (int i = 0; i < pool_size (e->pool); i++)
        {
          Worker *w = &e->workers[i];

          ZSTD_freeCCtx (w->zstd);
          tj3Destroy (w->jpeg);
          free (w->strip);
          free (w->ops.data);
          free (w->body.data);
        }
    }
  for (int i = 0; i < MAX_SLICES; i++)
    free (e->slices[i].out.data);
  free (e->out.data);
  free (e->workers);
  pool_free (e->pool);
  free (e);
}
