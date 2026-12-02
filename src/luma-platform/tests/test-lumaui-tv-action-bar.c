/* SPDX-License-Identifier: Apache-2.0 */
/* LumaUI TvActionBar against tv_parts.TvActionBar: the tree, the transport form, the one command, Back,
 * and the bar in a TV frame (its sizes in TV units, the remote's arrows left to right and right to left,
 * Back folding a grown row before the app puts the bar away, a toast above it). */
#include "luma-ui.h"
#include "luma-tv-frame-private.h"
#include "luma-ui-private.h"
#include "luma-ui-tokens-private.h"
#include <adwaita.h>

static void spin(int ms) {
  gint64 until = g_get_monotonic_time() + ms * 1000;
  while (g_get_monotonic_time() < until) {
    while (g_main_context_iteration(NULL, FALSE));
    g_usleep(2000);
  }
}

static GtkWidget *nth(GtkWidget *w, int n) {
  GtkWidget *c = gtk_widget_get_first_child(w);
  while (c != NULL && n-- > 0) c = gtk_widget_get_next_sibling(c);
  return c;
}

static void test_tree(void) {
  GtkWidget *widget = g_object_ref_sink(luma_tv_action_bar_new("Terminal"));
  LumaTvActionBar *bar = LUMA_TV_ACTION_BAR(widget);
  g_assert_true(gtk_widget_has_css_class(widget, "tv-ab") && gtk_widget_has_css_class(widget, "tv-bar"));
  g_assert_false(gtk_widget_has_css_class(widget, "transport"));
  g_assert_false(luma_tv_action_bar_get_transport(bar));
  g_assert_cmpint(gtk_accessible_get_accessible_role(GTK_ACCESSIBLE(widget)), ==, GTK_ACCESSIBLE_ROLE_TOOLBAR);
  gtk_test_accessible_assert_property(GTK_ACCESSIBLE(widget), GTK_ACCESSIBLE_PROPERTY_LABEL, "Terminal");
  g_assert_cmpint(gtk_widget_get_halign(widget), ==, GTK_ALIGN_CENTER);
  g_assert_cmpint(gtk_widget_get_valign(widget), ==, GTK_ALIGN_END);

  GtkWidget *plus = luma_tv_action_bar_add_item(bar, "New session", "plus", NULL, FALSE);
  GtkWidget *divider = luma_tv_action_bar_add_divider(bar);
  GtkWidget *up = luma_tv_action_bar_add_item(bar, NULL, "arrow-up", "Up", FALSE);
  GtkWidget *esc = luma_tv_action_bar_add_item(bar, "esc", NULL, NULL, TRUE);
  g_assert_true(nth(widget, 0) == plus && nth(widget, 1) == divider && nth(widget, 2) == up);
  g_assert_true(LUMA_IS_TV_ACTION_BAR_ITEM(plus) && GTK_IS_ACTIONABLE(plus) && gtk_widget_get_focusable(plus));
  g_assert_cmpstr(gtk_widget_get_css_name(plus), ==, "box");
  g_assert_true(gtk_widget_has_css_class(plus, "tv-ab-item"));
  g_assert_false(gtk_widget_has_css_class(plus, "tv-ab-icon"));
  g_assert_true(gtk_widget_has_css_class(up, "tv-ab-icon"));
  g_assert_true(gtk_widget_has_css_class(esc, "tv-ab-mono"));
  g_assert_cmpint(gtk_accessible_get_accessible_role(GTK_ACCESSIBLE(plus)), ==, GTK_ACCESSIBLE_ROLE_BUTTON);
  gtk_test_accessible_assert_property(GTK_ACCESSIBLE(plus), GTK_ACCESSIBLE_PROPERTY_LABEL, "New session");
  gtk_test_accessible_assert_property(GTK_ACCESSIBLE(up), GTK_ACCESSIBLE_PROPERTY_LABEL, "Up");
  g_assert_cmpstr(luma_tv_action_bar_item_get_label(LUMA_TV_ACTION_BAR_ITEM(plus)), ==, "New session");
  g_assert_cmpstr(luma_tv_action_bar_item_get_label(LUMA_TV_ACTION_BAR_ITEM(up)), ==, "");
  /* the icon-only item: its glyph, and a hidden label */
  GtkWidget *inner = gtk_widget_get_first_child(up);
  g_assert_true(GTK_IS_IMAGE(gtk_widget_get_first_child(inner)));
  g_assert_false(gtk_widget_get_visible(gtk_widget_get_last_child(inner)));
  g_assert_true(gtk_widget_has_css_class(divider, "tv-ab-divider"));
  g_assert_cmpint(gtk_accessible_get_accessible_role(GTK_ACCESSIBLE(divider)), ==, GTK_ACCESSIBLE_ROLE_SEPARATOR);

  GList *items = luma_tv_action_bar_get_items(bar);
  g_assert_cmpint(g_list_length(items), ==, 3);
  g_assert_true(items->data == plus && items->next->data == up);
  g_list_free(items);

  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(plus), TRUE);
  g_assert_true(gtk_widget_has_css_class(plus, "on") && luma_tv_action_bar_item_get_on(LUMA_TV_ACTION_BAR_ITEM(plus)));
  gtk_test_accessible_assert_state(GTK_ACCESSIBLE(plus), GTK_ACCESSIBLE_STATE_PRESSED, GTK_ACCESSIBLE_TRISTATE_TRUE);
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(plus), FALSE);
  g_assert_false(gtk_widget_has_css_class(plus, "on"));
  luma_tv_action_bar_item_set_tv_focus(LUMA_TV_ACTION_BAR_ITEM(up), TRUE);
  g_assert_true(gtk_widget_has_css_class(up, "tv-key"));
  luma_tv_action_bar_item_set_tv_focus(LUMA_TV_ACTION_BAR_ITEM(up), FALSE);
  g_assert_false(gtk_widget_has_css_class(up, "tv-key"));

  /* a single-row bar has no heading and grows nothing */
  g_test_expect_message(G_LOG_DOMAIN, G_LOG_LEVEL_CRITICAL, "*self->transport*");
  g_assert_null(luma_tv_action_bar_grow(bar));
  g_test_assert_expected_messages();
  g_assert_null(luma_tv_action_bar_get_grown(bar));
  g_object_unref(widget);
}

