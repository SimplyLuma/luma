/* SPDX-License-Identifier: Apache-2.0 */
/* "Send shortcuts to <device>" without the stock dialog. gnome-shell (js/ui/inhibitShortcutsDialog.js) asks nothing
 * when PermissionStore table "gnome", id "shortcuts-inhibitor" holds GRANTED for the app's desktop-file id; Hop sets
 * that entry when it is absent, only when the person turns the switch on. */
#include "hop-inhibit.h"

#define STORE_NAME "org.freedesktop.impl.portal.PermissionStore"
#define STORE_PATH "/org/freedesktop/impl/portal/PermissionStore"
#define STORE_IFACE "org.freedesktop.impl.portal.PermissionStore"
#define TABLE "gnome"
#define ID "shortcuts-inhibitor"

gboolean hop_inhibit_permissions_granted(GVariant *permissions, const char *app) {
  /* a{sas}: app id -> ["GRANTED"] or ["DENIED"] */
  g_autoptr(GVariant) value = g_variant_lookup_value(permissions, app, G_VARIANT_TYPE_STRING_ARRAY);
  if (value == NULL) return FALSE;
  g_autofree const char **list = g_variant_get_strv(value, NULL);
  return list[0] != NULL && g_str_equal(list[0], "GRANTED");
}

static void set_done(GObject *source, GAsyncResult *res, gpointer data) {
  (void)data;
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, &error);
  if (ret == NULL) g_message("PermissionStore.SetPermission: %s", error->message);
}

static void lookup_done(GObject *source, GAsyncResult *res, gpointer data) {
  (void)data;
  GDBusConnection *bus = G_DBUS_CONNECTION(source);
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(bus, res, &error);
  if (ret != NULL) {
    g_autoptr(GVariant) perms = g_variant_get_child_value(ret, 0);
    if (hop_inhibit_permissions_granted(perms, HOP_DESKTOP_ID)) return;
  }
  /* absent (no table yet, no entry) or DENIED by an earlier stock dialog: the switch is the person's answer */
  g_dbus_connection_call(bus, STORE_NAME, STORE_PATH, STORE_IFACE, "SetPermission",
                         g_variant_new("(sbss^as)", TABLE, TRUE, ID, HOP_DESKTOP_ID,
                                       (const char *const[]){"GRANTED", NULL}),
                         NULL, G_DBUS_CALL_FLAGS_NONE, -1, NULL, set_done, NULL);
}

void hop_inhibit_grant(void) {
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
  if (bus == NULL) return;
  g_dbus_connection_call(bus, STORE_NAME, STORE_PATH, STORE_IFACE, "Lookup", g_variant_new("(ss)", TABLE, ID),
                         G_VARIANT_TYPE("(a{sas}v)"), G_DBUS_CALL_FLAGS_NONE, -1, NULL, lookup_done, NULL);
}
