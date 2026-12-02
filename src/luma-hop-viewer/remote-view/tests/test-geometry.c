/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-geometry.h"

#include <math.h>

static const double scales[] = { 1.0, 1.25, 1.5, 2.0 };
static const double origins[] = { 0.0, 0.25, 0.6 };

static void
check_roundtrip (const LhrvGeom *g, int step)
{
  for (int ry = g->crop_y; ry < g->crop_y + g->crop_h; ry += step)
    for (int rx = g->crop_x; rx < g->crop_x + g->crop_w; rx += step)
      {
        double wx, wy;
        int bx, by;
        lhrv_geom_to_widget (g, rx, ry, &wx, &wy);
        g_assert_true (lhrv_geom_to_remote (g, wx, wy, &bx, &by));
        g_assert_cmpint (bx, ==, rx);
        g_assert_cmpint (by, ==, ry);
      }
}

/* Every device pixel of the drawn box maps to a remote pixel and the mapping never goes backwards; the drawn box's
 * outermost device positions reach the first and last remote pixel. */
static void
check_device_sweep (const LhrvGeom *g)
{
  LhrvLayout l;
  lhrv_geom_layout (g, &l);
  int prev = -1;
  for (int dx = 0; dx < l.dev_w; dx++)
    {
      double sub = dx == 0 ? 0.01 : dx == l.dev_w - 1 ? 0.99 : 0.5;
      double wx = (l.shift_x + l.dev_x + dx + sub) / g->scale;
      double wy = (l.shift_y + l.dev_y + l.dev_h / 2) / g->scale;
      int rx, ry;
      g_assert_true (lhrv_geom_to_remote (g, wx, wy, &rx, &ry));
      g_assert_cmpint (rx, >=, prev);
      if (dx == 0)
        g_assert_cmpint (rx, ==, g->crop_x);
      if (dx == l.dev_w - 1)
        g_assert_cmpint (rx, ==, g->crop_x + g->crop_w - 1);
      prev = rx;
    }
}

static void
test_fit_same_aspect (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (scales); i++)
    for (guint o = 0; o < G_N_ELEMENTS (origins); o++)
      {
        double s = scales[i];
        LhrvGeom g = { 0, 0, 2880, 1920, 1440 / s, 960 / s, s, FALSE, 0, 0, origins[o], origins[o] };
        LhrvLayout l;
        lhrv_geom_layout (&g, &l);
        /* no letterbox when the aspect matches, edges on device pixels */
        g_assert_cmpint (l.dev_w, >=, 1439);
        g_assert_cmpfloat (l.x, >=, 0);
        g_assert_cmpfloat (l.x + l.w, <=, g.widget_w + 1e-9);
        int ex, ey;
        lhrv_geom_to_remote (&g, g.widget_w - 1e-6, g.widget_h - 1e-6, &ex, &ey);
        g_assert_cmpint (ex, ==, 2879);
        g_assert_cmpint (ey, ==, 1919);
        lhrv_geom_to_remote (&g, 0, 0, &ex, &ey);
        g_assert_cmpint (ex, ==, 0);
        g_assert_cmpint (ey, ==, 0);
        g_assert_cmpfloat_with_epsilon (fmod (l.x * s + g.origin_x + 1000, 1.0), 0.0, 1e-9);
        g_assert_cmpfloat_with_epsilon (l.factor, l.dev_w / 2880.0, 1e-3);
        check_roundtrip (&g, 7);
        check_device_sweep (&g);
      }
}

static void
test_fit_letterbox (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (scales); i++)
    {
      double s = scales[i];
      /* wider widget than the 3:2 remote: bars left and right only */
      LhrvGeom g = { 0, 0, 2880, 1920, 1600 / s, 800 / s, s, FALSE, 0, 0, 0, 0 };
      LhrvLayout l;
      int rx, ry;
      lhrv_geom_layout (&g, &l);
      g_assert_cmpint (l.dev_y, ==, 0);
      g_assert_cmpint (l.dev_h, ==, 800);
      g_assert_cmpint (l.dev_w, ==, 1200);
      g_assert_cmpint (l.dev_x, ==, 200);
      /* a point in the left bar clamps to column 0 and reports outside */
      g_assert_false (lhrv_geom_to_remote (&g, 50 / s, 400 / s, &rx, &ry));
      g_assert_cmpint (rx, ==, 0);
      g_assert_false (lhrv_geom_to_remote (&g, 1590 / s, 400 / s, &rx, &ry));
      g_assert_cmpint (rx, ==, 2879);
      check_roundtrip (&g, 11);
      check_device_sweep (&g);
    }
}

