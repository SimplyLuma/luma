/* SPDX-License-Identifier: Apache-2.0 */
/* HopSession against a fake org.projectluma.Hop1 on a private bus: one Authenticate call per attempt, counted on the
 * service side; nothing resent on rtt/route refreshes; the attempt closes only on its verdict; awaiting-approval only
 * when the session says so. */
#include "hop-session.h"

static const char XML[] =
  "<node><interface name='org.projectluma.Hop1'>"
  "<method name='Connect'><arg type='s' direction='in'/><arg type='s' direction='out'/></method>"
  "<method name='Authenticate'><arg type='s' direction='in'/><arg type='s' direction='in'/></method>"
  "<method name='Stop'><arg type='s' direction='in'/></method>"
  "<signal name='SessionChanged'><arg type='a{sv}'/></signal>"
  "<signal name='SessionEnded'><arg type='s'/><arg type='s'/></signal>"
  "</interface></node>";

typedef struct {
  GDBusConnection *svc;
  guint authenticate, stop;
  char *last_password;
  gboolean refuse_next;
} Fake;

static void method(GDBusConnection *c, const char *sender, const char *path, const char *iface, const char *name,
                   GVariant *params, GDBusMethodInvocation *inv, gpointer data) {
  (void)c; (void)sender; (void)path; (void)iface;
  Fake *f = data;
  if (g_str_equal(name, "Connect")) {
    g_dbus_method_invocation_return_value(inv, g_variant_new("(s)", "s1"));
  } else if (g_str_equal(name, "Authenticate")) {
    f->authenticate++;
    g_free(f->last_password);
    g_variant_get(params, "(ss)", NULL, &f->last_password);
    if (f->refuse_next) {
      f->refuse_next = FALSE;
      g_dbus_method_invocation_return_dbus_error(inv, "org.freedesktop.DBus.Error.Failed", "no password is being asked for");
    } else {
      g_dbus_method_invocation_return_value(inv, NULL);
    }
  } else {
    f->stop++;
    g_dbus_method_invocation_return_value(inv, NULL);
  }
}

static void spin(void) {
  /* a round trip through the bus: flush, then run until idle a few times */
  for (int i = 0; i < 50; i++) {
    while (g_main_context_iteration(NULL, FALSE)) {}
    g_usleep(1000);
  }
}

static void emit(Fake *f, const char *state, const char *target, const char *error, int attempts, int retry,
                 double rtt) {
  GVariantBuilder b;
  g_variant_builder_init(&b, G_VARIANT_TYPE("a{sv}"));
  g_variant_builder_add(&b, "{sv}", "id", g_variant_new_string("s1"));
  g_variant_builder_add(&b, "{sv}", "direction", g_variant_new_string("outgoing"));
  g_variant_builder_add(&b, "{sv}", "state", g_variant_new_string(state));
  g_variant_builder_add(&b, "{sv}", "route", g_variant_new_string("local"));
  g_variant_builder_add(&b, "{sv}", "rtt_ms", g_variant_new_double(rtt));
  g_variant_builder_add(&b, "{sv}", "target", g_variant_new_string(target));
  g_variant_builder_add(&b, "{sv}", "error", g_variant_new_string(error));
  g_variant_builder_add(&b, "{sv}", "attempts_left", g_variant_new_int32(attempts));
  g_variant_builder_add(&b, "{sv}", "retry_after", g_variant_new_int32(retry));
  g_dbus_connection_emit_signal(f->svc, NULL, HOP1_PATH, HOP1_IFACE, "SessionChanged", g_variant_new("(a{sv})", &b),
                                NULL);
  g_dbus_connection_flush_sync(f->svc, NULL, NULL);
  spin();
}

