/* SPDX-License-Identifier: Apache-2.0 */
/* TV posture (mockups/hop hop.html?posture=tv): the remote drives the pointer, Back brings the TV action bar's
 * transport form and puts it away, Special keys and Display grow it a row that Back folds first, Type hands the
 * remote's keys to the remote until Back. Needs a display (xvfb-run). */
#include "hop-window.h"
#include <adwaita.h>
#include <luma-ui.h>
#include <math.h>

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
  return w != NULL && gtk_widget_is_visible(w) && gtk_widget_get_mapped(w);
}

static void settle(int ms) {
  gint64 end = g_get_monotonic_time() + ms * 1000;
  while (g_get_monotonic_time() < end) {
    while (g_main_context_iteration(NULL, FALSE)) {}
    g_usleep(2000);
  }
}

static GtkWindow *open_state(const char *state) {
  g_autoptr(GError) error = NULL;
  GtkWindow *win = hop_window_new_fixture(app, fixture, state, &error);
  g_assert_no_error(error);
  /* the TV's screen (xvfb has no window manager to make it full screen) */
  gtk_widget_set_visible(GTK_WIDGET(win), FALSE);
  gtk_widget_unrealize(GTK_WIDGET(win));
  gtk_window_set_default_size(win, 1920, 1080);
  gtk_window_present(win);
  settle(600);
  return win;
}

/* HOP_SNAPSHOT_DIR=<dir>: tv-<state>.png for a look */
static void snapshot(GtkWindow *win, const char *state) {
  const char *dir = g_getenv("HOP_SNAPSHOT_DIR");
  if (dir == NULL) return;
  int w = gtk_widget_get_width(GTK_WIDGET(win)), h = gtk_widget_get_height(GTK_WIDGET(win));
  GdkPaintable *p = gtk_widget_paintable_new(GTK_WIDGET(win));
  GtkSnapshot *s = gtk_snapshot_new();
  gdk_paintable_snapshot(p, s, w, h);
  g_autoptr(GskRenderNode) node = gtk_snapshot_free_to_node(s);
  if (node != NULL) {
    g_autoptr(GdkTexture) t = gsk_renderer_render_texture(gtk_native_get_renderer(GTK_NATIVE(win)), node,
                                                          &GRAPHENE_RECT_INIT(0, 0, w, h));
    g_autofree char *path = g_strdup_printf("%s/tv-%s.png", dir, state);
    gdk_texture_save_to_png(t, path);
  }
  g_object_unref(p);
}

static GtkWidget *focus(GtkWindow *win) { return gtk_root_get_focus(GTK_ROOT(win)); }

static gboolean on(GtkWindow *win, const char *item) {
  return luma_tv_action_bar_item_get_on(LUMA_TV_ACTION_BAR_ITEM(find(GTK_WIDGET(win), item)));
}

static void press(GtkWindow *win, guint key) {
  hop_window_tv_key(win, key, TRUE);
  hop_window_tv_key(win, key, FALSE);
}

static void close_window(GtkWindow *win) {
  gtk_window_destroy(win);
  settle(50);
}

/* connected: the picture only, the hint toast; the desktop's bar and the phone's parts never show */
static void test_connected(void) {
  GtkWindow *win = open_state("connected");
  g_assert_false(shown(win, "hop-tv-bar"));
  g_assert_false(shown(win, "hop-bar"));
  g_assert_false(shown(win, "hop-handle"));
  g_assert_false(shown(win, "hop-drawer"));
  GtkWidget *toast = find(GTK_WIDGET(win), "hop-toast");
  g_assert_nonnull(toast);
  g_assert_true(gtk_widget_has_css_class(GTK_WIDGET(win), "lumaui-tv"));
  close_window(win);
}

