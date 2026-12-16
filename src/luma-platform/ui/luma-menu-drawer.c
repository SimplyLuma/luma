/* SPDX-License-Identifier: Apache-2.0 */
/* Twin of structure_drawer.MenuDrawer and action_bubble.FloatingMenu /
 * MenuItem / float_at / rect_in (Python). */
#include "luma-menu-drawer.h"
#include "luma-controls.h"
#include "luma-action-private.h"
#include "luma-layer-host.h"
#include "luma-tv-frame-private.h"
#include "luma-ui-private.h"

#include <math.h>

/* ── placement (action_bubble.float_at / rect_in) ─────────────────────── */

static void natural_size(GtkWidget *widget, int for_width, int *width, int *height) {
  int w = 0, h = 0;
  gtk_widget_measure(widget, GTK_ORIENTATION_HORIZONTAL, -1, NULL, &w, NULL, NULL);
  if (for_width > 0)
    w = for_width;
  gtk_widget_measure(widget, GTK_ORIENTATION_VERTICAL, w, NULL, &h, NULL, NULL);
  *width = w;
  *height = h;
}

LumaFloatSide luma_ui_float_at(GtkWidget *host, GtkWidget *widget, const GdkRectangle *rect,
                               LumaFloatSide prefer, LumaFloatAlign align, int offset, int edge, int inset,
                               int width) {
  g_return_val_if_fail(GTK_IS_WIDGET(host) && GTK_IS_WIDGET(widget) && rect != NULL, LUMA_FLOAT_ABOVE);
  if (offset < 0)
    offset = LUMA_UI_SELECTION_BUBBLE_OFFSET;
  if (edge < 0)
    edge = LUMA_UI_SELECTION_BUBBLE_EDGE;
  if (inset < 0)
    inset = LUMA_UI_SELECTION_BUBBLE_INSET;
  gtk_widget_set_halign(widget, GTK_ALIGN_START);
  gtk_widget_set_valign(widget, GTK_ALIGN_START);
  gtk_widget_set_margin_start(widget, 0);
  gtk_widget_set_margin_top(widget, 0);
  gtk_widget_set_margin_end(widget, 0);
  gtk_widget_set_margin_bottom(widget, 0);
  if (width > 0)
    gtk_widget_set_size_request(widget, width, -1);
  int bw, bh;
  natural_size(widget, width > 0 ? width : -1, &bw, &bh);
  int hw = gtk_widget_get_width(host), hh = gtk_widget_get_height(host);
  int above_y = rect->y - bh - offset;
  int below_y = rect->y + rect->height + offset;
  LumaFloatSide side;
  if (prefer == LUMA_FLOAT_ABOVE)
    side = above_y >= edge ? LUMA_FLOAT_ABOVE : LUMA_FLOAT_BELOW;
  else
    side = (below_y + bh <= hh - edge || above_y < edge) ? LUMA_FLOAT_BELOW : LUMA_FLOAT_ABOVE;
  double y = side == LUMA_FLOAT_ABOVE ? above_y : below_y;
  /* Taller than the room on either side of the rectangle: its edges stay inside the host (float_at). */
  if (hh > 0)
    y = MAX(edge, MIN(y, MAX(edge, hh - bh - edge)));
  double x;
  if (align == LUMA_FLOAT_ALIGN_START)
    x = rect->x;
  else if (align == LUMA_FLOAT_ALIGN_END)
    x = rect->x + rect->width - bw;
  else
    x = rect->x + rect->width / 2.0 - bw / 2.0;
  if (hw > 0)
    x = MAX(inset, MIN(hw - bw - inset, x));
  if (gtk_widget_get_direction(host) == GTK_TEXT_DIR_RTL && hw > 0)
    x = hw - x - bw; /* START is the right edge: measure the margin from there */
  gtk_widget_set_margin_start(widget, MAX(0, (int)round(x)));
  gtk_widget_set_margin_top(widget, MAX(0, (int)round(y)));
  luma_ui_set_css_class(widget, "below", side == LUMA_FLOAT_BELOW);
  return side;
}

void luma_ui_float_at_point(GtkWidget *host, GtkWidget *widget, double x, double y, int edge) {
  g_return_if_fail(GTK_IS_WIDGET(host) && GTK_IS_WIDGET(widget));
  gtk_widget_set_halign(widget, GTK_ALIGN_START);
  gtk_widget_set_valign(widget, GTK_ALIGN_START);
  gtk_widget_set_margin_start(widget, 0);
  gtk_widget_set_margin_top(widget, 0);
  gtk_widget_set_margin_end(widget, 0);
  gtk_widget_set_margin_bottom(widget, 0);
  int bw, bh;
  natural_size(widget, -1, &bw, &bh);
  int hw = gtk_widget_get_width(host), hh = gtk_widget_get_height(host);
  gboolean rtl = gtk_widget_get_direction(host) == GTK_TEXT_DIR_RTL;
  /* In the reading direction: start at the point, else end at it. */
  double forward = rtl ? x - bw : x, backward = rtl ? x : x - bw;
  gboolean forward_fits = hw <= 0 || (forward >= edge && forward <= hw - bw - edge);
  gboolean backward_fits = hw <= 0 || (backward >= edge && backward <= hw - bw - edge);
  double left = !forward_fits && backward_fits ? backward : forward;
  if (hw > 0)
    left = MAX(edge, MIN(left, hw - bw - edge));
  double top = y;
  gboolean up = FALSE;
  if (hh > 0 && y + bh > hh - edge) {
    if (y - bh >= edge) {
      top = y - bh;
      up = TRUE;
    } else {
      top = MAX(edge, hh - bh - edge);
    }
  }
  if (rtl && hw > 0)
    left = hw - left - bw;
  gtk_widget_set_margin_start(widget, MAX(0, (int)round(left)));
  gtk_widget_set_margin_top(widget, MAX(0, (int)round(top)));
  luma_ui_set_css_class(widget, "below", !up);
}

GdkRectangle luma_ui_rect_in(GtkWidget *host, GtkWidget *widget, const GdkRectangle *rect) {
  GdkRectangle out = {0, 0, 0, 0};
  g_return_val_if_fail(GTK_IS_WIDGET(host) && GTK_IS_WIDGET(widget), out);
  if (rect == NULL) {
    graphene_rect_t bounds;
    if (gtk_widget_compute_bounds(widget, host, &bounds)) {
      out.x = (int)bounds.origin.x;
      out.y = (int)bounds.origin.y;
      out.width = (int)bounds.size.width;
      out.height = (int)bounds.size.height;
    } else {
      out.width = gtk_widget_get_width(widget);
      out.height = gtk_widget_get_height(widget);
    }
    return out;
  }
  graphene_point_t point;
  if (gtk_widget_compute_point(widget, host, &GRAPHENE_POINT_INIT((float)rect->x, (float)rect->y), &point)) {
    out.x = (int)point.x;
    out.y = (int)point.y;
  } else {
    out.x = rect->x;
    out.y = rect->y;
  }
  out.width = rect->width;
  out.height = rect->height;
  return out;
}

/* ── rows ─────────────────────────────────────────────────────────────── */

static void activate_detailed(GtkWidget *where, const char *detailed);
static void switch_view_gone(gpointer data, GObject *gone);

LumaMenuRow *luma_menu_row_new(LumaMenuRowKind kind, const char *label, const char *icon, GIcon *gicon,
                               const char *note, const char *action, gboolean selected) {
  LumaMenuRow *row = g_new0(LumaMenuRow, 1);
  row->kind = kind;
  row->label = g_strdup(label);
  row->icon = g_strdup(icon);
  row->gicon = gicon != NULL ? g_object_ref(gicon) : NULL;
  row->note = g_strdup(note);
  row->action = g_strdup(action);
  row->selected = selected;
  return row;
}

void luma_menu_row_free(LumaMenuRow *row) {
  if (row == NULL)
    return;
  g_free(row->label);
  g_free(row->icon);
  g_clear_object(&row->gicon);
  g_free(row->note);
  g_free(row->description);
  g_free(row->action);
  g_free(row->shortcut);
  g_clear_pointer(&row->rows, g_ptr_array_unref);
  if (row->views != NULL)
    for (guint i = 0; i < row->views->len; i++)
    {
      GObject *view = g_ptr_array_index(row->views, i);
      g_object_weak_unref(view, switch_view_gone, row);
      g_object_set_data(view, "luma-menu-switch-row", NULL);
    }
  g_clear_pointer(&row->views, g_ptr_array_unref);
  g_free(row);
}

static void switch_view_sync(GtkWidget *button, gboolean active) {
  luma_ui_set_css_class(button, "checked", active);
  gtk_accessible_update_state(GTK_ACCESSIBLE(button), GTK_ACCESSIBLE_STATE_CHECKED,
                              active ? GTK_ACCESSIBLE_TRISTATE_TRUE : GTK_ACCESSIBLE_TRISTATE_FALSE, -1);
  GtkWidget *sw = g_object_get_data(G_OBJECT(button), "luma-menu-switch");
  if (sw != NULL && gtk_switch_get_active(GTK_SWITCH(sw)) != active) {
    gtk_switch_set_active(GTK_SWITCH(sw), active);
    gtk_switch_set_state(GTK_SWITCH(sw), active);
  }
}

void luma_menu_row_set_active(LumaMenuRow *row, gboolean active) {
  g_return_if_fail(row != NULL && row->kind == LUMA_MENU_ROW_SWITCH);
  row->selected = !!active;
  if (row->views != NULL)
    for (guint i = 0; i < row->views->len; i++)
      switch_view_sync(g_ptr_array_index(row->views, i), row->selected);
}

static void switch_view_gone(gpointer data, GObject *gone) {
  LumaMenuRow *row = data;
  if (row->views != NULL)
    g_ptr_array_remove_fast(row->views, gone);
}

static void switch_row_clicked(GtkButton *button, gpointer user_data G_GNUC_UNUSED) {
  LumaMenuRow *row = g_object_get_data(G_OBJECT(button), "luma-menu-switch-row");
  if (row == NULL)
    return;
  luma_menu_row_set_active(row, !row->selected);
  GtkWidget *where = g_object_get_data(G_OBJECT(button), "luma-menu-switch-where");
  if (where != NULL && row->action != NULL)
    activate_detailed(where, row->action);
}

static void switch_where_gone(gpointer data, GObject *gone G_GNUC_UNUSED) {
  g_object_set_data(G_OBJECT(data), "luma-menu-switch-where", NULL);
}

static void switch_view_dispose(GtkWidget *button, gpointer data G_GNUC_UNUSED) {
  GtkWidget *where = g_object_get_data(G_OBJECT(button), "luma-menu-switch-where");
  if (where != NULL)
    g_object_weak_unref(G_OBJECT(where), switch_where_gone, button);
  g_object_set_data(G_OBJECT(button), "luma-menu-switch-where", NULL);
}


