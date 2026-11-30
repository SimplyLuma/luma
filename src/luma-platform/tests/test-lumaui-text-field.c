/* SPDX-License-Identifier: Apache-2.0 */
/* LumaUI TextField, HeroTitleField and ParagraphField against content_field.py. */
#include "luma-ui.h"

static gboolean stop(gpointer data) {
  *(gboolean *)data = TRUE;
  return G_SOURCE_REMOVE;
}

static void spin(void) {
  gboolean done = FALSE;
  g_timeout_add(250, stop, &done);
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

static void remember(gpointer instance G_GNUC_UNUSED, const char *text, gpointer data) {
  g_free(*(char **)data);
  *(char **)data = g_strdup(text);
}

static void test_text_field(void) {
  GtkWidget *widget = g_object_ref_sink(luma_text_field_new("Server address", "url"));
  LumaTextField *self = LUMA_TEXT_FIELD(widget);
  g_assert_true(gtk_widget_has_css_class(widget, "lumaui-field"));
  GtkWidget *label = gtk_widget_get_first_child(widget);
  GtkWidget *entry = gtk_widget_get_next_sibling(label);
  GtkWidget *hint = gtk_widget_get_next_sibling(entry);
  g_assert_true(gtk_widget_has_css_class(label, "lumaui-field-label"));
  g_assert_cmpstr(gtk_label_get_label(GTK_LABEL(label)), ==, "Server address");
  g_assert_true(GTK_IS_ENTRY(entry));
  g_assert_true(gtk_widget_has_css_class(entry, "lumaui-field-well"));
  g_assert_cmpint(gtk_entry_get_input_purpose(GTK_ENTRY(entry)), ==, GTK_INPUT_PURPOSE_URL);
  g_assert_true(gtk_entry_get_visibility(GTK_ENTRY(entry)));
  g_assert_true(gtk_widget_has_css_class(hint, "lumaui-field-hint"));
  g_assert_false(gtk_widget_get_visible(hint));

  luma_text_field_set_hint(self, "Luma signs in with a token.");
  g_assert_true(gtk_widget_get_visible(hint));
  g_assert_cmpstr(gtk_label_get_label(GTK_LABEL(hint)), ==, "Luma signs in with a token.");
  luma_text_field_set_hint(self, NULL);
  g_assert_false(gtk_widget_get_visible(hint));
  luma_text_field_set_placeholder(self, "music.example.com");
  g_assert_cmpstr(gtk_entry_get_placeholder_text(GTK_ENTRY(entry)), ==, "music.example.com");

  char *changed = NULL, *activated = NULL;
  g_signal_connect(widget, "changed", G_CALLBACK(remember), &changed);
  g_signal_connect(widget, "activate", G_CALLBACK(remember), &activated);
  luma_text_field_set_text(self, "music.example.org");
  g_assert_cmpstr(changed, ==, "music.example.org");
  g_assert_cmpstr(luma_text_field_get_text(self), ==, "music.example.org");
  g_signal_emit_by_name(entry, "activate");
  g_assert_cmpstr(activated, ==, "music.example.org");
  g_free(changed);
  g_free(activated);
  g_object_unref(widget);

  widget = g_object_ref_sink(luma_text_field_new("PIN", "pin"));
  entry = gtk_widget_get_next_sibling(gtk_widget_get_first_child(widget));
  g_assert_false(gtk_entry_get_visibility(GTK_ENTRY(entry)));
  g_object_unref(widget);

  g_test_expect_message(G_LOG_DOMAIN, G_LOG_LEVEL_CRITICAL, "a field's purpose is one of*");
  g_assert_null(luma_text_field_new("Fax", "fax"));
  g_test_assert_expected_messages();
  g_test_expect_message(G_LOG_DOMAIN, G_LOG_LEVEL_CRITICAL, "a text field needs a label");
  g_assert_null(luma_text_field_new("  ", NULL));
  g_test_assert_expected_messages();
}

static void test_hero_title_field(void) {
  GtkWidget *widget = luma_hero_title_field_new("Priya Raman", NULL);
  LumaHeroTitleField *self = LUMA_HERO_TITLE_FIELD(widget);
  g_assert_true(GTK_IS_ENTRY(widget));
  g_assert_true(gtk_widget_has_css_class(widget, "lumaui-hero-field"));
  g_assert_true(gtk_widget_has_css_class(widget, "lumaui-t-hero"));
  g_assert_true(gtk_widget_has_css_class(widget, "editable"));
  g_assert_cmpstr(gtk_entry_get_placeholder_text(GTK_ENTRY(widget)), ==, "Name");
  gtk_test_accessible_assert_property(GTK_ACCESSIBLE(widget), GTK_ACCESSIBLE_PROPERTY_LABEL, "Name");
  g_assert_cmpfloat(gtk_editable_get_alignment(GTK_EDITABLE(widget)), ==, 0.5);

  GtkWidget *window = gtk_window_new();
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  GtkWidget *other = gtk_button_new_with_label("x");
  gtk_box_append(GTK_BOX(box), widget);
  gtk_box_append(GTK_BOX(box), other);
  gtk_window_set_child(GTK_WINDOW(window), box);
  gtk_window_present(GTK_WINDOW(window));
  spin();
  char *committed = NULL;
  g_signal_connect(widget, "committed", G_CALLBACK(remember), &committed);
  gtk_widget_grab_focus(widget);
  spin();
  gtk_editable_set_text(GTK_EDITABLE(widget), "Priya R.");
  g_signal_emit_by_name(widget, "activate");
  g_assert_cmpstr(committed, ==, "Priya R.");

  /* Esc puts back what was there when it was entered. */
  gtk_widget_grab_focus(widget);
  spin();
  gtk_editable_set_text(GTK_EDITABLE(widget), "Oops");
  luma_hero_title_field_commit(self);
  g_assert_cmpstr(committed, ==, "Oops");
  g_free(committed);

  luma_hero_title_field_set_editable_title(self, FALSE);
  g_assert_false(gtk_widget_has_css_class(widget, "editable"));
  g_assert_false(gtk_editable_get_editable(GTK_EDITABLE(widget)));
  g_assert_false(gtk_widget_get_focusable(widget));
  gtk_window_destroy(GTK_WINDOW(window));
}

static void test_paragraph_field(void) {
  GtkWidget *widget = g_object_ref_sink(luma_paragraph_field_new(NULL, "Add a note", NULL));
  LumaParagraphField *self = LUMA_PARAGRAPH_FIELD(widget);
  g_assert_true(GTK_IS_TEXT_VIEW(widget));
  g_assert_true(gtk_widget_has_css_class(widget, "lumaui-paragraph-field"));
  g_assert_true(gtk_widget_has_css_class(widget, "lumaui-t-body"));
  gtk_test_accessible_assert_property(GTK_ACCESSIBLE(widget), GTK_ACCESSIBLE_PROPERTY_LABEL, "Add a note");
  GtkWidget *placeholder = find_class(widget, "lumaui-paragraph-placeholder");
  g_assert_nonnull(placeholder);
  g_assert_true(gtk_widget_get_visible(placeholder));
  luma_paragraph_field_set_text(self, "Allergic to peanuts");
  g_assert_false(gtk_widget_get_visible(placeholder));
  g_autofree char *text = luma_paragraph_field_get_text(self);
  g_assert_cmpstr(text, ==, "Allergic to peanuts");
  luma_paragraph_field_set_text(self, NULL);
  g_assert_true(gtk_widget_get_visible(placeholder));
  g_object_unref(widget);
}

static int clicks;
static void count(gpointer instance G_GNUC_UNUSED, const char *text G_GNUC_UNUSED, gpointer data G_GNUC_UNUSED) {
  clicks++;
}

static graphene_rect_t bounds_in(GtkWidget *widget, GtkWidget *target) {
  graphene_rect_t r;
  g_assert_true(gtk_widget_compute_bounds(widget, target, &r));
  return r;
}

/* The kit's .fld: no label over it, a lock glyph and a go key inside a 36 well, the error 6 under it. */
static void inline_field(GtkTextDirection direction) {
  gtk_widget_set_default_direction(direction);
  GtkWidget *widget = luma_text_field_new("Password", "password");
  LumaTextField *self = LUMA_TEXT_FIELD(widget);
  GtkWidget *entry = gtk_widget_get_next_sibling(gtk_widget_get_first_child(widget));
  luma_text_field_set_size(self, "inline");
  g_assert_cmpstr(luma_text_field_get_size(self), ==, "inline");
  luma_text_field_set_label_visible(self, FALSE);
  g_assert_false(gtk_widget_get_visible(gtk_widget_get_first_child(widget)));
  g_assert_null(gtk_test_accessible_check_property(GTK_ACCESSIBLE(entry), GTK_ACCESSIBLE_PROPERTY_LABEL, "Password"));
  g_assert_true(luma_text_field_get_well(self) == entry);
  luma_text_field_set_glyph(self, "lock");
  GtkWidget *go = luma_text_field_set_go_key(self, NULL, "Unlock");
  GtkWidget *well = luma_text_field_get_well(self);
  g_assert_true(GTK_IS_BOX(well) && well != entry);
  g_assert_true(gtk_widget_has_css_class(well, "lumaui-field-well"));
  g_assert_false(gtk_widget_has_css_class(entry, "lumaui-field-well"));
  g_assert_true(gtk_widget_get_parent(entry) == well);
  g_assert_true(gtk_widget_get_parent(well) == widget);
  /* glyph, text, key; the box mirrors itself in RTL */
  GtkWidget *glyph = gtk_widget_get_first_child(well);
  g_assert_true(gtk_widget_has_css_class(glyph, "lumaui-field-glyph"));
  g_assert_true(gtk_widget_get_next_sibling(glyph) == entry);
  g_assert_true(gtk_widget_get_last_child(well) == go);
  g_assert_false(gtk_widget_get_can_target(glyph));
  g_assert_null(gtk_test_accessible_check_state(GTK_ACCESSIBLE(glyph), GTK_ACCESSIBLE_STATE_HIDDEN, TRUE));
  g_assert_null(gtk_test_accessible_check_property(GTK_ACCESSIBLE(go), GTK_ACCESSIBLE_PROPERTY_LABEL, "Unlock"));
  g_assert_cmpstr(gtk_widget_get_tooltip_text(go), ==, "Unlock");
  g_assert_false(gtk_widget_get_focusable(go));
  /* the label still names the well's entry */
  g_assert_null(gtk_test_accessible_check_property(GTK_ACCESSIBLE(entry), GTK_ACCESSIBLE_PROPERTY_LABEL, "Password"));

  clicks = 0;
  char *activated = NULL;
  g_signal_connect(widget, "activate", G_CALLBACK(remember), &activated);
  g_signal_connect(widget, "activate", G_CALLBACK(count), NULL);
  luma_text_field_set_text(self, "hunter2");
  g_signal_emit_by_name(go, "clicked");
  g_assert_cmpstr(activated, ==, "hunter2");
  g_signal_emit_by_name(entry, "activate");
  g_assert_cmpint(clicks, ==, 2);
  g_free(activated);

  GtkWidget *window = gtk_window_new();
  GtkWidget *box = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_size_request(widget, 292, -1);
  gtk_widget_set_halign(widget, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(widget, GTK_ALIGN_START);
  gtk_box_append(GTK_BOX(box), widget);
  gtk_window_set_child(GTK_WINDOW(window), box);
  gtk_window_set_default_size(GTK_WINDOW(window), 400, 200);
  gtk_window_present(GTK_WINDOW(window));
  spin();
  /* in the outer box's coordinates, then made relative to the well's border box */
  graphene_rect_t w = bounds_in(well, box), g = bounds_in(glyph, box), k = bounds_in(go, box);
  g.origin.x -= w.origin.x; g.origin.y -= w.origin.y;
  k.origin.x -= w.origin.x; k.origin.y -= w.origin.y;
  g_assert_cmpfloat(w.size.height, ==, 36);
  g_assert_cmpfloat(w.size.width, ==, 292);
  g_assert_cmpfloat(g.size.width, ==, 15);
  g_assert_cmpfloat(k.size.width, ==, 30);
  g_assert_cmpfloat(k.size.height, ==, 30);
  g_assert_cmpfloat(k.origin.y, ==, 3);
  if (direction == GTK_TEXT_DIR_RTL) {
    g_assert_cmpfloat(g.origin.x + g.size.width, ==, 292 - 12);
    g_assert_cmpfloat(k.origin.x, ==, 3);
  } else {
    g_assert_cmpfloat(g.origin.x, ==, 12);
    g_assert_cmpfloat(k.origin.x + k.size.width, ==, 292 - 3);
  }
  /* long text scrolls inside the well: nothing grows */
  GString *longer = g_string_new(NULL);
  for (int i = 0; i < 80; i++)
    g_string_append(longer, "correct horse ");
  luma_text_field_set_text(self, longer->str);
  g_string_free(longer, TRUE);
  spin();
  w = bounds_in(well, box);
  k = bounds_in(go, box);
  g_assert_cmpfloat(w.size.width, ==, 292);
  g_assert_cmpfloat(k.size.width, ==, 30);

  /* a wrong answer: ringed, the message 6 under the well, invalid for AT; cleared again */
  luma_text_field_set_error(self, "Wrong password. 2 tries left.");
  GtkWidget *hint = luma_text_field_get_hint_label(self);
  g_assert_true(gtk_widget_has_css_class(widget, "error"));
  g_assert_true(gtk_widget_get_visible(hint));
  g_assert_cmpstr(gtk_label_get_label(GTK_LABEL(hint)), ==, "Wrong password. 2 tries left.");
  g_assert_null(gtk_test_accessible_check_state(GTK_ACCESSIBLE(entry), GTK_ACCESSIBLE_STATE_INVALID,
                                                GTK_ACCESSIBLE_INVALID_TRUE));
  spin();
  graphene_rect_t h = bounds_in(hint, box);
  w = bounds_in(well, box);
  g_assert_cmpfloat(h.origin.y - (w.origin.y + w.size.height), ==, 6);
  g_assert_cmpfloat(direction == GTK_TEXT_DIR_RTL ? (w.origin.x + w.size.width) - (h.origin.x + h.size.width)
                                                 : h.origin.x - w.origin.x, ==, 2);
  luma_text_field_set_error(self, NULL);
  g_assert_false(gtk_widget_has_css_class(widget, "error"));
  g_assert_false(gtk_widget_get_visible(hint));
  g_assert_null(gtk_test_accessible_check_state(GTK_ACCESSIBLE(entry), GTK_ACCESSIBLE_STATE_INVALID,
                                                GTK_ACCESSIBLE_INVALID_FALSE));

  /* keyboard: focus lands in the text, the key is not a Tab stop */
  gtk_widget_grab_focus(widget);
  spin();
  /* the window's focus widget (has-focus also needs an active window, which a shared X server may not give) */
  GtkWidget *focus = gtk_root_get_focus(GTK_ROOT(window));
  g_assert_true(focus != NULL && (focus == entry || gtk_widget_is_ancestor(focus, entry)));

  /* removing the parts leaves the box, the label comes back as the visible name */
  g_assert_null(luma_text_field_set_go_key(self, NULL, NULL));
  luma_text_field_set_glyph(self, NULL);
  g_assert_true(gtk_widget_get_first_child(well) == entry && gtk_widget_get_last_child(well) == entry);
  luma_text_field_set_label_visible(self, TRUE);
  g_assert_true(gtk_widget_get_visible(gtk_widget_get_first_child(widget)));
  gtk_window_destroy(GTK_WINDOW(window));
  gtk_widget_set_default_direction(GTK_TEXT_DIR_LTR);
}

static void test_inline_field(void) { inline_field(GTK_TEXT_DIR_LTR); }
static void test_inline_field_rtl(void) { inline_field(GTK_TEXT_DIR_RTL); }

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  if (!gtk_init_check())
    return 77;
  g_test_add_func("/lumaui/text-field/text-field", test_text_field);
  g_test_add_func("/lumaui/text-field/hero-title-field", test_hero_title_field);
  g_test_add_func("/lumaui/text-field/paragraph-field", test_paragraph_field);
  g_test_add_func("/lumaui/text-field/inline", test_inline_field);
  g_test_add_func("/lumaui/text-field/inline-rtl", test_inline_field_rtl);
  return g_test_run();
}