/* Back brings the bar with the remote on Resume; Back again (or Resume) puts it away */
static void test_back(void) {
  GtkWindow *win = open_state("connected");
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Escape, TRUE));
  hop_window_tv_key(win, GDK_KEY_Escape, FALSE);
  settle(100);
  g_assert_true(shown(win, "hop-tv-bar"));
  g_assert_true(focus(win) == find(GTK_WIDGET(win), "hop-tv-resume"));
  g_assert_true(luma_tv_action_bar_get_transport(LUMA_TV_ACTION_BAR(find(GTK_WIDGET(win), "hop-tv-bar"))));
  g_assert_false(shown(win, "hop-tv-display")); /* one display: no chooser */
  press(win, GDK_KEY_Escape);
  settle(100);
  g_assert_false(shown(win, "hop-tv-bar"));
  press(win, GDK_KEY_Back);
  settle(100);
  g_assert_true(shown(win, "hop-tv-bar"));
  g_assert_true(gtk_widget_activate_action(GTK_WIDGET(win), "win.tv-resume", NULL));
  settle(100);
  g_assert_false(shown(win, "hop-tv-bar"));
  close_window(win);
}

/* the remote's arrows move the pointer: a press nudges it, a held arrow glides; it stays on the remote screen */
static void test_pointer(void) {
  GtkWindow *win = open_state("connected");
  double x0, y0, x, y;
  g_assert_false(hop_window_get_tv_pointer(win, &x0, &y0));
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Right, TRUE));
  hop_window_tv_key(win, GDK_KEY_Right, FALSE);
  g_assert_true(hop_window_get_tv_pointer(win, &x0, &y0));
  GtkWidget *pic = find(GTK_WIDGET(win), "hop-remote");
  int pw = gtk_widget_get_width(pic), ph = gtk_widget_get_height(pic);
  double unit = luma_ui_tv_unit(gtk_widget_get_width(GTK_WIDGET(win)), gtk_widget_get_height(GTK_WIDGET(win)));
  g_assert_cmpfloat(fabs(x0 - (pw / 2.0 + 12 * unit)), <, 0.01);
  g_assert_cmpfloat(fabs(y0 - ph / 2.0), <, 0.01);
  /* held: past the 250 ms hold it glides */
  hop_window_tv_key(win, GDK_KEY_Down, TRUE);
  hop_window_tv_key(win, GDK_KEY_Down, TRUE); /* a repeat moves nothing itself */
  hop_window_get_tv_pointer(win, &x, &y);
  g_assert_cmpfloat(fabs(y - (y0 + 12 * unit)), <, 0.01);
  settle(700);
  hop_window_tv_key(win, GDK_KEY_Down, FALSE);
  hop_window_get_tv_pointer(win, &x, &y);
  g_assert_cmpfloat(y, >, y0 + 12 * unit + 50 * unit);
  g_assert_cmpfloat(x, ==, x0);
  settle(200);
  double y1 = y;
  hop_window_get_tv_pointer(win, &x, &y);
  g_assert_cmpfloat(y, ==, y1); /* released: it stops */
  for (int i = 0; i < 400; i++) press(win, GDK_KEY_Left);
  hop_window_get_tv_pointer(win, &x, &y);
  g_assert_cmpfloat(x, ==, 0);
  /* OK is the button: Hop takes it */
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Return, TRUE));
  hop_window_tv_key(win, GDK_KEY_Return, FALSE);
  close_window(win);
}

/* Special keys grows a row with the remote on its first key; Back folds it (back on Special keys), then Back puts
 * the bar away. Display (two displays) grows the displays, the remote on the one shown. */