GtkWidget *luma_menu_switch_row_new(LumaMenuRow *row, const char *css, GtkWidget *where) {
  g_return_val_if_fail(row != NULL && row->kind == LUMA_MENU_ROW_SWITCH, NULL);
  /* v70 .mi[role=switch]: the words (a second, quieter line when there is one), the kit switch at the end. In a
   * menu, assistive technology reads it as a checkable menu item; the drawn switch is the row's own state. */
  GtkWidget *button = g_object_new(GTK_TYPE_BUTTON, "accessible-role", GTK_ACCESSIBLE_ROLE_MENU_ITEM_CHECKBOX, NULL);
  gtk_widget_add_css_class(button, css);
  gtk_widget_add_css_class(button, "lumaui-menu-switch-row");
  gboolean described = row->note != NULL && *row->note != '\0';
  if (described)
    gtk_widget_add_css_class(button, "rich");
  /* each surface's own line: the card's 10 apart, the drawer's and the bar panel's gaps from their tokens */
  gboolean card = g_str_equal(css, "lumaui-menu-item");
  gboolean panel = g_str_equal(css, "lumaui-panel-row");
  GtkWidget *line = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, card ? 10 : 0);
  if (!card)
    gtk_widget_add_css_class(line, panel ? "lumaui-panel-row-line" : "lumaui-menu-line");
  if (row->icon != NULL && *row->icon != '\0') {
    GtkWidget *glyph = luma_ui_icon_image(row->icon, 0);
    if (!card)
      gtk_widget_add_css_class(glyph, panel ? "lumaui-ac-panel-icon" : "lumaui-menu-icon");
    gtk_box_append(GTK_BOX(line), glyph);
  }
  GtkWidget *text = gtk_box_new(GTK_ORIENTATION_VERTICAL, 1);
  gtk_widget_set_valign(text, GTK_ALIGN_CENTER);
  gtk_widget_set_hexpand(text, TRUE);
  GtkWidget *words = gtk_label_new(row->label);
  gtk_label_set_xalign(GTK_LABEL(words), 0);
  gtk_label_set_ellipsize(GTK_LABEL(words), PANGO_ELLIPSIZE_END);
  gtk_label_set_max_width_chars(GTK_LABEL(words), 40); /* a menu's width, whatever the words */
  if (!card)
    gtk_widget_add_css_class(words, panel ? "lumaui-panel-row-title" : "lumaui-menu-label");
  gtk_box_append(GTK_BOX(text), words);
  if (described) {
    GtkWidget *detail = gtk_label_new(row->note);
    gtk_label_set_xalign(GTK_LABEL(detail), 0);
    gtk_label_set_wrap(GTK_LABEL(detail), TRUE);
    gtk_label_set_max_width_chars(GTK_LABEL(detail), 40);
    gtk_widget_add_css_class(detail, "lumaui-menu-description");
    gtk_box_append(GTK_BOX(text), detail);
  }
  gtk_box_append(GTK_BOX(line), text);
  GtkWidget *sw = luma_switch_new(FALSE);
  gtk_widget_set_can_target(sw, FALSE);
  gtk_widget_set_focusable(sw, FALSE);
  gtk_accessible_update_state(GTK_ACCESSIBLE(sw), GTK_ACCESSIBLE_STATE_HIDDEN, TRUE, -1);
  gtk_box_append(GTK_BOX(line), sw);
  gtk_button_set_child(GTK_BUTTON(button), line);
  g_object_set_data(G_OBJECT(button), "luma-menu-switch", sw);
  g_autofree char *name = described ? g_strdup_printf("%s, %s", row->label, row->note) : g_strdup(row->label);
  luma_ui_set_accessible_label(button, name);
  if (row->views == NULL)
    row->views = g_ptr_array_new();
  g_ptr_array_add(row->views, button);
  g_object_weak_ref(G_OBJECT(button), switch_view_gone, row);
  g_object_set_data(G_OBJECT(button), "luma-menu-switch-row", row);
  if (where != NULL) { /* a card has no fixed place: it activates on the anchor it opened from */
    g_object_weak_ref(G_OBJECT(where), switch_where_gone, button);
    g_object_set_data(G_OBJECT(button), "luma-menu-switch-where", where);
  }
  g_signal_connect(button, "destroy", G_CALLBACK(switch_view_dispose), NULL);
  g_signal_connect(button, "clicked", G_CALLBACK(switch_row_clicked), NULL);
  switch_view_sync(button, row->selected);
  return button;
}

/* Activate a detailed action name on @where, as MenuItem.on_activate would. */
static void activate_detailed(GtkWidget *where, const char *detailed) {
  g_autofree char *name = NULL;
  g_autoptr(GVariant) target = NULL;
  g_autoptr(GError) error = NULL;
  if (!g_action_parse_detailed_name(detailed, &name, &target, &error)) {
    g_critical("menu row: %s", error->message);
    return;
  }
  luma_ui_activate_action(where, name, target);
}

/* ── MenuDrawer ───────────────────────────────────────────────────────── */

enum { CLOSED, N_DRAWER_SIGNALS };
static guint drawer_signals[N_DRAWER_SIGNALS];

struct _LumaMenuDrawer {
  GtkBox parent_instance;
  GtkWidget *pages;
  GtkWidget *scroller;
  LumaModalHandle *handle; /* weak; the card keeps it */
  GtkWidget *where;        /* the widget actions are activated on */
  char *title;
  int depth;
  gboolean closed;
};

G_DEFINE_FINAL_TYPE(LumaMenuDrawer, luma_menu_drawer, GTK_TYPE_BOX)

static void luma_menu_drawer_dispose(GObject *object) {
  LumaMenuDrawer *self = LUMA_MENU_DRAWER(object);
  g_clear_weak_pointer(&self->handle);
  g_clear_object(&self->where);
  G_OBJECT_CLASS(luma_menu_drawer_parent_class)->dispose(object);
}

static void luma_menu_drawer_finalize(GObject *object) {
  g_free(LUMA_MENU_DRAWER(object)->title);
  G_OBJECT_CLASS(luma_menu_drawer_parent_class)->finalize(object);
}

static void luma_menu_drawer_class_init(LumaMenuDrawerClass *klass) {
  G_OBJECT_CLASS(klass)->dispose = luma_menu_drawer_dispose;
  G_OBJECT_CLASS(klass)->finalize = luma_menu_drawer_finalize;
  gtk_widget_class_set_accessible_role(GTK_WIDGET_CLASS(klass), GTK_ACCESSIBLE_ROLE_MENU);
  /**
   * LumaMenuDrawer::closed:
   * @self: the drawer
   *
   * The drawer closed: a row was chosen, or it was cancelled (Esc, a tap
   * outside, a swipe down), or luma_menu_drawer_close(). Emitted once.
   */
  drawer_signals[CLOSED] = g_signal_new("closed", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL,
                                        NULL, G_TYPE_NONE, 0);
}

static void luma_menu_drawer_init(LumaMenuDrawer *self) {
  luma_ui_install();
  gtk_orientable_set_orientation(GTK_ORIENTABLE(self), GTK_ORIENTATION_VERTICAL);
  gtk_widget_add_css_class(GTK_WIDGET(self), "lumaui-menu-drawer");
  GtkWidget *grab = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_halign(grab, GTK_ALIGN_CENTER);
  gtk_widget_add_css_class(grab, "lumaui-drawer-handle");
  gtk_box_append(GTK_BOX(self), grab);
  self->pages = gtk_stack_new();
  gtk_stack_set_transition_type(GTK_STACK(self->pages), GTK_STACK_TRANSITION_TYPE_SLIDE_LEFT_RIGHT);
  gtk_stack_set_transition_duration(GTK_STACK(self->pages), luma_ui_duration(LUMA_UI_MOTION_MORPH_MS, FALSE));
  gtk_stack_set_vhomogeneous(GTK_STACK(self->pages), FALSE);
  gtk_stack_set_interpolate_size(GTK_STACK(self->pages), TRUE);
  self->scroller = gtk_scrolled_window_new();
  gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(self->scroller), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
  gtk_scrolled_window_set_propagate_natural_height(GTK_SCROLLED_WINDOW(self->scroller), TRUE);
  gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(self->scroller), self->pages);
  gtk_box_append(GTK_BOX(self), self->scroller);
}

static LumaMenuDrawer *drawer_new(const char *title) {
  LumaMenuDrawer *self = g_object_new(LUMA_TYPE_MENU_DRAWER, NULL);
  self->title = g_strdup(title);
  if (title != NULL && *title != '\0')
    luma_ui_set_accessible_label(GTK_WIDGET(self), title);
  return self;
}

static GtkWidget *menu_heading(const char *text) {
  GtkWidget *label = g_object_new(GTK_TYPE_LABEL, "label", text, "xalign", 0.0f, "ellipsize",
                                  PANGO_ELLIPSIZE_END, "accessible-role", GTK_ACCESSIBLE_ROLE_HEADING, NULL);
  gtk_widget_add_css_class(label, "lumaui-menu-heading");
  return label;
}

static GtkWidget *menu_separator(void) {
  GtkWidget *rule = g_object_new(GTK_TYPE_BOX, "accessible-role", GTK_ACCESSIBLE_ROLE_SEPARATOR, NULL);
  gtk_widget_add_css_class(rule, "lumaui-menu-separator");
  return rule;
}

/* MenuDrawer._row, for the rows C menus have (no registry: no description,
 * shortcut, count, check or danger). */
static GtkWidget *menu_row(const char *label, const char *icon, GIcon *gicon, const char *note, gboolean selected,
                           gboolean submenu, const char *css) {
  GtkWidget *row = g_object_new(GTK_TYPE_BUTTON, "accessible-role", GTK_ACCESSIBLE_ROLE_MENU_ITEM, NULL);
  gtk_widget_add_css_class(row, "lumaui-menu-row");
  if (css != NULL)
    gtk_widget_add_css_class(row, css);
  GtkWidget *line = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(line, "lumaui-menu-line");
  if (selected)
    gtk_widget_add_css_class(row, "on");
  if (gicon != NULL) {
    GtkWidget *glyph = gtk_image_new_from_gicon(gicon);
    gtk_widget_add_css_class(glyph, "lumaui-app-icon");
    gtk_box_append(GTK_BOX(line), glyph);
  } else if (icon != NULL && *icon != '\0') {
    GtkWidget *glyph = luma_ui_icon_image(icon, 0);
    gtk_widget_add_css_class(glyph, "lumaui-menu-icon");
    gtk_box_append(GTK_BOX(line), glyph);
  }
  GtkWidget *text = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_valign(text, GTK_ALIGN_CENTER);
  gtk_widget_set_hexpand(text, TRUE);
  GtkWidget *words = gtk_label_new(label);
  gtk_label_set_xalign(GTK_LABEL(words), 0);
  gtk_label_set_ellipsize(GTK_LABEL(words), PANGO_ELLIPSIZE_END);
  gtk_widget_add_css_class(words, "lumaui-menu-label");
  gtk_box_append(GTK_BOX(text), words);
  gtk_box_append(GTK_BOX(line), text);
  if (note != NULL && *note != '\0') {
    GtkWidget *quiet = gtk_label_new(note);
    gtk_widget_add_css_class(quiet, "lumaui-menu-note");
    gtk_box_append(GTK_BOX(line), quiet);
  }
  if (submenu) {
    GtkWidget *chevron = luma_ui_icon_image("chevron-right", 0);
    gtk_widget_add_css_class(chevron, "lumaui-menu-chevron");
    gtk_box_append(GTK_BOX(line), chevron);
  }
  gtk_button_set_child(GTK_BUTTON(row), line);
  g_autofree char *spoken = note != NULL && *note != '\0' ? g_strdup_printf("%s, %s", label, note) : g_strdup(label);
  luma_ui_set_accessible_label(row, spoken);
  return row;
}

static void drawer_closed(LumaMenuDrawer *self) {
  if (self->closed)
    return;
  self->closed = TRUE;
  g_signal_emit(self, drawer_signals[CLOSED], 0);
}

