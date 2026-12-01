/* SPDX-License-Identifier: Apache-2.0 */
/* The frame pipeline at 2880x1920: a worker thread publishes GDI damage, the main thread builds damage-updated
 * textures exactly as the view does. Checks every texture shows the source exactly (stale-region bookkeeping) and
 * measures the per-frame cost on each side. */
#include "lhrv-session.h"

#include <string.h>

#define W 2880
#define H 1920
#define FRAMES 360

static guint8 *src;
static GAsyncQueue *done;
static GdkTexture *tex;
static GArray *main_us;
static guint frames_built;
static GMutex src_lock; /* the worker writes src; the main thread compares under the same lock */

static LhrvSession *cur;

static void
on_event (gpointer user, const LhrvEvent *ev)
{
  LhrvSession *s = cur;
  (void) user;
  GBytes *bytes;
  int w, h;
  gsize stride;
  cairo_region_t *damage;
  if (ev->type != LHRV_EV_FRAME)
    return;
  gint64 t0 = g_get_monotonic_time ();
  if (!lhrv_session_take_frame (s, &bytes, &w, &h, &stride, &damage))
    return;
  GdkMemoryTextureBuilder *b = gdk_memory_texture_builder_new ();
  gdk_memory_texture_builder_set_bytes (b, bytes);
  gdk_memory_texture_builder_set_width (b, w);
  gdk_memory_texture_builder_set_height (b, h);
  gdk_memory_texture_builder_set_stride (b, stride);
  gdk_memory_texture_builder_set_format (b, GDK_MEMORY_B8G8R8X8);
  if (tex)
    {
      gdk_memory_texture_builder_set_update_texture (b, tex);
      gdk_memory_texture_builder_set_update_region (b, damage);
    }
  GdkTexture *t = gdk_memory_texture_builder_build (b);
  g_object_unref (b);
  g_bytes_unref (bytes);
  cairo_region_destroy (damage);
  g_set_object (&tex, t);
  g_object_unref (t);
  gint64 dt = g_get_monotonic_time () - t0;
  g_array_append_val (main_us, dt);
  frames_built++;
}

typedef struct {
  LhrvSession *s;
  int band; /* rows changed per frame; H = full frame */
  GArray *worker_us;
} Job;

static gpointer
worker (gpointer data)
{
  Job *j = data;
  for (int f = 0; f < FRAMES; f++)
    {
      int y0 = (f * 97) % (H - j->band + 1);
      cairo_rectangle_int_t r = { (f * 31) % 64, y0, W - 64, j->band };
      g_mutex_lock (&src_lock);
      for (int y = r.y; y < r.y + r.height; y++)
        memset (src + (gsize) y * W * 4 + r.x * 4, (f * 7 + y) & 0xFF, (gsize) r.width * 4);
      g_mutex_unlock (&src_lock);
      cairo_region_t *d = cairo_region_create_rectangle (&r);
      gint64 t0 = g_get_monotonic_time ();
      lhrv_session_test_publish (j->s, src, W, H, (gsize) W * 4, d);
      gint64 dt = g_get_monotonic_time () - t0;
      g_array_append_val (j->worker_us, dt);
      cairo_region_destroy (d);
      g_usleep (G_USEC_PER_SEC / 120); /* faster than 60 Hz: the main thread must keep up or coalesce */
    }
  g_async_queue_push (done, GINT_TO_POINTER (1));
  g_main_context_wakeup (NULL);
  return NULL;
}

static int
cmp64 (gconstpointer a, gconstpointer b)
{
  gint64 x = *(const gint64 *) a, y = *(const gint64 *) b;
  return x < y ? -1 : x > y;
}

static void
stats (GArray *a, double *avg, double *p99, double *max)
{
  gint64 sum = 0;
  g_array_sort (a, cmp64);
  for (guint i = 0; i < a->len; i++)
    sum += g_array_index (a, gint64, i);
  *avg = a->len ? sum / (double) a->len / 1000.0 : 0;
  *p99 = a->len ? g_array_index (a, gint64, (a->len * 99) / 100) / 1000.0 : 0;
  *max = a->len ? g_array_index (a, gint64, a->len - 1) / 1000.0 : 0;
}

static gboolean
texture_matches_source (void)
{
  guint8 *px = g_malloc ((gsize) W * H * 4);
  GdkTextureDownloader *d = gdk_texture_downloader_new (tex);
  gdk_texture_downloader_set_format (d, GDK_MEMORY_B8G8R8X8);
  gdk_texture_downloader_download_into (d, px, (gsize) W * 4);
  gdk_texture_downloader_free (d);
  g_mutex_lock (&src_lock);
  gboolean same = memcmp (px, src, (gsize) W * H * 4) == 0;
  g_mutex_unlock (&src_lock);
  g_free (px);
  return same;
}

int
main (int argc, char **argv)
{
  (void) argc; (void) argv;
  const struct { int band; const char *label; } cases[] = { { H, "full-frame" }, { H / 10, "10%-band" } };
  int fails = 0;

  src = g_malloc0 ((gsize) W * H * 4);
  done = g_async_queue_new ();
  for (guint c = 0; c < G_N_ELEMENTS (cases); c++)
    {
      Job j = { NULL, cases[c].band, g_array_new (FALSE, FALSE, sizeof (gint64)) };
      main_us = g_array_new (FALSE, FALSE, sizeof (gint64));
      frames_built = 0;
      g_clear_object (&tex);
      cur = j.s = lhrv_session_new (on_event, NULL);
      /* start from a fully published first frame */
      cairo_rectangle_int_t all = { 0, 0, W, H };
      cairo_region_t *full = cairo_region_create_rectangle (&all);
      lhrv_session_test_publish (cur, src, W, H, (gsize) W * 4, full);
      cairo_region_destroy (full);

      gint64 t0 = g_get_monotonic_time ();
      GThread *t = g_thread_new ("publisher", worker, &j);
      while (!g_async_queue_try_pop (done))
        g_main_context_iteration (NULL, TRUE);
      g_thread_join (t);
      /* drain what is still queued */
      for (int i = 0; i < 50; i++)
        g_main_context_iteration (NULL, FALSE);
      double secs = (g_get_monotonic_time () - t0) / 1e6;

      double wa, wp, wm, ma, mp, mm;
      stats (j.worker_us, &wa, &wp, &wm);
      stats (main_us, &ma, &mp, &mm);
      gboolean exact = tex && texture_matches_source ();
      g_print ("measure: %s %dx%d published=%d built=%u (%.0f/s) worker_copy_ms avg=%.2f p99=%.2f max=%.2f "
               "main_ms avg=%.3f p99=%.3f max=%.3f exact=%d\n",
               cases[c].label, W, H, FRAMES, frames_built, frames_built / secs, wa, wp, wm, ma, mp, mm, exact);
      if (!exact)
        {
          g_printerr ("FAIL: %s: last texture differs from the source\n", cases[c].label);
          fails++;
        }
      /* the main thread only swaps pointers: well under a millisecond per frame */
      if (mp > 2.0)
        {
          g_printerr ("FAIL: %s: main thread p99 %.3f ms\n", cases[c].label, mp);
          fails++;
        }
      /* the worker side must sustain 60 Hz with room to spare for decoding */
      if (wa > 8.0)
        {
          g_printerr ("FAIL: %s: worker copy avg %.2f ms\n", cases[c].label, wa);
          fails++;
        }
      lhrv_session_detach (cur);
      g_clear_object (&tex);
      g_array_unref (j.worker_us);
      g_array_unref (main_us);
    }
  g_free (src);
  return fails ? 1 : 0;
}
