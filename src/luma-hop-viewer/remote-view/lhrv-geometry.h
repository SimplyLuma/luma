/* SPDX-License-Identifier: Apache-2.0 */
/* Pure layout math of the remote view: where the shown remote area lands in the widget, and the exact inverse for
 * pointer input. Device-pixel accurate at any (fractional) surface scale. No GTK objects: unit-tested headless. */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

typedef struct {
  /* The shown area of the remote desktop, in remote pixels (the whole desktop or one monitor). */
  int crop_x, crop_y, crop_w, crop_h;
  /* The widget, in logical pixels, and the surface scale (device pixels per logical pixel, may be fractional). */
  double widget_w, widget_h, scale;
  gboolean actual;            /* TRUE: one remote pixel per device pixel (LUMA_HOP_FIT_ACTUAL) */
  double scroll_x, scroll_y;  /* actual only: adjustment values, logical pixels */
  /* Where the widget's origin falls on the surface, in device pixels. Only the fraction matters: with fractional
   * scaling a logical pixel boundary need not be a device pixel boundary, and the drawn box is shifted onto one. */
  double origin_x, origin_y;
} LhrvGeom;

typedef struct {
  /* Device-pixel rectangle the shown area is drawn into, relative to the widget's first whole device pixel (integers:
   * edges sit on device pixels). */
  int dev_x, dev_y, dev_w, dev_h;
  /* Device-pixel shift from the widget origin to its first whole device pixel (0 <= shift < 1). */
  double shift_x, shift_y;
  /* Same rectangle in logical pixels (dev / scale), what GtkSnapshot takes. */
  double x, y, w, h;
  /* Device pixels per remote pixel. */
  double factor;
} LhrvLayout;

void lhrv_geom_layout(const LhrvGeom *g, LhrvLayout *out);

/* Widget point (logical) -> remote desktop pixel. Points in the letterbox clamp to the nearest edge pixel; returns
 * FALSE when the point lies outside the drawn area (the result is still clamped and usable). */
gboolean lhrv_geom_to_remote(const LhrvGeom *g, double wx, double wy, int *rx, int *ry);

/* Remote desktop pixel centre -> widget point (logical). Inverse of lhrv_geom_to_remote. */
void lhrv_geom_to_widget(const LhrvGeom *g, int rx, int ry, double *wx, double *wy);

/* Logical size of the shown area at 1:1 (scrollable content size for LUMA_HOP_FIT_ACTUAL). */
void lhrv_geom_content_size(const LhrvGeom *g, double *w, double *h);

/* Dynamic-resolution request for a widget: device pixels (even width, clamped 200..8192 per MS-RDPEDISP) and the
 * desktop scale factor in percent (100..500). */
void lhrv_geom_disp_request(double widget_w, double widget_h, double scale, guint32 *w, guint32 *h,
                            guint32 *desktop_scale);

G_END_DECLS