static void test_transport(void) {
  GtkWidget *widget = g_object_ref_sink(luma_tv_action_bar_new_transport("Hop"));
  LumaTvActionBar *bar = LUMA_TV_ACTION_BAR(widget);
  g_assert_true(luma_tv_action_bar_get_transport(bar) && gtk_widget_has_css_class(widget, "transport"));
  g_assert_cmpint(gtk_orientable_get_orientation(GTK_ORIENTABLE(widget)), ==, GTK_ORIENTATION_VERTICAL);
  GtkWidget *top = nth(widget, 0), *acts = nth(widget, 1);
  g_assert_true(gtk_widget_has_css_class(top, "tv-ab-row") && gtk_widget_has_css_class(top, "top"));
  g_assert_true(gtk_widget_has_css_class(acts, "tv-ab-row") && gtk_widget_has_css_class(acts, "acts"));
  g_assert_false(gtk_widget_get_visible(top));

  luma_tv_action_bar_set_heading(bar, "Surface Pro 11", "laptop", "Wi-Fi · 4 ms", NULL);
  g_assert_true(gtk_widget_get_visible(top));
  GtkWidget *lead = nth(top, 0), *title = nth(top, 1), *time = nth(top, 2), *note = nth(top, 3);
  g_assert_true(GTK_IS_IMAGE(lead) && gtk_widget_get_visible(lead));
  g_assert_cmpstr(gtk_image_get_icon_name(GTK_IMAGE(lead)), ==, "lumaui-laptop-symbolic");
  g_assert_cmpstr(gtk_label_get_label(GTK_LABEL(title)), ==, "Surface Pro 11");
  g_assert_true(gtk_widget_has_css_class(title, "tv-ab-title"));
  g_assert_cmpint(gtk_label_get_ellipsize(GTK_LABEL(title)), ==, PANGO_ELLIPSIZE_END);
  g_assert_true(gtk_widget_get_visible(time) && gtk_widget_has_css_class(time, "tv-ab-time"));
  g_assert_false(gtk_widget_get_visible(note));
  g_assert_true(gtk_widget_has_css_class(note, "tv-ab-note"));
  luma_tv_action_bar_set_heading(bar, NULL, NULL, NULL, NULL);
  g_assert_false(gtk_widget_get_visible(top) || gtk_widget_get_visible(lead));

  GtkWidget *resume = luma_tv_action_bar_add_item(bar, "Resume", "play", NULL, FALSE);
  GtkWidget *keys = luma_tv_action_bar_add_item(bar, "Special keys", "keyboard", NULL, FALSE);
  g_assert_true(gtk_widget_get_parent(resume) == acts && gtk_widget_get_parent(keys) == acts);
  GtkWidget *row = luma_tv_action_bar_grow(bar);
  g_assert_true(gtk_widget_has_css_class(row, "acts") && gtk_widget_has_css_class(row, "grown"));
  g_assert_true(luma_tv_action_bar_get_grown(bar) == row);
  GtkWidget *cad = luma_tv_action_bar_add_item(bar, "Ctrl Alt Delete", NULL, NULL, FALSE);
  g_assert_true(gtk_widget_get_parent(cad) == row);
  GList *items = luma_tv_action_bar_get_items(bar);
  g_assert_cmpint(g_list_length(items), ==, 3);
  g_assert_true(g_list_last(items)->data == cad);
  g_list_free(items);

  /* Back folds the grown row first, then it is the app's */
  g_assert_true(luma_tv_action_bar_back(bar));
  g_assert_null(luma_tv_action_bar_get_grown(bar));
  g_assert_true(nth(widget, 2) == NULL);
  g_assert_false(luma_tv_action_bar_back(bar));
  g_object_unref(widget);
}

