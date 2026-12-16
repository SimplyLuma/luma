/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-ui.h"
#include "luma-menu-drawer.h"

#include <math.h>

static gboolean stop(gpointer data) {
  *(gboolean *)data = TRUE;
  return G_SOURCE_REMOVE;
}
static void spin(void) {
  gboolean done = FALSE;
  g_timeout_add(300, stop, &done);
  while (!done)
    g_main_context_iteration(NULL, TRUE);
}

static GtkWidget *find_class(GtkWidget *widget, const char *css) {
  if (gtk_widget_has_css_class(widget, css))
    return widget;
  for (GtkWidget *child = gtk_widget_get_first_child(widget); child; child = gtk_widget_get_next_sibling(child)) {
    GtkWidget *found = find_class(child, css);
    if (found)
      return found;
  }
  return NULL;
}

static int count_class(GtkWidget *widget, const char *css) {
  int n = gtk_widget_has_css_class(widget, css) ? 1 : 0;
  for (GtkWidget *child = gtk_widget_get_first_child(widget); child; child = gtk_widget_get_next_sibling(child))
    n += count_class(child, css);
  return n;
}

static GtkWidget *row_labelled(GtkWidget *root, const char *text) {
  if (GTK_IS_BUTTON(root)) {
    GtkWidget *label = find_class(root, "lumaui-menu-label");
    if (label == NULL)
      for (GtkWidget *c = gtk_widget_get_first_child(gtk_button_get_child(GTK_BUTTON(root))); c;
           c = gtk_widget_get_next_sibling(c))
        if (GTK_IS_LABEL(c))
          label = c;
    if (label != NULL && g_strcmp0(gtk_label_get_label(GTK_LABEL(label)), text) == 0)
      return root;
  }
  for (GtkWidget *child = gtk_widget_get_first_child(root); child; child = gtk_widget_get_next_sibling(child)) {
    GtkWidget *found = row_labelled(child, text);
    if (found)
      return found;
  }
  return NULL;
}

static char *last_sort;
static void sort_activated(GtkWidget *widget G_GNUC_UNUSED, const char *name G_GNUC_UNUSED, GVariant *param) {
  g_free(last_sort);
  last_sort = g_variant_dup_string(param, NULL);
}

static void count(gpointer instance G_GNUC_UNUSED, gpointer data) { (*(int *)data)++; }

static GtkWidget *window_with(GtkWidget *child, int width) {
  GtkWidget *window = gtk_window_new();
  gtk_window_set_default_size(GTK_WINDOW(window), width, 700);
  gtk_window_set_child(GTK_WINDOW(window), child);
  luma_layer_host_install(GTK_WINDOW(window));
  gtk_window_present(GTK_WINDOW(window));
  spin();
  return window;
}

static GMenuModel *model(void) {
  GMenu *menu = g_menu_new();
  GMenu *sort = g_menu_new();
  g_menu_append(sort, "By _Name", "anchor.sort::name");
  g_menu_append(sort, "By Date", "anchor.sort::date");
  g_menu_append_section(menu, "Sort", G_MENU_MODEL(sort));
  GMenu *sub = g_menu_new();
  g_menu_append(sub, "Everyone", "anchor.sort::everyone");
  g_menu_append_submenu(menu, "Share", G_MENU_MODEL(sub));
  g_object_unref(sort);
  g_object_unref(sub);
  return G_MENU_MODEL(menu);
}

/* A button class with an "anchor.sort" action, so rows activate on @where. */
static GType anchor_button_get_type(void);
typedef GtkButton AnchorButton;
typedef GtkButtonClass AnchorButtonClass;
G_DEFINE_TYPE(AnchorButton, anchor_button, GTK_TYPE_BUTTON)
static int flips;
static void flip_activated(GtkWidget *widget G_GNUC_UNUSED, const char *name G_GNUC_UNUSED,
                           GVariant *param G_GNUC_UNUSED) {
  flips++;
}
static void anchor_button_class_init(AnchorButtonClass *klass) {
  gtk_widget_class_install_action(GTK_WIDGET_CLASS(klass), "anchor.sort", "s",
                                  (GtkWidgetActionActivateFunc)sort_activated);
  gtk_widget_class_install_action(GTK_WIDGET_CLASS(klass), "anchor.flip", NULL,
                                  (GtkWidgetActionActivateFunc)flip_activated);
}
static void anchor_button_init(AnchorButton *self G_GNUC_UNUSED) {}

