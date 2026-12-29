/* SPDX-License-Identifier: Apache-2.0 */
#include "hop-pull.h"

#define SHELL_NAME "org.gnome.Shell"
#define SHELL_PATH "/org/projectluma/BorrowShell"
#define SHELL_IFACE "org.projectluma.BorrowShell1"

static void pull_done(GObject *source, GAsyncResult *res, gpointer data) {
  g_autoptr(LumaHopRemoteView) view = data;
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, NULL);
  const char *outcome = "nothing"; /* also a Shell without the feature: it has no such object */
  if (ret != NULL) g_variant_get(ret, "(&s)", &outcome);
  luma_hop_remote_view_pull_ended(view, g_str_equal(outcome, "gone")   ? LUMA_HOP_PULL_GONE
                                        : g_str_equal(outcome, "back") ? LUMA_HOP_PULL_BACK
                                                                       : LUMA_HOP_PULL_NOTHING);
}

static void on_pulled_out(LumaHopRemoteView *view, gboolean touch, gboolean push, gpointer data) {
  const char *device = data;
  GtkNative *native = gtk_widget_get_native(GTK_WIDGET(view));
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
  graphene_rect_t drawn;
  graphene_point_t at;
  GdkRectangle shown;
  double tx = 0, ty = 0;
  luma_hop_remote_view_get_picture(view, &drawn, &shown);
  if (bus == NULL || native == NULL ||
      !gtk_widget_compute_point(GTK_WIDGET(view), GTK_WIDGET(native), &drawn.origin, &at)) {
    luma_hop_remote_view_pull_ended(view, LUMA_HOP_PULL_NOTHING);
    return;
  }
  gtk_native_get_surface_transform(native, &tx, &ty);
  GVariantBuilder o;
  g_variant_builder_init(&o, G_VARIANT_TYPE_VARDICT);
  g_variant_builder_add(&o, "{sv}", "x", g_variant_new_double(at.x + tx));
  g_variant_builder_add(&o, "{sv}", "y", g_variant_new_double(at.y + ty));
  g_variant_builder_add(&o, "{sv}", "width", g_variant_new_double(drawn.size.width));
  g_variant_builder_add(&o, "{sv}", "height", g_variant_new_double(drawn.size.height));
  g_variant_builder_add(&o, "{sv}", "shown_x", g_variant_new_int32(shown.x));
  g_variant_builder_add(&o, "{sv}", "shown_y", g_variant_new_int32(shown.y));
  g_variant_builder_add(&o, "{sv}", "shown_width", g_variant_new_int32(shown.width));
  g_variant_builder_add(&o, "{sv}", "shown_height", g_variant_new_int32(shown.height));
  g_variant_builder_add(&o, "{sv}", "touch", g_variant_new_boolean(touch));
  g_variant_builder_add(&o, "{sv}", "push", g_variant_new_boolean(push));
  /* It answers when the person lets go. If the Shell goes away, so does the call. */
  g_dbus_connection_call(bus, SHELL_NAME, SHELL_PATH, SHELL_IFACE, "PullOut", g_variant_new("(sa{sv})", device, &o),
                         G_VARIANT_TYPE("(s)"), G_DBUS_CALL_FLAGS_NO_AUTO_START, G_MAXINT, NULL, pull_done,
                         g_object_ref(view));
}

/* luma-borrowd runs only while somebody may need it. It takes a moment to find the other computer, and a person who
 * looks at that computer may pull a window out at any time. Without the package this does nothing. */
static void get_ready(void) {
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
  if (bus == NULL) return;
  g_dbus_connection_call(bus, "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                         "StartServiceByName", g_variant_new("(su)", "org.projectluma.Borrow1", 0), NULL,
                         G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, NULL);
}

void hop_pull_watch(LumaHopRemoteView *view, const char *device) {
  g_return_if_fail(LUMA_HOP_IS_REMOTE_VIEW(view) && device != NULL && *device);
  if (g_object_get_data(G_OBJECT(view), "hop-pull") != NULL) return;
  g_object_set_data(G_OBJECT(view), "hop-pull", (gpointer) "on");
  get_ready();
  g_signal_connect_data(view, "pulled-out", G_CALLBACK(on_pulled_out), g_strdup(device), (GClosureNotify)(void (*)(void))g_free, 0);
}
