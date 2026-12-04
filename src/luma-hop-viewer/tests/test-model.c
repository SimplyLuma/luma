/* SPDX-License-Identifier: Apache-2.0 */
#include "hop-model.h"

static void test_args_client(void) {
  /* What luma-hop's viewer.rs passes. */
  const char *argv[] = {"luma-hop-viewer", "/v:/run/user/1000/hop/view-7.sock", "/u:hop-3f", "/d:", "/from-stdin:force",
                        "/cert:fingerprint:sha256:AB:cd:01", "/title:Hop into Surface Pro 11", "/network:lan",
                        "/gfx:AVC444", "+clipboard", "/dynamic-resolution", "-wallpaper", "/audio-mode:0", NULL};
  HopArgs a;
  g_autoptr(GError) e = NULL;
  g_assert_true(hop_args_parse(&a, G_N_ELEMENTS(argv) - 1, argv, &e));
  g_assert_no_error(e);
  g_assert_cmpint(a.mode, ==, HOP_MODE_CLIENT);
  g_assert_cmpstr(a.address, ==, "/run/user/1000/hop/view-7.sock");
  g_assert_cmpstr(a.user, ==, "hop-3f");
  g_assert_cmpstr(a.domain, ==, "");
  g_assert_cmpstr(a.cert_sha256, ==, "AB:cd:01");
  g_assert_cmpstr(a.title, ==, "Hop into Surface Pro 11");
  g_assert_true(a.password_from_stdin && a.clipboard && a.dynamic_resolution && !a.fullscreen);
  /* no LUMA_HOP_DEVICE_NAME: the name is the title without luma-hop's prefix */
  g_assert_cmpstr(hop_args_device_name(&a), ==, "Surface Pro 11");
  /* luma-hop's own name for the device wins over the title */
  hop_args_set_peer(&a, "Nick’s Surface", "tablet");
  g_assert_cmpstr(hop_args_device_name(&a), ==, "Nick’s Surface");
  g_assert_cmpstr(a.device_class, ==, "tablet");
  hop_args_set_peer(&a, "", "");
  g_assert_null(a.device_class);
  g_assert_cmpstr(hop_args_device_name(&a), ==, "Surface Pro 11");
  hop_args_clear(&a);
  g_assert_null(a.name);
  /* a title of someone else's making stays whole; the bare prefix is not a name */
  const char *other[] = {"x", "/v:/s", "/u:u", "/cert:fingerprint:sha256:00", "/title:Desk", NULL};
  g_assert_true(hop_args_parse(&a, G_N_ELEMENTS(other) - 1, other, NULL));
  g_assert_cmpstr(hop_args_device_name(&a), ==, "Desk");
  hop_args_clear(&a);
  const char *bare[] = {"x", "/v:/s", "/u:u", "/cert:fingerprint:sha256:00", "/title:Hop into ", NULL};
  g_assert_true(hop_args_parse(&a, G_N_ELEMENTS(bare) - 1, bare, NULL));
  g_assert_cmpstr(hop_args_device_name(&a), ==, "Hop into ");
  hop_args_clear(&a);
  const char *none[] = {"x", "/v:/s", "/u:u", "/cert:fingerprint:sha256:00", NULL};
  g_assert_true(hop_args_parse(&a, G_N_ELEMENTS(none) - 1, none, NULL));
  g_assert_null(hop_args_device_name(&a));
  hop_args_clear(&a);
}

static void test_args_window(void) {
  const char *argv[] = {"luma-hop-viewer", "--device", "dev-42", NULL};
  HopArgs a;
  g_assert_true(hop_args_parse(&a, 3, argv, NULL));
  g_assert_cmpint(a.mode, ==, HOP_MODE_WINDOW);
  g_assert_cmpstr(a.device, ==, "dev-42");
  hop_args_clear(&a);
  const char *eq[] = {"x", "--device=Surface", "-clipboard", NULL};
  g_assert_true(hop_args_parse(&a, 3, eq, NULL));
  g_assert_cmpstr(a.device, ==, "Surface");
  g_assert_false(a.clipboard);
  hop_args_clear(&a);
  const char *none[] = {"x", NULL};
  g_assert_true(hop_args_parse(&a, 1, none, NULL));
  g_assert_cmpint(a.mode, ==, HOP_MODE_NONE);
}