static void test_model(void) {
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "More", NULL);
  GtkWidget *window = window_with(button, 1000);
  g_autoptr(GMenuModel) menu = model();
  int closed = 0;
  LumaMenuDrawer *drawer = luma_menu_drawer_present_model(button, menu, "View");
  g_assert_nonnull(drawer);
  g_signal_connect(drawer, "closed", G_CALLBACK(count), &closed);
  LumaModalHandle *handle = luma_layer_host_get_modal(luma_layer_host_window_host(button));
  g_assert_true(luma_modal_handle_get_is_drawer(handle));
  g_assert_true(gtk_widget_has_css_class(GTK_WIDGET(drawer), "lumaui-menu-drawer"));
  g_assert_nonnull(find_class(GTK_WIDGET(drawer), "lumaui-drawer-handle"));
  g_assert_cmpint(count_class(GTK_WIDGET(drawer), "lumaui-menu-heading"), ==, 2); /* View, Sort */
  g_assert_cmpint(count_class(GTK_WIDGET(drawer), "lumaui-menu-separator"), ==, 0);
  g_assert_cmpint(count_class(GTK_WIDGET(drawer), "lumaui-menu-row"), ==, 3);
  g_assert_cmpint(count_class(GTK_WIDGET(drawer), "lumaui-menu-chevron"), ==, 1);
  spin();

  /* A submenu is a second page with a Back row. */
  GtkWidget *share = row_labelled(GTK_WIDGET(drawer), "Share");
  g_assert_nonnull(share);
  g_signal_emit_by_name(share, "clicked");
  spin();
  GtkWidget *back = find_class(GTK_WIDGET(drawer), "back");
  g_assert_nonnull(back);
  g_signal_emit_by_name(back, "clicked");
  spin();
  spin();
  g_assert_null(find_class(GTK_WIDGET(drawer), "back"));

  GtkWidget *name = row_labelled(GTK_WIDGET(drawer), "By Name");
  g_assert_nonnull(name);
  g_signal_emit_by_name(name, "clicked");
  g_assert_cmpint(closed, ==, 1);
  g_assert_null(luma_layer_host_get_modal(luma_layer_host_window_host(button)));
  spin();
  g_assert_cmpstr(last_sort, ==, "name");

  /* Cancel and close emit closed once. */
  closed = 0;
  drawer = luma_menu_drawer_present_model(button, menu, NULL);
  g_signal_connect(drawer, "closed", G_CALLBACK(count), &closed);
  luma_modal_handle_cancel(luma_layer_host_get_modal(luma_layer_host_window_host(button)));
  g_assert_cmpint(closed, ==, 1);
  spin();
  closed = 0;
  drawer = luma_menu_drawer_present_model(button, menu, NULL);
  g_signal_connect(drawer, "closed", G_CALLBACK(count), &closed);
  luma_menu_drawer_close(drawer);
  luma_menu_drawer_close(drawer);
  g_assert_cmpint(closed, ==, 1);
  spin();
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_floating(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Open in", "halign", GTK_ALIGN_END, NULL);
  gtk_box_append(GTK_BOX(box), button);
  GtkWidget *window = window_with(box, 1000);
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Open in"));
  luma_floating_menu_add_heading(LUMA_FLOATING_MENU(menu), "Apps");
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Text Editor", "file-text", NULL, "Default",
                              "anchor.sort::text", TRUE);
  luma_floating_menu_add_separator(LUMA_FLOATING_MENU(menu));
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Files", "folder", NULL, NULL, "anchor.sort::files", FALSE);
  luma_floating_menu_add_rich_item(LUMA_FLOATING_MENU(menu), "SUM", NULL, NULL, "(values)",
                                   "Adds numbers", "anchor.sort::sum", FALSE);
  g_assert_true(gtk_widget_has_css_class(menu, "lumaui-menu"));
  g_assert_cmpint(count_class(menu, "lumaui-menu-item"), ==, 3);
  g_assert_cmpint(count_class(menu, "lumaui-menu-description"), ==, 1);
  g_assert_nonnull(find_class(menu, "rich"));
  g_assert_cmpint(count_class(menu, "on"), ==, 1);
  g_assert_false(gtk_widget_get_visible(find_class(menu, "lumaui-drawer-handle")));
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));

  LumaLayerHost *host = luma_layer_host_window_host(button);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_true(gtk_widget_get_parent(menu) == GTK_WIDGET(host));
  g_assert_cmpint(gtk_widget_get_halign(menu), ==, GTK_ALIGN_START);
  g_assert_cmpint(gtk_widget_get_margin_top(menu), >, 0);
  g_assert_true(gtk_widget_has_css_class(menu, "below"));
  g_assert_true(gtk_widget_has_css_class(button, "open")); /* the control it drops from shows it open */
  spin();
  g_assert_true(gtk_widget_has_css_class(menu, "shown"));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_null(gtk_widget_get_parent(menu));
  g_assert_false(gtk_widget_has_css_class(button, "open"));

  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  GtkWidget *files = row_labelled(menu, "Files");
  g_signal_emit_by_name(files, "clicked");
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_cmpstr(last_sort, ==, "files");
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* A menu from a control on a floating bar drops 8 from the bar's edge, not the control's (lumakit .fbar). */
static void test_floating_bar(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *bar = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(bar, "lumaui-ac-bar");
  gtk_widget_set_halign(bar, GTK_ALIGN_CENTER);
  gtk_widget_set_margin_top(bar, 16);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Keys", "valign", GTK_ALIGN_CENTER,
                                   "margin-top", 4, "margin-bottom", 4, NULL);
  gtk_box_append(GTK_BOX(bar), button);
  gtk_box_append(GTK_BOX(box), bar);
  GtkWidget *window = window_with(box, 1000);
  spin();
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Keys"));
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Files", "folder", NULL, NULL, "anchor.sort::files", FALSE);
  luma_floating_menu_set_align(LUMA_FLOATING_MENU(menu), LUMA_FLOAT_ALIGN_START);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  LumaLayerHost *host = luma_layer_host_window_host(button);
  graphene_rect_t b, k;
  g_assert_true(gtk_widget_compute_bounds(bar, GTK_WIDGET(host), &b));
  g_assert_true(gtk_widget_compute_bounds(button, GTK_WIDGET(host), &k));
  g_assert_cmpfloat(k.origin.y + k.size.height, <, b.origin.y + b.size.height);
  g_assert_cmpint(gtk_widget_get_margin_top(menu), ==, (int)(b.origin.y + b.size.height + 0.5) + 8);
  g_assert_cmpint(gtk_widget_get_margin_start(menu), ==, (int)(k.origin.x + 0.5));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* Settings' metered picker (v70 .cfpop): 36 px rows, the chosen one ending in a check, 200 wide at least. */