static gboolean focus_page(gpointer user_data) {
  gtk_widget_child_focus(GTK_WIDGET(user_data), GTK_DIR_TAB_FORWARD);
  g_object_unref(user_data);
  return G_SOURCE_REMOVE;
}

static void drawer_push(LumaMenuDrawer *self, GtkWidget *page, gboolean root) {
  self->depth = root ? 0 : self->depth + 1;
  g_autofree char *name = g_strdup_printf("page-%d", self->depth);
  GtkWidget *old = gtk_stack_get_child_by_name(GTK_STACK(self->pages), name);
  if (old != NULL)
    gtk_stack_remove(GTK_STACK(self->pages), old);
  gtk_stack_add_named(GTK_STACK(self->pages), page, name);
  gtk_stack_set_visible_child(GTK_STACK(self->pages), page);
  if (!root)
    g_idle_add(focus_page, g_object_ref(page));
}

typedef struct {
  GtkStack *stack;
  GtkWidget *page;
} PageRemoval;

static gboolean remove_page(gpointer user_data) {
  PageRemoval *removal = user_data;
  if (gtk_widget_get_parent(removal->page) == GTK_WIDGET(removal->stack))
    gtk_stack_remove(removal->stack, removal->page);
  g_object_unref(removal->stack);
  g_object_unref(removal->page);
  g_free(removal);
  return G_SOURCE_REMOVE;
}

static void drawer_pop(LumaMenuDrawer *self) {
  if (self->depth == 0)
    return;
  GtkWidget *current = gtk_stack_get_visible_child(GTK_STACK(self->pages));
  self->depth--;
  g_autofree char *name = g_strdup_printf("page-%d", self->depth);
  GtkWidget *previous = gtk_stack_get_child_by_name(GTK_STACK(self->pages), name);
  gtk_stack_set_visible_child(GTK_STACK(self->pages), previous);
  PageRemoval *removal = g_new0(PageRemoval, 1);
  removal->stack = GTK_STACK(g_object_ref(self->pages));
  removal->page = g_object_ref(current);
  g_timeout_add(MAX(1u, gtk_stack_get_transition_duration(GTK_STACK(self->pages))), remove_page, removal);
  g_idle_add(focus_page, g_object_ref(previous));
}

static void back_clicked(GtkButton *button G_GNUC_UNUSED, gpointer user_data) { drawer_pop(user_data); }

static GtkWidget *drawer_page(LumaMenuDrawer *self, const char *title, gboolean back) {
  GtkWidget *page = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_add_css_class(page, "lumaui-menu-page");
  if (back) {
    GtkWidget *row = menu_row(title != NULL && *title != '\0' ? title : "Back", "chevron-left", NULL, NULL, FALSE,
                              FALSE, "back");
    g_signal_connect_object(row, "clicked", G_CALLBACK(back_clicked), self, 0);
    gtk_box_append(GTK_BOX(page), row);
  } else if (title != NULL && *title != '\0') {
    gtk_box_append(GTK_BOX(page), menu_heading(title));
  }
  luma_ui_arrow_keys(page, GTK_ORIENTATION_VERTICAL, FALSE);
  return page;
}

typedef struct {
  GtkWidget *where;
  char *name;
  GVariant *target;
  char *detailed;
} Choice;

static gboolean run_choice(gpointer user_data) {
  Choice *choice = user_data;
  if (choice->detailed != NULL)
    activate_detailed(choice->where, choice->detailed);
  else if (choice->name != NULL)
    luma_ui_activate_action(choice->where, choice->name, choice->target);
  g_object_unref(choice->where);
  g_free(choice->name);
  g_free(choice->detailed);
  g_clear_pointer(&choice->target, g_variant_unref);
  g_free(choice);
  return G_SOURCE_REMOVE;
}

/* Close, then run: an action may rebuild the widget the menu opened from. */
static void drawer_choose(LumaMenuDrawer *self, Choice *choice) {
  g_object_ref(self);
  if (self->handle != NULL)
    luma_modal_handle_close(self->handle);
  drawer_closed(self);
  if (choice != NULL && choice->where != NULL)
    g_idle_add(run_choice, choice);
  else if (choice != NULL)
    run_choice(choice);
  g_object_unref(self);
}

static void model_row_clicked(GtkButton *button, gpointer user_data) {
  LumaMenuDrawer *self = LUMA_MENU_DRAWER(user_data);
  if (self->where == NULL)
    return;
  Choice *choice = g_new0(Choice, 1);
  choice->where = g_object_ref(self->where);
  choice->name = g_strdup(g_object_get_data(G_OBJECT(button), "luma-menu-action"));
  GVariant *target = g_object_get_data(G_OBJECT(button), "luma-menu-target");
  choice->target = target != NULL ? g_variant_ref(target) : NULL;
  drawer_choose(self, choice);
}

static GtkWidget *model_page(LumaMenuDrawer *self, GMenuModel *model, const char *title, gboolean back);

static void submenu_clicked(GtkButton *button, gpointer user_data) {
  LumaMenuDrawer *self = LUMA_MENU_DRAWER(user_data);
  GMenuModel *submenu = g_object_get_data(G_OBJECT(button), "luma-menu-submenu");
  const char *label = g_object_get_data(G_OBJECT(button), "luma-menu-label");
  drawer_push(self, model_page(self, submenu, label, TRUE), FALSE);
}

static char *without_mnemonic(const char *text) {
  GString *out = g_string_new(NULL);
  for (const char *c = text; *c != '\0'; c++)
    if (*c != '_')
      g_string_append_c(out, *c);
  return g_string_free(out, FALSE);
}

static void fill_from_model(LumaMenuDrawer *self, GtkWidget *page, GMenuModel *model) {
  gboolean wrote = FALSE;
  int n = g_menu_model_get_n_items(model);
  for (int index = 0; index < n; index++) {
    g_autoptr(GMenuModel) section = g_menu_model_get_item_link(model, index, G_MENU_LINK_SECTION);
    g_autofree char *text = NULL;
    if (!g_menu_model_get_item_attribute(model, index, G_MENU_ATTRIBUTE_LABEL, "s", &text))
      text = g_strdup("");
    if (section != NULL) {
      if (wrote)
        gtk_box_append(GTK_BOX(page), menu_separator());
      if (*text != '\0')
        gtk_box_append(GTK_BOX(page), menu_heading(text));
      fill_from_model(self, page, section);
      wrote = TRUE;
      continue;
    }
    g_autoptr(GMenuModel) submenu = g_menu_model_get_item_link(model, index, G_MENU_LINK_SUBMENU);
    g_autofree char *action = NULL;
    g_menu_model_get_item_attribute(model, index, G_MENU_ATTRIBUTE_ACTION, "s", &action);
    GVariant *target = g_menu_model_get_item_attribute_value(model, index, G_MENU_ATTRIBUTE_TARGET, NULL);
    g_autofree char *plain = without_mnemonic(text);
    GtkWidget *row = menu_row(plain, NULL, NULL, NULL, FALSE, submenu != NULL, NULL);
    if (submenu != NULL) {
      g_object_set_data_full(G_OBJECT(row), "luma-menu-submenu", g_object_ref(submenu), g_object_unref);
      g_object_set_data_full(G_OBJECT(row), "luma-menu-label", g_strdup(plain), g_free);
      g_signal_connect_object(row, "clicked", G_CALLBACK(submenu_clicked), self, 0);
    } else if (action != NULL) {
      g_object_set_data_full(G_OBJECT(row), "luma-menu-action", g_strdup(action), g_free);
      if (target != NULL)
        g_object_set_data_full(G_OBJECT(row), "luma-menu-target", g_variant_ref(target),
                               (GDestroyNotify)g_variant_unref);
      g_signal_connect_object(row, "clicked", G_CALLBACK(model_row_clicked), self, 0);
    }
    g_clear_pointer(&target, g_variant_unref);
    gtk_box_append(GTK_BOX(page), row);
    wrote = TRUE;
  }
}

static GtkWidget *model_page(LumaMenuDrawer *self, GMenuModel *model, const char *title, gboolean back) {
  GtkWidget *page = drawer_page(self, title, back);
  fill_from_model(self, page, model);
  return page;
}

static void handle_cancelled(LumaModalHandle *handle G_GNUC_UNUSED, gpointer user_data) {
  drawer_closed(LUMA_MENU_DRAWER(user_data));
}

static gboolean drawer_show(LumaMenuDrawer *self, GtkWidget *where) {
  LumaLayerHost *host = luma_layer_host_window_host(where);
  if (host == NULL) {
    g_critical("a menu drawer needs a widget that is inside a window");
    return FALSE;
  }
  int height = gtk_widget_get_height(GTK_WIDGET(host));
  if (height > 0)
    gtk_scrolled_window_set_max_content_height(GTK_SCROLLED_WINDOW(self->scroller),
                                               MAX(120, (int)(height * LUMA_UI_DRAWER_MAX_HEIGHT_PCT / 100.0) - 40));
  LumaModalHandle *handle = luma_layer_host_present_modal(host, GTK_WIDGET(self), NULL, LUMA_DRAWER_MODE_ALWAYS);
  if (handle == NULL)
    return FALSE;
  g_set_weak_pointer(&self->handle, handle);
  g_signal_connect_object(handle, "cancelled", G_CALLBACK(handle_cancelled), self, 0);
  return TRUE;
}

static LumaMenuDrawer *drawer_present(LumaMenuDrawer *self, GtkWidget *where, GtkWidget *page) {
  g_set_object(&self->where, where);
  drawer_push(self, page, TRUE);
  if (!drawer_show(self, where)) {
    g_object_ref_sink(self);
    g_object_unref(self);
    return NULL;
  }
  return self;
}

LumaMenuDrawer *luma_menu_drawer_present_model(GtkWidget *where, GMenuModel *model, const char *title) {
  g_return_val_if_fail(GTK_IS_WIDGET(where), NULL);
  g_return_val_if_fail(G_IS_MENU_MODEL(model), NULL);
  LumaMenuDrawer *self = drawer_new(title);
  return drawer_present(self, where, model_page(self, model, title, FALSE));
}

LumaMenuDrawer *luma_menu_drawer_present_child(GtkWidget *where, GtkWidget *child,
                                               const char *title) {
  g_return_val_if_fail(GTK_IS_WIDGET(where), NULL);
  g_return_val_if_fail(GTK_IS_WIDGET(child), NULL);
  g_return_val_if_fail(gtk_widget_get_parent(child) == NULL, NULL);
  LumaMenuDrawer *self = drawer_new(title);
  GtkWidget *page = drawer_page(self, title, FALSE);
  gtk_box_append(GTK_BOX(page), child);
  return drawer_present(self, where, page);
}

static void item_row_clicked(GtkButton *button, gpointer user_data) {
  LumaMenuDrawer *self = LUMA_MENU_DRAWER(user_data);
  const char *detailed = g_object_get_data(G_OBJECT(button), "luma-menu-action");
  Choice *choice = NULL;
  if (detailed != NULL && self->where != NULL) {
    choice = g_new0(Choice, 1);
    choice->where = g_object_ref(self->where);
    choice->detailed = g_strdup(detailed);
  }
  drawer_choose(self, choice);
}

static void items_fill(LumaMenuDrawer *self, GtkWidget *page, GPtrArray *rows, GtkWidget *where);