static void test_rows(void) {
  GtkWindow *win = open_state("monitor-2"); /* the second display shown, the bar up */
  g_assert_true(shown(win, "hop-tv-bar"));
  g_assert_true(focus(win) == find(GTK_WIDGET(win), "hop-tv-resume"));
  g_assert_true(shown(win, "hop-tv-display"));
  gtk_widget_activate_action(GTK_WIDGET(win), "win.tv-keys", NULL);
  settle(100);
  g_assert_true(shown(win, "hop-tv-keys-row"));
  g_assert_true(on(win, "hop-tv-special-keys"));
  GtkWidget *f = focus(win);
  g_assert_true(LUMA_IS_TV_ACTION_BAR_ITEM(f));
  g_assert_cmpstr(luma_tv_action_bar_item_get_label(LUMA_TV_ACTION_BAR_ITEM(f)), ==, "Ctrl Alt Delete");
  g_assert_cmpstr(gtk_actionable_get_action_name(GTK_ACTIONABLE(f)), ==, "win.key");
  /* the other row replaces it */
  gtk_widget_activate_action(GTK_WIDGET(win), "win.tv-display", NULL);
  settle(100);
  g_assert_null(find(GTK_WIDGET(win), "hop-tv-keys-row"));
  g_assert_true(shown(win, "hop-tv-display-row"));
  g_assert_false(on(win, "hop-tv-special-keys"));
  g_assert_true(on(win, "hop-tv-display"));
  f = focus(win);
  g_assert_cmpstr(luma_tv_action_bar_item_get_label(LUMA_TV_ACTION_BAR_ITEM(f)), ==, "External display");
  g_assert_true(luma_tv_action_bar_item_get_on(LUMA_TV_ACTION_BAR_ITEM(f)));
  /* Back: the row folds, the remote returns to Display, which is no longer on */
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Escape, TRUE));
  settle(100);
  g_assert_null(find(GTK_WIDGET(win), "hop-tv-display-row"));
  g_assert_false(on(win, "hop-tv-display"));
  g_assert_true(focus(win) == find(GTK_WIDGET(win), "hop-tv-display"));
  g_assert_true(shown(win, "hop-tv-bar"));
  press(win, GDK_KEY_Escape);
  settle(100);
  g_assert_false(shown(win, "hop-tv-bar"));
  close_window(win);
}

/* Type: the remote's keys go to the remote (Hop takes none but Back); Back brings the bar */
static void test_type(void) {
  GtkWindow *win = open_state("bar");
  g_assert_true(shown(win, "hop-tv-bar"));
  gtk_widget_activate_action(GTK_WIDGET(win), "win.tv-type", NULL);
  settle(100);
  g_assert_false(shown(win, "hop-tv-bar"));
  g_assert_false(hop_window_tv_key(win, GDK_KEY_Left, TRUE));
  g_assert_false(hop_window_tv_key(win, GDK_KEY_Return, TRUE));
  double x, y;
  g_assert_false(hop_window_get_tv_pointer(win, &x, &y));
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Escape, TRUE));
  settle(100);
  g_assert_true(shown(win, "hop-tv-bar"));
  /* Resume: the remote drives the pointer again */
  gtk_widget_activate_action(GTK_WIDGET(win), "win.tv-resume", NULL);
  g_assert_true(hop_window_tv_key(win, GDK_KEY_Left, TRUE));
  close_window(win);
}

/* the fixture states as the mockup draws them */
static void test_states(void) {
  GtkWindow *win = open_state("connected");
  snapshot(win, "connected");
  close_window(win);
  win = open_state("keys");
  g_assert_true(shown(win, "hop-tv-bar") && shown(win, "hop-tv-keys-row"));
  snapshot(win, "keys");
  close_window(win);
  win = open_state("monitors");
  g_assert_true(shown(win, "hop-tv-display-row"));
  close_window(win);
  win = open_state("fullscreen"); /* a TV is full screen already: the bar */
  g_assert_true(shown(win, "hop-tv-bar"));
  close_window(win);
  win = open_state("lost"); /* not live: no bar, Back is not Hop's */
  g_assert_false(shown(win, "hop-tv-bar"));
  g_assert_false(hop_window_tv_key(win, GDK_KEY_Escape, TRUE));
  g_assert_true(shown(win, "hop-empty"));
  close_window(win);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_set_application_name("Hop");
  if (!gtk_init_check()) return 77;
  adw_init();
  luma_ui_install();
  fixture = g_getenv("LUMA_HOP_VIEWER_FIXTURE");
  if (fixture == NULL || gdk_display_get_default() == NULL) return 77;
  app = gtk_application_new("org.projectluma.Hop.TvTest", G_APPLICATION_NON_UNIQUE);
  g_application_register(G_APPLICATION(app), NULL, NULL);
  g_test_add_func("/hop/tv/connected", test_connected);
  g_test_add_func("/hop/tv/back", test_back);
  g_test_add_func("/hop/tv/pointer", test_pointer);
  g_test_add_func("/hop/tv/rows", test_rows);
  g_test_add_func("/hop/tv/type", test_type);
  g_test_add_func("/hop/tv/states", test_states);
  return g_test_run();
}