static void test_picker(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Automatic", "halign", GTK_ALIGN_END, NULL);
  gtk_box_append(GTK_BOX(box), button);
  GtkWidget *window = window_with(box, 1000);
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Metered connection"));
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Automatic", NULL, NULL, NULL, NULL, TRUE);
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Yes", NULL, NULL, NULL, NULL, FALSE);
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "No", NULL, NULL, NULL, NULL, FALSE);
  luma_floating_menu_set_picker(LUMA_FLOATING_MENU(menu), TRUE);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  spin();
  GtkWidget *chosen = row_labelled(menu, "Automatic");
  GtkWidget *other = row_labelled(menu, "Yes");
  g_assert_cmpint(gtk_widget_get_height(chosen) + 10, ==, 36); /* its content, less the 5 px padding */
  g_assert_true(gtk_widget_get_visible(find_class(chosen, "lumaui-menu-check")));
  g_assert_false(gtk_widget_get_visible(find_class(other, "lumaui-menu-check")));
  g_assert_cmpint(gtk_widget_get_width(menu) + 12, >=, 200);
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* a choice of rich rows in an ordinary menu (Hop's displays; lumakit .mi > span > small, .mi.on .ck): the glyph,
 * the two lines beside it, the chosen row's check at its end in accent ink; 44 tall at least with the padding */
static void test_rich_check_chosen(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Display", "halign", GTK_ALIGN_END, NULL);
  gtk_box_append(GTK_BOX(box), button);
  GtkWidget *window = window_with(box, 1000);
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Display"));
  luma_floating_menu_add_heading(LUMA_FLOATING_MENU(menu), "Show");
  luma_floating_menu_add_rich_item(LUMA_FLOATING_MENU(menu), "Built-in display", "monitor", NULL, NULL, "2880 × 1920",
                                   NULL, TRUE);
  luma_floating_menu_add_rich_item(LUMA_FLOATING_MENU(menu), "External display", "monitor", NULL, NULL, "1920 × 1080",
                                   NULL, FALSE);
  luma_floating_menu_set_check_chosen(LUMA_FLOATING_MENU(menu), TRUE);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  spin();
  g_assert_false(gtk_widget_has_css_class(menu, "picker")); /* its own width and place */
  GtkWidget *chosen = find_class(menu, "on");
  g_assert_nonnull(chosen);
  g_assert_true(gtk_widget_has_css_class(chosen, "rich"));
  GtkWidget *line = gtk_button_get_child(GTK_BUTTON(chosen));
  GtkWidget *glyph = gtk_widget_get_first_child(line);
  GtkWidget *check = find_class(chosen, "lumaui-menu-check");
  GtkWidget *detail = find_class(chosen, "lumaui-menu-description");
  g_assert_true(GTK_IS_IMAGE(glyph));
  g_assert_true(gtk_widget_get_parent(check) == line); /* the row's end, not under the words */
  g_assert_true(gtk_widget_get_last_child(line) == check);
  g_assert_true(gtk_widget_get_visible(check));
  g_assert_true(gtk_widget_has_css_class(check, "chosen"));
  graphene_rect_t g, d, c;
  g_assert_true(gtk_widget_compute_bounds(glyph, chosen, &g));
  g_assert_true(gtk_widget_compute_bounds(detail, chosen, &d));
  g_assert_true(gtk_widget_compute_bounds(check, chosen, &c));
  g_assert_cmpfloat(d.origin.x, >=, g.origin.x + g.size.width); /* the second line beside the glyph */
  g_assert_cmpfloat(c.origin.x, >=, d.origin.x + d.size.width);
  /* at least 44 with the 5 px padding (GTK's height is the content box); the two lines decide above that */
  g_assert_cmpint(gtk_widget_get_height(chosen), >=, 34);
  GtkWidget *col = gtk_widget_get_next_sibling(glyph);
  g_assert_cmpint(gtk_widget_get_height(chosen), ==, MAX(34, gtk_widget_get_height(col)));
  GtkWidget *other = gtk_widget_get_next_sibling(chosen);
  g_assert_false(gtk_widget_get_visible(find_class(other, "lumaui-menu-check")));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_floating_phone(void) {
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Open in", NULL);
  GtkWidget *window = window_with(button, 400);
  if (gtk_widget_get_width(window) > 639) {
    g_test_skip("the display did not give a phone-width window");
    gtk_window_destroy(GTK_WINDOW(window));
    return;
  }
  /* Not kept: the open menu keeps itself alive, and goes when it closes. */
  GtkWidget *menu = luma_floating_menu_new(NULL);
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Photos", "image", NULL, NULL, "anchor.sort::photos", FALSE);
  g_object_add_weak_pointer(G_OBJECT(menu), (gpointer *)&menu);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_null(gtk_widget_get_parent(menu));
  LumaModalHandle *handle = luma_layer_host_get_modal(luma_layer_host_window_host(button));
  GtkWidget *card = luma_modal_handle_get_card(handle);
  g_assert_true(LUMA_IS_MENU_DRAWER(card));
  g_signal_emit_by_name(row_labelled(card, "Photos"), "clicked");
  g_assert_null(menu);
  spin();
  g_assert_cmpstr(last_sort, ==, "photos");
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_custom_child(void) {
  GtkWidget *anchor = gtk_button_new_with_label("Layouts");
  GtkWidget *window = window_with(anchor, 390);
  GtkWidget *grid = gtk_grid_new();
  GtkWidget *tile = gtk_button_new_with_label("Photo");
  gtk_grid_attach(GTK_GRID(grid), tile, 0, 0, 1, 1);
  LumaMenuDrawer *drawer = luma_menu_drawer_present_child(anchor, grid, NULL);
  g_assert_nonnull(drawer);
  g_assert_true(gtk_widget_is_ancestor(grid, GTK_WIDGET(drawer)));
  g_assert_true(gtk_widget_is_ancestor(tile, GTK_WIDGET(drawer)));
  int closed = 0;
  g_signal_connect(drawer, "closed", G_CALLBACK(count), &closed);
  luma_menu_drawer_close(drawer);
  g_assert_cmpint(closed, ==, 1);
  spin();
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_grown_menu(void) {
  GtkWidget *button=gtk_button_new_with_label("Open");
  GtkWidget *window=window_with(button,400);
  LumaActionCenter *center=LUMA_ACTION_CENTER(luma_action_center_new(NULL));
  luma_action_center_attach(center,button);
  LumaBarItem *item=luma_bar_item_new_action("plus","Add",NULL);
  luma_action_center_show_bar(center,&item,1,NULL);
  spin();
  LumaFloatingMenu *menu=LUMA_FLOATING_MENU(g_object_ref_sink(luma_floating_menu_new(NULL)));
  luma_floating_menu_add_item(menu,"Choice",NULL,NULL,NULL,NULL,FALSE);
  luma_floating_menu_popup(menu,button);
  g_assert_true(luma_floating_menu_get_is_open(menu));
  g_assert_cmpstr(luma_action_center_get_grown(center),==,"menu");
  luma_floating_menu_close(menu);
  g_assert_false(luma_floating_menu_get_is_open(menu));
  g_assert_null(luma_action_center_get_grown(center));
  luma_floating_menu_popup(menu,button);
  luma_action_center_fold(center);
  g_assert_false(luma_floating_menu_get_is_open(menu));
  luma_floating_menu_popup(menu,button);
  gtk_window_destroy(GTK_WINDOW(window));
  g_object_unref(menu);
  g_object_unref(item);
}

static gboolean menu_key(GtkWidget *window, guint keyval) {
  /* The open menu's keys: the newest capture-phase key controller on its window. */
  g_autoptr(GListModel) controllers = gtk_widget_observe_controllers(window);
  GtkEventController *keys = NULL;
  for (guint i = 0; i < g_list_model_get_n_items(controllers); i++) {
    g_autoptr(GObject) controller = g_list_model_get_item(controllers, i);
    if (keys == NULL && GTK_IS_EVENT_CONTROLLER_KEY(controller) &&
        gtk_event_controller_get_propagation_phase(GTK_EVENT_CONTROLLER(controller)) == GTK_PHASE_CAPTURE)
      keys = GTK_EVENT_CONTROLLER(controller);
  }
  g_assert_nonnull(keys);
  gboolean handled = FALSE;
  g_signal_emit_by_name(keys, "key-pressed", keyval, 0, 0, &handled);
  return handled;
}

static void bounds_in(GtkWidget *widget, GtkWidget *host, graphene_rect_t *out) {
  g_assert_true(gtk_widget_compute_bounds(widget, host, out));
}

/* A long menu in a short window stays inside it and scrolls (FloatingMenu._present, float_at's clamp);
 * its search field narrows the rows, Down steps over the hidden ones and Enter takes the first match. */
static void test_long_search(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *spacer = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_size_request(spacer, -1, 120);
  gtk_box_append(GTK_BOX(box), spacer);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Add a layout", "halign", GTK_ALIGN_START, NULL);
  gtk_box_append(GTK_BOX(box), button);
  GtkWidget *window = gtk_window_new();
  gtk_window_set_default_size(GTK_WINDOW(window), 600, 360);
  gtk_window_set_child(GTK_WINDOW(window), box);
  luma_layer_host_install(GTK_WINDOW(window));
  gtk_window_present(GTK_WINDOW(window));
  spin();
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Add a layout"));
  luma_floating_menu_set_search(LUMA_FLOATING_MENU(menu), "Search layouts");
  for (int i = 0; i < 60; i++) {
    g_autofree char *label = g_strdup_printf("Layout %02d", i);
    g_autofree char *action = g_strdup_printf("anchor.sort::l%02d", i);
    luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), label, NULL, NULL, NULL, action, FALSE);
  }
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Español", NULL, NULL, NULL, "anchor.sort::es", FALSE);
  LumaLayerHost *host = luma_layer_host_window_host(button);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  spin();
  int hh = gtk_widget_get_height(GTK_WIDGET(host));
  g_assert_cmpint(hh, >, 0);
  graphene_rect_t r;
  bounds_in(menu, GTK_WIDGET(host), &r);
  g_assert_cmpfloat(r.origin.y, >=, 0);
  g_assert_cmpfloat(r.origin.y + r.size.height, <=, hh); /* never past the window's edge */
  GtkWidget *scroll = gtk_widget_get_ancestor(row_labelled(menu, "Layout 59"), GTK_TYPE_SCROLLED_WINDOW);
  g_assert_nonnull(scroll);
  g_assert_true(gtk_widget_is_ancestor(scroll, menu));
  GtkWidget *search = find_class(menu, "lumaui-menu-search");
  g_assert_nonnull(search);
  g_assert_false(gtk_widget_is_ancestor(search, scroll)); /* the field stays over the rows */
  g_assert_true(gtk_widget_is_ancestor(gtk_root_get_focus(GTK_ROOT(window)), search) || gtk_root_get_focus(GTK_ROOT(window)) == search);

  gtk_editable_set_text(GTK_EDITABLE(search), "layout 4");
  g_signal_emit_by_name(search, "search-changed");
  g_assert_false(gtk_widget_get_visible(row_labelled(menu, "Layout 03")));
  g_assert_true(gtk_widget_get_visible(row_labelled(menu, "Layout 41")));
  g_assert_false(gtk_widget_get_visible(find_class(menu, "lumaui-menu-no-match")));
  g_assert_false(gtk_widget_get_visible(row_labelled(menu, "Layout 04"))); /* words start with the query */
  g_assert_true(menu_key(window, GDK_KEY_Down));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == row_labelled(menu, "Layout 40"));
  g_assert_true(menu_key(window, GDK_KEY_Down));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == row_labelled(menu, "Layout 41"));
  gtk_widget_grab_focus(search);
  g_assert_true(menu_key(window, GDK_KEY_Up)); /* from the field, Up wraps to the last match */
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == row_labelled(menu, "Layout 49"));

  gtk_editable_set_text(GTK_EDITABLE(search), "espa"); /* accents folded */
  g_signal_emit_by_name(search, "search-changed");
  g_assert_true(gtk_widget_get_visible(row_labelled(menu, "Español")));
  gtk_editable_set_text(GTK_EDITABLE(search), "zzz");
  g_signal_emit_by_name(search, "search-changed");
  g_assert_true(gtk_widget_get_visible(find_class(menu, "lumaui-menu-no-match")));
  gtk_editable_set_text(GTK_EDITABLE(search), "07");
  g_signal_emit_by_name(search, "search-changed");
  g_signal_emit_by_name(search, "activate");
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_cmpstr(last_sort, ==, "l07");

  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button); /* opens again with every row */
  g_assert_cmpstr(gtk_editable_get_text(GTK_EDITABLE(search)), ==, "");
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

