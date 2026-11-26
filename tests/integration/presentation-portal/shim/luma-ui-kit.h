/* SPDX-License-Identifier: Apache-2.0 */
/* The one LumaUI kit call luma-context.c makes, for building LumaContext
 * against GIO alone (the probe runs on org.freedesktop.Platform, no GTK). */
#pragma once
#include <glib.h>
gboolean luma_ui_tv_posture(void);