static void test_args_errors(void) {
  HopArgs a;
  GError *e = NULL;
  const char *bad[] = {"x", "/bogus", NULL};
  g_assert_false(hop_args_parse(&a, 2, bad, &e));
  g_assert_error(e, HOP_ARGS_ERROR, 2);
  g_clear_error(&e);
  const char *nodev[] = {"x", "--device", NULL};
  g_assert_false(hop_args_parse(&a, 2, nodev, &e));
  g_clear_error(&e);
  const char *nocert[] = {"x", "/v:/s", "/u:u", NULL};
  g_assert_false(hop_args_parse(&a, 3, nocert, &e));
  g_assert_error(e, HOP_ARGS_ERROR, 3);
  g_clear_error(&e);
  g_assert_null(a.address);
}

static void test_lines(void) {
  HopLine l;
  g_assert_true(hop_line_parse("route=direct rtt_ms=18.4\n", &l));
  g_assert_cmpint(l.kind, ==, HOP_LINE_STATUS);
  g_assert_cmpstr(l.route, ==, "direct");
  g_assert_cmpfloat_with_epsilon(l.rtt_ms, 18.4, 1e-9);
  g_assert_true(hop_line_parse("end reason=stopped", &l));
  g_assert_cmpint(l.kind, ==, HOP_LINE_END);
  g_assert_cmpstr(l.reason, ==, "stopped");
  const char *bad[] = {"", "route=local", "rtt_ms=3", "route=local rtt_ms=x", "end", "hello", "route=local rtt_ms=-1",
                       "end reason=", "route=local rtt_ms=1 extra=2", NULL};
  for (int i = 0; bad[i]; i++) {
    g_assert_false(hop_line_parse(bad[i], &l));
    g_assert_cmpint(l.kind, ==, HOP_LINE_NONE);
  }
}

static void test_session_states(void) {
  g_assert_cmpint(hop_state_from_session("authenticating", "", "", 0), ==, HOP_UI_CONNECTING);
  g_assert_cmpint(hop_state_from_session("authenticating", "locked", "", 0), ==, HOP_UI_AUTH_LOCKED);
  g_assert_cmpint(hop_state_from_session("authenticating", "unlocked", "", 0), ==, HOP_UI_AUTH_LOCKED);
  g_assert_cmpint(hop_state_from_session("authenticating", "login", "", 0), ==, HOP_UI_AUTH_OUT);
  g_assert_cmpint(hop_state_from_session("authenticating", "locked", "wrong-password", 0), ==, HOP_UI_AUTH_WRONG);
  g_assert_cmpint(hop_state_from_session("authenticating", "locked", "wrong-password", 900), ==, HOP_UI_AUTH_LOCKOUT);
  g_assert_cmpint(hop_state_from_session("awaiting-approval", "locked", "", 0), ==, HOP_UI_AUTH_APPROVE);
  g_assert_cmpint(hop_state_from_session("active", "", "", 0), ==, HOP_UI_CONNECTED);
  g_assert_cmpint(hop_state_from_session(NULL, NULL, NULL, 0), ==, HOP_UI_CONNECTING);
}

static void test_end_states(void) {
  g_assert_cmpint(hop_state_from_end("stopped", TRUE, -1), ==, HOP_UI_ENDED_HERE);
  g_assert_cmpint(hop_state_from_end("stopped", FALSE, -1), ==, HOP_UI_ENDED_THERE);
  g_assert_cmpint(hop_state_from_end("closed", FALSE, 0), ==, HOP_UI_ENDED_THERE);
  g_assert_cmpint(hop_state_from_end("closed", FALSE, 1), ==, HOP_UI_LOST);
  g_assert_cmpint(hop_state_from_end("closed", FALSE, -1), ==, HOP_UI_LOST);
  g_assert_cmpint(hop_state_from_end("error", FALSE, -1), ==, HOP_UI_LOST);
  g_assert_cmpint(hop_state_from_end("auth-failed", FALSE, -1), ==, HOP_UI_ENDED_AUTH_FAILED);
  g_assert_cmpint(hop_state_from_end("denied", FALSE, -1), ==, HOP_UI_ENDED_DENIED);
  g_assert_cmpint(hop_state_from_end("locked-out", FALSE, -1), ==, HOP_UI_AUTH_LOCKOUT);
  g_assert_cmpint(hop_state_from_end("paused", FALSE, -1), ==, HOP_UI_ENDED_PAUSED);
  g_assert_cmpint(hop_state_from_end("unreachable", FALSE, -1), ==, HOP_UI_ENDED_UNREACHABLE);
  g_assert_cmpint(hop_state_from_end("no-direct-route", FALSE, -1), ==, HOP_UI_ENDED_NO_ROUTE);
  g_assert_cmpint(hop_state_from_end("off", FALSE, -1), ==, HOP_UI_ENDED_OFF);
  g_assert_cmpint(hop_state_from_end("busy", FALSE, -1), ==, HOP_UI_ENDED_BUSY);
  g_assert_cmpint(hop_state_from_end(NULL, FALSE, 3), ==, HOP_UI_ENDED_HERE);
  g_assert_cmpint(hop_state_from_end(NULL, FALSE, 0), ==, HOP_UI_ENDED_THERE);
  g_assert_cmpint(hop_state_from_end(NULL, FALSE, 2), ==, HOP_UI_LOST);
}