static GtkWidget *sized_menu(void) {
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Widget"));
  luma_floating_menu_add_heading(LUMA_FLOATING_MENU(menu), "Order");
  luma_floating_menu_add_shortcut_item(LUMA_FLOATING_MENU(menu), "Bring to front", NULL, "Ctrl+Shift+]",
                                       "anchor.sort::front");
  GtkWidget *size = luma_floating_menu_new("Size");
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(size), "Fit", NULL, NULL, NULL, "anchor.sort::fit", FALSE);
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(size), "Fill", NULL, NULL, NULL, "anchor.sort::fill", FALSE);
  luma_floating_menu_add_submenu(LUMA_FLOATING_MENU(menu), "Size", "ratio", LUMA_FLOATING_MENU(size));
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Delete", NULL, NULL, NULL, "anchor.sort::delete", FALSE);
  return menu;
}


static GtkWidget *switch_in(GtkWidget *root) {
  GtkWidget *row = find_class(root, "lumaui-menu-switch-row");
  g_assert_nonnull(row);
  GtkWidget *sw = find_class(row, "lumaui-switch");
  g_assert_true(GTK_IS_SWITCH(sw));
  return row;
}

static gboolean switch_on(GtkWidget *row) {
  GtkWidget *sw = find_class(row, "lumaui-switch");
  gboolean on = gtk_switch_get_active(GTK_SWITCH(sw));
  /* the drawn state, the row's state and the switch's own flag agree (high contrast reads the flag) */
  g_assert_cmpint(gtk_switch_get_state(GTK_SWITCH(sw)), ==, on);
  g_assert_cmpint(gtk_widget_has_css_class(row, "checked"), ==, on);
  g_assert_cmpint(!!(gtk_widget_get_state_flags(sw) & GTK_STATE_FLAG_CHECKED), ==, on);
  gtk_test_accessible_assert_state(row, GTK_ACCESSIBLE_STATE_CHECKED,
                                   on ? GTK_ACCESSIBLE_TRISTATE_TRUE : GTK_ACCESSIBLE_TRISTATE_FALSE);
  return on;
}

/* v70 .mi[role=switch] (Hop's "Send shortcuts to <device>"): words, a quiet line, the kit switch at the end; a
 * flip activates the action and leaves the menu open; a change made elsewhere is followed. */
