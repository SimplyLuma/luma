/* SPDX-License-Identifier: Apache-2.0 */
/* The Hop window: a LumaUI application window whose subject is the other device, the remote view in its island at
 * the remote's aspect, the hover bar, the password sheet and every session state (hop-model.h HopUiState). */
#pragma once
#include <gtk/gtk.h>
#include "hop-model.h"

G_BEGIN_DECLS

/* Window first: the window opens at once and runs Hop1.Connect(@device). */
GtkWindow *hop_window_new_for_device(GtkApplication *app, const char *device);
/* Client mode: luma-hop started the RDP client; @cmdline's stdin carries the password line, then status lines.
 * @session (nullable) is LUMA_HOP_SESSION. @window (nullable): the window that owns the session. The window keeps
 * @cmdline until the session ends, then sets its exit status. */
GtkWindow *hop_window_attach_client(GtkApplication *app, GtkWindow *window, const HopArgs *args, const char *session,
                                    GApplicationCommandLine *cmdline);
/* Fixture (LUMA_HOP_VIEWER_FIXTURE json, LUMA_HOP_VIEWER_FIXTURE_STATE): no bus, no RDP, a picture as the remote. */
GtkWindow *hop_window_new_fixture(GtkApplication *app, const char *fixture_path, const char *state_name,
                                  GError **error);

/* The Hop1 session id this window runs, NULL before Connect returned. */
const char *hop_window_get_session_id(GtkWindow *window);
HopUiState hop_window_get_state(GtkWindow *window);

/* TV posture, for tests: a key from the remote as the window's capture phase sees it (TRUE when Hop took it), and
 * where the remote has put the pointer (in the remote view; FALSE before it moved). */
gboolean hop_window_tv_key(GtkWindow *window, guint keyval, gboolean down);
gboolean hop_window_get_tv_pointer(GtkWindow *window, double *x, double *y);

G_END_DECLS