static void test_fixture_names(void) {
  /* every state of the mockup (viewer.js STATES) */
  const char *all[] = {"connecting", "auth-locked", "auth-out", "auth-wrong", "auth-lockout", "auth-approve", "connected",
                       "bar", "keys", "shortcuts", "reconnecting", "lost", "ended-here", "ended-there", "ended-denied",
                       "ended-off", "ended-busy", "ended-paused", "ended-auth-failed", "fullscreen", "actual", "monitors",
                       "monitor-2", "files", NULL};
  for (int i = 0; all[i]; i++) {
    HopUiState s;
    HopViewFlags f;
    g_assert_true(hop_fixture_state_parse(all[i], &s, &f));
  }
  HopUiState s;
  HopViewFlags f;
  g_assert_true(hop_fixture_state_parse("keys", &s, &f));
  g_assert_cmpint(s, ==, HOP_UI_CONNECTED);
  g_assert_cmpint(f, ==, HOP_VIEW_BAR | HOP_VIEW_KEYS);
  g_assert_true(hop_fixture_state_parse("ended-busy", &s, &f));
  g_assert_cmpstr(hop_ui_state_name(s), ==, "ended-busy");
  g_assert_false(hop_fixture_state_parse("nope", &s, &f));
  for (int i = 0; i < HOP_UI_N_STATES; i++) g_assert_true(hop_fixture_state_parse(hop_ui_state_name(i), &s, &f) && (int)s == i);
}

static void test_route(void) {
  g_assert_false(hop_route_slow("local", 3));
  g_assert_true(hop_route_slow("direct", 62));
  g_assert_true(hop_route_slow("relayed", 10));
  g_assert_cmpstr(hop_route_label("relayed"), ==, "Relayed");
  g_assert_cmpstr(hop_route_label(NULL), ==, "Local");
  g_autofree char *a = hop_rtt_label(3.4), *b = hop_rtt_label(0), *c = hop_rtt_label(0.3);
  g_assert_cmpstr(a, ==, "3 ms");
  g_assert_cmpstr(b, ==, "");
  g_assert_cmpstr(c, ==, "1 ms");
}

static void test_registry(void) {
  HopRegistry *r = hop_registry_new();
  int w1, w2;
  hop_registry_set(r, "s1", &w1);
  hop_registry_set(r, "s2", &w2);
  g_assert_true(hop_registry_lookup(r, "s1") == &w1);
  g_assert_true(hop_registry_lookup(r, "s2") == &w2);
  g_assert_null(hop_registry_lookup(r, "s3"));
  g_assert_null(hop_registry_lookup(r, ""));
  g_assert_null(hop_registry_lookup(r, NULL));
  hop_registry_set(r, "s3", &w1); /* Reconnect: a new session id for the same window */
  hop_registry_remove_window(r, &w1);
  g_assert_null(hop_registry_lookup(r, "s1"));
  g_assert_null(hop_registry_lookup(r, "s3"));
  g_assert_true(hop_registry_lookup(r, "s2") == &w2);
  hop_registry_free(r);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_test_add_func("/hop/args/client", test_args_client);
  g_test_add_func("/hop/args/window", test_args_window);
  g_test_add_func("/hop/args/errors", test_args_errors);
  g_test_add_func("/hop/stdin/lines", test_lines);
  g_test_add_func("/hop/state/session", test_session_states);
  g_test_add_func("/hop/state/end", test_end_states);
  g_test_add_func("/hop/state/fixture-names", test_fixture_names);
  g_test_add_func("/hop/route", test_route);
  g_test_add_func("/hop/registry", test_registry);
  return g_test_run();
}