static void test_switch_item(void) {
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Keys", "halign", GTK_ALIGN_END, NULL);
  gtk_box_append(GTK_BOX(box), button);
  GtkWidget *window = window_with(box, 1000);
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new("Keys"));
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(menu), "Ctrl+Alt+Del", "keyboard", NULL, NULL, "anchor.sort::cad",
                              FALSE);
  luma_floating_menu_add_separator(LUMA_FLOATING_MENU(menu));
  GtkWidget *added = luma_floating_menu_add_switch_item(LUMA_FLOATING_MENU(menu), "Send shortcuts to Studio", NULL,
                                     "Super+Esc gives shortcuts back to this computer", "anchor.flip", TRUE);
  GtkWidget *row = switch_in(menu);
  g_assert_true(added == row);
  gtk_test_accessible_assert_role(row, GTK_ACCESSIBLE_ROLE_MENU_ITEM_CHECKBOX);
  gtk_test_accessible_assert_property(row, GTK_ACCESSIBLE_PROPERTY_LABEL,
                                      "Send shortcuts to Studio, Super+Esc gives shortcuts back to this computer");
  GtkWidget *sw = find_class(row, "lumaui-switch");
  g_assert_false(gtk_widget_get_can_target(sw));
  g_assert_false(gtk_widget_get_focusable(sw));
  g_assert_true(gtk_widget_get_focusable(row));
  g_assert_false(gtk_widget_has_css_class(row, "on")); /* never the chosen-row fill */
  g_assert_true(gtk_widget_has_css_class(row, "rich"));
  g_assert_nonnull(find_class(row, "lumaui-menu-description"));
  g_assert_true(switch_on(row));
  g_assert_true(luma_floating_menu_get_switch_active(LUMA_FLOATING_MENU(menu), "anchor.flip"));
  /* a picker's checks never land on a switch */
  luma_floating_menu_set_picker(LUMA_FLOATING_MENU(menu), TRUE);
  g_assert_null(find_class(row, "lumaui-menu-check"));
  luma_floating_menu_set_picker(LUMA_FLOATING_MENU(menu), FALSE);

  flips = 0;
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  spin();
  g_signal_emit_by_name(row, "clicked");
  g_assert_cmpint(flips, ==, 1);
  g_assert_false(switch_on(row));
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  /* keyboard: Enter and Space are the button's activate; arrows reach the row like any other */
  g_assert_true(gtk_widget_activate(row));
  spin(); /* the button's pressed look, then its click */
  g_assert_cmpint(flips, ==, 2);
  g_assert_true(switch_on(row));
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  /* Super+Esc gave shortcuts back: the app says so; nothing is activated */
  luma_floating_menu_set_switch_active(LUMA_FLOATING_MENU(menu), "anchor.flip", FALSE);
  g_assert_false(switch_on(row));
  g_assert_cmpint(flips, ==, 2);
  spin();

  /* right to left: the switch is at the row's start side's opposite end, the words before it */
  graphene_rect_t words, knob;
  bounds_in(find_class(row, "lumaui-menu-description"), row, &words);
  bounds_in(sw, row, &knob);
  g_assert_cmpfloat(knob.origin.x, >, words.origin.x);
  gtk_widget_set_direction(menu, GTK_TEXT_DIR_RTL);
  for (GtkWidget *w = gtk_widget_get_first_child(row); w; w = gtk_widget_get_first_child(w))
    gtk_widget_set_direction(w, GTK_TEXT_DIR_RTL);
  gtk_widget_set_direction(row, GTK_TEXT_DIR_RTL);
  spin();
  bounds_in(find_class(row, "lumaui-menu-description"), row, &words);
  bounds_in(sw, row, &knob);
  g_assert_cmpfloat(knob.origin.x, <, words.origin.x);
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* Long words: the label ellipsizes, the description wraps, and the card keeps a menu's width. */
static void test_switch_item_long(void) {
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new(NULL));
  luma_floating_menu_add_switch_item(LUMA_FLOATING_MENU(menu),
      "Send shortcuts to the conference room computer on the third floor of the north building", "keyboard",
      "Super+Esc gives shortcuts back to this computer, wherever the pointer is and whichever window is in front",
      NULL, FALSE);
  GtkWidget *row = switch_in(menu);
  int nat = 0;
  gtk_widget_measure(menu, GTK_ORIENTATION_HORIZONTAL, -1, NULL, &nat, NULL, NULL);
  g_assert_cmpint(nat, <, 560);
  GtkWidget *detail = find_class(row, "lumaui-menu-description");
  g_assert_true(gtk_label_get_wrap(GTK_LABEL(detail)));
  g_assert_cmpint(gtk_label_get_ellipsize(GTK_LABEL(gtk_widget_get_first_child(gtk_widget_get_parent(detail)))), ==,
                  PANGO_ELLIPSIZE_END);
  g_signal_emit_by_name(row, "clicked"); /* no action: flips, activates nothing */
  g_assert_true(switch_on(row));
  g_object_unref(menu);
}

/* A phone: the same row in the drawer, and in the grown bar when a bar shows; each flips in place. */
static void test_switch_item_phone(void) {
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "Keys", NULL);
  GtkWidget *window = window_with(button, 400);
  if (gtk_widget_get_width(window) > 639) {
    g_test_skip("the display did not give a phone-width window");
    gtk_window_destroy(GTK_WINDOW(window));
    return;
  }
  GtkWidget *menu = g_object_ref_sink(luma_floating_menu_new(NULL));
  luma_floating_menu_add_switch_item(LUMA_FLOATING_MENU(menu), "Send shortcuts", "keyboard", NULL, "anchor.flip",
                                     FALSE);
  flips = 0;
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  GtkWidget *card = luma_modal_handle_get_card(luma_layer_host_get_modal(luma_layer_host_window_host(button)));
  g_assert_true(LUMA_IS_MENU_DRAWER(card));
  GtkWidget *row = switch_in(card);
  g_assert_true(gtk_widget_has_css_class(row, "lumaui-menu-row"));
  gtk_test_accessible_assert_role(row, GTK_ACCESSIBLE_ROLE_MENU_ITEM_CHECKBOX);
  g_assert_false(switch_on(row));
  g_signal_emit_by_name(row, "clicked");
  g_assert_cmpint(flips, ==, 1);
  g_assert_true(switch_on(row));
  g_assert_true(luma_floating_menu_get_switch_active(LUMA_FLOATING_MENU(menu), "anchor.flip"));
  g_assert_true(switch_on(switch_in(menu))); /* the card's own row follows */
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  luma_floating_menu_set_switch_active(LUMA_FLOATING_MENU(menu), "anchor.flip", FALSE);
  g_assert_false(switch_on(row));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  spin();
  gtk_window_destroy(GTK_WINDOW(window));
  g_object_unref(menu);

  /* with a bar: the grown panel */
  button = g_object_new(anchor_button_get_type(), "label", "Keys", NULL);
  window = window_with(button, 400);
  LumaActionCenter *center = LUMA_ACTION_CENTER(luma_action_center_new(NULL));
  luma_action_center_attach(center, button);
  LumaBarItem *item = luma_bar_item_new_action("plus", "Add", NULL);
  luma_action_center_show_bar(center, &item, 1, NULL);
  spin();
  menu = g_object_ref_sink(luma_floating_menu_new(NULL));
  luma_floating_menu_add_switch_item(LUMA_FLOATING_MENU(menu), "Send shortcuts", "keyboard", "Super+Esc",
                                     "anchor.flip", TRUE);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), button);
  g_assert_cmpstr(luma_action_center_get_grown(center), ==, "menu");
  row = switch_in(GTK_WIDGET(center));
  g_assert_true(gtk_widget_has_css_class(row, "lumaui-panel-row"));
  g_assert_true(switch_on(row));
  flips = 0;
  g_signal_emit_by_name(row, "clicked");
  g_assert_cmpint(flips, ==, 1);
  g_assert_false(switch_on(row));
  g_assert_cmpstr(luma_action_center_get_grown(center), ==, "menu");
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  gtk_window_destroy(GTK_WINDOW(window));
  g_object_unref(menu);
  g_object_unref(item);
}

