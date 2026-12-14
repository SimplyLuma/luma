/* SPDX-License-Identifier: Apache-2.0 */
/* LumaContext's sources, in order (ADR-058): the Settings portal's
 * org.projectluma.presentation namespace, then ShellState1, then what the
 * context was built with. Both services are stubs on a private bus. */
#include "luma-context.h"
#include <gio/gio.h>

static const char SHELL_XML[] =
  "<node><interface name='org.project_luma.ShellState1'>"
  "<property name='Presentation' type='s' access='read'/>"
  "<property name='Posture' type='s' access='read'/>"
  "<property name='InputCapabilities' type='a{sb}' access='read'/>"
  "</interface></node>";
static const char PORTAL_XML[] =
  "<node><interface name='org.freedesktop.portal.Settings'>"
  "<method name='ReadAll'><arg type='as' direction='in'/>"
  "<arg type='a{sa{sv}}' direction='out'/></method>"
  "<signal name='SettingChanged'><arg type='s'/><arg type='s'/><arg type='v'/></signal>"
  "</interface></node>";

static GDBusConnection *stub;
static const char *shell_presentation = "tablet";
static const char *portal_mode = "mobile";
static gboolean portal_has_namespace = TRUE;
static gboolean portal_client_fullscreen = TRUE;

static GVariant *shell_get(GDBusConnection *c, const char *sender, const char *path,
                           const char *iface, const char *name, GError **error,
                           gpointer data) {
  (void)c; (void)sender; (void)path; (void)iface; (void)error; (void)data;
  if (g_str_equal(name, "Presentation"))
    return g_variant_new_string(shell_presentation);
  if (g_str_equal(name, "Posture"))
    return g_variant_new_string(shell_presentation);
  GVariantBuilder caps;
  g_variant_builder_init(&caps, G_VARIANT_TYPE("a{sb}"));
  g_variant_builder_add(&caps, "{sb}", "touchscreen", FALSE);
  return g_variant_builder_end(&caps);
}

static GVariant *portal_namespace(void) {
  GVariantBuilder keys;
  g_variant_builder_init(&keys, G_VARIANT_TYPE("a{sv}"));
  g_variant_builder_add(&keys, "{sv}", "mode", g_variant_new_string(portal_mode));
  g_variant_builder_add(&keys, "{sv}", "presentation", g_variant_new_string(portal_mode));
  g_variant_builder_add(&keys, "{sv}", "status-height", g_variant_new_uint32(44));
  g_variant_builder_add(&keys, "{sv}", "gesture-height", g_variant_new_uint32(28));
  g_variant_builder_add(&keys, "{sv}", "touchscreen", g_variant_new_boolean(TRUE));
  if (portal_client_fullscreen)
    g_variant_builder_add(&keys, "{sv}", "client-fullscreen", g_variant_new_boolean(TRUE));
  return g_variant_builder_end(&keys);
}

static void portal_call(GDBusConnection *c, const char *sender, const char *path,
                        const char *iface, const char *method, GVariant *parameters,
                        GDBusMethodInvocation *invocation, gpointer data) {
  (void)c; (void)sender; (void)path; (void)iface; (void)method; (void)parameters; (void)data;
  GVariantBuilder all;
  g_variant_builder_init(&all, G_VARIANT_TYPE("a{sa{sv}}"));
  if (portal_has_namespace)
    g_variant_builder_add(&all, "{s@a{sv}}", "org.projectluma.presentation", portal_namespace());
  /* What the GNOME backend adds; the context must ignore it. */
  GVariantBuilder appearance;
  g_variant_builder_init(&appearance, G_VARIANT_TYPE("a{sv}"));
  g_variant_builder_add(&appearance, "{sv}", "color-scheme", g_variant_new_uint32(1));
  g_variant_builder_add(&all, "{sa{sv}}", "org.freedesktop.appearance", &appearance);
  g_dbus_method_invocation_return_value(invocation, g_variant_new("(a{sa{sv}})", &all));
}

static void own(const char *name, gboolean owned) {
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) reply = g_dbus_connection_call_sync(stub, "org.freedesktop.DBus",
      "/org/freedesktop/DBus", "org.freedesktop.DBus", owned ? "RequestName" : "ReleaseName",
      owned ? g_variant_new("(su)", name, 4) : g_variant_new("(s)", name), NULL,
      G_DBUS_CALL_FLAGS_NONE, 3000, NULL, &error);
  g_assert_no_error(error);
}

static void setting_changed(const char *key, GVariant *value) {
  g_autoptr(GError) error = NULL;
  g_dbus_connection_emit_signal(stub, NULL, "/org/freedesktop/portal/desktop",
      "org.freedesktop.portal.Settings", "SettingChanged",
      g_variant_new("(ssv)", "org.projectluma.presentation", key, value), &error);
  g_assert_no_error(error);
}

/* Iterate until @experience and @status are seen, then a little longer so a
 * slower source has its chance to (wrongly) override them. */
static void settle(LumaContext *context, const char *experience, int status) {
  gint64 deadline = g_get_monotonic_time() + 3 * G_USEC_PER_SEC;
  while (g_get_monotonic_time() < deadline &&
         (g_strcmp0(luma_context_get_experience(context), experience) != 0 ||
          luma_context_get_status_height(context) != status)) {
    g_main_context_iteration(NULL, FALSE);
    g_usleep(1000);
  }
  for (gint64 end = g_get_monotonic_time() + 300000; g_get_monotonic_time() < end;) {
    g_main_context_iteration(NULL, FALSE);
    g_usleep(1000);
  }
  g_assert_cmpstr(luma_context_get_experience(context), ==, experience);
  g_assert_cmpint(luma_context_get_status_height(context), ==, status);
}

