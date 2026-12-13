/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-ui-private.h"

/* One window's displays, reported to the context it is drawn from. */
typedef struct {
  GWeakRef context;
  GdkSurface *surface;
  GPtrArray *monitors; /* GdkMonitor */
  char *on; /* connector of the one it belongs to */
} WindowOutputs;

/* A window belongs to one display until it has left it: its shadow, which depends on its form, can reach the next one.
 * Between two displays it is on neither and keeps the last. An unplugged display need not be left. */
static void window_outputs_report(WindowOutputs *state) {
  g_autoptr(LumaContext) context = g_weak_ref_get(&state->context);
  if (context == NULL)
    return;
  const char *first = NULL;
  gboolean stays = FALSE;
  for (guint i = 0; i < state->monitors->len; i++) {
    GdkMonitor *monitor = state->monitors->pdata[i];
    const char *connector = gdk_monitor_get_connector(monitor);
    if (connector == NULL || !gdk_monitor_is_valid(monitor))
      continue;
    first = first ? first : connector;
    stays = stays || g_strcmp0(connector, state->on) == 0;
  }
  if (first && !stays)
    g_set_str(&state->on, first);
  if (state->on) {
    luma_context_set_outputs(context, (const char *const[]){ state->on, NULL }, FALSE);
    return;
  }
  /* Before its first frame the Shell has maximized a Tablet window. */
  GdkToplevelState toplevel = state->surface && GDK_IS_TOPLEVEL(state->surface)
                                  ? gdk_toplevel_get_state(GDK_TOPLEVEL(state->surface)) : 0;
  luma_context_set_outputs(context, NULL, toplevel != 0 &&
      !(toplevel & (GDK_TOPLEVEL_STATE_FULLSCREEN | GDK_TOPLEVEL_STATE_MAXIMIZED)));
}
static void window_entered(GdkSurface *surface, GdkMonitor *monitor, WindowOutputs *state) {
  (void)surface;
  if (!g_ptr_array_find(state->monitors, monitor, NULL))
    g_ptr_array_add(state->monitors, g_object_ref(monitor));
  window_outputs_report(state);
}
static void window_left(GdkSurface *surface, GdkMonitor *monitor, WindowOutputs *state) {
  (void)surface;
  if (g_ptr_array_remove(state->monitors, monitor))
    window_outputs_report(state);
}
static void displays_changed(GListModel *displays, guint position, guint removed, guint added, WindowOutputs *state) {
  (void)displays; (void)position; (void)added;
  if (removed && state->on)
    window_outputs_report(state);
}
static void window_state_changed(GObject *surface, GParamSpec *pspec, WindowOutputs *state) {
  (void)surface; (void)pspec;
  if (state->on == NULL)
    window_outputs_report(state);
}
static void window_unrealized(GtkWidget *window, WindowOutputs *state) {
  (void)window;
  if (state->surface) {
    g_signal_handlers_disconnect_by_data(gdk_display_get_monitors(gdk_surface_get_display(state->surface)), state);
    g_signal_handlers_disconnect_by_data(state->surface, state);
  }
  g_clear_object(&state->surface);
  g_ptr_array_set_size(state->monitors, 0);
  g_clear_pointer(&state->on, g_free);
}
static void window_realized(GtkWidget *window, WindowOutputs *state) {
  window_unrealized(window, state);
  state->surface = g_object_ref(gtk_native_get_surface(GTK_NATIVE(window)));
  g_signal_connect(state->surface, "enter-monitor", G_CALLBACK(window_entered), state);
  g_signal_connect(state->surface, "leave-monitor", G_CALLBACK(window_left), state);
  g_signal_connect(state->surface, "notify::state", G_CALLBACK(window_state_changed), state);
  g_signal_connect(gdk_display_get_monitors(gdk_surface_get_display(state->surface)), "items-changed",
                   G_CALLBACK(displays_changed), state);
}
static void window_outputs_free(gpointer data) {
  WindowOutputs *state = data;
  window_unrealized(NULL, state);
  g_weak_ref_clear(&state->context);
  g_ptr_array_unref(state->monitors);
  g_free(state);
}
void luma_context_follow_window(LumaContext *self, GtkWindow *window) {
  g_return_if_fail(LUMA_IS_CONTEXT(self));
  g_return_if_fail(GTK_IS_WINDOW(window));
  WindowOutputs *state = g_object_get_data(G_OBJECT(window), "luma-window-outputs");
  if (state) {
    g_weak_ref_set(&state->context, self);
    window_outputs_report(state);
    return;
  }
  state = g_new0(WindowOutputs, 1);
  g_weak_ref_init(&state->context, self);
  state->monitors = g_ptr_array_new_with_free_func(g_object_unref);
  g_object_set_data_full(G_OBJECT(window), "luma-window-outputs", state, window_outputs_free);
  g_signal_connect(window, "realize", G_CALLBACK(window_realized), state);
  g_signal_connect(window, "unrealize", G_CALLBACK(window_unrealized), state);
  if (gtk_widget_get_realized(GTK_WIDGET(window)))
    window_realized(GTK_WIDGET(window), state);
}
