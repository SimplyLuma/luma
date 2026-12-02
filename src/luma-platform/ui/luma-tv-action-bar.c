/* SPDX-License-Identifier: Apache-2.0 */
/* Twin of tv_parts.TvActionBar (Python): the same tree and classes, so the TV sheet
 * (luma-tv-frame.c, luma_appkit tv_stage) styles both alike. */
#include "luma-tv-action-bar.h"

#include "luma-tv-frame-private.h"
#include "luma-ui-kit.h"
#include "luma-ui-private.h"
#include "luma-ui-tokens-private.h"

/* ── an item ─────────────────────────────────────────────────────────────────────────────── */

struct _LumaTvActionBarItem {
  GtkBox parent_instance;
  GtkWidget *label;
  char *action_name;
  GVariant *action_target;
  gboolean on;
};

enum { ITEM_PROP_0, ITEM_PROP_ACTION_NAME, ITEM_PROP_ACTION_TARGET, ITEM_N_PROPS };
enum { ITEM_ACTIVATE, ITEM_N_SIGNALS };
static guint item_signals[ITEM_N_SIGNALS];

static void item_actionable_init(GtkActionableInterface *iface);
G_DEFINE_FINAL_TYPE_WITH_CODE(LumaTvActionBarItem, luma_tv_action_bar_item, GTK_TYPE_BOX,
                              G_IMPLEMENT_INTERFACE(GTK_TYPE_ACTIONABLE, item_actionable_init))

static const char *item_get_action_name(GtkActionable *actionable) {
  return LUMA_TV_ACTION_BAR_ITEM(actionable)->action_name;
}

static void item_set_action_name(GtkActionable *actionable, const char *name) {
  LumaTvActionBarItem *self = LUMA_TV_ACTION_BAR_ITEM(actionable);
  if (g_strcmp0(self->action_name, name) == 0)
    return;
  g_free(self->action_name);
  self->action_name = g_strdup(name);
  g_object_notify(G_OBJECT(self), "action-name");
}

static GVariant *item_get_action_target(GtkActionable *actionable) {
  return LUMA_TV_ACTION_BAR_ITEM(actionable)->action_target;
}

static void item_set_action_target(GtkActionable *actionable, GVariant *target) {
  LumaTvActionBarItem *self = LUMA_TV_ACTION_BAR_ITEM(actionable);
  if (self->action_target == target)
    return;
  g_clear_pointer(&self->action_target, g_variant_unref);
  if (target != NULL)
    self->action_target = g_variant_ref_sink(target);
  g_object_notify(G_OBJECT(self), "action-target");
}

static void item_actionable_init(GtkActionableInterface *iface) {
  iface->get_action_name = item_get_action_name;
  iface->set_action_name = item_set_action_name;
  iface->get_action_target_value = item_get_action_target;
  iface->set_action_target_value = item_set_action_target;
}

static void item_get_property(GObject *object, guint id, GValue *value, GParamSpec *pspec) {
  LumaTvActionBarItem *self = LUMA_TV_ACTION_BAR_ITEM(object);
  switch (id) {
  case ITEM_PROP_ACTION_NAME: g_value_set_string(value, self->action_name); break;
  case ITEM_PROP_ACTION_TARGET: g_value_set_variant(value, self->action_target); break;
  default: G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
  }
}

static void item_set_property(GObject *object, guint id, const GValue *value, GParamSpec *pspec) {
  GtkActionable *actionable = GTK_ACTIONABLE(object);
  switch (id) {
  case ITEM_PROP_ACTION_NAME: item_set_action_name(actionable, g_value_get_string(value)); break;
  case ITEM_PROP_ACTION_TARGET: item_set_action_target(actionable, g_value_get_variant(value)); break;
  default: G_OBJECT_WARN_INVALID_PROPERTY_ID(object, id, pspec);
  }
}

static void item_finalize(GObject *object) {
  LumaTvActionBarItem *self = LUMA_TV_ACTION_BAR_ITEM(object);
  g_free(self->action_name);
  g_clear_pointer(&self->action_target, g_variant_unref);
  G_OBJECT_CLASS(luma_tv_action_bar_item_parent_class)->finalize(object);
}

