/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-ui.h"

static GtkWidget *find_class(GtkWidget *widget, const char *css) {
  if (gtk_widget_has_css_class(widget, css)) return widget;
  for (GtkWidget *child = gtk_widget_get_first_child(widget); child;
       child = gtk_widget_get_next_sibling(child)) {
    GtkWidget *found = find_class(child, css);
    if (found) return found;
  }
  return NULL;
}
static void settle(void) {
  gint64 until = g_get_monotonic_time() + 100000;
  while (g_get_monotonic_time() < until) {
    while (g_main_context_iteration(NULL, FALSE));
    g_usleep(1000);
  }
}
int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  if (!gtk_init_check()) return 77;
  luma_init();
  const int widths[] = {360, 500, 1024, 1440};
  for (int dark = 0; dark < 2; dark++) {
    adw_style_manager_set_color_scheme(adw_style_manager_get_default(),
        dark ? ADW_COLOR_SCHEME_FORCE_DARK : ADW_COLOR_SCHEME_FORCE_LIGHT);
    for (int compact = 0; compact < 2; compact++) {
      for (guint n = 0; n < G_N_ELEMENTS(widths); n++) {
        GtkWidget *window = gtk_window_new();
        GtkWidget *page = adw_status_page_new();
        GtkWidget *action = gtk_button_new_with_label("Open…");
        gtk_actionable_set_action_name(GTK_ACTIONABLE(action), "win.open");
        adw_status_page_set_icon_name(ADW_STATUS_PAGE(page), "folder-symbolic");
        adw_status_page_set_title(ADW_STATUS_PAGE(page), "This folder is empty");
        adw_status_page_set_description(ADW_STATUS_PAGE(page), "Files you save here appear here.");
        adw_status_page_set_child(ADW_STATUS_PAGE(page), action);
        luma_empty_state_configure(ADW_STATUS_PAGE(page), compact);
        gtk_window_set_child(GTK_WINDOW(window), page);
        gtk_window_set_default_size(GTK_WINDOW(window), widths[n], 500);
        gtk_window_present(GTK_WINDOW(window));
        settle();
        GtkWidget *icon = find_class(page, "icon");
        g_assert_nonnull(icon);
        /* Allocated bounds include CSS padding: actual coloured disc geometry. */
        graphene_rect_t bounds;
        g_assert_true(gtk_widget_compute_bounds(icon, gtk_widget_get_parent(icon), &bounds));
        g_assert_cmpint((int)(bounds.size.width + .5f), ==, compact ? 48 : 84);
        g_assert_cmpint((int)(bounds.size.height + .5f), ==, compact ? 48 : 84);
        g_assert_true(adw_status_page_get_child(ADW_STATUS_PAGE(page)) == action);
        g_assert_cmpstr(gtk_actionable_get_action_name(GTK_ACTIONABLE(action)), ==, "win.open");
        g_assert_cmpint(gtk_widget_get_width(page), <=, widths[n]);
        gtk_widget_set_direction(page, GTK_TEXT_DIR_RTL);
        luma_empty_state_configure(ADW_STATUS_PAGE(page), !compact);
        settle();
        g_assert_true(gtk_widget_compute_bounds(icon, gtk_widget_get_parent(icon), &bounds));
        g_assert_cmpint((int)(bounds.size.width + .5f), ==, compact ? 84 : 48);
        gtk_window_destroy(GTK_WINDOW(window));
      }
    }
  }
  /* inline (lumakit .empty): no disc, a 28 glyph with 4 under it, padding 28 20, text at most 260 wide */
  GtkWidget *window = gtk_window_new();
  GtkWidget *page = adw_status_page_new();
  adw_status_page_set_icon_name(ADW_STATUS_PAGE(page), "folder-symbolic");
  adw_status_page_set_title(ADW_STATUS_PAGE(page), "Connection lost");
  adw_status_page_set_description(ADW_STATUS_PAGE(page),
                                  "Surface Pro 11 stopped answering. It may be asleep, or off the network.");
  luma_empty_state_configure(ADW_STATUS_PAGE(page), TRUE);
  luma_empty_state_configure_inline(ADW_STATUS_PAGE(page));
  g_assert_false(gtk_widget_has_css_class(page, "compact"));
  gtk_widget_set_halign(page, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(page, GTK_ALIGN_CENTER);
  gtk_window_set_child(GTK_WINDOW(window), page);
  gtk_window_set_default_size(GTK_WINDOW(window), 800, 600);
  gtk_window_present(GTK_WINDOW(window));
  settle();
  GtkWidget *icon = find_class(page, "icon");
  graphene_rect_t bounds, title;
  g_assert_true(gtk_widget_compute_bounds(icon, page, &bounds));
  g_assert_cmpint((int)(bounds.size.height + .5f), ==, 28);
  g_assert_cmpint((int)(bounds.origin.y + .5f), ==, 28);
  g_assert_true(gtk_widget_compute_bounds(find_class(page, "title"), page, &title));
  g_assert_cmpint((int)(title.origin.y - (bounds.origin.y + bounds.size.height) + .5f), ==, 4 + 6);
  g_assert_true(gtk_widget_compute_bounds(find_class(page, "description"), page, &bounds));
  g_assert_cmpint((int)bounds.size.width, <=, 260);
  /* on media (a picture, a remote screen's black): the media's inks in either theme; a key keeps its own */
  GtkWidget *plain = luma_text_button_new("Cancel", NULL, "fill");
  adw_status_page_set_child(ADW_STATUS_PAGE(page), plain);
  for (int dark = 0; dark < 2; dark++) {
    adw_style_manager_set_color_scheme(adw_style_manager_get_default(),
        dark ? ADW_COLOR_SCHEME_FORCE_DARK : ADW_COLOR_SCHEME_FORCE_LIGHT);
    luma_empty_state_set_on_media(ADW_STATUS_PAGE(page), TRUE);
    luma_empty_state_configure_inline(ADW_STATUS_PAGE(page)); /* configuring keeps it */
    settle();
    g_assert_true(gtk_widget_has_css_class(page, "on-media"));
    GdkRGBA ink;
    gtk_widget_get_color(find_class(page, "title"), &ink);
    g_assert_cmpfloat_with_epsilon(ink.red, 0xf3 / 255.0, .01);
    g_assert_cmpfloat_with_epsilon(ink.blue, 0xf2 / 255.0, .01);
    gtk_widget_get_color(plain, &ink);
    g_assert_cmpfloat_with_epsilon(ink.red, 0xf3 / 255.0, .01);
    gtk_widget_get_color(find_class(page, "description"), &ink);
    g_assert_cmpfloat_with_epsilon(ink.red, 1, .01);
    g_assert_cmpfloat_with_epsilon(ink.alpha, .55, .01);
    gtk_widget_get_color(find_class(page, "icon"), &ink);
    g_assert_cmpfloat_with_epsilon(ink.alpha, .4, .01);
    gtk_widget_remove_css_class(plain, "fill");
    gtk_widget_add_css_class(plain, "key");
    settle();
    GdkRGBA key_on, key_off;
    gtk_widget_get_color(plain, &key_on);
    luma_empty_state_set_on_media(ADW_STATUS_PAGE(page), FALSE);
    settle();
    gtk_widget_get_color(plain, &key_off);
    g_assert_true(gdk_rgba_equal(&key_on, &key_off));
    luma_empty_state_set_on_media(ADW_STATUS_PAGE(page), TRUE);
    gtk_widget_remove_css_class(plain, "key");
    gtk_widget_add_css_class(plain, "fill");
  }
  /* working: Adw's spinner paintable at 24 with 6 under it */
  AdwSpinnerPaintable *spin = adw_spinner_paintable_new(page);
  adw_status_page_set_paintable(ADW_STATUS_PAGE(page), GDK_PAINTABLE(spin));
  g_object_unref(spin);
  settle();
  g_assert_true(gtk_widget_compute_bounds(find_class(page, "icon"), page, &bounds));
  g_assert_cmpint((int)(bounds.size.height + .5f), ==, 24);
  g_assert_true(gtk_widget_compute_bounds(find_class(page, "title"), page, &title));
  g_assert_cmpint((int)(title.origin.y - (bounds.origin.y + bounds.size.height) + .5f), ==, 6 + 6);
  adw_status_page_set_paintable(ADW_STATUS_PAGE(page), NULL);
  adw_style_manager_set_color_scheme(adw_style_manager_get_default(), ADW_COLOR_SCHEME_FORCE_LIGHT);
  luma_empty_state_set_on_media(ADW_STATUS_PAGE(page), FALSE);
  settle();
  g_assert_false(gtk_widget_has_css_class(page, "on-media"));
  GdkRGBA ink;
  gtk_widget_get_color(find_class(page, "title"), &ink);
  g_assert_cmpfloat(ink.red, <, .5); /* the light theme's ink again */
  luma_empty_state_configure(ADW_STATUS_PAGE(page), FALSE);
  g_assert_false(gtk_widget_has_css_class(page, "inline"));
  gtk_window_destroy(GTK_WINDOW(window));
  return 0;
}
