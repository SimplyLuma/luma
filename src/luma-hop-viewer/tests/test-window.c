/* SPDX-License-Identifier: Apache-2.0 */
/* Every fixture state (mockups/hop viewer.js STATES) builds the window it names: which parts show, the window's
 * shape. HOP_SNAPSHOT_DIR=<dir> also writes <state>.png for a look. Needs a display (xvfb-run). */
#include "hop-window.h"
#include <adwaita.h>
#include <luma-ui.h>

static GtkApplication *app;
static const char *fixture;

static GtkWidget *find(GtkWidget *root, const char *name) {
  if (g_strcmp0(gtk_widget_get_name(root), name) == 0) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c != NULL; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *f = find(c, name);
    if (f != NULL) return f;
  }
  return NULL;
}

static gboolean shown(GtkWindow *win, const char *name) {
  GtkWidget *w = find(GTK_WIDGET(win), name);
  if (w == NULL || !gtk_widget_is_visible(w)) return FALSE;
  for (GtkWidget *p = w; p != NULL; p = gtk_widget_get_parent(p))
    if (GTK_IS_REVEALER(p) && !gtk_revealer_get_reveal_child(GTK_REVEALER(p))) return FALSE;
  return TRUE;
}

static void settle(int ms) {
  gint64 end = g_get_monotonic_time() + ms * 1000;
  while (g_get_monotonic_time() < end) {
    while (g_main_context_iteration(NULL, FALSE)) {}
    g_usleep(2000);
  }
}

static void snapshot(GtkWindow *win, const char *state) {
  const char *dir = g_getenv("HOP_SNAPSHOT_DIR");
  if (dir == NULL) return;
  GdkPaintable *p = gtk_widget_paintable_new(GTK_WIDGET(win));
  int w = gtk_widget_get_width(GTK_WIDGET(win)), h = gtk_widget_get_height(GTK_WIDGET(win));
  GtkSnapshot *s = gtk_snapshot_new();
  gdk_paintable_snapshot(p, s, w, h);
  g_autoptr(GskRenderNode) node = gtk_snapshot_free_to_node(s);
  if (node != NULL) {
    GskRenderer *r = gtk_native_get_renderer(GTK_NATIVE(win));
    g_autoptr(GdkTexture) t = gsk_renderer_render_texture(r, node, &GRAPHENE_RECT_INIT(0, 0, w, h));
    g_autofree char *path = g_strdup_printf("%s/%s.png", dir, state);
    gdk_texture_save_to_png(t, path);
  }
  g_object_unref(p);
}

typedef struct {
  const char *state;
  const char *on[8];
  const char *off[8];
} Case;

static const Case CASES[] = {
  {"connecting", {"hop-empty"}, {"hop-remote", "hop-auth", "hop-bar"}},
  {"auth-locked", {"hop-auth", "hop-password"}, {"hop-password-help", "hop-empty", "hop-remote"}},
  {"auth-out", {"hop-auth", "hop-password"}, {"hop-password-help", "hop-remote"}},
  {"auth-wrong", {"hop-auth", "hop-password", "hop-password-help"}, {"hop-remote"}},
  {"auth-lockout", {"hop-auth", "hop-password"}, {"hop-password-help", "hop-remote"}},
  {"auth-approve", {"hop-auth"}, {"hop-password", "hop-remote", "hop-empty"}},
  {"connected", {"hop-remote"}, {"hop-bar", "hop-auth", "hop-empty"}},
  {"bar", {"hop-remote", "hop-bar", "hop-route", "hop-clipboard", "hop-send-files", "hop-special-keys",
           "hop-disconnect"}, {"hop-display", "hop-bar-device"}},
  {"keys", {"hop-bar", "hop-special-keys"}, {"hop-display"}},
  {"shortcuts", {"hop-remote", "hop-toast"}, {"hop-bar"}},
  {"reconnecting", {"hop-remote"}, {"hop-empty", "hop-auth"}},
  {"lost", {"hop-empty"}, {"hop-remote", "hop-bar"}},
  {"ended-here", {"hop-empty"}, {"hop-remote"}},
  {"ended-there", {"hop-empty"}, {"hop-remote"}},
  {"ended-denied", {"hop-empty"}, {"hop-remote"}},
  {"ended-off", {"hop-empty"}, {"hop-remote"}},
  {"ended-busy", {"hop-empty"}, {"hop-remote"}},
  {"ended-paused", {"hop-empty"}, {"hop-remote"}},
  {"ended-auth-failed", {"hop-empty"}, {"hop-remote"}},
  {"fullscreen", {"hop-bar", "hop-bar-device", "hop-fullscreen"}, {"hop-display"}},
  {"actual", {"hop-bar", "hop-size", "hop-remote"}, {"hop-empty"}},
  {"monitors", {"hop-bar", "hop-display"}, {"hop-empty"}},
  {"monitor-2", {"hop-bar", "hop-display", "hop-remote"}, {"hop-empty"}},
  {"files", {"hop-remote", "hop-toast"}, {"hop-bar"}},
};

