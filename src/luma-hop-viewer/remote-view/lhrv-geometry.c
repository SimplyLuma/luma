/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-geometry.h"

#include <math.h>

static double
safe_scale (const LhrvGeom *g)
{
  return g->scale > 0 ? g->scale : 1.0;
}

void
lhrv_geom_layout (const LhrvGeom *g, LhrvLayout *out)
{
  double s = safe_scale (g);
  /* The whole device pixels inside the widget: with fractional scaling the widget's edges can fall inside a device
   * pixel; drawing only on whole ones keeps every remote pixel reachable by the pointer. */
  double x0 = ceil (g->origin_x - 1e-6), x1 = floor (g->origin_x + g->widget_w * s + 1e-6);
  double y0 = ceil (g->origin_y - 1e-6), y1 = floor (g->origin_y + g->widget_h * s + 1e-6);
  int dev_w = (int) MAX (x1 - x0, 0), dev_h = (int) MAX (y1 - y0, 0);
  out->shift_x = x0 - g->origin_x;
  out->shift_y = y0 - g->origin_y;
  int cw = MAX (g->crop_w, 1), ch = MAX (g->crop_h, 1);

  if (g->actual)
    {
      out->factor = 1.0;
      out->dev_w = cw;
      out->dev_h = ch;
      out->dev_x = dev_w > cw ? (dev_w - cw) / 2 : -(int) lround (g->scroll_x * s);
      out->dev_y = dev_h > ch ? (dev_h - ch) / 2 : -(int) lround (g->scroll_y * s);
    }
  else
    {
      double f = MIN ((double) dev_w / cw, (double) dev_h / ch);
      if (f <= 0)
        f = 1.0 / MAX (cw, ch);
      out->factor = f;
      out->dev_w = MAX ((int) lround (cw * f), 1);
      out->dev_h = MAX ((int) lround (ch * f), 1);
      /* Letterbox only along the axis whose aspect differs; the drawn box is centred on whole device pixels. */
      out->dev_x = (dev_w - out->dev_w) / 2;
      out->dev_y = (dev_h - out->dev_h) / 2;
      /* The rounded box defines the real factor per axis; keep the one that maps the box exactly. */
      out->factor = MIN ((double) out->dev_w / cw, (double) out->dev_h / ch);
    }

  out->x = (out->dev_x + out->shift_x) / s;
  out->y = (out->dev_y + out->shift_y) / s;
  out->w = out->dev_w / s;
  out->h = out->dev_h / s;
}

gboolean
lhrv_geom_to_remote (const LhrvGeom *g, double wx, double wy, int *rx, int *ry)
{
  LhrvLayout l;
  double s = safe_scale (g);
  int cw = MAX (g->crop_w, 1), ch = MAX (g->crop_h, 1);

  lhrv_geom_layout (g, &l);
  /* Per-axis factor so the last device pixel maps to the last remote pixel. */
  double fx = (double) l.dev_w / cw, fy = (double) l.dev_h / ch;
  double dx = wx * s - l.shift_x - l.dev_x, dy = wy * s - l.shift_y - l.dev_y;
  int px = (int) floor (dx / fx), py = (int) floor (dy / fy);
  gboolean inside = px >= 0 && py >= 0 && px < cw && py < ch;

  *rx = g->crop_x + CLAMP (px, 0, cw - 1);
  *ry = g->crop_y + CLAMP (py, 0, ch - 1);
  return inside;
}

void
lhrv_geom_to_widget (const LhrvGeom *g, int rx, int ry, double *wx, double *wy)
{
  LhrvLayout l;
  double s = safe_scale (g);
  int cw = MAX (g->crop_w, 1), ch = MAX (g->crop_h, 1);

  lhrv_geom_layout (g, &l);
  double fx = (double) l.dev_w / cw, fy = (double) l.dev_h / ch;
  *wx = (l.shift_x + l.dev_x + (rx - g->crop_x + 0.5) * fx) / s;
  *wy = (l.shift_y + l.dev_y + (ry - g->crop_y + 0.5) * fy) / s;
}

void
lhrv_geom_content_size (const LhrvGeom *g, double *w, double *h)
{
  double s = safe_scale (g);
  *w = MAX (g->crop_w, 1) / s;
  *h = MAX (g->crop_h, 1) / s;
}

void
lhrv_geom_disp_request (double widget_w, double widget_h, double scale, guint32 *w, guint32 *h,
                        guint32 *desktop_scale)
{
  double s = scale > 0 ? scale : 1.0;
  long dw = lround (widget_w * s), dh = lround (widget_h * s);

  dw = CLAMP (dw, 200, 8192);
  dh = CLAMP (dh, 200, 8192);
  dw &= ~1L; /* MS-RDPEDISP 2.2.2.2.1: Width MUST NOT be odd */
  *w = (guint32) dw;
  *h = (guint32) dh;
  *desktop_scale = (guint32) CLAMP (lround (s * 100), 100, 500);
}