/* A submenu row: its rows as a page pushed in place, with Back. */
static void items_submenu_clicked(GtkButton *button, gpointer user_data) {
  LumaMenuDrawer *self = LUMA_MENU_DRAWER(user_data);
  GPtrArray *rows = g_object_get_data(G_OBJECT(button), "luma-menu-rows");
  const char *title = g_object_get_data(G_OBJECT(button), "luma-menu-title");
  if (rows == NULL || self->where == NULL)
    return;
  GtkWidget *page = drawer_page(self, title, TRUE);
  items_fill(self, page, rows, self->where);
  drawer_push(self, page, FALSE);
}

static void items_fill(LumaMenuDrawer *self, GtkWidget *page, GPtrArray *rows, GtkWidget *where) {
  for (guint i = 0; i < rows->len; i++) {
    LumaMenuRow *row = g_ptr_array_index(rows, i);
    if (row->kind == LUMA_MENU_ROW_SEPARATOR) {
      gtk_box_append(GTK_BOX(page), menu_separator());
    } else if (row->kind == LUMA_MENU_ROW_HEADING) {
      gtk_box_append(GTK_BOX(page), menu_heading(row->label));
    } else if (row->kind == LUMA_MENU_ROW_SWITCH) {
      /* a switch flips in place; the drawer stays up, as the card does */
      gtk_box_append(GTK_BOX(page), luma_menu_switch_row_new(row, "lumaui-menu-row", where));
    } else if (row->kind == LUMA_MENU_ROW_SUBMENU) {
      GtkWidget *button = menu_row(row->label, row->icon, row->gicon, row->note, FALSE, TRUE, NULL);
      g_object_set_data_full(G_OBJECT(button), "luma-menu-rows", g_ptr_array_ref(row->rows),
                             (GDestroyNotify)g_ptr_array_unref);
      g_object_set_data_full(G_OBJECT(button), "luma-menu-title", g_strdup(row->label), g_free);
      g_signal_connect_object(button, "clicked", G_CALLBACK(items_submenu_clicked), self, 0);
      gtk_box_append(GTK_BOX(page), button);
    } else {
      GtkWidget *button = menu_row(row->label, row->icon, row->gicon, row->note, row->selected, FALSE, NULL);
      /* A picker's drawer marks the chosen value too (v70 .cfpop in its phone drawer). */
      gboolean picker = g_object_get_data(G_OBJECT(where), "luma-menu-picker") != NULL;
      if (row->selected && (picker || g_object_get_data(G_OBJECT(where), "luma-menu-check-chosen") != NULL)) {
        GtkWidget *check = luma_ui_icon_image("check", 0);
        gtk_widget_add_css_class(check, "lumaui-menu-check");
        if (picker)
          gtk_widget_add_css_class(check, "picker");
        gtk_box_append(GTK_BOX(gtk_button_get_child(GTK_BUTTON(button))), check);
      }
      if (row->action != NULL)
        g_object_set_data_full(G_OBJECT(button), "luma-menu-action", g_strdup(row->action), g_free);
      g_signal_connect_object(button, "clicked", G_CALLBACK(item_row_clicked), self, 0);
      gtk_box_append(GTK_BOX(page), button);
    }
  }
}

LumaMenuDrawer *luma_menu_drawer_present_items(GtkWidget *where, GPtrArray *rows, const char *title) {
  g_return_val_if_fail(GTK_IS_WIDGET(where), NULL);
  g_return_val_if_fail(rows != NULL, NULL);
  LumaMenuDrawer *self = drawer_new(title);
  GtkWidget *page = drawer_page(self, title, FALSE);
  items_fill(self, page, rows, where);
  return drawer_present(self, where, page);
}

void luma_menu_drawer_close(LumaMenuDrawer *self) {
  g_return_if_fail(LUMA_IS_MENU_DRAWER(self));
  if (self->handle == NULL)
    return;
  g_object_ref(self);
  luma_modal_handle_close(self->handle);
  drawer_closed(self);
  g_object_unref(self);
}

/* ── FloatingMenu ─────────────────────────────────────────────────────── */

struct _LumaFloatingMenu {
  GtkBox parent_instance;
  LumaFloatAlign align;
  GPtrArray *rows;    /* LumaMenuRow */
  GPtrArray *buttons; /* the item buttons, children */
  GtkWidget *handle_bar;
  LumaMenuDrawer *drawer; /* weak */
  LumaActionCenter *grown_center; /* weak, menu holds itself until this panel closes */
  gulong grown_handler;
  GtkWidget *grow_host;  /* weak: an app's own drawer the menu grows on a phone (set_grow_host) */
  int grow_columns;
  GtkWidget *grown;      /* weak: the rows grown in their host (luma_floating_menu_grow) while open */
  GtkWidget *catcher;
  GtkWidget *host;       /* weak */
  GtkWidget *anchor;     /* weak: focus returns and actions go here */
  GtkEventController *keys;
  GtkWidget *keys_root; /* weak */
  gboolean held;        /* a reference held while open */
  gboolean picker;      /* v70 .cfpop: the chosen item carries a check; as wide as its anchor, 200 at least */
  gboolean check_chosen; /* lumakit .mi.on .ck: the chosen row ends in a check in an ordinary menu */
  /* Opened at a point (popup_at), in the anchor's coordinates. */
  gboolean at_point;
  double point_x, point_y;
  /* Cascades. */
  LumaFloatingMenu *parent_menu; /* the menu this one opened from, while open */
  LumaFloatingMenu *open_submenu; /* strong while open */
  GtkWidget *submenu_button;     /* the row it opened from */
  GtkWidget *hovered;            /* the row under the pointer */
  guint switch_id;
  double pointer[2][2]; /* the pointer's last two points, host coordinates */
  guint pointer_n;
  /* A menu taller than its window scrolls (FloatingMenu._present); a long one has a search field. */
  GtkWidget *scroll;
  GtkWidget *search;
  GtkWidget *no_match;
};

#define SUBMENU_GRACE_MS 250

static void submenu_close(LumaFloatingMenu *self);

G_DEFINE_FINAL_TYPE(LumaFloatingMenu, luma_floating_menu, GTK_TYPE_BOX)

/* The box the rows are in: the menu itself, or the scrolled box once it scrolls. */
static GtkWidget *rows_box(LumaFloatingMenu *self) {
  if (self->scroll == NULL)
    return GTK_WIDGET(self);
  GtkWidget *child = gtk_scrolled_window_get_child(GTK_SCROLLED_WINDOW(self->scroll));
  return GTK_IS_VIEWPORT(child) ? gtk_viewport_get_child(GTK_VIEWPORT(child)) : child;
}

static void menu_append(LumaFloatingMenu *self, GtkWidget *row) {
  gtk_box_append(GTK_BOX(rows_box(self)), row);
}

/* FloatingMenu._present: a menu taller than its window keeps every row reachable by scrolling, at most the
 * window's height less 16; the search field stays above the rows. */
static void fit_to_host(LumaFloatingMenu *self, GtkWidget *host) {
  int room = gtk_widget_get_height(host);
  GtkRoot *root = gtk_widget_get_root(host);
  if (room <= 0 && root != NULL)
    room = gtk_widget_get_height(GTK_WIDGET(root));
  if (room <= 0)
    return;
  int available = MAX(96, room - 16);
  if (self->scroll == NULL) {
    int w, h;
    natural_size(GTK_WIDGET(self), -1, &w, &h);
    if (h <= available)
      return;
    GtkWidget *content = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
    GtkWidget *child = gtk_widget_get_first_child(GTK_WIDGET(self));
    while (child != NULL) {
      GtkWidget *next = gtk_widget_get_next_sibling(child);
      if (child != self->handle_bar && child != self->search) {
        g_object_ref(child);
        gtk_box_remove(GTK_BOX(self), child);
        gtk_box_append(GTK_BOX(content), child);
        g_object_unref(child);
      }
      child = next;
    }
    self->scroll = gtk_scrolled_window_new();
    gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(self->scroll), GTK_POLICY_NEVER, GTK_POLICY_AUTOMATIC);
    gtk_scrolled_window_set_propagate_natural_height(GTK_SCROLLED_WINDOW(self->scroll), TRUE);
    gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(self->scroll), content);
    gtk_box_append(GTK_BOX(self), self->scroll);
  }
  int above = 0;
  if (self->search != NULL) {
    int w;
    natural_size(self->search, -1, &w, &above);
  }
  gtk_scrolled_window_set_max_content_height(GTK_SCROLLED_WINDOW(self->scroll), MAX(48, available - 12 - above));
}

static gboolean row_matches(GtkWidget *button, const char *folded) {
  LumaMenuRow *row = g_object_get_data(G_OBJECT(button), "luma-menu-row");
  if (row == NULL || row->label == NULL)
    return FALSE;
  if (g_str_match_string(folded, row->label, TRUE))
    return TRUE; /* a word's start, accents folded: "espa" finds Español */
  g_autofree char *label = g_utf8_casefold(row->label, -1);
  return strstr(label, folded) != NULL;
}

/* The rows whose words hold the query; headings and separators step aside while it filters. */
static void search_changed(GtkSearchEntry *entry, LumaFloatingMenu *self) {
  const char *text = gtk_editable_get_text(GTK_EDITABLE(entry));
  g_autofree char *stripped = g_strstrip(g_strdup(text != NULL ? text : ""));
  g_autofree char *folded = g_utf8_casefold(stripped, -1);
  gboolean all = *folded == '\0';
  guint shown = 0;
  for (GtkWidget *child = gtk_widget_get_first_child(rows_box(self)); child != NULL;
       child = gtk_widget_get_next_sibling(child)) {
    if (child == self->no_match)
      continue;
    gboolean row = g_object_get_data(G_OBJECT(child), "luma-menu-row") != NULL;
    gboolean visible = all || (row && row_matches(child, folded));
    gtk_widget_set_visible(child, visible);
    shown += row && visible;
  }
  gtk_widget_set_visible(self->no_match, !all && shown == 0);
}

static GtkWidget *first_shown(LumaFloatingMenu *self) {
  for (guint i = 0; i < self->buttons->len; i++) {
    GtkWidget *button = g_ptr_array_index(self->buttons, i);
    if (gtk_widget_get_visible(button))
      return button;
  }
  return NULL;
}

static void search_activated(GtkSearchEntry *entry G_GNUC_UNUSED, LumaFloatingMenu *self) {
  GtkWidget *first = first_shown(self);
  if (first != NULL)
    g_signal_emit_by_name(first, "clicked"); /* Enter takes the first row that matches */
}

void luma_floating_menu_set_search(LumaFloatingMenu *self, const char *placeholder) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  if (self->search == NULL) {
    self->search = gtk_search_entry_new();
    gtk_widget_add_css_class(self->search, "lumaui-menu-search");
    gtk_widget_insert_after(self->search, GTK_WIDGET(self), self->handle_bar);
    g_signal_connect(self->search, "search-changed", G_CALLBACK(search_changed), self);
    g_signal_connect(self->search, "activate", G_CALLBACK(search_activated), self);
    self->no_match = gtk_label_new("No matches");
    gtk_label_set_xalign(GTK_LABEL(self->no_match), 0);
    gtk_widget_add_css_class(self->no_match, "lumaui-menu-note");
    gtk_widget_add_css_class(self->no_match, "lumaui-menu-no-match");
    gtk_widget_set_visible(self->no_match, FALSE);
    menu_append(self, self->no_match);
  }
  const char *words = placeholder != NULL ? placeholder : "Search";
  g_object_set(self->search, "placeholder-text", words, NULL);
  luma_ui_set_accessible_label(self->search, words);
}