static void test_one_call_per_attempt(void) {
  GTestDBus *tdb = g_test_dbus_new(G_TEST_DBUS_NONE);
  g_test_dbus_up(tdb);
  const char *addr = g_test_dbus_get_bus_address(tdb);
  Fake f = {0};
  f.svc = g_dbus_connection_new_for_address_sync(addr, G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT |
                                                 G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION, NULL, NULL, NULL);
  g_assert_nonnull(f.svc);
  g_autoptr(GDBusNodeInfo) info = g_dbus_node_info_new_for_xml(XML, NULL);
  static const GDBusInterfaceVTable vt = {method, NULL, NULL, {0}};
  g_assert_cmpuint(g_dbus_connection_register_object(f.svc, HOP1_PATH, info->interfaces[0], &vt, &f, NULL, NULL), >, 0);
  guint own = g_bus_own_name_on_connection(f.svc, HOP1_NAME, G_BUS_NAME_OWNER_FLAGS_NONE, NULL, NULL, NULL, NULL);
  GDBusConnection *client = g_dbus_connection_new_for_address_sync(addr,
      G_DBUS_CONNECTION_FLAGS_AUTHENTICATION_CLIENT | G_DBUS_CONNECTION_FLAGS_MESSAGE_BUS_CONNECTION, NULL, NULL, NULL);
  spin();

  HopSession *s = hop_session_new(client);
  hop_session_connect(s, "dev-surface");
  spin();
  g_assert_cmpstr(hop_session_get_id(s), ==, "s1");

  /* dialing: no password asked yet */
  emit(&f, "authenticating", "", "", 0, 0, 0);
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_CONNECTING);
  g_assert_false(hop_session_submit(s, "secret"));

  /* asked: one submit is one call; a second submit while it is open sends nothing */
  emit(&f, "authenticating", "locked", "", 0, 0, 3.1);
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_AUTH_LOCKED);
  g_assert_false(hop_session_submit(s, ""));
  g_assert_true(hop_session_submit(s, "first"));
  g_assert_true(hop_session_get_busy(s));
  g_assert_false(hop_session_submit(s, "first"));
  spin();
  g_assert_cmpuint(f.authenticate, ==, 1);
  g_assert_cmpstr(f.last_password, ==, "first");

  /* an rtt refresh is not the verdict: still open, still one call */
  emit(&f, "authenticating", "locked", "", 0, 0, 4.0);
  g_assert_true(hop_session_get_busy(s));
  g_assert_false(hop_session_submit(s, "first"));

  /* wrong: the attempt closes; the next submit is the second call */
  emit(&f, "authenticating", "locked", "wrong-password", 2, 0, 4.0);
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_AUTH_WRONG);
  g_assert_false(hop_session_get_busy(s));
  g_assert_true(hop_session_submit(s, "second"));
  emit(&f, "authenticating", "locked", "wrong-password", 2, 0, 5.0); /* refresh with the old count */
  g_assert_true(hop_session_get_busy(s));
  g_assert_cmpuint(f.authenticate, ==, 2);

  /* a refused call (nothing queued) reopens the field without resending */
  emit(&f, "authenticating", "locked", "wrong-password", 1, 0, 5.0);
  g_assert_false(hop_session_get_busy(s));
  f.refuse_next = TRUE;
  g_assert_true(hop_session_submit(s, "third"));
  spin();
  g_assert_false(hop_session_get_busy(s));
  g_assert_cmpuint(f.authenticate, ==, 3);
  spin();
  g_assert_cmpuint(f.authenticate, ==, 3);

  /* right: the attempt stays closed to new submits until the state moves on */
  g_assert_true(hop_session_submit(s, "right"));
  emit(&f, "authenticating", "locked", "", 1, 0, 5.0);
  g_assert_true(hop_session_get_busy(s));
  /* approval only when the session enters it */
  emit(&f, "awaiting-approval", "locked", "", 1, 0, 5.0);
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_AUTH_APPROVE);
  g_assert_false(hop_session_get_busy(s));
  g_assert_false(hop_session_submit(s, "right"));
  emit(&f, "active", "locked", "", 1, 0, 5.0);
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_CONNECTED);
  g_assert_cmpuint(f.authenticate, ==, 4);

  /* own device, no approval: password -> active directly */
  g_dbus_connection_emit_signal(f.svc, NULL, HOP1_PATH, HOP1_IFACE, "SessionEnded", g_variant_new("(ss)", "s1", "stopped"),
                                NULL);
  g_dbus_connection_flush_sync(f.svc, NULL, NULL);
  spin();
  g_assert_cmpint(hop_session_get_state(s), ==, HOP_UI_ENDED_THERE);
  g_assert_cmpuint(hop_session_get_authenticate_calls(s), ==, f.authenticate);

  g_object_unref(s);
  g_bus_unown_name(own);
  g_dbus_connection_close_sync(client, NULL, NULL);
  g_dbus_connection_close_sync(f.svc, NULL, NULL);
  g_object_unref(client);
  g_object_unref(f.svc);
  g_free(f.last_password);
  g_test_dbus_down(tdb);
  g_object_unref(tdb);
}

static void test_ended_here(void) {
  /* Stop from this window turns "stopped" into ended-here */
  g_assert_cmpint(hop_state_from_end("stopped", TRUE, -1), ==, HOP_UI_ENDED_HERE);
  g_assert_cmpint(hop_state_from_end("stopped", FALSE, -1), ==, HOP_UI_ENDED_THERE);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_test_add_func("/hop/session/one-call-per-attempt", test_one_call_per_attempt);
  g_test_add_func("/hop/session/ended-here", test_ended_here);
  return g_test_run();
}