static void
test_actual (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (scales); i++)
    {
      double s = scales[i];
      LhrvGeom g = { 0, 0, 2880, 1920, 1000 / s, 700 / s, s, TRUE, 300 / s, 120 / s, 0, 0 };
      LhrvLayout l;
      double cw, ch;
      int rx, ry;
      lhrv_geom_layout (&g, &l);
      g_assert_cmpfloat (l.factor, ==, 1.0);
      g_assert_cmpint (l.dev_w, ==, 2880);
      g_assert_cmpint (l.dev_x, ==, -300);
      g_assert_cmpint (l.dev_y, ==, -120);
      /* device pixel (d) shows remote pixel (scroll + d), exactly */
      for (int d = 0; d < 1000; d += 37)
        {
          g_assert_true (lhrv_geom_to_remote (&g, (d + 0.5) / s, (5 + 0.5) / s, &rx, &ry));
          g_assert_cmpint (rx, ==, 300 + d);
          g_assert_cmpint (ry, ==, 125);
        }
      lhrv_geom_content_size (&g, &cw, &ch);
      g_assert_cmpfloat_with_epsilon (cw * s, 2880, 1e-9);
      g_assert_cmpfloat_with_epsilon (ch * s, 1920, 1e-9);
      /* a remote smaller than the widget is centred, not scrolled */
      LhrvGeom small = { 0, 0, 800, 600, 1000 / s, 700 / s, s, TRUE, 0, 0, 0, 0 };
      lhrv_geom_layout (&small, &l);
      g_assert_cmpint (l.dev_x, ==, 100);
      g_assert_cmpint (l.dev_y, ==, 50);
      check_roundtrip (&small, 13);
    }
}

static void
test_monitor_crop (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (scales); i++)
    {
      double s = scales[i];
      /* second monitor of a 1920x1080 + 2560x1440 desktop */
      LhrvGeom g = { 1920, 0, 2560, 1440, 1280 / s, 720 / s, s, FALSE, 0, 0, 0.5, 0 };
      int rx, ry;
      LhrvLayout l;
      lhrv_geom_layout (&g, &l);
      /* the box sits inside the widget on whole device pixels (origin 0.5: one device column is lost) */
      g_assert_cmpfloat (l.x, >=, 0);
      g_assert_cmpfloat (l.x + l.w, <=, g.widget_w + 1e-9);
      /* the widget's first and last points reach the monitor's first and last pixel */
      lhrv_geom_to_remote (&g, 0, 0, &rx, &ry);
      g_assert_cmpint (rx, ==, 1920);
      g_assert_cmpint (ry, ==, 0);
      lhrv_geom_to_remote (&g, g.widget_w - 1e-6, g.widget_h - 1e-6, &rx, &ry);
      g_assert_cmpint (rx, ==, 1920 + 2559);
      g_assert_cmpint (ry, ==, 1439);
      check_roundtrip (&g, 9);
      check_device_sweep (&g);
    }
}

static void
test_disp_request (void)
{
  guint32 w, h, sc;
  lhrv_geom_disp_request (1001, 700, 1.25, &w, &h, &sc);
  g_assert_cmpuint (w, ==, 1250); /* 1251.25 -> 1251 -> even */
  g_assert_cmpuint (h, ==, 875);
  g_assert_cmpuint (sc, ==, 125);
  lhrv_geom_disp_request (50, 50, 1, &w, &h, &sc);
  g_assert_cmpuint (w, ==, 200);
  g_assert_cmpuint (h, ==, 200);
  lhrv_geom_disp_request (6000, 3000, 2, &w, &h, &sc);
  g_assert_cmpuint (w, ==, 8192);
  g_assert_cmpuint (h, ==, 6000);
  g_assert_cmpuint (sc, ==, 200);
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/geometry/fit-same-aspect", test_fit_same_aspect);
  g_test_add_func ("/geometry/fit-letterbox", test_fit_letterbox);
  g_test_add_func ("/geometry/actual", test_actual);
  g_test_add_func ("/geometry/monitor-crop", test_monitor_crop);
  g_test_add_func ("/geometry/disp-request", test_disp_request);
  return g_test_run ();
}