/* The control a menu drops from shows that it is open (v70 .bt.open, aria-expanded) while the menu is up. */
static void mark_anchor(LumaFloatingMenu *self, gboolean open) {
  if (self->at_point || self->anchor == NULL)
    return;
  if (open) gtk_widget_add_css_class(self->anchor, "open");
  else gtk_widget_remove_css_class(self->anchor, "open");
  gtk_accessible_update_state(GTK_ACCESSIBLE(self->anchor), GTK_ACCESSIBLE_STATE_EXPANDED, open, -1);
}

static void menu_release(LumaFloatingMenu *self) {
  if (self->held) {
    mark_anchor(self, FALSE);
    self->held = FALSE;
    g_object_unref(self);
  }
}

static void grown_center_gone(gpointer data, GObject *object G_GNUC_UNUSED) {
  LumaFloatingMenu *self = data;
  self->grown_center = NULL;
  self->grown_handler = 0;
  menu_release(self);
}

static void grown_menu_closed(LumaActionCenter *center, const char *key, gpointer data) {
  LumaFloatingMenu *self = data;
  if (g_strcmp0(key, "menu") == 0) return;
  if (self->grown_handler) g_signal_handler_disconnect(center, self->grown_handler);
  self->grown_handler = 0;
  g_object_weak_unref(G_OBJECT(center), grown_center_gone, self);
  self->grown_center = NULL;
  menu_release(self);
}

static void cancel_switch(LumaFloatingMenu *self) {
  if (self->switch_id != 0) {
    g_source_remove(self->switch_id);
    self->switch_id = 0;
  }
}

static void luma_floating_menu_dispose(GObject *object) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(object);
  cancel_switch(self);
  submenu_close(self);
  if (self->keys != NULL && self->keys_root != NULL)
    gtk_widget_remove_controller(self->keys_root, self->keys);
  self->keys = NULL;
  g_clear_weak_pointer(&self->keys_root);
  g_clear_weak_pointer(&self->drawer);
  g_clear_weak_pointer(&self->host);
  g_clear_weak_pointer(&self->grow_host);
  if (self->grown != NULL && GTK_IS_BOX(gtk_widget_get_parent(self->grown)))
    gtk_box_remove(GTK_BOX(gtk_widget_get_parent(self->grown)), self->grown);
  g_clear_weak_pointer(&self->grown);
  g_clear_weak_pointer(&self->anchor);
  G_OBJECT_CLASS(luma_floating_menu_parent_class)->dispose(object);
}

static void luma_floating_menu_finalize(GObject *object) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(object);
  g_ptr_array_unref(self->rows);
  g_ptr_array_unref(self->buttons);
  G_OBJECT_CLASS(luma_floating_menu_parent_class)->finalize(object);
}

static void luma_floating_menu_class_init(LumaFloatingMenuClass *klass) {
  G_OBJECT_CLASS(klass)->dispose = luma_floating_menu_dispose;
  G_OBJECT_CLASS(klass)->finalize = luma_floating_menu_finalize;
  gtk_widget_class_set_accessible_role(GTK_WIDGET_CLASS(klass), GTK_ACCESSIBLE_ROLE_MENU);
}

/* ── cascades ── */

static void menu_motion(GtkEventControllerMotion *controller G_GNUC_UNUSED, double x, double y, gpointer data) {
  LumaFloatingMenu *self = data;
  graphene_point_t point;
  if (self->host == NULL ||
      !gtk_widget_compute_point(GTK_WIDGET(self), self->host, &GRAPHENE_POINT_INIT((float)x, (float)y), &point))
    return;
  if (self->pointer_n == 2) {
    self->pointer[0][0] = self->pointer[1][0];
    self->pointer[0][1] = self->pointer[1][1];
    self->pointer_n = 1;
  }
  self->pointer[self->pointer_n][0] = point.x;
  self->pointer[self->pointer_n][1] = point.y;
  self->pointer_n++;
}

static double side_of(const double p[2], const double a[2], const double b[2]) {
  return (p[0] - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (p[1] - b[1]);
}

/* Whether the pointer's last move points into the triangle from where it was to the open submenu's
 * near edge (menu aim): it is on its way there across other rows. */
static gboolean heading_to_submenu(LumaFloatingMenu *self) {
  graphene_rect_t box;
  if (self->open_submenu == NULL || self->pointer_n < 2 ||
      !gtk_widget_compute_bounds(GTK_WIDGET(self->open_submenu), self->host, &box))
    return FALSE;
  const double *from = self->pointer[0], *at = self->pointer[1];
  double near = box.origin.x >= from[0] ? box.origin.x : box.origin.x + box.size.width;
  double b[2] = {near, box.origin.y}, c[2] = {near, box.origin.y + box.size.height};
  double d1 = side_of(at, from, b), d2 = side_of(at, b, c), d3 = side_of(at, c, from);
  gboolean negative = d1 < 0 || d2 < 0 || d3 < 0, positive = d1 > 0 || d2 > 0 || d3 > 0;
  return !(negative && positive);
}

static void place_submenu(LumaFloatingMenu *self, LumaFloatingMenu *child, GtkWidget *button) {
  graphene_rect_t menu, row;
  if (!gtk_widget_compute_bounds(GTK_WIDGET(self), self->host, &menu) ||
      !gtk_widget_compute_bounds(button, self->host, &row))
    return;
  int cw, ch;
  natural_size(GTK_WIDGET(child), -1, &cw, &ch);
  int hw = gtk_widget_get_width(self->host), hh = gtk_widget_get_height(self->host);
  gboolean rtl = gtk_widget_get_direction(self->host) == GTK_TEXT_DIR_RTL;
  const double gap = 2, edge = 8, pad = 6; /* the card's padding: its first row lines up with the opener */
  double after = menu.origin.x + menu.size.width + gap, before = menu.origin.x - gap - cw;
  double first = rtl ? before : after, second = rtl ? after : before;
  double left = first >= edge && first <= hw - cw - edge ? first : second;
  left = MAX(edge, MIN(left, hw - cw - edge));
  double top = MAX(edge, MIN(row.origin.y - pad, hh - ch - edge));
  gtk_widget_set_halign(GTK_WIDGET(child), GTK_ALIGN_START);
  gtk_widget_set_valign(GTK_WIDGET(child), GTK_ALIGN_START);
  gtk_widget_set_margin_start(GTK_WIDGET(child), MAX(0, (int)round(rtl ? hw - left - cw : left)));
  gtk_widget_set_margin_top(GTK_WIDGET(child), MAX(0, (int)round(top)));
  luma_ui_set_css_class(GTK_WIDGET(child), "flipped", (left < menu.origin.x) != rtl);
}

static gboolean menu_shown(gpointer user_data);

static LumaFloatingMenu *submenu_open(LumaFloatingMenu *self, GtkWidget *button, gboolean focus) {
  LumaFloatingMenu *child = g_object_get_data(G_OBJECT(button), "luma-menu-submenu");
  if (child == NULL || self->host == NULL)
    return NULL;
  cancel_switch(self);
  if (self->open_submenu != child) {
    submenu_close(self);
    child->parent_menu = self;
    g_set_weak_pointer(&child->host, self->host);
    gtk_widget_add_css_class(GTK_WIDGET(child), "submenu");
    luma_layer_host_add_layer(self->host, GTK_WIDGET(child));
    self->open_submenu = g_object_ref(child);
    self->submenu_button = button;
    gtk_widget_add_css_class(button, "open");
    place_submenu(self, child, button);
    luma_ui_on_next_frame(GTK_WIDGET(child), menu_shown, child);
  }
  if (focus && child->buttons->len > 0)
    gtk_widget_grab_focus(g_ptr_array_index(child->buttons, 0));
  return child;
}

static void submenu_close(LumaFloatingMenu *self) {
  LumaFloatingMenu *child = self->open_submenu;
  if (child == NULL)
    return;
  self->open_submenu = NULL;
  if (self->submenu_button != NULL)
    gtk_widget_remove_css_class(self->submenu_button, "open");
  self->submenu_button = NULL;
  submenu_close(child);
  cancel_switch(child);
  gtk_widget_remove_css_class(GTK_WIDGET(child), "shown");
  GtkWidget *host = child->host;
  if (host != NULL && gtk_widget_get_parent(GTK_WIDGET(child)) == host)
    luma_layer_host_remove_layer(host, GTK_WIDGET(child));
  g_clear_weak_pointer(&child->host);
  child->parent_menu = NULL;
  child->pointer_n = 0;
  g_object_unref(child);
}

static gboolean switch_now(gpointer data) {
  LumaFloatingMenu *self = data;
  self->switch_id = 0;
  if (self->hovered == NULL || self->host == NULL)
    return G_SOURCE_REMOVE;
  if (g_object_get_data(G_OBJECT(self->hovered), "luma-menu-submenu") != NULL)
    submenu_open(self, self->hovered, FALSE);
  else
    submenu_close(self);
  return G_SOURCE_REMOVE;
}

/* The pointer came onto a row: open its submenu, or close another, unless the pointer is on its way
 * to the open submenu (then wait SUBMENU_GRACE_MS and look again). */
static void row_entered(GtkEventControllerMotion *controller, double x G_GNUC_UNUSED, double y G_GNUC_UNUSED,
                        gpointer data) {
  LumaFloatingMenu *self = data;
  GtkWidget *button = gtk_event_controller_get_widget(GTK_EVENT_CONTROLLER(controller));
  self->hovered = button;
  if (self->open_submenu != NULL && self->submenu_button != button && heading_to_submenu(self)) {
    cancel_switch(self);
    self->switch_id = g_timeout_add(SUBMENU_GRACE_MS, switch_now, self);
    return;
  }
  cancel_switch(self);
  switch_now(self);
}

static void watch_row(LumaFloatingMenu *self, GtkWidget *button) {
  GtkEventController *hover = gtk_event_controller_motion_new();
  g_signal_connect(hover, "enter", G_CALLBACK(row_entered), self);
  gtk_widget_add_controller(button, hover);
}

static void luma_floating_menu_init(LumaFloatingMenu *self) {
  self->align = LUMA_FLOAT_ALIGN_END;
  luma_ui_install();
  self->rows = g_ptr_array_new_with_free_func((GDestroyNotify)luma_menu_row_free);
  self->buttons = g_ptr_array_new();
  gtk_orientable_set_orientation(GTK_ORIENTABLE(self), GTK_ORIENTATION_VERTICAL);
  gtk_widget_add_css_class(GTK_WIDGET(self), "lumaui-menu");
  self->handle_bar = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_halign(self->handle_bar, GTK_ALIGN_CENTER);
  gtk_widget_set_visible(self->handle_bar, FALSE);
  gtk_widget_add_css_class(self->handle_bar, "lumaui-drawer-handle");
  gtk_box_append(GTK_BOX(self), self->handle_bar);
  GtkEventController *motion = gtk_event_controller_motion_new();
  g_signal_connect(motion, "motion", G_CALLBACK(menu_motion), self);
  gtk_widget_add_controller(GTK_WIDGET(self), motion);
}

GtkWidget *luma_floating_menu_new(const char *label) {
  GtkWidget *self = g_object_new(LUMA_TYPE_FLOATING_MENU, NULL);
  luma_ui_set_accessible_label(self, label != NULL ? label : "Menu");
  g_object_set_data_full(G_OBJECT(self), "luma-menu-label", g_strdup(label != NULL ? label : "Menu"), g_free);
  return self;
}

static void item_activated(GtkButton *button, gpointer user_data) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(user_data);
  if (g_object_get_data(G_OBJECT(button), "luma-menu-submenu") != NULL) {
    submenu_open(self, GTK_WIDGET(button), TRUE);
    return;
  }
  LumaMenuRow *row = g_object_get_data(G_OBJECT(button), "luma-menu-row");
  while (self->parent_menu != NULL) /* a submenu's row closes every level, its action on the first anchor */
    self = self->parent_menu;
  GtkWidget *anchor = self->anchor != NULL ? g_object_ref(self->anchor) : NULL;
  g_autofree char *action = row != NULL ? g_strdup(row->action) : NULL;
  luma_floating_menu_close(self);
  if (anchor != NULL && action != NULL)
    activate_detailed(anchor, action);
  g_clear_object(&anchor);
}