static void test_portal_first(void) {
  own("org.project_luma.ShellState1", TRUE);
  own("org.freedesktop.portal.Desktop", TRUE);
  shell_presentation = "tablet";
  portal_mode = "mobile";
  portal_has_namespace = TRUE;
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  settle(context, "mobile", 44);
  g_assert_cmpint(luma_context_get_gesture_height(context), ==, 28);
  g_assert_true(luma_context_get_client_fullscreen(context));
  g_assert_false(luma_context_get_decorated(context));
  g_assert_true(luma_context_get_touch_targets(context)); /* the portal's, over the shell's FALSE */

  /* A mode switch arrives as SettingChanged. */
  setting_changed("presentation", g_variant_new_string("tablet"));
  setting_changed("mode", g_variant_new_string("tablet"));
  settle(context, "tablet", 44);
  setting_changed("mode", g_variant_new_string("tv"));
  for (gint64 end = g_get_monotonic_time() + 300000; g_get_monotonic_time() < end;)
    g_main_context_iteration(NULL, FALSE);
  g_assert_true(luma_context_get_tv(context));
  g_assert_cmpstr(luma_context_get_experience(context), ==, "tablet");
  setting_changed("mode", g_variant_new_string("desktop"));
  setting_changed("presentation", g_variant_new_string("desktop"));
  setting_changed("status-height", g_variant_new_uint32(0));
  settle(context, "desktop", 0);
  g_assert_false(luma_context_get_tv(context));
  g_assert_true(luma_context_get_decorated(context));
}

/* A Shell from before it kept full screen for the application's own request. */
static void test_older_shell(void) {
  own("org.project_luma.ShellState1", TRUE);
  own("org.freedesktop.portal.Desktop", TRUE);
  portal_mode = "tablet";
  portal_has_namespace = TRUE;
  portal_client_fullscreen = FALSE;
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  settle(context, "tablet", 44);
  g_assert_false(luma_context_get_client_fullscreen(context));
  setting_changed("client-fullscreen", g_variant_new_boolean(TRUE));
  for (gint64 end = g_get_monotonic_time() + 300000; g_get_monotonic_time() < end;)
    g_main_context_iteration(NULL, FALSE);
  g_assert_true(luma_context_get_client_fullscreen(context));
  portal_client_fullscreen = TRUE;
}

static void test_shell_without_namespace(void) {
  own("org.project_luma.ShellState1", TRUE);
  own("org.freedesktop.portal.Desktop", TRUE);
  shell_presentation = "tablet";
  portal_has_namespace = FALSE; /* a portal without Luma's backend */
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  settle(context, "tablet", 0);
  g_assert_false(luma_context_get_touch_targets(context));
}

static void test_shell_without_portal(void) {
  own("org.project_luma.ShellState1", TRUE);
  own("org.freedesktop.portal.Desktop", FALSE);
  shell_presentation = "mobile";
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  settle(context, "mobile", 0);
}

static void test_defaults(void) {
  own("org.project_luma.ShellState1", FALSE);
  own("org.freedesktop.portal.Desktop", FALSE);
  g_autoptr(LumaContext) context = luma_context_new_from_environment();
  settle(context, "desktop", 0);
  g_assert_true(luma_context_get_decorated(context));
  g_assert_false(luma_context_get_touch_targets(context));
  g_assert_cmpint(luma_context_get_gesture_height(context), ==, 0);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_setenv("LUMA_DEVICE_CLASS", "desktop", TRUE);
  g_unsetenv("LUMA_PRESENTATION_MODE");
  g_unsetenv("LUMA_INPUT_MODE");
  g_unsetenv("LUMA_POSTURE");
  g_autoptr(GTestDBus) bus = g_test_dbus_new(G_TEST_DBUS_NONE);
  g_test_dbus_up(bus);
  g_autoptr(GError) error = NULL;
  stub = g_dbus_connection_new_for_address_sync(g_test_dbus_get_bus_address(bus),
      G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
      G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION, NULL, NULL, &error);
  g_assert_no_error(error);
  g_autoptr(GDBusNodeInfo) shell = g_dbus_node_info_new_for_xml(SHELL_XML, &error);
  g_autoptr(GDBusNodeInfo) portal = g_dbus_node_info_new_for_xml(PORTAL_XML, &error);
  g_assert_no_error(error);
  static const GDBusInterfaceVTable shell_vtable = { NULL, shell_get, NULL, { 0 } };
  static const GDBusInterfaceVTable portal_vtable = { portal_call, NULL, NULL, { 0 } };
  g_dbus_connection_register_object(stub, "/org/project_luma/ShellState1",
      shell->interfaces[0], &shell_vtable, NULL, NULL, &error);
  g_assert_no_error(error);
  g_dbus_connection_register_object(stub, "/org/freedesktop/portal/desktop",
      portal->interfaces[0], &portal_vtable, NULL, NULL, &error);
  g_assert_no_error(error);
  g_test_add_func("/luma/context/sources/portal-first", test_portal_first);
  g_test_add_func("/luma/context/sources/older-shell", test_older_shell);
  g_test_add_func("/luma/context/sources/shell-without-namespace", test_shell_without_namespace);
  g_test_add_func("/luma/context/sources/shell-without-portal", test_shell_without_portal);
  g_test_add_func("/luma/context/sources/defaults", test_defaults);
  int status = g_test_run();
  g_dbus_connection_close_sync(stub, NULL, NULL);
  g_clear_object(&stub);
  return status;
}