/* A context menu: the corner on the point, flipped at the window's edges, never moved to an edge. */
static void test_point(void) {
  GtkWidget *canvas = g_object_new(anchor_button_get_type(), "hexpand", TRUE, "vexpand", TRUE, NULL);
  GtkWidget *window = window_with(canvas, 1000);
  GtkWidget *host = GTK_WIDGET(luma_layer_host_window_host(canvas));
  double hw = gtk_widget_get_width(host), hh = gtk_widget_get_height(host);
  GtkWidget *menu = sized_menu();
  graphene_rect_t box, at;
  graphene_point_t origin;
  g_assert_true(gtk_widget_compute_point(canvas, host, &GRAPHENE_POINT_INIT(0, 0), &origin));
  luma_floating_menu_popup_at(LUMA_FLOATING_MENU(menu), canvas, 120, 90);
  spin();
  bounds_in(menu, host, &box);
  g_assert_cmpfloat(fabs(box.origin.x - (origin.x + 120)), <, 1);
  g_assert_cmpfloat(fabs(box.origin.y - (origin.y + 90)), <, 1);
  g_assert_true(find_class(menu, "lumaui-menu-shortcut") != NULL);
  g_assert_cmpint(count_class(menu, "lumaui-menu-keycap"), ==, 3);
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  /* Bottom right: to the left of the point and above it. */
  double px = hw - origin.x - 20, py = hh - origin.y - 10;
  luma_floating_menu_popup_at(LUMA_FLOATING_MENU(menu), canvas, px, py);
  spin();
  bounds_in(menu, host, &box);
  g_assert_cmpfloat(fabs(box.origin.x + box.size.width - (origin.x + px)), <, 1);
  g_assert_cmpfloat(fabs(box.origin.y + box.size.height - (origin.y + py)), <, 1);
  g_assert_false(gtk_widget_has_css_class(menu, "below"));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  /* The anchor itself still works (the Menu key). */
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), canvas);
  spin();
  bounds_in(menu, host, &at);
  g_assert_cmpfloat(at.origin.x, >=, 0);
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_submenus(void) {
  GtkWidget *canvas = g_object_new(anchor_button_get_type(), "hexpand", TRUE, "vexpand", TRUE, NULL);
  GtkWidget *window = window_with(canvas, 1000);
  GtkWidget *host = GTK_WIDGET(luma_layer_host_window_host(canvas));
  GtkWidget *menu = sized_menu();
  luma_floating_menu_popup_at(LUMA_FLOATING_MENU(menu), canvas, 120, 90);
  spin();
  GtkWidget *size = row_labelled(menu, "Size");
  g_assert_true(gtk_widget_has_css_class(size, "submenu"));
  /* Keyboard: → opens it beside the menu, focus on its first row; ← and Esc close one level. */
  gtk_widget_grab_focus(size);
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == size);
  g_assert_true(menu_key(window, GDK_KEY_Right));
  spin();
  GtkWidget *sub = g_object_get_data(G_OBJECT(size), "luma-menu-submenu");
  g_assert_true(LUMA_IS_FLOATING_MENU(sub));
  GtkWidget *fit = row_labelled(sub, "Fit");
  g_assert_nonnull(fit);
  g_assert_true(gtk_widget_get_parent(sub) == host);
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == fit);
  graphene_rect_t box, child;
  bounds_in(menu, host, &box);
  bounds_in(sub, host, &child);
  g_assert_cmpfloat(child.origin.x, >=, box.origin.x + box.size.width);
  g_assert_true(menu_key(window, GDK_KEY_Down));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == row_labelled(sub, "Fill"));
  g_assert_true(menu_key(window, GDK_KEY_Left));
  g_assert_null(gtk_widget_get_parent(sub));
  g_assert_true(gtk_root_get_focus(GTK_ROOT(window)) == size);
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_true(menu_key(window, GDK_KEY_Right));
  g_assert_true(menu_key(window, GDK_KEY_Escape));
  g_assert_null(gtk_widget_get_parent(sub));
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  /* Hover: onto the row opens it; onto another row, heading away, closes it. */
  GtkEventController *hover = NULL;
  {
    g_autoptr(GListModel) list = gtk_widget_observe_controllers(size);
    for (guint i = 0; i < g_list_model_get_n_items(list); i++) {
      g_autoptr(GObject) c = g_list_model_get_item(list, i);
      if (GTK_IS_EVENT_CONTROLLER_MOTION(c))
        hover = GTK_EVENT_CONTROLLER(c);
    }
  }
  g_signal_emit_by_name(hover, "enter", 4.0, 4.0);
  g_assert_true(gtk_widget_get_parent(sub) == host);
  GtkWidget *delete = row_labelled(menu, "Delete");
  GtkEventController *away = NULL;
  {
    g_autoptr(GListModel) list = gtk_widget_observe_controllers(delete);
    for (guint i = 0; i < g_list_model_get_n_items(list); i++) {
      g_autoptr(GObject) c = g_list_model_get_item(list, i);
      if (GTK_IS_EVENT_CONTROLLER_MOTION(c))
        away = GTK_EVENT_CONTROLLER(c);
    }
  }
  g_signal_emit_by_name(away, "enter", 4.0, 4.0);
  g_assert_null(gtk_widget_get_parent(sub));
  /* A leaf in the submenu runs its action on the anchor and closes every level. */
  g_signal_emit_by_name(hover, "enter", 4.0, 4.0);
  g_signal_emit_by_name(row_labelled(sub, "Fill"), "clicked");
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_null(gtk_widget_get_parent(sub));
  spin();
  g_assert_cmpstr(last_sort, ==, "fill");
  /* Near the right edge the submenu opens on the menu's other side. */
  luma_floating_menu_popup_at(LUMA_FLOATING_MENU(menu), canvas, gtk_widget_get_width(canvas) - 10, 90);
  spin();
  g_signal_emit_by_name(row_labelled(menu, "Size"), "clicked");
  spin();
  bounds_in(menu, host, &box);
  bounds_in(sub, host, &child);
  g_assert_cmpfloat(child.origin.x + child.size.width, <=, box.origin.x);
  g_assert_true(gtk_widget_has_css_class(sub, "flipped"));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_assert_null(gtk_widget_get_parent(sub));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* A phone: the drawer drills into a submenu in place, with Back. */