/* The one command: the item's action, as a button's. */
static void item_activate(LumaTvActionBarItem *self) {
  if (self->action_name != NULL && gtk_widget_is_sensitive(GTK_WIDGET(self)))
    gtk_widget_activate_action_variant(GTK_WIDGET(self), self->action_name, self->action_target);
}

static gboolean is_ok(guint key) {
  return key == GDK_KEY_Return || key == GDK_KEY_KP_Enter || key == GDK_KEY_ISO_Enter ||
         key == GDK_KEY_space || key == GDK_KEY_Select;
}

static gboolean item_key(GtkEventControllerKey *keys, guint key, guint code, GdkModifierType state, gpointer data) {
  (void)keys; (void)code;
  if ((state & (GDK_CONTROL_MASK | GDK_ALT_MASK | GDK_SUPER_MASK)) != 0 || !is_ok(key))
    return GDK_EVENT_PROPAGATE;
  gtk_widget_activate(GTK_WIDGET(data));
  return GDK_EVENT_STOP;
}

static void item_released(GtkGestureClick *click, int n, double x, double y, gpointer data) {
  (void)n;
  GtkWidget *item = GTK_WIDGET(data);
  if (!gtk_widget_contains(item, x, y))
    return;
  gtk_gesture_set_state(GTK_GESTURE(click), GTK_EVENT_SEQUENCE_CLAIMED);
  gtk_widget_activate(item);
}

/* The item takes the focus itself, as a button does (a GtkBox only passes it to its children). */
static gboolean item_grab_focus(GtkWidget *widget) {
  return GTK_WIDGET_CLASS(g_type_class_peek(GTK_TYPE_WIDGET))->grab_focus(widget);
}

static gboolean item_focus(GtkWidget *widget, GtkDirectionType direction) {
  (void)direction;
  if (gtk_widget_is_focus(widget) || !gtk_widget_get_focusable(widget) || !gtk_widget_is_sensitive(widget))
    return FALSE; /* the next item, in the arrow's direction */
  return gtk_widget_grab_focus(widget);
}

static void luma_tv_action_bar_item_class_init(LumaTvActionBarItemClass *klass) {
  GObjectClass *object_class = G_OBJECT_CLASS(klass);
  GtkWidgetClass *widget_class = GTK_WIDGET_CLASS(klass);
  object_class->get_property = item_get_property;
  object_class->set_property = item_set_property;
  object_class->finalize = item_finalize;
  g_object_class_override_property(object_class, ITEM_PROP_ACTION_NAME, "action-name");
  g_object_class_override_property(object_class, ITEM_PROP_ACTION_TARGET, "action-target");
  /**
   * LumaTvActionBarItem::activate:
   *
   * OK on the item, or a click: its action runs.
   */
  item_signals[ITEM_ACTIVATE] = g_signal_new_class_handler(
      "activate", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_FIRST | G_SIGNAL_ACTION, G_CALLBACK(item_activate),
      NULL, NULL, NULL, G_TYPE_NONE, 0);
  gtk_widget_class_set_activate_signal(widget_class, item_signals[ITEM_ACTIVATE]);
  widget_class->grab_focus = item_grab_focus;
  widget_class->focus = item_focus;
  gtk_widget_class_set_css_name(widget_class, "box"); /* the Python item is a plain Gtk.Box */
  gtk_widget_class_set_accessible_role(widget_class, GTK_ACCESSIBLE_ROLE_BUTTON);
}

static void luma_tv_action_bar_item_init(LumaTvActionBarItem *self) {
  GtkWidget *widget = GTK_WIDGET(self);
  gtk_widget_set_valign(widget, GTK_ALIGN_CENTER);
  gtk_widget_set_focusable(widget, TRUE);
  gtk_widget_add_css_class(widget, "tv-ab-item");
  GtkEventController *keys = gtk_event_controller_key_new();
  g_signal_connect(keys, "key-pressed", G_CALLBACK(item_key), self);
  gtk_widget_add_controller(widget, keys);
  GtkGesture *click = gtk_gesture_click_new();
  gtk_gesture_single_set_button(GTK_GESTURE_SINGLE(click), GDK_BUTTON_PRIMARY);
  g_signal_connect(click, "released", G_CALLBACK(item_released), self);
  gtk_widget_add_controller(widget, GTK_EVENT_CONTROLLER(click));
}