static void test_state(gconstpointer data) {
  const Case *c = data;
  g_autoptr(GError) error = NULL;
  GtkWindow *win = hop_window_new_fixture(app, fixture, c->state, &error);
  g_assert_no_error(error);
  settle(600);
  /* a fixture is a still: its toast outlasts the toast timeout (2.4 s) */
  if (g_str_equal(c->state, "shortcuts") || g_str_equal(c->state, "files")) settle(2600);
  g_assert_cmpstr(hop_ui_state_name(hop_window_get_state(win)), ==,
                  g_str_has_prefix(c->state, "ended-") || g_str_has_prefix(c->state, "auth-") ||
                          g_str_equal(c->state, "connecting") || g_str_equal(c->state, "lost") ||
                          g_str_equal(c->state, "reconnecting")
                      ? c->state : "connected");
  for (int i = 0; i < 8 && c->on[i]; i++)
    if (!shown(win, c->on[i])) g_error("%s: %s is not shown", c->state, c->on[i]);
  for (int i = 0; i < 8 && c->off[i]; i++)
    if (shown(win, c->off[i])) g_error("%s: %s is shown", c->state, c->off[i]);
  /* the subject is the device, in the kit's identity place */
  g_assert_nonnull(find(GTK_WIDGET(win), "lumaui-subject-glyph"));
  g_assert_cmpstr(gtk_window_get_title(win), ==, "Surface Pro 11 — Hop");
  if (!g_str_equal(c->state, "fullscreen") && !g_str_equal(c->state, "monitor-2")) {
    /* 3:2 remote: the island is 1032 x 688, the window 1048 x 742 */
    GtkWidget *island = find(GTK_WIDGET(win), "hop-island");
    /* without a compositor GTK draws solid CSD, a 5 px border inside the default size */
    int csd = gtk_widget_has_css_class(GTK_WIDGET(win), "solid-csd") ? 10 : 0;
    g_assert_cmpint(gtk_widget_get_width(island), ==, 1032 - csd);
    g_assert_cmpint(gtk_widget_get_height(island), ==, 688 - csd);
  }
  if (g_str_equal(c->state, "fullscreen")) {
    /* full screen: the screen is the view (no title row, no gutter); needs a window manager that grants it */
    if (gtk_window_is_fullscreen(win)) {
      GtkWidget *island = find(GTK_WIDGET(win), "hop-island");
      g_assert_true(gtk_widget_has_css_class(GTK_WIDGET(win), "lumaui-immersive"));
      g_assert_cmpint(gtk_widget_get_width(island), ==, gtk_widget_get_width(GTK_WIDGET(win)));
      g_assert_cmpint(gtk_widget_get_height(island), ==, gtk_widget_get_height(GTK_WIDGET(win)));
    } else {
      g_test_message("fullscreen: not granted (no window manager): immersive layout unchecked");
    }
  }
  if (g_str_equal(c->state, "actual")) {
    /* a still of a scrolled 1:1 picture: the mockup's place, 30% across and halfway down */
    GtkScrolledWindow *sw = GTK_SCROLLED_WINDOW(gtk_widget_get_ancestor(find(GTK_WIDGET(win), "hop-remote"), GTK_TYPE_SCROLLED_WINDOW));
    GtkAdjustment *h = gtk_scrolled_window_get_hadjustment(sw), *v = gtk_scrolled_window_get_vadjustment(sw);
    double hr = gtk_adjustment_get_upper(h) - gtk_adjustment_get_page_size(h), vr = gtk_adjustment_get_upper(v) - gtk_adjustment_get_page_size(v);
    g_assert_cmpfloat(hr, >, 0);
    g_assert_cmpfloat(vr, >, 0);
    g_assert_cmpfloat_with_epsilon(gtk_adjustment_get_value(h), hr * 0.3, 0.51);
    g_assert_cmpfloat_with_epsilon(gtk_adjustment_get_value(v), vr * 0.5, 0.51);
    /* and the picture is drawn there, not only the adjustments moved */
    graphene_point_t at;
    g_assert_true(gtk_widget_compute_point(find(GTK_WIDGET(win), "hop-remote"), GTK_WIDGET(sw), &GRAPHENE_POINT_INIT(0, 0), &at));
    g_assert_cmpfloat_with_epsilon(at.x, -gtk_adjustment_get_value(h), 0.51);
    g_assert_cmpfloat_with_epsilon(at.y, -gtk_adjustment_get_value(v), 0.51);
  }
  snapshot(win, c->state);
  gtk_window_destroy(win);
  settle(50);
}