static void add_check(GtkWidget *button);
/* a row added after set_picker / set_check_chosen gets its check as the rows before it did */
static void mark_chosen(LumaFloatingMenu *self, GtkWidget *button) {
  if (!self->picker && !self->check_chosen)
    return;
  add_check(button);
  luma_ui_set_css_class(g_object_get_data(G_OBJECT(button), "luma-menu-check"), "chosen", !self->picker);
}

void luma_floating_menu_add_item(LumaFloatingMenu *self, const char *label, const char *icon, GIcon *gicon,
                                 const char *note, const char *action_name, gboolean selected) {
  luma_floating_menu_add_rich_item(self, label, icon, gicon, note, NULL, action_name, selected);
}

void luma_floating_menu_add_rich_item(LumaFloatingMenu *self, const char *label, const char *icon, GIcon *gicon,
                                      const char *note, const char *description, const char *action_name,
                                      gboolean selected) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(label != NULL);
  g_return_if_fail(gicon == NULL || G_IS_ICON(gicon));
  LumaMenuRow *row = luma_menu_row_new(LUMA_MENU_ROW_ITEM, label, icon, gicon, note, action_name, selected);
  row->description = description != NULL && *description != '\0' ? g_strdup(description) : NULL;
  g_ptr_array_add(self->rows, row);
  GtkWidget *button = g_object_new(GTK_TYPE_BUTTON, "accessible-role", GTK_ACCESSIBLE_ROLE_MENU_ITEM, NULL);
  gtk_widget_add_css_class(button, "lumaui-menu-item");
  if (description != NULL && *description != '\0')
    gtk_widget_add_css_class(button, "rich");
  if (selected)
    gtk_widget_add_css_class(button, "on");
  GtkWidget *line = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
  if (gicon != NULL) {
    GtkWidget *image = gtk_image_new_from_gicon(gicon);
    gtk_widget_add_css_class(image, "lumaui-app-icon");
    gtk_box_append(GTK_BOX(line), image);
  } else if (icon != NULL && *icon != '\0') {
    gtk_box_append(GTK_BOX(line), luma_ui_icon_image(icon, 0));
  }
  /* lumakit .mi: the glyph, then the words (a second line under them, lumakit .mi > span > small), then a picker's
   * check at the end of the row */
  GtkWidget *words = line;
  if (description != NULL && *description != '\0') {
    GtkWidget *column = gtk_box_new(GTK_ORIENTATION_VERTICAL, 1);
    gtk_widget_set_hexpand(column, TRUE);
    gtk_widget_set_valign(column, GTK_ALIGN_CENTER);
    words = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
    gtk_box_append(GTK_BOX(column), words);
    GtkWidget *detail = gtk_label_new(description);
    gtk_label_set_xalign(GTK_LABEL(detail), 0);
    gtk_label_set_ellipsize(GTK_LABEL(detail), PANGO_ELLIPSIZE_END);
    gtk_widget_add_css_class(detail, "lumaui-menu-description");
    gtk_box_append(GTK_BOX(column), detail);
    gtk_box_append(GTK_BOX(line), column);
  }
  GtkWidget *text = gtk_label_new(label);
  gtk_label_set_xalign(GTK_LABEL(text), 0);
  gtk_widget_set_hexpand(text, TRUE);
  gtk_box_append(GTK_BOX(words), text);
  if (note != NULL && *note != '\0') {
    GtkWidget *quiet = gtk_label_new(note);
    gtk_widget_add_css_class(quiet, "lumaui-menu-note");
    gtk_box_append(GTK_BOX(words), quiet);
  }
  gtk_button_set_child(GTK_BUTTON(button), line);
  g_autofree char *name = description != NULL && *description != '\0'
                             ? g_strdup_printf("%s, %s, %s", label, note != NULL ? note : "", description)
                             : note != NULL && *note != '\0' ? g_strdup_printf("%s, %s", label, note) : g_strdup(label);
  mark_chosen(self, button);
  luma_ui_set_accessible_label(button, name);
  g_object_set_data(G_OBJECT(button), "luma-menu-row", row);
  g_signal_connect(button, "clicked", G_CALLBACK(item_activated), self);
  watch_row(self, button);
  g_ptr_array_add(self->buttons, button);
  menu_append(self, button);
}

static void switch_item_activated(GtkButton *button, gpointer user_data) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(user_data);
  LumaMenuRow *row = g_object_get_data(G_OBJECT(button), "luma-menu-row");
  while (self->parent_menu != NULL)
    self = self->parent_menu;
  if (row != NULL && row->action != NULL && self->anchor != NULL)
    activate_detailed(self->anchor, row->action);
}

GtkWidget *luma_floating_menu_add_switch_item(LumaFloatingMenu *self, const char *label, const char *icon,
                                               const char *description, const char *action_name, gboolean active) {
  g_return_val_if_fail(LUMA_IS_FLOATING_MENU(self), NULL);
  g_return_val_if_fail(label != NULL, NULL);
  LumaMenuRow *row = luma_menu_row_new(LUMA_MENU_ROW_SWITCH, label, icon, NULL, description, action_name, active);
  g_ptr_array_add(self->rows, row);
  GtkWidget *button = luma_menu_switch_row_new(row, "lumaui-menu-item", NULL);
  g_object_set_data(G_OBJECT(button), "luma-menu-row", row);
  g_signal_connect(button, "clicked", G_CALLBACK(switch_item_activated), self);
  watch_row(self, button);
  g_ptr_array_add(self->buttons, button);
  menu_append(self, button);
  return button;
}

void luma_floating_menu_set_switch_active(LumaFloatingMenu *self, const char *action_name, gboolean active) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(action_name != NULL);
  for (guint i = 0; i < self->rows->len; i++) {
    LumaMenuRow *row = g_ptr_array_index(self->rows, i);
    if (row->kind == LUMA_MENU_ROW_SWITCH && g_strcmp0(row->action, action_name) == 0)
      luma_menu_row_set_active(row, active);
  }
}

gboolean luma_floating_menu_get_switch_active(LumaFloatingMenu *self, const char *action_name) {
  g_return_val_if_fail(LUMA_IS_FLOATING_MENU(self), FALSE);
  for (guint i = 0; i < self->rows->len; i++) {
    LumaMenuRow *row = g_ptr_array_index(self->rows, i);
    if (row->kind == LUMA_MENU_ROW_SWITCH && g_strcmp0(row->action, action_name) == 0)
      return row->selected;
  }
  return FALSE;
}

/* The last item's line (its row of glyph, words, note), for what a variant appends. */
static GtkWidget *last_line(LumaFloatingMenu *self, GtkWidget **button) {
  *button = g_ptr_array_index(self->buttons, self->buttons->len - 1);
  return gtk_button_get_child(GTK_BUTTON(*button));
}

void luma_floating_menu_add_shortcut_item(LumaFloatingMenu *self, const char *label, const char *icon,
                                          const char *shortcut, const char *action_name) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(label != NULL && shortcut != NULL);
  luma_floating_menu_add_rich_item(self, label, icon, NULL, NULL, NULL, action_name, FALSE);
  LumaMenuRow *row = g_ptr_array_index(self->rows, self->rows->len - 1);
  row->shortcut = g_strdup(shortcut);
  GtkWidget *button, *line = last_line(self, &button);
  GtkWidget *caps = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 2);
  gtk_widget_add_css_class(caps, "lumaui-menu-shortcut");
  g_auto(GStrv) parts = g_strsplit(shortcut, "+", -1);
  for (guint i = 0; parts[i] != NULL; i++) {
    g_strstrip(parts[i]);
    if (*parts[i] == '\0')
      continue;
    GtkWidget *cap = gtk_label_new(parts[i]);
    gtk_widget_add_css_class(cap, "lumaui-menu-keycap");
    gtk_box_append(GTK_BOX(caps), cap);
  }
  gtk_box_append(GTK_BOX(line), caps);
  gtk_accessible_update_property(GTK_ACCESSIBLE(button), GTK_ACCESSIBLE_PROPERTY_KEY_SHORTCUTS, shortcut, -1);
}

void luma_floating_menu_add_submenu(LumaFloatingMenu *self, const char *label, const char *icon,
                                    LumaFloatingMenu *submenu) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(label != NULL && LUMA_IS_FLOATING_MENU(submenu) && submenu != self);
  luma_floating_menu_add_rich_item(self, label, icon, NULL, NULL, NULL, NULL, FALSE);
  LumaMenuRow *row = g_ptr_array_index(self->rows, self->rows->len - 1);
  row->kind = LUMA_MENU_ROW_SUBMENU;
  row->rows = g_ptr_array_ref(submenu->rows);
  GtkWidget *button, *line = last_line(self, &button);
  gtk_widget_add_css_class(button, "submenu");
  GtkWidget *chevron = luma_ui_icon_image("chevron-right", 0);
  gtk_widget_add_css_class(chevron, "lumaui-menu-chevron");
  gtk_box_append(GTK_BOX(line), chevron);
  gtk_accessible_update_property(GTK_ACCESSIBLE(button), GTK_ACCESSIBLE_PROPERTY_HAS_POPUP, TRUE, -1);
  g_object_set_data_full(G_OBJECT(button), "luma-menu-submenu", g_object_ref_sink(submenu), g_object_unref);
}

/* A picker's chosen item ends in a check (v70 .cfpop .crmi svg.i, 15 in ink-2). */
static void add_check(GtkWidget *button) {
  if (g_object_get_data(G_OBJECT(button), "luma-menu-check") != NULL)
    return;
  GtkWidget *check = luma_ui_icon_image("check", 0);
  gtk_widget_add_css_class(check, "lumaui-menu-check");
  gtk_widget_set_visible(check, gtk_widget_has_css_class(button, "on"));
  gtk_box_append(GTK_BOX(gtk_button_get_child(GTK_BUTTON(button))), check);
  g_object_set_data(G_OBJECT(button), "luma-menu-check", check);
}

static void update_checks(LumaFloatingMenu *self) {
  for (guint i = 0; i < self->buttons->len; i++) {
    GtkWidget *button = g_ptr_array_index(self->buttons, i);
    if (g_object_get_data(G_OBJECT(button), "luma-menu-switch") != NULL)
      continue; /* a switch shows its own state */
    if (self->picker || self->check_chosen)
      add_check(button);
    GtkWidget *check = g_object_get_data(G_OBJECT(button), "luma-menu-check");
    if (check != NULL) {
      gtk_widget_set_visible(check, (self->picker || self->check_chosen) && gtk_widget_has_css_class(button, "on"));
      luma_ui_set_css_class(check, "chosen", !self->picker && self->check_chosen);
    }
  }
}

