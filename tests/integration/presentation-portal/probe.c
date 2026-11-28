/* SPDX-License-Identifier: Apache-2.0 */
/* Runs inside a Flatpak with no talk-names: what LumaContext learns about the
 * session, and the decision LumaUI's window makes from it (apply_window_context:
 * lumaui-tablet-mode when the experience is "tablet", whose frame top is
 * --lumaui-tablet-frame-top, 52 px). One JSON line per state. Built twice: from
 * the tree under test, and with -DBASELINE from the tree before ADR-058. */
#include "luma-context.h"
#include <gio/gio.h>
#include <stdio.h>
#include <stdlib.h>

#define TABLET_FRAME_TOP 52

gboolean luma_ui_tv_posture(void) { return FALSE; }

static void report(LumaContext *context, const char *phase) {
  const char *experience = luma_context_get_experience(context);
  gboolean tablet = g_strcmp0(experience, "tablet") == 0;
#ifdef BASELINE
  int status = -1, gesture = -1;
#else
  int status = luma_context_get_status_height(context);
  int gesture = luma_context_get_gesture_height(context);
#endif
  printf("{\"phase\":\"%s\",\"experience\":\"%s\",\"decorated\":%s,\"tv\":%s,"
         "\"lumaui_tablet_mode\":%s,\"tablet_frame_top\":%d,"
         "\"status_height\":%d,\"gesture_height\":%d}\n",
         phase, experience, luma_context_get_decorated(context) ? "true" : "false",
         luma_context_get_tv(context) ? "true" : "false", tablet ? "true" : "false",
         tablet ? TABLET_FRAME_TOP : 0, status, gesture);
  fflush(stdout);
}

static void changed(LumaContext *context, GParamSpec *pspec, gpointer data) {
  (void)pspec; (void)data;
  report(context, "changed");
}

static void spin(int ms) {
  gint64 end = g_get_monotonic_time() + ms * 1000;
  while (g_get_monotonic_time() < end) {
    g_main_context_iteration(NULL, FALSE);
    g_usleep(2000);
  }
}

int main(int argc, char **argv) {
  int seconds = argc > 1 ? atoi(argv[1]) : 3;
  g_autoptr(GError) error = NULL;
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
  g_assert_no_error(error);
  /* Without a talk-name the Shell's own service is out of reach. */
  g_autoptr(GVariant) direct = g_dbus_connection_call_sync(bus, "org.project_luma.ShellState1",
      "/org/project_luma/ShellState1", "org.freedesktop.DBus.Properties", "Get",
      g_variant_new("(ss)", "org.project_luma.ShellState1", "Presentation"), NULL,
      G_DBUS_CALL_FLAGS_NONE, 2000, NULL, &error);
  printf("{\"phase\":\"shellstate-direct\",\"reachable\":%s,\"error\":\"%s\"}\n",
         direct ? "true" : "false", error ? error->message : "");
  g_clear_error(&error);
  /* Which namespaces the merged Settings portal answers. */
  g_autoptr(GVariant) all = g_dbus_connection_call_sync(bus, "org.freedesktop.portal.Desktop",
      "/org/freedesktop/portal/desktop", "org.freedesktop.portal.Settings", "ReadAll",
      g_variant_new_parsed("(@as [],)"), G_VARIANT_TYPE("(a{sa{sv}})"),
      G_DBUS_CALL_FLAGS_NONE, 5000, NULL, &error);
  printf("{\"phase\":\"portal-namespaces\",\"namespaces\":[");
  if (all) {
    g_autoptr(GVariant) map = g_variant_get_child_value(all, 0);
    GVariantIter iter;
    const char *name;
    g_variant_iter_init(&iter, map);
    for (gboolean first = TRUE; g_variant_iter_next(&iter, "{&s@a{sv}}", &name, NULL); first = FALSE)
      printf("%s\"%s\"", first ? "" : ",", name);
  }
  printf("],\"error\":\"%s\"}\n", error ? error->message : "");
  fflush(stdout);
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  spin(2000);
  report(context, "initial");
  g_signal_connect(context, "notify::experience", G_CALLBACK(changed), NULL);
  spin(seconds * 1000);
  report(context, "final");
  return 0;
}