static GtkWidget *find_class(GtkWidget *root, const char *css) {
  if (gtk_widget_has_css_class(root, css)) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *found = find_class(c, css);
    if (found) return found;
  }
  return NULL;
}

static GtkWidget *find_label(GtkWidget *root, const char *text) {
  if (GTK_IS_LABEL(root) && g_strcmp0(gtk_label_get_label(GTK_LABEL(root)), text) == 0) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *found = find_label(c, text);
    if (found) return found;
  }
  return NULL;
}

/* phone (mockup drawer): Special keys and Display grow the drawer in place, two to a line under a hairline; the
 * drawer's header, input switch and keys stay in view; the button again folds it */
static void test_phone_grow(gconstpointer data) {
  const char *state = data;
  g_autoptr(GError) error = NULL;
  GtkWindow *win = hop_window_new_fixture(app, fixture, state, &error);
  g_assert_no_error(error);
  settle(600);
  GtkWidget *drawer = find(GTK_WIDGET(win), "hop-drawer");
  g_assert_true(gtk_widget_get_mapped(drawer));
  GtkWidget *grow = find_class(drawer, "lumaui-menu-grow");
  g_assert_nonnull(grow);
  g_assert_true(gtk_widget_get_parent(grow) == drawer);
  gboolean keys = g_str_equal(state, "keys");
  GtkWidget *button = find(drawer, keys ? "hop-special-keys" : "hop-display");
  g_assert_true(gtk_widget_has_css_class(button, "open"));
  if (keys) {
    g_assert_nonnull(find_label(grow, "Ctrl Alt Delete"));
    g_assert_nonnull(find_label(grow, "Ctrl Alt F2"));
  } else {
    g_assert_nonnull(find_label(grow, "2880 × 1920"));
    g_assert_nonnull(find_class(grow, "lumaui-menu-check"));
    g_assert_null(find_label(grow, "Show"));
  }
  /* the header and the input switch are still there to see */
  g_assert_true(gtk_widget_get_mapped(find(drawer, "hop-input-mode")));
  g_assert_true(gtk_widget_get_mapped(find_class(drawer, "hop-dh")));
  gtk_widget_activate_action(button, keys ? "win.keys-menu" : "win.display-menu", NULL);
  settle(100);
  g_assert_null(find_class(drawer, "lumaui-menu-grow"));
  g_assert_false(gtk_widget_has_css_class(button, "open"));
  snapshot(win, state);
  gtk_window_destroy(win);
  settle(50);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_set_application_name("Hop");
  if (!gtk_init_check()) return 77;
  adw_init();
  luma_ui_install();
  fixture = g_getenv("LUMA_HOP_VIEWER_FIXTURE");
  if (fixture == NULL || gdk_display_get_default() == NULL) return 77;
  app = gtk_application_new("org.projectluma.Hop.Test", G_APPLICATION_NON_UNIQUE);
  g_application_register(G_APPLICATION(app), NULL, NULL);
  g_autoptr(GtkCssProvider) css = gtk_css_provider_new();
  gtk_css_provider_load_from_resource(css, "/org/projectluma/Hop/hop-viewer.css");
  gtk_style_context_add_provider_for_display(gdk_display_get_default(), GTK_STYLE_PROVIDER(css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
  if (g_strcmp0(g_getenv("LUMA_DEVICE_CLASS"), "handheld") == 0) {
    g_test_add_data_func("/hop/window/phone/keys", "keys", test_phone_grow);
    g_test_add_data_func("/hop/window/phone/monitors", "monitors", test_phone_grow);
    return g_test_run();
  }
  for (gsize i = 0; i < G_N_ELEMENTS(CASES); i++) {
    g_autofree char *path = g_strdup_printf("/hop/window/%s", CASES[i].state);
    g_test_add_data_func(path, &CASES[i], test_state);
  }
  return g_test_run();
}
