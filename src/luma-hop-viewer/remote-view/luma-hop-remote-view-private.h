/* SPDX-License-Identifier: Apache-2.0 */
/* Hooks for tests: drive the view's input paths without a seat and read what it shows. */
#pragma once

#include "luma-hop-remote-view.h"

G_BEGIN_DECLS

gboolean lhrv_view_key(LumaHopRemoteView *self, guint hardware_keycode, gboolean down);
void lhrv_view_button(LumaHopRemoteView *self, guint button, gboolean down);
void lhrv_view_scroll(LumaHopRemoteView *self, double dx, double dy, gboolean surface_units);
void lhrv_view_motion(LumaHopRemoteView *self, double x, double y);
gboolean lhrv_view_to_remote(LumaHopRemoteView *self, double x, double y, int *rx, int *ry);
void lhrv_view_release_all(LumaHopRemoteView *self);
guint64 lhrv_view_get_frame_count(LumaHopRemoteView *self);
GdkTexture *lhrv_view_get_texture(LumaHopRemoteView *self);
int lhrv_view_get_pointer_x(LumaHopRemoteView *self);
int lhrv_view_get_pointer_y(LumaHopRemoteView *self);
guint lhrv_view_get_held_key_count(LumaHopRemoteView *self);

G_END_DECLS