void luma_floating_menu_set_picker(LumaFloatingMenu *self, gboolean picker) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  self->picker = picker;
  luma_ui_set_css_class(GTK_WIDGET(self), "picker", picker);
  update_checks(self);
}

void luma_floating_menu_set_check_chosen(LumaFloatingMenu *self, gboolean check_chosen) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  self->check_chosen = check_chosen;
  update_checks(self);
}

void luma_floating_menu_add_heading(LumaFloatingMenu *self, const char *heading) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(heading != NULL);
  g_ptr_array_add(self->rows, luma_menu_row_new(LUMA_MENU_ROW_HEADING, heading, NULL, NULL, NULL, NULL, FALSE));
  GtkWidget *label = gtk_label_new(heading);
  gtk_label_set_xalign(GTK_LABEL(label), 0);
  gtk_widget_add_css_class(label, "lumaui-menu-heading");
  menu_append(self, label);
}

void luma_floating_menu_add_separator(LumaFloatingMenu *self) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_ptr_array_add(self->rows, luma_menu_row_new(LUMA_MENU_ROW_SEPARATOR, NULL, NULL, NULL, NULL, NULL, FALSE));
  GtkWidget *rule = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(rule, "lumaui-menu-separator");
  menu_append(self, rule);
}

static void catcher_released(GtkGestureClick *gesture G_GNUC_UNUSED, int n G_GNUC_UNUSED, double x G_GNUC_UNUSED,
                             double y G_GNUC_UNUSED, gpointer user_data) {
  luma_floating_menu_close(user_data);
}

static gboolean menu_key(GtkEventControllerKey *controller G_GNUC_UNUSED, guint keyval, guint code G_GNUC_UNUSED,
                         GdkModifierType state G_GNUC_UNUSED, gpointer user_data) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(user_data);
  LumaFloatingMenu *menu = self; /* the keys belong to the deepest open level */
  while (menu->open_submenu != NULL)
    menu = menu->open_submenu;
  gboolean rtl = gtk_widget_get_direction(GTK_WIDGET(self)) == GTK_TEXT_DIR_RTL;
  guint deeper = rtl ? GDK_KEY_Left : GDK_KEY_Right, back = rtl ? GDK_KEY_Right : GDK_KEY_Left;
  GtkRoot *root = gtk_widget_get_root(GTK_WIDGET(self));
  GtkWidget *focus = root != NULL ? gtk_root_get_focus(root) : NULL;
  int index = -1;
  for (guint i = 0; i < menu->buttons->len && focus != NULL; i++) {
    GtkWidget *button = g_ptr_array_index(menu->buttons, i);
    if (focus == button || gtk_widget_is_ancestor(focus, button)) {
      index = (int)i;
      break;
    }
  }
  if (keyval == GDK_KEY_Escape || (keyval == back && menu->parent_menu != NULL)) {
    if (menu->parent_menu == NULL) {
      luma_floating_menu_close(self);
    } else {
      LumaFloatingMenu *parent = menu->parent_menu;
      GtkWidget *opener = parent->submenu_button;
      submenu_close(parent);
      if (opener != NULL)
        gtk_widget_grab_focus(opener);
    }
    return TRUE;
  }
  if (keyval == deeper && index >= 0) {
    GtkWidget *current = g_ptr_array_index(menu->buttons, (guint)index);
    if (g_object_get_data(G_OBJECT(current), "luma-menu-submenu") != NULL) {
      submenu_open(menu, current, TRUE);
      return TRUE;
    }
  }
  if ((keyval == GDK_KEY_Up || keyval == GDK_KEY_Down) && menu->buttons->len > 0) {
    int n = (int)menu->buttons->len;
    int step = keyval == GDK_KEY_Down ? 1 : -1;
    if (index < 0 && step < 0)
      index = 0; /* from the search field, Up wraps to the last row */
    for (int k = 1; k <= n; k++) { /* rows the search hides are stepped over */
      GtkWidget *next = g_ptr_array_index(menu->buttons, (guint)(((index + step * k) % n + n) % n));
      if (gtk_widget_get_visible(next)) {
        gtk_widget_grab_focus(next);
        break;
      }
    }
    return TRUE;
  }
  return FALSE;
}

static gboolean menu_shown(gpointer user_data) {
  gtk_widget_add_css_class(GTK_WIDGET(user_data), "shown");
  return G_SOURCE_REMOVE;
}

static void menu_drawer_closed(LumaMenuDrawer *drawer G_GNUC_UNUSED, gpointer user_data) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(user_data);
  g_clear_weak_pointer(&self->drawer);
  menu_release(self);
}

static void popup_from(LumaFloatingMenu *self, GtkWidget *anchor);

void luma_floating_menu_popup(LumaFloatingMenu *self, GtkWidget *anchor) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(GTK_IS_WIDGET(anchor));
  self->at_point = FALSE;
  popup_from(self, anchor);
}

void luma_floating_menu_popup_at(LumaFloatingMenu *self, GtkWidget *anchor, double x, double y) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(GTK_IS_WIDGET(anchor));
  self->at_point = TRUE;
  self->point_x = x;
  self->point_y = y;
  popup_from(self, anchor);
}

static gboolean has_submenus(LumaFloatingMenu *self) {
  for (guint i = 0; i < self->rows->len; i++)
    if (((LumaMenuRow *)g_ptr_array_index(self->rows, i))->kind == LUMA_MENU_ROW_SUBMENU)
      return TRUE;
  return FALSE;
}

static void popup_from(LumaFloatingMenu *self, GtkWidget *anchor) {
  if (luma_floating_menu_get_is_open(self))
    luma_floating_menu_close(self);
  LumaLayerHost *layer_host = luma_layer_host_window_host(anchor);
  if (layer_host == NULL) {
    g_critical("a floating menu needs an anchor that is inside a window");
    return;
  }
  GtkWidget *host = GTK_WIDGET(layer_host);
  GtkRoot *root = gtk_widget_get_root(anchor);
  g_set_weak_pointer(&self->anchor, anchor);
  /* The open menu keeps itself alive; an app that reuses it keeps a reference. */
  g_object_ref_sink(self);
  self->held = TRUE;
  mark_anchor(self, TRUE);
  if ((luma_ui_mobile_form_factor() || luma_ui_is_phone(host)) && self->grow_host != NULL &&
      gtk_widget_get_mapped(self->grow_host) && !has_submenus(self)) {
    /* the app's own drawer grows in place (Hop's .hp-grow) rather than the shared drawer covering it */
    self->held = FALSE; /* luma_floating_menu_grow takes the hold (its own reference) */
    luma_floating_menu_grow(self, anchor, self->grow_host, self->grow_columns);
    g_object_unref(self);
    return;
  }
  if (luma_ui_mobile_form_factor() || luma_ui_is_phone(host)) {
    /* v71: on a phone every menu rises from the bar, as its grown panel, when a bar is showing;
     * otherwise it is the drawer in the bar's frame (16 gutter, 34 up, 26 corners). */
    LumaActionCenter *center = has_submenus(self) ? NULL : luma_action_center_find(anchor); /* submenus drill in the drawer */
    if (center != NULL && gtk_widget_get_mapped(GTK_WIDGET(center)) &&
        (g_str_equal(luma_action_center_get_state(center), "bar") ||
         g_str_equal(luma_action_center_get_state(center), "double"))) {
      luma_action_center_grow_rows(center, "menu", self->rows, anchor);
      self->grown_center = center;
      g_object_weak_ref(G_OBJECT(center), grown_center_gone, self);
      self->grown_handler = g_signal_connect(center, "panel-changed", G_CALLBACK(grown_menu_closed), self);
      return;
    }
    g_object_set_data(G_OBJECT(anchor), "luma-menu-picker", GINT_TO_POINTER(self->picker));
    g_object_set_data(G_OBJECT(anchor), "luma-menu-check-chosen", GINT_TO_POINTER(self->check_chosen));
    LumaMenuDrawer *drawer = luma_menu_drawer_present_items(anchor, self->rows, NULL);
    if (drawer == NULL) {
      menu_release(self);
      return;
    }
    g_set_weak_pointer(&self->drawer, drawer);
    g_signal_connect_object(drawer, "closed", G_CALLBACK(menu_drawer_closed), self, 0);
    return;
  }
  g_set_weak_pointer(&self->host, host);
  self->catcher = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_hexpand(self->catcher, TRUE);
  gtk_widget_set_vexpand(self->catcher, TRUE);
  GtkGesture *click = gtk_gesture_click_new();
  gtk_gesture_single_set_button(GTK_GESTURE_SINGLE(click), 0); /* any button: a right click elsewhere too */
  g_signal_connect_object(click, "released", G_CALLBACK(catcher_released), self, 0);
  gtk_widget_add_controller(self->catcher, GTK_EVENT_CONTROLLER(click));
  luma_layer_host_add_layer(host, self->catcher);
  luma_layer_host_add_layer(host, GTK_WIDGET(self));
  if (self->search != NULL)
    gtk_editable_set_text(GTK_EDITABLE(self->search), "");
  fit_to_host(self, host);
  GdkRectangle rect = luma_ui_rect_in(host, anchor, NULL);
  /* On a TV the list drops from the value it changes (the TV mockup's drop list): under it, its right
   * edges on the value's, 400 wide at least, in the TV look (lumaui-tv-menu in the frame's sheet). */
  gboolean tv = GTK_IS_WINDOW(root) && luma_tv_frame_is_active(GTK_WINDOW(root));
  if (tv)
    gtk_widget_add_css_class(GTK_WIDGET(self), "lumaui-tv-menu");
  else
    gtk_widget_remove_css_class(GTK_WIDGET(self), "lumaui-tv-menu");
  if (tv) {
    double u = luma_ui_tv_unit(gtk_widget_get_width(host), gtk_widget_get_height(host));
    luma_ui_float_at(host, GTK_WIDGET(self), &rect, LUMA_FLOAT_BELOW, LUMA_FLOAT_ALIGN_END, (int)round(10 * u),
                     (int)round(40 * u), -1, MAX((int)round(400 * u), rect.width));
  } else if (self->at_point) {
    /* A context menu: its corner on the pointer (or the touch), flipped at the window's edges. */
    graphene_point_t point;
    if (!gtk_widget_compute_point(anchor, host, &GRAPHENE_POINT_INIT((float)self->point_x, (float)self->point_y),
                                  &point))
      point = GRAPHENE_POINT_INIT((float)self->point_x, (float)self->point_y);
    luma_ui_float_at_point(host, GTK_WIDGET(self), point.x, point.y, 8);
  } else {
  /* A menu from a control on a floating bar clears the bar: 8 from the bar's edge, not the control's (lumakit
   * .fbar's menus); its start or end still lines up with the control. */
  for (GtkWidget *a = gtk_widget_get_parent(anchor); a != NULL && a != host; a = gtk_widget_get_parent(a))
    if (gtk_widget_has_css_class(a, "lumaui-ac-bar")) {
      GdkRectangle bar = luma_ui_rect_in(host, a, NULL);
      rect.y = bar.y;
      rect.height = bar.height;
      break;
    }
  LumaFloatSide prefer = rect.y > gtk_widget_get_height(host) * 0.5 ? LUMA_FLOAT_ABOVE : LUMA_FLOAT_BELOW;
  /* A picker is at least as wide as what it picks for (200 at least) and sits 6 from it (v70 cfPop). */
  int width = self->picker ? MAX(200, rect.width) : 0;
  luma_ui_float_at(host, GTK_WIDGET(self), &rect, prefer, self->align, self->picker ? 6 : 8, 8, -1, width);
  }
  if (root != NULL) {
    self->keys = gtk_event_controller_key_new();
    gtk_event_controller_set_propagation_phase(self->keys, GTK_PHASE_CAPTURE);
    g_signal_connect_object(self->keys, "key-pressed", G_CALLBACK(menu_key), self, 0);
    gtk_widget_add_controller(GTK_WIDGET(root), self->keys);
    g_set_weak_pointer(&self->keys_root, GTK_WIDGET(root));
  }
  luma_ui_on_next_frame(GTK_WIDGET(self), menu_shown, self);
  if (self->search != NULL)
    gtk_widget_grab_focus(self->search); /* typing narrows the rows at once */
  else if (self->buttons->len > 0)
    gtk_widget_grab_focus(g_ptr_array_index(self->buttons, 0));
}