static int back_count;
static gboolean on_back(LumaTvActionBar *bar, gpointer data) {
  (void)bar; (void)data;
  back_count++;
  return TRUE;
}

static int go_count;
static void go(GSimpleAction *action, GVariant *param, gpointer data) {
  (void)action; (void)data;
  g_assert_cmpstr(g_variant_get_string(param, NULL), ==, "resume");
  go_count++;
}

static void test_command(void) {
  GtkWidget *window = gtk_window_new();
  GtkWidget *widget = luma_tv_action_bar_new(NULL);
  gtk_window_set_child(GTK_WINDOW(window), widget);
  LumaTvActionBar *bar = LUMA_TV_ACTION_BAR(widget);
  GSimpleActionGroup *group = g_simple_action_group_new();
  GSimpleAction *action = g_simple_action_new("go", G_VARIANT_TYPE_STRING);
  g_signal_connect(action, "activate", G_CALLBACK(go), NULL);
  g_action_map_add_action(G_ACTION_MAP(group), G_ACTION(action));
  gtk_widget_insert_action_group(window, "test", G_ACTION_GROUP(group));
  GtkWidget *item = luma_tv_action_bar_add_item(bar, "Resume", "play", NULL, FALSE);
  gtk_actionable_set_action_name(GTK_ACTIONABLE(item), "test.go");
  gtk_actionable_set_action_target_value(GTK_ACTIONABLE(item), g_variant_new_string("resume"));
  g_assert_cmpstr(gtk_actionable_get_action_name(GTK_ACTIONABLE(item)), ==, "test.go");
  g_assert_true(gtk_widget_activate(item));
  g_assert_cmpint(go_count, ==, 1);
  gtk_widget_set_sensitive(item, FALSE);
  gtk_widget_activate(item);
  g_assert_cmpint(go_count, ==, 1);
  /* Back with nothing grown: the app's handler */
  g_signal_connect(bar, "back", G_CALLBACK(on_back), NULL);
  g_assert_true(luma_tv_action_bar_back(bar));
  g_assert_cmpint(back_count, ==, 1);
  gtk_window_destroy(GTK_WINDOW(window));
  g_object_unref(action);
  g_object_unref(group);
}

static GtkWidget *hop_bar(LumaTvActionBar **bar, GtkWidget **resume, GtkWidget **keys) {
  GtkWidget *widget = luma_tv_action_bar_new_transport("Hop");
  *bar = LUMA_TV_ACTION_BAR(widget);
  luma_tv_action_bar_set_heading(*bar, "Surface Pro 11", "laptop", "Wi-Fi · 4 ms", NULL);
  *resume = luma_tv_action_bar_add_item(*bar, "Resume", "play", NULL, FALSE);
  *keys = luma_tv_action_bar_add_item(*bar, "Special keys", "keyboard", NULL, FALSE);
  luma_tv_action_bar_add_item(*bar, "Disconnect", "x", NULL, FALSE);
  g_signal_connect(*bar, "back", G_CALLBACK(on_back), NULL);
  return widget;
}