static void test_submenu_phone(void) {
  GtkWidget *button = g_object_new(anchor_button_get_type(), "label", "More", NULL);
  GtkWidget *window = window_with(button, 400);
  if (gtk_widget_get_width(window) > 639) {
    g_test_skip("the display did not give a phone-width window");
    gtk_window_destroy(GTK_WINDOW(window));
    return;
  }
  GtkWidget *menu = sized_menu();
  luma_floating_menu_popup_at(LUMA_FLOATING_MENU(menu), button, 4, 4);
  LumaModalHandle *handle = luma_layer_host_get_modal(luma_layer_host_window_host(button));
  GtkWidget *card = luma_modal_handle_get_card(handle);
  g_assert_true(LUMA_IS_MENU_DRAWER(card));
  g_assert_null(row_labelled(card, "Fit"));
  g_signal_emit_by_name(row_labelled(card, "Size"), "clicked");
  spin();
  GtkWidget *fit = row_labelled(card, "Fit");
  g_assert_nonnull(fit);
  g_assert_nonnull(find_class(card, "back"));
  g_signal_emit_by_name(fit, "clicked");
  spin();
  g_assert_cmpstr(last_sort, ==, "fit");
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}


/* The words of a grown row: the first label under its button. */
static GtkWidget *grown_labelled(GtkWidget *root, const char *text) {
  if (GTK_IS_LABEL(root) && g_strcmp0(gtk_label_get_label(GTK_LABEL(root)), text) == 0) {
    GtkWidget *button = gtk_widget_get_ancestor(root, GTK_TYPE_BUTTON);
    return button != NULL ? button : root;
  }
  for (GtkWidget *child = gtk_widget_get_first_child(root); child; child = gtk_widget_get_next_sibling(child)) {
    GtkWidget *found = grown_labelled(child, text);
    if (found)
      return found;
  }
  return NULL;
}

static GtkWidget *displays_menu(void) {
  GtkWidget *menu = luma_floating_menu_new("Display");
  LumaFloatingMenu *m = LUMA_FLOATING_MENU(menu);
  luma_floating_menu_add_heading(m, "Show");
  luma_floating_menu_add_rich_item(m, "Built-in display", "monitor", NULL, NULL, "2880 × 1920", "anchor.sort::one", TRUE);
  luma_floating_menu_add_rich_item(m, "External display", "monitor", NULL, NULL, "1920 × 1080", "anchor.sort::two", FALSE);
  luma_floating_menu_add_item(m, "Third", NULL, NULL, NULL, "anchor.sort::three", FALSE);
  luma_floating_menu_add_separator(m);
  luma_floating_menu_add_item(m, "Arrange…", NULL, NULL, NULL, "anchor.sort::arrange", FALSE);
  luma_floating_menu_set_check_chosen(m, TRUE);
  return menu;
}

/* Hop's phone drawer (.hp-grow): the menu grows the app's own drawer in place, two choices to a line under a
 * hairline at touch size; a choice folds it, then runs; Esc folds it; one menu grows a drawer at a time. */
