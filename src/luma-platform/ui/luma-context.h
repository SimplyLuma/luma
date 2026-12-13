/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <glib-object.h>

G_BEGIN_DECLS

typedef enum {
  LUMA_PRESENTATION_WINDOWED,
  LUMA_PRESENTATION_FULLSCREEN_MOBILE,
} LumaPresentationMode;

typedef enum {
  LUMA_INPUT_POINTER,
  LUMA_INPUT_TOUCH,
} LumaInputMode;

#define LUMA_TYPE_PRESENTATION_MODE (luma_presentation_mode_get_type())
#define LUMA_TYPE_INPUT_MODE (luma_input_mode_get_type())
GType luma_presentation_mode_get_type(void) G_GNUC_CONST;
GType luma_input_mode_get_type(void) G_GNUC_CONST;

#define LUMA_TYPE_CONTEXT (luma_context_get_type())
G_DECLARE_FINAL_TYPE(LumaContext, luma_context, LUMA, CONTEXT, GObject)

LumaContext *luma_context_new(LumaPresentationMode presentation,
                              LumaInputMode input);
LumaContext *luma_context_new_from_environment(void);
LumaPresentationMode luma_context_get_presentation(LumaContext *self);
LumaInputMode luma_context_get_input(LumaContext *self);
gboolean luma_context_get_decorated(LumaContext *self);
gboolean luma_context_get_touch_targets(LumaContext *self);
const char *luma_context_get_experience(LumaContext *self);
/**
 * luma_context_get_tv:
 * @self: a context
 *
 * Whether the shell is in TV posture (the `tv` property, live from the
 * shell-state `Posture`; `LUMA_POSTURE=tv` forces it). Since API level 5.
 */
gboolean luma_context_get_tv(LumaContext *self);
/**
 * luma_context_get_status_height:
 * @self: a context
 *
 * The Shell's status bar over a full-screen window, in logical pixels (the
 * `status-height` property): 0 on the desktop or when the session does not
 * say. Read from the Settings portal's `org.projectluma.presentation`
 * namespace, so a sandboxed app needs no talk-name. Since API level 16.
 */
int luma_context_get_status_height(LumaContext *self);
/**
 * luma_context_get_gesture_height:
 * @self: a context
 *
 * The Shell's gesture bar, like luma_context_get_status_height(). Since API
 * level 16.
 */
int luma_context_get_gesture_height(LumaContext *self);
/**
 * luma_context_get_client_fullscreen:
 * @self: a context
 *
 * Whether the Shell makes a window full screen on a tablet or phone only when
 * the application asked for it (the `client-fullscreen` property, from the
 * Settings portal). FALSE from a Shell that does not say: an older one makes
 * every window full screen there, so full screen says nothing about the
 * application and its frame stays. Since API level 21.
 */
gboolean luma_context_get_client_fullscreen(LumaContext *self);

G_END_DECLS