static GtkWidget *page_with(GtkWidget *bar) {
  GtkWidget *island = luma_island_new(GTK_ORIENTATION_VERTICAL);
  GtkWidget *overlay = gtk_overlay_new();
  gtk_widget_set_vexpand(overlay, TRUE);
  gtk_overlay_set_child(GTK_OVERLAY(overlay), gtk_label_new("the remote screen"));
  gtk_overlay_add_overlay(GTK_OVERLAY(overlay), bar);
  gtk_box_append(GTK_BOX(island), overlay);
  return island;
}

static AdwApplication *tv_app(void) {
  g_setenv("LUMA_POSTURE", "tv", TRUE);
  static AdwApplication *app;
  if (app == NULL) {
    app = adw_application_new("org.projectluma.tests.TvActionBar", G_APPLICATION_NON_UNIQUE);
    g_assert_true(g_application_register(G_APPLICATION(app), NULL, NULL));
  }
  return app;
}

/* A full-screen window on a TV (Hop's shape: no sidebar, so no TV frame): the bar styles itself. */
static void test_tv_fullscreen(void) {
  AdwApplication *app = tv_app(); /* LUMA_POSTURE=tv before the context reads it */
  GtkWidget *window = luma_application_window_new(GTK_APPLICATION(app), luma_context_new_from_environment());
  gtk_window_set_default_size(GTK_WINDOW(window), 1280, 720);
  LumaTvActionBar *bar;
  GtkWidget *resume, *keys;
  GtkWidget *widget = hop_bar(&bar, &resume, &keys);
  luma_application_window_set_frame(LUMA_APPLICATION_WINDOW(window), NULL, page_with(widget));
  gtk_window_present(GTK_WINDOW(window));
  spin(600);
  g_assert_true(gtk_widget_has_css_class(window, "lumaui-tv"));
  double unit = luma_tv_fade_unit(widget);
  g_assert_cmpfloat(unit, >, 0);

  /* its sizes are the tokens in TV units, pinned to the bottom safe line */
  int min, nat;
  gtk_widget_measure(resume, GTK_ORIENTATION_VERTICAL, -1, &min, &nat, NULL, NULL);
  g_assert_cmpint(abs(min - (int)(LUMA_UI_TV_ACTION_BAR_ITEM_HEIGHT * unit + 0.5)), <=, 1);
  gtk_widget_measure(widget, GTK_ORIENTATION_HORIZONTAL, -1, &min, &nat, NULL, NULL);
  g_assert_cmpint(min, >=, (int)(960 * unit) - 1);
  g_assert_cmpint(abs(gtk_widget_get_margin_bottom(widget) - (int)(LUMA_UI_TV_ACTION_BAR_BOTTOM * unit + 0.5)), <=, 1);
  /* a toast rises above the bar */
  g_assert_cmpint(luma_tv_action_bar_toast_bottom(window), >, (int)(LUMA_UI_TV_ACTION_BAR_HEIGHT * unit));
  /* no frame: the window is a full-screen activity, its island edge to edge on black, the toast the TV's */
  g_assert_true(gtk_widget_has_css_class(window, "lumaui-tv-frameless"));
  GtkWidget *island = gtk_widget_get_ancestor(widget, LUMA_TYPE_ISLAND);
  g_assert_cmpint(gtk_widget_get_width(island), ==, gtk_widget_get_width(window));
  LumaToast *toast = luma_toast_show(gtk_widget_get_parent(widget), "Back opens Hop’s bar", "remote");
  g_assert_nonnull(toast);
  spin(100);
  gtk_widget_measure(GTK_WIDGET(toast), GTK_ORIENTATION_VERTICAL, -1, &min, &nat, NULL, NULL);
  g_assert_cmpint(min, >=, (int)(76 * unit) - 1);
  luma_toast_dismiss(toast);

  /* the remote's arrows (GTK's directional focus): left to right */
  g_assert_true(gtk_widget_grab_focus(resume));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == resume);
  g_assert_true(gtk_widget_child_focus(window, GTK_DIR_RIGHT));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == keys);
  /* Special keys grows a row; Back folds it and returns to Special keys, then the app puts the bar away */
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(keys), TRUE);
  luma_tv_action_bar_grow(bar);
  GtkWidget *cad = luma_tv_action_bar_add_item(bar, "Ctrl Alt Delete", NULL, NULL, FALSE);
  spin(100);
  g_assert_true(gtk_widget_child_focus(window, GTK_DIR_DOWN));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == cad);
  back_count = 0;
  g_assert_true(luma_tv_action_bar_back(bar));
  g_assert_null(luma_tv_action_bar_get_grown(bar));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == keys);
  g_assert_cmpint(back_count, ==, 0);
  g_assert_true(luma_tv_action_bar_back(bar));
  g_assert_cmpint(back_count, ==, 1);

  /* right to left: the first item is drawn on the right, and Left moves on to the next */
  gtk_widget_set_default_direction(GTK_TEXT_DIR_RTL); /* a right-to-left language, as the person's locale sets it */
  spin(100);
  graphene_rect_t a, b;
  g_assert_true(gtk_widget_compute_bounds(resume, window, &a) && gtk_widget_compute_bounds(keys, window, &b));
  g_assert_cmpfloat(a.origin.x, >, b.origin.x);
  gtk_widget_grab_focus(resume);
  g_assert_true(gtk_widget_child_focus(window, GTK_DIR_LEFT));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == keys);
  gtk_widget_set_default_direction(GTK_TEXT_DIR_LTR);

  g_object_ref(window);
  gtk_window_destroy(GTK_WINDOW(window));
  spin(100);
  g_assert_cmpint(luma_tv_action_bar_toast_bottom(window), ==, 0);
  g_object_unref(window);
}

