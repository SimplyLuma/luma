/* SPDX-License-Identifier: Apache-2.0 */
/* Between luma-context.c and luma-context-window.c; not installed. */
#pragma once

#include "luma-context.h"

G_BEGIN_DECLS

/* The displays (connectors) of the window drawn from this context: on a Desktop display of a Tablet session it takes
 * the Desktop form. NULL while it is on none yet; opening_windowed then says that the Shell did not open it full
 * screen, as it does every Tablet window. */
void luma_context_set_outputs(LumaContext *self, const char *const *outputs, gboolean opening_windowed);

/* Whether the session is a tablet beside Desktop displays. Any notify of the context follows a change. */
gboolean luma_context_get_beside_desktop(LumaContext *self);

G_END_DECLS
