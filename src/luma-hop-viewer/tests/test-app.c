/* SPDX-License-Identifier: Apache-2.0 */
/* The installed entry points of luma-hop-viewer: the D-Bus service file starts it with --gapplication-service,
 * the desktop file activates it over org.freedesktop.Application, and a bad command line is refused. Runs on the
 * session bus of the test (dbus-run-session) with the binary from LUMA_HOP_VIEWER_BIN. */
#include <gio/gio.h>
#include <signal.h>
#include <string.h>

static const char *bin(void) {
  const char *b = g_getenv("LUMA_HOP_VIEWER_BIN");
  g_assert_nonnull(b);
  return b;
}

static void on_name(GDBusConnection *c, const char *name, const char *owner, gpointer data) {
  (void)c; (void)name; (void)owner;
  *(gboolean *)data = TRUE;
}

static gboolean on_timeout(gpointer data) {
  *(gboolean *)data = TRUE;
  return G_SOURCE_REMOVE;
}

static void test_service_activate(void) {
  g_autoptr(GError) error = NULL;
  GDBusConnection *bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, &error);
  g_assert_no_error(error);
  gboolean owned = FALSE, timed_out = FALSE;
  guint watch = g_bus_watch_name_on_connection(bus, "org.projectluma.Hop", G_BUS_NAME_WATCHER_FLAGS_NONE, on_name,
                                               NULL, &owned, NULL);
  const char *argv[] = {bin(), "--gapplication-service", NULL};
  g_autoptr(GSubprocess) proc = g_subprocess_newv(argv, G_SUBPROCESS_FLAGS_NONE, &error);
  g_assert_no_error(error);
  guint t = g_timeout_add_seconds(20, on_timeout, &timed_out);
  while (!owned && !timed_out) g_main_context_iteration(NULL, TRUE);
  g_assert_true(owned);
  g_source_remove(t);
  g_bus_unwatch_name(watch);

  /* what the shell sends for a DBusActivatable desktop file */
  g_autoptr(GVariantBuilder) pd = g_variant_builder_new(G_VARIANT_TYPE_VARDICT);
  g_autoptr(GVariant) r = g_dbus_connection_call_sync(bus, "org.projectluma.Hop", "/org/projectluma/Hop",
                                                      "org.freedesktop.Application", "Activate",
                                                      g_variant_new("(a{sv})", pd), NULL, G_DBUS_CALL_FLAGS_NONE,
                                                      10000, NULL, &error);
  g_assert_no_error(error);
  /* still serving after the activation (no window, no crash) */
  g_autoptr(GVariant) ping = g_dbus_connection_call_sync(bus, "org.projectluma.Hop", "/org/projectluma/Hop",
                                                         "org.freedesktop.DBus.Peer", "Ping", NULL, NULL,
                                                         G_DBUS_CALL_FLAGS_NONE, 10000, NULL, &error);
  g_assert_no_error(error);

  /* a second process with a bad command line is answered by the primary and exits 2 */
  const char *bad[] = {bin(), "/frobnicate:1", NULL};
  g_autoptr(GSubprocess) second = g_subprocess_newv(bad, G_SUBPROCESS_FLAGS_STDERR_PIPE, &error);
  g_assert_no_error(error);
  g_autofree char *err = NULL;
  g_subprocess_communicate_utf8(second, NULL, NULL, NULL, &err, &error);
  g_assert_no_error(error);
  g_assert_cmpint(g_subprocess_get_exit_status(second), ==, 2);
  g_assert_nonnull(strstr(err, "luma-hop-viewer:"));

  g_subprocess_send_signal(proc, SIGTERM);
  g_subprocess_wait(proc, NULL, NULL);
  g_object_unref(bus);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_test_add_func("/app/service-activate", test_service_activate);
  return g_test_run();
}