/* In a TV frame (a window with a sidebar): Back with the remote in the bar is the bar's first. */
static void test_tv_frame(void) {
  AdwApplication *app = tv_app(); /* LUMA_POSTURE=tv before the context reads it */
  GtkWidget *window = luma_application_window_new(GTK_APPLICATION(app), luma_context_new_from_environment());
  gtk_window_set_default_size(GTK_WINDOW(window), 1280, 720);
  GtkWidget *sidebar = luma_navigation_sidebar_new(NULL, NULL);
  GtkWidget *row = gtk_list_box_row_new();
  gtk_list_box_row_set_child(GTK_LIST_BOX_ROW(row), gtk_label_new("Screens"));
  luma_navigation_sidebar_append_row(LUMA_NAVIGATION_SIDEBAR(sidebar), GTK_LIST_BOX_ROW(row));
  LumaTvActionBar *bar;
  GtkWidget *resume, *keys;
  GtkWidget *widget = hop_bar(&bar, &resume, &keys);
  luma_application_window_set_frame(LUMA_APPLICATION_WINDOW(window), sidebar, page_with(widget));
  gtk_window_present(GTK_WINDOW(window));
  spin(600);
  g_assert_true(luma_tv_frame_is_active(GTK_WINDOW(window)));
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(keys), TRUE);
  luma_tv_action_bar_grow(bar);
  GtkWidget *cad = luma_tv_action_bar_add_item(bar, "Ctrl Alt Delete", NULL, NULL, FALSE);
  spin(100);
  gtk_widget_grab_focus(cad);
  back_count = 0;
  g_assert_true(luma_tv_frame_key(GTK_WINDOW(window), GDK_KEY_Escape));
  g_assert_null(luma_tv_action_bar_get_grown(bar));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == keys);
  g_assert_cmpint(back_count, ==, 0);
  g_assert_true(luma_tv_frame_key(GTK_WINDOW(window), GDK_KEY_Escape));
  g_assert_cmpint(back_count, ==, 1);
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == keys); /* the app's handler took Back: the page stays */
  gtk_window_destroy(GTK_WINDOW(window));
  spin(100);
}

int main(int argc, char **argv) {
  gtk_test_init(&argc, &argv, NULL);
  luma_init();
  g_test_add_func("/tv-action-bar/tree", test_tree);
  g_test_add_func("/tv-action-bar/transport", test_transport);
  g_test_add_func("/tv-action-bar/command", test_command);
  g_test_add_func("/tv-action-bar/tv-fullscreen", test_tv_fullscreen);
  g_test_add_func("/tv-action-bar/tv-frame", test_tv_frame);
  return g_test_run();
}