void luma_floating_menu_close(LumaFloatingMenu *self) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  cancel_switch(self);
  submenu_close(self);
  if (self->grown_center != NULL) {
    g_object_ref(self);
    luma_action_center_fold(self->grown_center);
    g_object_unref(self);
    return;
  }
  if (self->grown != NULL) {
    GtkWidget *grown = self->grown;
    g_clear_weak_pointer(&self->grown);
    GtkWidget *parent = gtk_widget_get_parent(grown);
    gboolean had_focus = gtk_widget_get_focus_child(grown) != NULL;
    if (parent != NULL && g_object_get_data(G_OBJECT(parent), "luma-menu-grown") == self)
      g_object_set_data(G_OBJECT(parent), "luma-menu-grown", NULL);
    if (GTK_IS_BOX(parent))
      gtk_box_remove(GTK_BOX(parent), grown);
    if (had_focus && self->anchor != NULL && gtk_widget_get_mapped(self->anchor))
      gtk_widget_grab_focus(self->anchor);
    menu_release(self);
    return;
  }
  if (self->drawer != NULL) {
    LumaMenuDrawer *drawer = self->drawer;
    g_clear_weak_pointer(&self->drawer);
    g_object_ref(self);
    luma_menu_drawer_close(drawer); /* emits closed, which releases the hold */
    menu_release(self);
    g_object_unref(self);
    return;
  }
  GtkWidget *host = self->host;
  if (host == NULL)
    return;
  g_clear_weak_pointer(&self->host);
  if (self->keys != NULL && self->keys_root != NULL)
    gtk_widget_remove_controller(self->keys_root, self->keys);
  self->keys = NULL;
  g_clear_weak_pointer(&self->keys_root);
  gtk_widget_remove_css_class(GTK_WIDGET(self), "shown");
  GtkWidget *catcher = self->catcher;
  self->catcher = NULL;
  if (catcher != NULL && gtk_widget_get_parent(catcher) == host)
    luma_layer_host_remove_layer(host, catcher);
  if (gtk_widget_get_parent(GTK_WIDGET(self)) == host)
    luma_layer_host_remove_layer(host, GTK_WIDGET(self));
  if (self->anchor != NULL && gtk_widget_get_mapped(self->anchor))
    gtk_widget_grab_focus(self->anchor);
  menu_release(self);
}

gboolean luma_floating_menu_get_is_open(LumaFloatingMenu *self) {
  g_return_val_if_fail(LUMA_IS_FLOATING_MENU(self), FALSE);
  return self->host != NULL || self->drawer != NULL || self->grown_center != NULL || self->grown != NULL;
}
void luma_floating_menu_set_align(LumaFloatingMenu *self, LumaFloatAlign align) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(align == LUMA_FLOAT_ALIGN_START || align == LUMA_FLOAT_ALIGN_CENTER ||
                   align == LUMA_FLOAT_ALIGN_END);
  self->align = align;
}

/* ── Grown in an app's own drawer ─────────────────────────────────────── */

static void grow_row_clicked(GtkButton *button, gpointer user_data) {
  LumaFloatingMenu *self = LUMA_FLOATING_MENU(user_data);
  LumaMenuRow *row = g_object_get_data(G_OBJECT(button), "luma-menu-row");
  GtkWidget *anchor = self->anchor != NULL ? g_object_ref(self->anchor) : NULL;
  g_autofree char *action = row != NULL ? g_strdup(row->action) : NULL;
  luma_floating_menu_close(self); /* the rows fold, then the action runs where the menu was asked */
  if (anchor != NULL && action != NULL)
    activate_detailed(anchor, action);
  g_clear_object(&anchor);
}

static gboolean grow_key(GtkEventControllerKey *controller G_GNUC_UNUSED, guint keyval, guint code G_GNUC_UNUSED,
                         GdkModifierType state G_GNUC_UNUSED, gpointer user_data) {
  if (keyval != GDK_KEY_Escape)
    return FALSE;
  luma_floating_menu_close(LUMA_FLOATING_MENU(user_data));
  return TRUE;
}

/* lumakit .mi at the drawer's size: the glyph, the words (a second line under them), the chosen check at the end */
static GtkWidget *grow_row(LumaFloatingMenu *self, LumaMenuRow *row) {
  GtkWidget *button = g_object_new(GTK_TYPE_BUTTON, "accessible-role", GTK_ACCESSIBLE_ROLE_MENU_ITEM, NULL);
  gtk_widget_add_css_class(button, "lumaui-menu-grow-row");
  if (row->selected)
    gtk_widget_add_css_class(button, "on");
  GtkWidget *line = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
  if (row->gicon != NULL) {
    GtkWidget *image = gtk_image_new_from_gicon(row->gicon);
    gtk_widget_add_css_class(image, "lumaui-app-icon");
    gtk_box_append(GTK_BOX(line), image);
  } else if (row->icon != NULL && *row->icon != '\0') {
    gtk_box_append(GTK_BOX(line), luma_ui_icon_image(row->icon, 0));
  }
  GtkWidget *column = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_hexpand(column, TRUE);
  gtk_widget_set_valign(column, GTK_ALIGN_CENTER);
  GtkWidget *words = gtk_label_new(row->label);
  gtk_label_set_xalign(GTK_LABEL(words), 0);
  gtk_label_set_ellipsize(GTK_LABEL(words), PANGO_ELLIPSIZE_END);
  gtk_box_append(GTK_BOX(column), words);
  if (row->description != NULL) {
    GtkWidget *detail = gtk_label_new(row->description);
    gtk_label_set_xalign(GTK_LABEL(detail), 0);
    gtk_label_set_ellipsize(GTK_LABEL(detail), PANGO_ELLIPSIZE_END);
    gtk_widget_add_css_class(detail, "lumaui-menu-description");
    gtk_box_append(GTK_BOX(column), detail);
  }
  gtk_box_append(GTK_BOX(line), column);
  if (row->note != NULL && *row->note != '\0') {
    GtkWidget *quiet = gtk_label_new(row->note);
    gtk_widget_add_css_class(quiet, "lumaui-menu-note");
    gtk_box_append(GTK_BOX(line), quiet);
  }
  if (row->selected && (self->picker || self->check_chosen)) {
    GtkWidget *check = luma_ui_icon_image("check", 0);
    gtk_widget_add_css_class(check, "lumaui-menu-check");
    gtk_box_append(GTK_BOX(line), check);
  }
  gtk_button_set_child(GTK_BUTTON(button), line);
  g_autofree char *name = row->description != NULL ? g_strdup_printf("%s, %s", row->label, row->description)
                          : row->note != NULL && *row->note != '\0' ? g_strdup_printf("%s, %s", row->label, row->note)
                                                                     : g_strdup(row->label);
  luma_ui_set_accessible_label(button, name);
  g_object_set_data(G_OBJECT(button), "luma-menu-row", row);
  g_signal_connect(button, "clicked", G_CALLBACK(grow_row_clicked), self);
  return button;
}

GtkWidget *luma_floating_menu_grow(LumaFloatingMenu *self, GtkWidget *anchor, GtkWidget *host, int columns) {
  g_return_val_if_fail(LUMA_IS_FLOATING_MENU(self), NULL);
  g_return_val_if_fail(GTK_IS_WIDGET(anchor), NULL);
  g_return_val_if_fail(GTK_IS_BOX(host), NULL);
  g_return_val_if_fail(columns >= 1, NULL);
  g_return_val_if_fail(!has_submenus(self), NULL);
  if (luma_floating_menu_get_is_open(self))
    luma_floating_menu_close(self);
  LumaFloatingMenu *other = g_object_get_data(G_OBJECT(host), "luma-menu-grown");
  if (other != NULL && other != self)
    luma_floating_menu_close(other); /* one menu grows a drawer at a time */
  g_set_weak_pointer(&self->anchor, anchor);
  self->at_point = FALSE;
  g_object_ref_sink(self); /* the open menu keeps itself alive, as a floating one does */
  self->held = TRUE;
  mark_anchor(self, TRUE);
  GtkWidget *grid = g_object_new(GTK_TYPE_GRID, "accessible-role", GTK_ACCESSIBLE_ROLE_MENU, NULL);
  gtk_widget_add_css_class(grid, "lumaui-menu-grow");
  gtk_grid_set_column_homogeneous(GTK_GRID(grid), TRUE);
  luma_ui_set_accessible_label(grid, g_object_get_data(G_OBJECT(self), "luma-menu-label"));
  int line = 0, column = 0;
  GtkWidget *first = NULL;
  for (guint i = 0; i < self->rows->len; i++) {
    LumaMenuRow *row = g_ptr_array_index(self->rows, i);
    GtkWidget *cell;
    gboolean whole = TRUE;
    if (row->kind == LUMA_MENU_ROW_SEPARATOR) {
      cell = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
      gtk_widget_add_css_class(cell, "lumaui-menu-grow-rule");
    } else if (row->kind == LUMA_MENU_ROW_HEADING) {
      cell = gtk_label_new(row->label);
      gtk_label_set_xalign(GTK_LABEL(cell), 0);
      gtk_widget_add_css_class(cell, "lumaui-menu-grow-heading");
    } else if (row->kind == LUMA_MENU_ROW_SWITCH) {
      cell = luma_menu_switch_row_new(row, "lumaui-menu-grow-row", anchor);
    } else {
      cell = grow_row(self, row);
      whole = FALSE;
    }
    if (whole && column > 0) {
      line++;
      column = 0;
    }
    gtk_grid_attach(GTK_GRID(grid), cell, column, line, whole ? columns : 1, 1);
    if (first == NULL && GTK_IS_BUTTON(cell))
      first = cell;
    if (whole || ++column == columns) {
      line++;
      column = 0;
    }
  }
  GtkEventController *keys = gtk_event_controller_key_new();
  g_signal_connect_object(keys, "key-pressed", G_CALLBACK(grow_key), self, 0);
  gtk_widget_add_controller(grid, keys);
  gtk_box_append(GTK_BOX(host), grid);
  g_set_weak_pointer(&self->grown, grid);
  g_object_set_data(G_OBJECT(host), "luma-menu-grown", self);
  if (first != NULL && gtk_widget_has_focus(anchor))
    gtk_widget_grab_focus(first);
  return grid;
}

void luma_floating_menu_set_grow_host(LumaFloatingMenu *self, GtkWidget *host, int columns) {
  g_return_if_fail(LUMA_IS_FLOATING_MENU(self));
  g_return_if_fail(host == NULL || GTK_IS_BOX(host));
  g_return_if_fail(columns >= 1);
  g_set_weak_pointer(&self->grow_host, host);
  self->grow_columns = columns;
}