void luma_tv_action_bar_item_set_on(LumaTvActionBarItem *self, gboolean on) {
  g_return_if_fail(LUMA_IS_TV_ACTION_BAR_ITEM(self));
  self->on = !!on;
  luma_ui_set_css_class(GTK_WIDGET(self), "on", self->on);
  gtk_accessible_update_state(GTK_ACCESSIBLE(self), GTK_ACCESSIBLE_STATE_PRESSED,
                              self->on ? GTK_ACCESSIBLE_TRISTATE_TRUE : GTK_ACCESSIBLE_TRISTATE_FALSE, -1);
}

gboolean luma_tv_action_bar_item_get_on(LumaTvActionBarItem *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR_ITEM(self), FALSE);
  return self->on;
}

void luma_tv_action_bar_item_set_tv_focus(LumaTvActionBarItem *self, gboolean on) {
  g_return_if_fail(LUMA_IS_TV_ACTION_BAR_ITEM(self));
  luma_ui_set_css_class(GTK_WIDGET(self), "tv-key", on);
}

const char *luma_tv_action_bar_item_get_label(LumaTvActionBarItem *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR_ITEM(self), "");
  return gtk_label_get_label(GTK_LABEL(self->label));
}

/* ── the bar ─────────────────────────────────────────────────────────────────────────────── */

struct _LumaTvActionBar {
  GtkBox parent_instance;
  gboolean transport;
  GtkWidget *top, *lead, *title, *time, *note; /* a transport bar's heading row */
  GtkWidget *acts;                             /* a transport bar's items' row */
  GdkSurface *surface;                         /* followed for the TV unit (weak) */
  gulong layout_id;
  guint place_id;
};

enum { BACK, N_SIGNALS };
static guint signals[N_SIGNALS];

G_DEFINE_FINAL_TYPE(LumaTvActionBar, luma_tv_action_bar, GTK_TYPE_BOX)

/* Every bar on screen, for a toast to rise above (Python: the stage docked "action-bar"). */
static GList *shown_bars;

static double unit_of(GtkWidget *widget) {
  double unit = luma_tv_fade_unit(widget);
  if (unit > 0)
    return unit;
  GtkRoot *root = gtk_widget_get_root(widget);
  if (root == NULL)
    return 1;
  unit = luma_ui_tv_unit(gtk_widget_get_width(GTK_WIDGET(root)), gtk_widget_get_height(GTK_WIDGET(root)));
  return unit > 0 ? unit : 1;
}

/* The bar's sheet, in TV units and materials (luma_tv_sheet_css): the mockups' .tv-ab, its items quiet until the remote
 * is on one (the key). The same rules as luma_appkit's tv_stage sheet, so a C bar and a Python one look alike. It is
 * the bar's own, not the TV frame's: a full-screen window (Hop) has no frame. */