static void test_grow(void) {
  GtkWidget *host = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_size_request(host, 368, -1);
  gtk_widget_set_halign(host, GTK_ALIGN_START);
  gtk_widget_set_valign(host, GTK_ALIGN_END);
  GtkWidget *anchor = g_object_new(anchor_button_get_type(), "label", "Display", NULL);
  gtk_box_append(GTK_BOX(host), anchor);
  GtkWidget *window = window_with(host, 860);
  GtkWidget *menu = g_object_ref_sink(displays_menu());
  GtkWidget *grid = luma_floating_menu_grow(LUMA_FLOATING_MENU(menu), anchor, host, 2);
  g_assert_true(GTK_IS_GRID(grid));
  g_assert_true(gtk_widget_get_parent(grid) == host);
  g_assert_true(gtk_widget_get_prev_sibling(grid) == anchor);
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_true(gtk_widget_has_css_class(anchor, "open"));
  g_assert_true(gtk_widget_has_css_class(grid, "lumaui-menu-grow"));
  /* the heading and the rule take a whole line; the choices go two to a line */
  int c, r, w, h;
  GtkWidget *one = grown_labelled(grid, "Built-in display"), *two = grown_labelled(grid, "External display");
  GtkWidget *three = grown_labelled(grid, "Third"), *arrange = grown_labelled(grid, "Arrange…");
  gtk_grid_query_child(GTK_GRID(grid), grown_labelled(grid, "Show"), &c, &r, &w, &h);
  g_assert_cmpint(c, ==, 0); g_assert_cmpint(r, ==, 0); g_assert_cmpint(w, ==, 2);
  gtk_grid_query_child(GTK_GRID(grid), one, &c, &r, &w, &h);
  g_assert_cmpint(c, ==, 0); g_assert_cmpint(r, ==, 1); g_assert_cmpint(w, ==, 1);
  gtk_grid_query_child(GTK_GRID(grid), two, &c, &r, &w, &h);
  g_assert_cmpint(c, ==, 1); g_assert_cmpint(r, ==, 1);
  gtk_grid_query_child(GTK_GRID(grid), three, &c, &r, &w, &h);
  g_assert_cmpint(c, ==, 0); g_assert_cmpint(r, ==, 2);
  gtk_grid_query_child(GTK_GRID(grid), find_class(grid, "lumaui-menu-grow-rule"), &c, &r, &w, &h);
  g_assert_cmpint(r, ==, 3); g_assert_cmpint(w, ==, 2);
  gtk_grid_query_child(GTK_GRID(grid), arrange, &c, &r, &w, &h);
  g_assert_cmpint(c, ==, 0); g_assert_cmpint(r, ==, 4);
  /* the chosen one: filled, its second line, its check */
  g_assert_true(gtk_widget_has_css_class(one, "on"));
  g_assert_nonnull(find_class(one, "lumaui-menu-check"));
  g_assert_null(find_class(two, "lumaui-menu-check"));
  g_assert_nonnull(grown_labelled(one, "2880 × 1920"));
  spin();
  /* touch size: 44 at least (two lines grow it), equal shares 6 apart, 2 between lines, 8 + 1 + 8 above */
  graphene_rect_t a, b, d, g;
  bounds_in(one, host, &a);
  bounds_in(two, host, &b);
  bounds_in(three, host, &d);
  bounds_in(grid, host, &g);
  /* (bounds are the border box: GTK's own height is the content box) */
  g_assert_cmpfloat(d.size.height, ==, 44);
  g_assert_cmpfloat(a.size.height, >, d.size.height);
  g_assert_cmpfloat(a.size.height, ==, 46); /* whole-pixel line boxes: 5 + 20 + 1 + 15 + 5 in any face */
  g_assert_cmpfloat_with_epsilon(a.size.width, b.size.width, 0.5);
  g_assert_cmpfloat_with_epsilon(b.origin.x - (a.origin.x + a.size.width), 6, 0.5);
  g_assert_cmpfloat_with_epsilon(d.origin.y - (a.origin.y + a.size.height), 2, 0.5);
  g_assert_cmpfloat_with_epsilon(a.size.width * 2 + 6, 368, 0.5);
  /* a choice folds the rows, then runs where the menu was asked */
  g_clear_pointer(&last_sort, g_free);
  g_signal_emit_by_name(two, "clicked");
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_null(gtk_widget_get_next_sibling(anchor));
  g_assert_false(gtk_widget_has_css_class(anchor, "open"));
  g_assert_cmpstr(last_sort, ==, "two");
  /* Esc folds it */
  grid = luma_floating_menu_grow(LUMA_FLOATING_MENU(menu), anchor, host, 2);
  g_autoptr(GListModel) controllers = gtk_widget_observe_controllers(grid);
  gboolean handled = FALSE;
  for (guint i = 0; i < g_list_model_get_n_items(controllers); i++) {
    g_autoptr(GObject) controller = g_list_model_get_item(controllers, i);
    if (GTK_IS_EVENT_CONTROLLER_KEY(controller))
      g_signal_emit_by_name(controller, "key-pressed", GDK_KEY_Escape, 0, 0, &handled);
  }
  g_assert_true(handled);
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  /* one menu grows a drawer at a time */
  GtkWidget *keys = luma_floating_menu_new("Special keys");
  luma_floating_menu_add_item(LUMA_FLOATING_MENU(keys), "Super", NULL, NULL, NULL, "anchor.sort::super", FALSE);
  g_object_add_weak_pointer(G_OBJECT(keys), (gpointer *)&keys);
  luma_floating_menu_grow(LUMA_FLOATING_MENU(menu), anchor, host, 2);
  luma_floating_menu_grow(LUMA_FLOATING_MENU(keys), anchor, host, 2); /* not kept: open, it keeps itself */
  g_assert_false(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(keys)));
  g_assert_nonnull(grown_labelled(host, "Super"));
  g_assert_null(grown_labelled(host, "Built-in display"));
  luma_floating_menu_close(LUMA_FLOATING_MENU(keys));
  g_assert_null(keys); /* folded, it goes */
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

/* With a grow host, a phone's popup grows the host instead of the shared drawer; away from a phone it floats. */
static void test_grow_host(void) {
  GtkWidget *host = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *anchor = g_object_new(anchor_button_get_type(), "label", "Display", NULL);
  gtk_box_append(GTK_BOX(host), anchor);
  GtkWidget *window = window_with(host, 400);
  if (gtk_widget_get_width(window) > 639) {
    g_test_skip("the display did not give a phone-width window");
    gtk_window_destroy(GTK_WINDOW(window));
    return;
  }
  GtkWidget *menu = g_object_ref_sink(displays_menu());
  luma_floating_menu_set_grow_host(LUMA_FLOATING_MENU(menu), host, 2);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), anchor);
  g_assert_true(luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(menu)));
  g_assert_nonnull(find_class(host, "lumaui-menu-grow"));
  g_assert_null(luma_layer_host_get_modal(luma_layer_host_window_host(anchor)));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_assert_null(find_class(host, "lumaui-menu-grow"));
  /* no host: the shared drawer */
  luma_floating_menu_set_grow_host(LUMA_FLOATING_MENU(menu), NULL, 2);
  luma_floating_menu_popup(LUMA_FLOATING_MENU(menu), anchor);
  g_assert_null(find_class(host, "lumaui-menu-grow"));
  g_assert_true(LUMA_IS_MENU_DRAWER(luma_modal_handle_get_card(luma_layer_host_get_modal(luma_layer_host_window_host(anchor)))));
  luma_floating_menu_close(LUMA_FLOATING_MENU(menu));
  g_object_unref(menu);
  gtk_window_destroy(GTK_WINDOW(window));
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  if (!gtk_init_check())
    return 77;
  luma_ui_install();
  g_test_add_func("/lumaui/menu-drawer/grown-menu", test_grown_menu);
  g_test_add_func("/lumaui/menu-drawer/grow", test_grow);
  g_test_add_func("/lumaui/menu-drawer/grow-host", test_grow_host);
  g_test_add_func("/lumaui/menu-drawer/model", test_model);
  g_test_add_func("/lumaui/menu-drawer/floating", test_floating);
  g_test_add_func("/lumaui/menu-drawer/long-search", test_long_search);
  g_test_add_func("/lumaui/menu-drawer/floating-bar", test_floating_bar);
  g_test_add_func("/lumaui/menu-drawer/floating-phone", test_floating_phone);
  g_test_add_func("/lumaui/menu-drawer/picker", test_picker);
  g_test_add_func("/lumaui/menu-drawer/rich-check-chosen", test_rich_check_chosen);
  g_test_add_func("/lumaui/menu-drawer/custom-child", test_custom_child);
  g_test_add_func("/lumaui/menu-drawer/point", test_point);
  g_test_add_func("/lumaui/menu-drawer/submenus", test_submenus);
  g_test_add_func("/lumaui/menu-drawer/submenu-phone", test_submenu_phone);
  g_test_add_func("/lumaui/menu-drawer/switch-item", test_switch_item);
  g_test_add_func("/lumaui/menu-drawer/switch-item-long", test_switch_item_long);
  g_test_add_func("/lumaui/menu-drawer/switch-item-phone", test_switch_item_phone);
  return g_test_run();
}
