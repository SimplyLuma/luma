/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-ui-private.h"

/* One window's displays, reported to the context it is drawn from. */
typedef struct {
  GWeakRef context;
  GdkSurface *surface;
  GPtrArray *monitors; /* GdkMonitor */
  gboolean placed;
} WindowOutputs;

static void window_outputs_report(WindowOutputs *state) {
  g_autoptr(LumaContext) context = g_weak_ref_get(&state->context);
  if (context == NULL)
    return;
  if (state->monitors->len == 0) {
    /* Between two displays a window is on neither: it keeps its form. Before
     * its first frame the Shell has maximized a Tablet window. */
    if (state->placed)
      return;
    GdkToplevelState toplevel = state->surface && GDK_IS_TOPLEVEL(state->surface)
                                    ? gdk_toplevel_get_state(GDK_TOPLEVEL(state->surface)) : 0;
    luma_context_set_outputs(context, NULL, toplevel != 0 &&
        !(toplevel & (GDK_TOPLEVEL_STATE_FULLSCREEN | GDK_TOPLEVEL_STATE_MAXIMIZED)));
    return;
  }
  g_autoptr(GStrvBuilder) names = g_strv_builder_new();
  for (guint i = 0; i < state->monitors->len; i++) {
    /* An unplugged display need not be left. */
    GdkMonitor *monitor = state->monitors->pdata[i];
    const char *connector = gdk_monitor_get_connector(monitor);
    if (connector && gdk_monitor_is_valid(monitor))
      g_strv_builder_add(names, connector);
  }
  g_auto(GStrv) outputs = g_strv_builder_end(names);
  state->placed = TRUE;
  luma_context_set_outputs(context, (const char *const *)outputs, FALSE);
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
static void window_state_changed(GObject *surface, GParamSpec *pspec, WindowOutputs *state) {
  (void)surface; (void)pspec;
  if (!state->placed)
    window_outputs_report(state);
}
static void window_unrealized(GtkWidget *window, WindowOutputs *state) {
  (void)window;
  if (state->surface)
    g_signal_handlers_disconnect_by_data(state->surface, state);
  g_clear_object(&state->surface);
  g_ptr_array_set_size(state->monitors, 0);
}
static void window_realized(GtkWidget *window, WindowOutputs *state) {
  window_unrealized(window, state);
  state->surface = g_object_ref(gtk_native_get_surface(GTK_NATIVE(window)));
  g_signal_connect(state->surface, "enter-monitor", G_CALLBACK(window_entered), state);
  g_signal_connect(state->surface, "leave-monitor", G_CALLBACK(window_left), state);
  g_signal_connect(state->surface, "notify::state", G_CALLBACK(window_state_changed), state);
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