static const char *const bar_sheet =
"window.lumaui-tv .tv-ab { min-height: 76tv; padding: 10tv; border-radius: 32tv; border-spacing: 6tv; color: @ink@;\n"
"  background-color: @bar@; background-image: none; border: none;\n"
"  box-shadow: inset 0 1.5tv 0 @bar_glint@, 0 0 0 1.5tv @bar_rim@, 0 18tv 44tv -10tv @bar_drop@; }\n"
"window.lumaui-tv .tv-ab label { font-family: Figtree, sans-serif; color: inherit; }\n"
"window.lumaui-tv .tv-ab-item { min-height: 76tv; min-width: 76tv; padding: 0 24tv; border-radius: 22tv; outline: none;\n"
"  font-size: 24tv; font-weight: 650; color: @ink_2@; }\n"
"window.lumaui-tv .tv-ab-item label { font-size: 24tv; font-weight: 650; }\n"
"window.lumaui-tv .tv-ab-item > box { border-spacing: 12tv; }\n"
"window.lumaui-tv .tv-ab-item image { -gtk-icon-size: 32tv; color: inherit; }\n"
"window.lumaui-tv .tv-ab-item.tv-ab-icon { padding: 0; }\n"
"window.lumaui-tv .tv-ab-item.tv-ab-mono label { font-family: \"IBM Plex Mono\", monospace; }\n"
"window.lumaui-tv .tv-ab-item.on { background-color: @chip@; color: @ink@;\n"
"  box-shadow: inset 0 1.5tv 0 @chip_glint@, 0 0 0 1.5tv @chip_rim@, 0 2tv 5tv @chip_drop@; }\n"
"window.lumaui-tv .tv-ab-item:focus-visible, window.lumaui-tv .tv-ab-item.tv-key {\n"
"  background-image: linear-gradient(180deg, @key_top@, @key_bottom@); color: @key_ink@;\n"
"  box-shadow: inset 0 1.5tv 0 @key_glint@, 0 0 0 1.5tv @key_rim@, 0 3tv 10tv @key_drop@; }\n"
"window.lumaui-tv .tv-ab-divider { min-width: 1.5tv; min-height: 48tv; margin: 0 10tv; background-color: @tv_divider@; opacity: 0.4; }\n"
/* a full-screen activity's bar (luma_tv_action_bar_new_transport, the mockups' .tv-ab.transport): near opaque, as there
 * is no live blur over a moving picture; a heading row over the items, grown rows under them */
"window.lumaui-tv .tv-ab.transport { min-height: 0; min-width: 960tv; border-spacing: 0; background-color: @ab_solid@; }\n"
"window.lumaui-tv .tv-ab-row { border-spacing: 6tv; }\n"
"window.lumaui-tv .tv-ab-row.top { min-height: 76tv; padding: 0 18tv 10tv; margin-bottom: 10tv; border-spacing: 20tv;\n"
"  border-bottom: 1.5tv solid rgba(255, 255, 255, 0.1); }\n"
"window.lumaui-tv .tv-ab-row.top image { -gtk-icon-size: 30tv; color: @ink_2@; }\n"
"window.lumaui-tv .tv-ab-title { font-size: 26tv; font-weight: 700; color: @ink@; }\n"
"window.lumaui-tv .tv-ab-time { font-size: 22tv; font-weight: 650; color: @ink_2@; font-feature-settings: \"tnum\"; }\n"
"window.lumaui-tv .tv-ab-note { font-size: 22tv; font-weight: 600; color: @ink_3@; }\n";

/* One provider per display at the unit of the newest bar placed on it (as luma_appkit's tv_stage). */
typedef struct {
  GtkCssProvider *provider;
  double unit;
  gboolean opaque;
} BarStyle;

static GSettings *shell_state, *a11y_settings;
static GSList *styles; /* every display's BarStyle */

static GSettings *settings_if_installed(const char *id, const char *key) {
  GSettingsSchemaSource *source = g_settings_schema_source_get_default();
  g_autoptr(GSettingsSchema) schema = source != NULL ? g_settings_schema_source_lookup(source, id, TRUE) : NULL;
  return schema != NULL && g_settings_schema_has_key(schema, key) ? g_settings_new(id) : NULL;
}

/* Reduce Transparency and High Contrast make the bar opaque (as the TV frame). */
static gboolean opaque_now(void) {
  return (shell_state != NULL && g_settings_get_boolean(shell_state, "reduce-transparency")) ||
         (a11y_settings != NULL && g_settings_get_boolean(a11y_settings, "high-contrast"));
}

static void style_load(BarStyle *style) {
  g_autofree char *css = luma_tv_sheet_css(bar_sheet, style->unit, style->opaque);
  gtk_css_provider_load_from_string(style->provider, css);
}

static void opacity_changed(void) {
  gboolean opaque = opaque_now();
  for (GSList *l = styles; l != NULL; l = l->next) {
    BarStyle *style = l->data;
    if (style->opaque != opaque) {
      style->opaque = opaque;
      style_load(style);
    }
  }
}

static void style_for(GtkWidget *widget, double unit) {
  static gsize watched = 0;
  if (g_once_init_enter(&watched)) {
    shell_state = settings_if_installed("org.project_luma.shell-state", "reduce-transparency");
    a11y_settings = settings_if_installed("org.gnome.desktop.a11y.interface", "high-contrast");
    if (shell_state != NULL)
      g_signal_connect(shell_state, "changed::reduce-transparency", G_CALLBACK(opacity_changed), NULL);
    if (a11y_settings != NULL)
      g_signal_connect(a11y_settings, "changed::high-contrast", G_CALLBACK(opacity_changed), NULL);
    g_once_init_leave(&watched, 1);
  }
  GdkDisplay *display = gtk_widget_get_display(widget);
  BarStyle *style = g_object_get_data(G_OBJECT(display), "lumaui-tv-action-bar-style");
  if (style == NULL) {
    style = g_new0(BarStyle, 1);
    style->provider = gtk_css_provider_new();
    style->opaque = opaque_now();
    /* over an app's own user-level rules, as the TV frame's sheet */
    gtk_style_context_add_provider_for_display(display, GTK_STYLE_PROVIDER(style->provider),
                                               GTK_STYLE_PROVIDER_PRIORITY_USER + 10U);
    g_object_set_data(G_OBJECT(display), "lumaui-tv-action-bar-style", style);
    styles = g_slist_prepend(styles, style);
  }
  if (style->unit == unit)
    return;
  style->unit = unit;
  style_load(style);
}

/* The pin: centred on the bottom safe line, in the TV unit of the screen it is on. */
static gboolean place(gpointer data) {
  LumaTvActionBar *self = data;
  self->place_id = 0;
  double unit = unit_of(GTK_WIDGET(self));
  style_for(GTK_WIDGET(self), unit);
  int bottom = (int)(LUMA_UI_TV_ACTION_BAR_BOTTOM * unit + 0.5);
  if (gtk_widget_get_margin_bottom(GTK_WIDGET(self)) != bottom)
    gtk_widget_set_margin_bottom(GTK_WIDGET(self), bottom);
  return G_SOURCE_REMOVE;
}

static void surface_layout(GdkSurface *surface, int width, int height, gpointer data) {
  (void)surface; (void)width; (void)height;
  LumaTvActionBar *self = data;
  if (self->place_id == 0)
    self->place_id = g_idle_add(place, self); /* not inside the layout pass */
}

static void forget_surface(LumaTvActionBar *self) {
  if (self->surface != NULL) {
    g_clear_signal_handler(&self->layout_id, self->surface);
    g_object_remove_weak_pointer(G_OBJECT(self->surface), (gpointer *)&self->surface);
    self->surface = NULL;
  }
}

static void bar_realize(GtkWidget *widget) {
  LumaTvActionBar *self = LUMA_TV_ACTION_BAR(widget);
  GTK_WIDGET_CLASS(luma_tv_action_bar_parent_class)->realize(widget);
  forget_surface(self);
  GtkNative *native = gtk_widget_get_native(widget);
  self->surface = native != NULL ? gtk_native_get_surface(native) : NULL;
  if (self->surface != NULL) {
    g_object_add_weak_pointer(G_OBJECT(self->surface), (gpointer *)&self->surface);
    self->layout_id = g_signal_connect(self->surface, "layout", G_CALLBACK(surface_layout), self);
  }
}

static void bar_unrealize(GtkWidget *widget) {
  forget_surface(LUMA_TV_ACTION_BAR(widget));
  GTK_WIDGET_CLASS(luma_tv_action_bar_parent_class)->unrealize(widget);
}

static void bar_map(GtkWidget *widget) {
  GTK_WIDGET_CLASS(luma_tv_action_bar_parent_class)->map(widget);
  shown_bars = g_list_prepend(shown_bars, widget);
  place(widget);
}

static void bar_unmap(GtkWidget *widget) {
  shown_bars = g_list_remove(shown_bars, widget);
  GTK_WIDGET_CLASS(luma_tv_action_bar_parent_class)->unmap(widget);
}

int luma_tv_action_bar_toast_bottom(GtkWidget *root) {
  int bottom = 0;
  int height = gtk_widget_get_height(root);
  for (GList *l = shown_bars; l != NULL; l = l->next) {
    GtkWidget *bar = l->data;
    graphene_point_t top;
    if (GTK_WIDGET(gtk_widget_get_root(bar)) != root || !gtk_widget_is_drawable(bar) ||
        !gtk_widget_compute_point(bar, root, &GRAPHENE_POINT_INIT(0, 0), &top))
      continue;
    /* the toast's gap over the bar: tv.toast.above_action_bar over the single-row bar's top */
    double gap = LUMA_UI_TV_TOAST_ABOVE_ACTION_BAR - LUMA_UI_TV_ACTION_BAR_BOTTOM - LUMA_UI_TV_ACTION_BAR_HEIGHT;
    bottom = MAX(bottom, (int)(height - top.y + gap * unit_of(bar) + 0.5));
  }
  return bottom;
}

static gboolean bar_key(GtkEventControllerKey *keys, guint key, guint code, GdkModifierType state, gpointer data) {
  (void)keys; (void)code;
  if ((state & (GDK_CONTROL_MASK | GDK_ALT_MASK | GDK_SUPER_MASK)) != 0)
    return GDK_EVENT_PROPAGATE;
  if (key != GDK_KEY_Escape && key != GDK_KEY_Back && key != GDK_KEY_BackSpace)
    return GDK_EVENT_PROPAGATE;
  return luma_tv_action_bar_back(LUMA_TV_ACTION_BAR(data)) ? GDK_EVENT_STOP : GDK_EVENT_PROPAGATE;
}

static void bar_dispose(GObject *object) {
  LumaTvActionBar *self = LUMA_TV_ACTION_BAR(object);
  shown_bars = g_list_remove(shown_bars, self);
  g_clear_handle_id(&self->place_id, g_source_remove);
  forget_surface(self);
  G_OBJECT_CLASS(luma_tv_action_bar_parent_class)->dispose(object);
}

static void luma_tv_action_bar_class_init(LumaTvActionBarClass *klass) {
  GObjectClass *object_class = G_OBJECT_CLASS(klass);
  GtkWidgetClass *widget_class = GTK_WIDGET_CLASS(klass);
  object_class->dispose = bar_dispose;
  widget_class->realize = bar_realize;
  widget_class->unrealize = bar_unrealize;
  widget_class->map = bar_map;
  widget_class->unmap = bar_unmap;
  /**
   * LumaTvActionBar::back:
   *
   * Back in the bar with no grown row to fold: put the bar away.
   *
   * Returns: %TRUE when the handler took Back
   */
  signals[BACK] = g_signal_new("back", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0,
                               g_signal_accumulator_true_handled, NULL, NULL, G_TYPE_BOOLEAN, 0);
  gtk_widget_class_set_css_name(widget_class, "box");
  gtk_widget_class_set_accessible_role(widget_class, GTK_ACCESSIBLE_ROLE_TOOLBAR);
}

static void luma_tv_action_bar_init(LumaTvActionBar *self) {
  GtkWidget *widget = GTK_WIDGET(self);
  gtk_widget_set_halign(widget, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(widget, GTK_ALIGN_END);
  gtk_widget_add_css_class(widget, "tv-ab");
  gtk_widget_add_css_class(widget, "tv-bar");
  GtkEventController *keys = gtk_event_controller_key_new();
  g_signal_connect(keys, "key-pressed", G_CALLBACK(bar_key), self);
  gtk_widget_add_controller(widget, keys);
}

static GtkWidget *add_row(LumaTvActionBar *self, gboolean grown) {
  GtkWidget *row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_halign(row, GTK_ALIGN_CENTER);
  gtk_widget_add_css_class(row, "tv-ab-row");
  gtk_widget_add_css_class(row, "acts");
  if (grown)
    gtk_widget_add_css_class(row, "grown");
  gtk_box_append(GTK_BOX(self), row);
  return row;
}

static GtkWidget *new_bar(const char *label, gboolean transport) {
  LumaTvActionBar *self = g_object_new(LUMA_TYPE_TV_ACTION_BAR, "orientation",
                                       transport ? GTK_ORIENTATION_VERTICAL : GTK_ORIENTATION_HORIZONTAL, NULL);
  if (label != NULL && *label != '\0')
    luma_ui_set_accessible_label(GTK_WIDGET(self), label);
  self->transport = transport;
  if (!transport)
    return GTK_WIDGET(self);
  gtk_widget_add_css_class(GTK_WIDGET(self), "transport");
  self->top = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_visible(self->top, FALSE);
  gtk_widget_add_css_class(self->top, "tv-ab-row");
  gtk_widget_add_css_class(self->top, "top");
  self->lead = g_object_new(GTK_TYPE_IMAGE, "accessible-role", GTK_ACCESSIBLE_ROLE_PRESENTATION, "visible", FALSE, NULL);
  self->title = gtk_label_new(NULL);
  gtk_label_set_xalign(GTK_LABEL(self->title), 0);
  gtk_label_set_ellipsize(GTK_LABEL(self->title), PANGO_ELLIPSIZE_END);
  gtk_label_set_max_width_chars(GTK_LABEL(self->title), 40);
  self->time = gtk_label_new(NULL);
  self->note = gtk_label_new(NULL);
  gtk_widget_set_visible(self->time, FALSE);
  gtk_widget_set_visible(self->note, FALSE);
  gtk_widget_add_css_class(self->title, "tv-ab-title");
  gtk_widget_add_css_class(self->time, "tv-ab-time");
  gtk_widget_add_css_class(self->note, "tv-ab-note");
  gtk_box_append(GTK_BOX(self->top), self->lead);
  gtk_box_append(GTK_BOX(self->top), self->title);
  gtk_box_append(GTK_BOX(self->top), self->time);
  gtk_box_append(GTK_BOX(self->top), self->note);
  gtk_box_append(GTK_BOX(self), self->top);
  self->acts = add_row(self, FALSE);
  return GTK_WIDGET(self);
}

GtkWidget *luma_tv_action_bar_new(const char *label) {
  return new_bar(label, FALSE);
}

GtkWidget *luma_tv_action_bar_new_transport(const char *label) {
  return new_bar(label, TRUE);
}

gboolean luma_tv_action_bar_get_transport(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), FALSE);
  return self->transport;
}

static gboolean set(const char *text) {
  return text != NULL && *text != '\0';
}

void luma_tv_action_bar_set_heading(LumaTvActionBar *self, const char *title, const char *icon,
                                    const char *time, const char *note) {
  g_return_if_fail(LUMA_IS_TV_ACTION_BAR(self));
  g_return_if_fail(self->transport);
  if (set(icon)) {
    g_autofree char *name = luma_ui_icon_name(icon);
    gtk_image_set_from_icon_name(GTK_IMAGE(self->lead), name);
  } else {
    gtk_image_clear(GTK_IMAGE(self->lead));
  }
  gtk_widget_set_visible(self->lead, set(icon));
  gtk_label_set_label(GTK_LABEL(self->title), title != NULL ? title : "");
  gtk_label_set_label(GTK_LABEL(self->time), time != NULL ? time : "");
  gtk_widget_set_visible(self->time, set(time));
  gtk_label_set_label(GTK_LABEL(self->note), note != NULL ? note : "");
  gtk_widget_set_visible(self->note, set(note));
  gtk_widget_set_visible(self->top, set(title) || set(time) || set(note) || set(icon));
}

/* Where items and dividers go: the newest grown row, the items' row, or the bar itself. */
static GtkWidget *current_row(LumaTvActionBar *self) {
  if (!self->transport)
    return GTK_WIDGET(self);
  GtkWidget *last = gtk_widget_get_last_child(GTK_WIDGET(self));
  return last != NULL && gtk_widget_has_css_class(last, "grown") ? last : self->acts;
}

GtkWidget *luma_tv_action_bar_add_item(LumaTvActionBar *self, const char *label, const char *icon,
                                       const char *label_for, gboolean mono) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), NULL);
  LumaTvActionBarItem *item = g_object_new(LUMA_TYPE_TV_ACTION_BAR_ITEM, NULL);
  GtkWidget *widget = GTK_WIDGET(item);
  if (!set(label))
    gtk_widget_add_css_class(widget, "tv-ab-icon");
  if (mono)
    gtk_widget_add_css_class(widget, "tv-ab-mono");
  GtkWidget *inner = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_set_halign(inner, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(inner, GTK_ALIGN_CENTER);
  gtk_widget_set_hexpand(inner, TRUE);
  if (set(icon))
    gtk_box_append(GTK_BOX(inner), luma_ui_icon_image(icon, 0));
  item->label = gtk_label_new(label != NULL ? label : "");
  gtk_widget_set_visible(item->label, set(label));
  gtk_box_append(GTK_BOX(inner), item->label);
  gtk_box_append(GTK_BOX(item), inner);
  luma_ui_set_accessible_label(widget, set(label) ? label : label_for != NULL ? label_for : "");
  gtk_box_append(GTK_BOX(current_row(self)), widget);
  return widget;
}

GtkWidget *luma_tv_action_bar_add_divider(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), NULL);
  GtkWidget *divider = g_object_new(GTK_TYPE_BOX, "valign", GTK_ALIGN_CENTER,
                                    "accessible-role", GTK_ACCESSIBLE_ROLE_SEPARATOR, NULL);
  gtk_widget_add_css_class(divider, "tv-ab-divider");
  gtk_box_append(GTK_BOX(current_row(self)), divider);
  return divider;
}

GList *luma_tv_action_bar_get_items(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), NULL);
  GList *found = NULL;
  for (GtkWidget *row = gtk_widget_get_first_child(GTK_WIDGET(self)); row != NULL; row = gtk_widget_get_next_sibling(row)) {
    if (!self->transport) {
      if (LUMA_IS_TV_ACTION_BAR_ITEM(row))
        found = g_list_prepend(found, row);
      continue;
    }
    if (!gtk_widget_has_css_class(row, "acts"))
      continue;
    for (GtkWidget *c = gtk_widget_get_first_child(row); c != NULL; c = gtk_widget_get_next_sibling(c))
      if (LUMA_IS_TV_ACTION_BAR_ITEM(c))
        found = g_list_prepend(found, c);
  }
  return g_list_reverse(found);
}

GtkWidget *luma_tv_action_bar_grow(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), NULL);
  g_return_val_if_fail(self->transport, NULL);
  return add_row(self, TRUE);
}

GtkWidget *luma_tv_action_bar_get_grown(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), NULL);
  GtkWidget *row = current_row(self);
  return self->transport && row != self->acts ? row : NULL;
}

void luma_tv_action_bar_fold(LumaTvActionBar *self) {
  g_return_if_fail(LUMA_IS_TV_ACTION_BAR(self));
  GtkRoot *root = gtk_widget_get_root(GTK_WIDGET(self));
  GtkWidget *focus = root != NULL ? gtk_root_get_focus(root) : NULL;
  gboolean refocus = FALSE;
  GtkWidget *row;
  while ((row = luma_tv_action_bar_get_grown(self)) != NULL) {
    if (focus != NULL && (focus == row || gtk_widget_is_ancestor(focus, row)))
      refocus = TRUE;
    gtk_box_remove(GTK_BOX(self), row);
  }
  if (!refocus || self->acts == NULL)
    return;
  GtkWidget *back = NULL;
  for (GtkWidget *c = gtk_widget_get_first_child(self->acts); c != NULL; c = gtk_widget_get_next_sibling(c)) {
    if (!LUMA_IS_TV_ACTION_BAR_ITEM(c))
      continue;
    if (back == NULL || LUMA_TV_ACTION_BAR_ITEM(c)->on)
      back = c;
    if (LUMA_TV_ACTION_BAR_ITEM(c)->on)
      break;
  }
  if (back != NULL)
    gtk_widget_grab_focus(back);
}

gboolean luma_tv_action_bar_back(LumaTvActionBar *self) {
  g_return_val_if_fail(LUMA_IS_TV_ACTION_BAR(self), FALSE);
  if (luma_tv_action_bar_get_grown(self) != NULL) {
    luma_tv_action_bar_fold(self);
    return TRUE;
  }
  gboolean taken = FALSE;
  g_signal_emit(self, signals[BACK], 0, &taken);
  return taken;
}
