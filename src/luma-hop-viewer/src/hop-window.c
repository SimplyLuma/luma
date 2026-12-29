/* SPDX-License-Identifier: Apache-2.0 */
#include "hop-window.h"
#include "hop-pull.h"
#include "hop-inhibit.h"
#include "hop-session.h"
#include "luma-hop-remote-view.h"
#include <adwaita.h>
#include <json-glib/json-glib.h>
#include <luma-ui.h>
#include <string.h>

typedef struct {
  char *name, *size, *img;
  int w, h;
} Screen;

typedef struct {
  GtkWindow *win;
  LumaContext *ctx;
  gboolean phone, tablet, tv, windowed;
  /* who */
  char *device, *name, *icon, *me, *user;
  /* the session */
  HopSession *session;
  GApplicationCommandLine *cmdline;
  GDataInputStream *input;
  GCancellable *cancel;
  HopUiState state;
  HopViewFlags flags;
  int view_end;
  char *route;
  double rtt_ms;
  /* fixture */
  gboolean fixture;
  GPtrArray *screens; /* Screen* */
  int monitor;
  /* widgets */
  GtkWidget *island, *view, *scroller, *remote, *picture, *frame;
  GtkWidget *lockbg, *auth, *auth_avatar, *auth_title, *auth_body, *password, *go, *approve_spinner;
  GtkWidget *empty, *empty_action;
  GtkWidget *bar_revealer, *bar, *route_chip[2], *route_label[2], *rtt_label[2], *clip_button, *display_button, *size_button,
      *fs_button, *bar_device, *handle, *drawer, *input_mode;
  GtkWidget *keys_menu, *display_menu;
  /* TV: the transport bar Back brings; the remote drives the pointer (or, typing, sends its keys) */
  GtkWidget *tv_bar, *tv_resume, *tv_keys, *tv_display;
  gboolean tv_bar_up, tv_typing, tv_click;
  guint tv_held, tv_tick_id;
  gint64 tv_held_us, tv_last_us;
  double tv_px, tv_py; /* in the remote widget (fixture: the picture), -1 until placed */
  LumaToast *toast; /* weak */
  gboolean toast_busy;
  guint fixture_waits, fixture_menus_id;
  guint bar_hide_id;
  gboolean inhibit_wanted, inhibit_held, inhibit_toasted, restoring;
} HopWin;

static HopWin *hw(GtkWindow *win) { return g_object_get_data(G_OBJECT(win), "hop-win"); }
static void apply(HopWin *w);
static void tv_apply(HopWin *w);
static void tv_hint(HopWin *w);

static void screen_free(gpointer p) {
  Screen *s = p;
  g_free(s->name); g_free(s->size); g_free(s->img);
  g_free(s);
}

static void hop_win_free(gpointer p) {
  HopWin *w = p;
  if (w->bar_hide_id) g_source_remove(w->bar_hide_id);
  g_cancellable_cancel(w->cancel);
  g_clear_object(&w->cancel);
  g_clear_object(&w->input);
  if (w->cmdline != NULL) g_application_command_line_set_exit_status(w->cmdline, 0);
  g_clear_object(&w->cmdline);
  if (w->session != NULL) g_signal_handlers_disconnect_by_data(w->session, w);
  g_clear_object(&w->session);
  g_clear_object(&w->ctx);
  g_clear_pointer(&w->screens, g_ptr_array_unref);
  g_free(w->device); g_free(w->name); g_free(w->icon); g_free(w->me); g_free(w->user); g_free(w->route);
  g_clear_weak_pointer(&w->toast);
  g_clear_handle_id(&w->fixture_menus_id, g_source_remove);
  g_clear_object(&w->display_menu);
  g_free(w);
}

/* ── the remote's shape ── */

static void shown_size(HopWin *w, int *width, int *height) {
  *width = *height = 0;
  if (w->fixture) {
    /* (the screens are read after the window is built, and a window built full screen notifies at once) */
    Screen *s = w->screens != NULL && w->screens->len > (guint)w->monitor ? w->screens->pdata[w->monitor] : NULL;
    if (s != NULL) { *width = s->w; *height = s->h; }
  } else if (w->remote != NULL) {
    *width = luma_hop_remote_view_get_shown_width(LUMA_HOP_REMOTE_VIEW(w->remote));
    *height = luma_hop_remote_view_get_shown_height(LUMA_HOP_REMOTE_VIEW(w->remote));
  }
}

/* Windowed: the island takes the remote's aspect (3:2 -> 1032 wide, wider than 1.7 -> 1040), the window adds the
 * title row (46) and the gutters (8). The aspect lock keeps it while the person resizes. */
static void update_shape(HopWin *w, gboolean resize) {
  int sw, sh;
  shown_size(w, &sw, &sh);
  if (w->fixture && w->frame != NULL && sw > 0) gtk_aspect_frame_set_ratio(GTK_ASPECT_FRAME(w->frame), (float)sw / sh);
  if (!w->windowed || sw <= 0 || sh <= 0) {
    luma_window_set_aspect_ratio(w->win, 0, 0);
    return;
  }
  luma_window_set_aspect_ratio(w->win, sw, sh);
  if (resize) {
    double a = (double)sw / sh;
    int vw = a < 1.7 ? 1032 : 1040, vh = (int)lround(vw / a);
    gtk_window_set_default_size(w->win, vw + 16, vh + 54);
  }
}

/* ── the route chip ── */

static void update_route(HopWin *w) {
  const char *route = w->route != NULL ? w->route : "local";
  g_autofree char *rtt = hop_rtt_label(w->rtt_ms);
  g_autofree char *tip = g_strdup_printf("%s connection", hop_route_label(route));
  /* the bar's chip and the phone drawer's */
  for (int i = 0; i < 2; i++) {
    if (w->route_chip[i] == NULL) continue;
    gtk_label_set_label(GTK_LABEL(w->route_label[i]), hop_route_label(route));
    gtk_label_set_label(GTK_LABEL(w->rtt_label[i]), rtt);
    gtk_widget_set_visible(w->rtt_label[i], *rtt != '\0');
    if (hop_route_slow(route, w->rtt_ms)) gtk_widget_add_css_class(w->route_chip[i], "slow");
    else gtk_widget_remove_css_class(w->route_chip[i], "slow");
    gtk_widget_set_tooltip_text(w->route_chip[i], tip);
  }
}

/* The middle is the view's, not the layer host's: the host also spans the island's foot gutter. The view
 * may not be allocated when the toast is shown, so this waits for a frame where it is. */
static gboolean centre_toast_on_view(GtkWidget *toast, GdkFrameClock *clock, gpointer data) {
  (void)clock;
  HopWin *w = data;
  GtkWidget *host = gtk_widget_get_parent(toast);
  graphene_rect_t view;
  if (host == NULL || !gtk_widget_compute_bounds(w->view, host, &view) || view.size.height <= 0 ||
      gtk_widget_get_height(host) <= 0)
    return G_SOURCE_CONTINUE;
  gtk_widget_set_margin_top(toast, MAX(0, (int)view.origin.y));
  gtk_widget_set_margin_bottom(toast, MAX(0, gtk_widget_get_height(host) - (int)(view.origin.y + view.size.height)));
  return G_SOURCE_REMOVE;
}

/* A toast on the view: on the bar's line at the top (the remote screen's foot is the remote's own), the
 * reconnecting one in the middle; one at a time, held weakly. */
static void hop_toast(HopWin *w, const char *msg, const char *kind, gboolean busy) {
  LumaToast *t = busy ? luma_toast_show_busy(w->view, msg) : luma_toast_show(w->view, msg, kind);
  if (t == NULL) return;
  gtk_widget_set_name(GTK_WIDGET(t), "hop-toast");
  if (busy || !w->tv) luma_toast_set_place(t, busy ? LUMA_TOAST_PLACE_CENTER : LUMA_TOAST_PLACE_TOP, 16);
  if (busy) gtk_widget_add_tick_callback(GTK_WIDGET(t), centre_toast_on_view, w, NULL);
  /* a fixture is a still of its state: the toast stays */
  if (w->fixture) luma_toast_hold(t);
  g_clear_weak_pointer(&w->toast);
  g_set_weak_pointer(&w->toast, t);
  w->toast_busy = busy;
}

/* ── shortcut inhibit: only while the switch is on and the view has the keyboard ── */

static void update_inhibit(HopWin *w) {
  GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(w->win));
  if (surface == NULL || !GDK_IS_TOPLEVEL(surface)) return;
  gboolean focused = gtk_window_is_active(w->win) && w->remote != NULL && gtk_widget_has_focus(w->remote);
  gboolean want = w->inhibit_wanted && focused && hop_ui_state_is_live(w->state);
  if (want == w->inhibit_held) return;
  w->inhibit_held = want;
  if (want) {
    gdk_toplevel_inhibit_system_shortcuts(GDK_TOPLEVEL(surface), NULL);
    if (!w->inhibit_toasted) {
      w->inhibit_toasted = TRUE;
      g_autofree char *msg = g_strdup_printf("Shortcuts now go to %s. Super+Esc gives them back.", w->name);
      hop_toast(w, msg, "keys", FALSE);
    }
  } else {
    w->restoring = TRUE;
    gdk_toplevel_restore_system_shortcuts(GDK_TOPLEVEL(surface));
    w->restoring = FALSE;
  }
}

static void on_shortcuts_inhibited(GObject *surface, GParamSpec *pspec, gpointer data) {
  (void)pspec;
  HopWin *w = data;
  gboolean on = FALSE;
  g_object_get(surface, "shortcuts-inhibited", &on, NULL);
  if (!on && w->inhibit_held && !w->restoring) {
    /* Super+Esc (mutter) took them back: the switch follows */
    w->inhibit_held = FALSE;
    GAction *a = g_action_map_lookup_action(G_ACTION_MAP(w->win), "send-shortcuts");
    g_simple_action_set_state(G_SIMPLE_ACTION(a), g_variant_new_boolean(FALSE));
    w->inhibit_wanted = FALSE;
    if (w->keys_menu != NULL)
      luma_floating_menu_set_switch_active(LUMA_FLOATING_MENU(w->keys_menu), "win.send-shortcuts", FALSE);
  }
}

static void on_send_shortcuts(GSimpleAction *a, GVariant *value, gpointer data) {
  HopWin *w = data;
  g_simple_action_set_state(a, value);
  w->inhibit_wanted = g_variant_get_boolean(value);
  if (w->keys_menu != NULL)
    luma_floating_menu_set_switch_active(LUMA_FLOATING_MENU(w->keys_menu), "win.send-shortcuts", w->inhibit_wanted);
  if (w->inhibit_wanted) hop_inhibit_grant();
  update_inhibit(w);
}

/* ── the hover bar: shows while the pointer is in the top 8 px, and 2 s after it leaves the bar ── */

static gboolean bar_forced(HopWin *w) {
  return w->flags & (HOP_VIEW_BAR | HOP_VIEW_KEYS | HOP_VIEW_FULLSCREEN | HOP_VIEW_MONITORS | HOP_VIEW_MONITOR_2 |
                     HOP_VIEW_ACTUAL);
}

static gboolean bar_hide(gpointer data) {
  HopWin *w = data;
  w->bar_hide_id = 0;
  gboolean menu_open = (w->keys_menu && luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(w->keys_menu))) ||
                       (w->display_menu && luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(w->display_menu)));
  if (!bar_forced(w) && !menu_open && !gtk_widget_has_focus(w->bar) && gtk_widget_get_focus_child(w->bar) == NULL)
    gtk_revealer_set_reveal_child(GTK_REVEALER(w->bar_revealer), FALSE);
  return G_SOURCE_REMOVE;
}

static void bar_show(HopWin *w, gboolean linger) {
  if (!hop_ui_state_is_live(w->state) || w->phone) return;
  gtk_revealer_set_reveal_child(GTK_REVEALER(w->bar_revealer), TRUE);
  if (w->bar_hide_id) g_source_remove(w->bar_hide_id);
  w->bar_hide_id = linger ? g_timeout_add(2000, bar_hide, w) : 0;
}

static void on_view_motion(GtkEventControllerMotion *c, double x, double y, gpointer data) {
  (void)c; (void)x;
  HopWin *w = data;
  if (y < 8) bar_show(w, FALSE);
  else if (gtk_revealer_get_reveal_child(GTK_REVEALER(w->bar_revealer)) && w->bar_hide_id == 0) {
    graphene_point_t p = GRAPHENE_POINT_INIT((float)x, (float)y), q;
    if (gtk_widget_compute_point(w->view, w->bar, &p, &q) && !gtk_widget_contains(w->bar, q.x, q.y))
      bar_show(w, TRUE);
  }
}

/* ── actions ── */

static void build_display_menu(HopWin *w);

static GtkWidget *find_named(GtkWidget *root, const char *name) {
  if (g_strcmp0(gtk_widget_get_name(root), name) == 0) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *found = find_named(c, name);
    if (found) return found;
  }
  return NULL;
}

/* a menu drops from its button (the bar's, or the phone drawer's row); its button again folds it */
static void open_menu(HopWin *w, GtkWidget *menu, const char *button) {
  LumaFloatingMenu *m = LUMA_FLOATING_MENU(menu);
  if (luma_floating_menu_get_is_open(m)) {
    luma_floating_menu_close(m);
    return;
  }
  GtkWidget *anchor = find_named(w->phone ? w->drawer : w->bar, button);
  /* phone: the drawer grows in place with the choices, two to a line (mockup .hp-grow), not the shared drawer */
  luma_floating_menu_set_grow_host(m, w->phone ? w->drawer : NULL, 2);
  luma_floating_menu_popup(m, anchor != NULL ? anchor : w->bar);
}

static void on_keys_menu(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  open_menu(w, w->keys_menu, "hop-special-keys");
}

static void on_display_menu(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  build_display_menu(w);
  open_menu(w, w->display_menu, "hop-display");
}

static void on_key(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a;
  HopWin *w = data;
  if (w->remote != NULL)
    luma_hop_remote_view_send_keys(LUMA_HOP_REMOTE_VIEW(w->remote), (LumaHopSpecialKeys)g_variant_get_int32(p));
}

static void on_show_display(GSimpleAction *a, GVariant *p, gpointer data) {
  HopWin *w = data;
  g_simple_action_set_state(a, p);
  w->monitor = g_variant_get_int32(p);
  if (w->remote != NULL) luma_hop_remote_view_set_focused_monitor(LUMA_HOP_REMOTE_VIEW(w->remote), w->monitor);
  if (w->fixture) apply(w);
  update_shape(w, TRUE);
}

static void on_clipboard(GSimpleAction *a, GVariant *value, gpointer data) {
  HopWin *w = data;
  g_simple_action_set_state(a, value);
  gboolean on = g_variant_get_boolean(value);
  if (w->remote != NULL) luma_hop_remote_view_set_clipboard_shared(LUMA_HOP_REMOTE_VIEW(w->remote), on);
  luma_icon_button_set_active(GTK_BUTTON(w->clip_button), on);
  gtk_widget_set_tooltip_text(w->clip_button, on ? "Clipboard is shared" : "Clipboard is not shared");
}

static void files_chosen(GObject *source, GAsyncResult *res, gpointer data) {
  HopWin *w = data;
  g_autoptr(GListModel) files = gtk_file_dialog_open_multiple_finish(GTK_FILE_DIALOG(source), res, NULL);
  if (files != NULL && w->remote != NULL) luma_hop_remote_view_send_files(LUMA_HOP_REMOTE_VIEW(w->remote), files);
}

static void on_send_files(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  g_autoptr(GtkFileDialog) d = gtk_file_dialog_new();
  g_autofree char *title = g_strdup_printf("Send files to %s", w->name);
  gtk_file_dialog_set_title(d, title);
  gtk_file_dialog_open_multiple(d, w->win, w->cancel, files_chosen, w);
}

static void on_files_offered(LumaHopRemoteView *v, guint n, gpointer data) {
  (void)v;
  HopWin *w = data;
  g_autofree char *msg = n == 1 ? g_strdup_printf("1 file ready to paste on %s", w->name)
                                : g_strdup_printf("%u files ready to paste on %s", n, w->name);
  hop_toast(w, msg, "done", FALSE);
}

static void set_actual(HopWin *w, gboolean actual) {
  if (actual) w->flags |= HOP_VIEW_ACTUAL;
  else w->flags &= ~HOP_VIEW_ACTUAL;
  if (w->remote != NULL)
    luma_hop_remote_view_set_fit(LUMA_HOP_REMOTE_VIEW(w->remote), actual ? LUMA_HOP_FIT_ACTUAL : LUMA_HOP_FIT_SCALE);
  apply(w);
}

static void on_actual(GSimpleAction *a, GVariant *value, gpointer data) {
  g_simple_action_set_state(a, value);
  set_actual(data, g_variant_get_boolean(value));
}

static void on_fullscreen(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  if (gtk_window_is_fullscreen(w->win)) {
    gtk_window_unfullscreen(w->win);
    return;
  }
  /* the monitor the window is on now */
  GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(w->win));
  GdkMonitor *mon = surface ? gdk_display_get_monitor_at_surface(gdk_surface_get_display(surface), surface) : NULL;
  if (mon != NULL) gtk_window_fullscreen_on_monitor(w->win, mon);
  else gtk_window_fullscreen(w->win);
}

static void on_fullscreened(GObject *o, GParamSpec *pspec, gpointer data) {
  (void)o; (void)pspec;
  HopWin *w = data;
  /* a phone, a tablet and a TV are full screen by posture: there it is not the desktop's full-screen state */
  if (w->phone || w->tablet || w->tv) return;
  gboolean full = gtk_window_is_fullscreen(w->win);
  if (full) w->flags |= HOP_VIEW_FULLSCREEN;
  else w->flags &= ~HOP_VIEW_FULLSCREEN;
  w->windowed = !full;
  update_shape(w, FALSE);
  apply(w);
}

static void on_disconnect(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  if (w->session != NULL) hop_session_stop(w->session);
  if (w->remote != NULL) luma_hop_remote_view_disconnect(LUMA_HOP_REMOTE_VIEW(w->remote));
  if (w->session == NULL) { w->state = HOP_UI_ENDED_HERE; apply(w); }
}

static void start_session(HopWin *w);

static void on_again(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  if (w->device == NULL || w->fixture) return;
  start_session(w);
}

static void on_input_mode_changed(gpointer data) {
  HopWin *w = data;
  const char *sel = luma_mode_switch_get_current(LUMA_MODE_SWITCH(w->input_mode));
  if (w->remote != NULL)
    luma_hop_remote_view_set_input_mode(LUMA_HOP_REMOTE_VIEW(w->remote), g_strcmp0(sel, "touch") == 0
                                                                              ? LUMA_HOP_INPUT_DIRECT
                                                                              : LUMA_HOP_INPUT_TOUCHPAD);
}

/* ── the password ── */

static void on_password_activate(HopWin *w) {
  if (w->session == NULL) return;
  const char *pw = luma_text_field_get_text(LUMA_TEXT_FIELD(w->password));
  if (pw == NULL || !*pw) return;
  g_autofree char *copy = g_strdup(pw);
  luma_text_field_set_text(LUMA_TEXT_FIELD(w->password), "");
  hop_session_submit(w->session, copy);
  memset(copy, 0, strlen(copy));
}

static void on_field_activate(LumaTextField *f, const char *text, gpointer data) {
  (void)f; (void)text;
  on_password_activate(data);
}


/* ── the remote view ── */

static void on_view_state(GObject *o, GParamSpec *pspec, gpointer data) {
  (void)pspec;
  HopWin *w = data;
  LumaHopViewState s = luma_hop_remote_view_get_state(LUMA_HOP_REMOTE_VIEW(o));
  if (hop_ui_state_is_ended(w->state)) return;
  if (s == LUMA_HOP_VIEW_CONNECTED) w->state = HOP_UI_CONNECTED;
  else if (s == LUMA_HOP_VIEW_STALLED) w->state = HOP_UI_RECONNECTING;
  else if (s == LUMA_HOP_VIEW_CONNECTING && !hop_ui_state_is_live(w->state)) w->state = HOP_UI_CONNECTING;
  apply(w);
  if (s == LUMA_HOP_VIEW_CONNECTED) {
    gtk_widget_grab_focus(w->remote);
    if (w->tv && !w->tv_bar_up) tv_hint(w);
  }
}

static void finish(HopWin *w) {
  if (w->cmdline != NULL) {
    g_application_command_line_set_exit_status(w->cmdline, 0);
    g_clear_object(&w->cmdline);
  }
}

static void on_view_disconnected(LumaHopRemoteView *v, int reason, const char *detail, gpointer data) {
  (void)v;
  HopWin *w = data;
  g_message("remote view ended: %d %s", reason, detail != NULL ? detail : "");
  w->view_end = reason;
  const char *ended = w->session != NULL ? hop_session_get_end_reason(w->session) : NULL;
  gboolean here = (w->session != NULL && hop_session_get_stopped_here(w->session)) || reason == LUMA_HOP_END_LOCAL;
  if (!hop_ui_state_is_ended(w->state) || ended == NULL) w->state = hop_state_from_end(ended, here, reason);
  apply(w);
  finish(w);
}

static void on_view_shape(GObject *o, GParamSpec *pspec, gpointer data) {
  (void)o; (void)pspec;
  update_shape(data, FALSE);
}

static void on_n_monitors(GObject *o, GParamSpec *pspec, gpointer data) {
  (void)pspec;
  HopWin *w = data;
  guint n = luma_hop_remote_view_get_n_monitors(LUMA_HOP_REMOTE_VIEW(o));
  if (n > 1) w->flags |= HOP_VIEW_MONITORS;
  else w->flags &= ~HOP_VIEW_MONITORS;
  /* the chooser's rows: rebuilt on change (apply) */
  apply(w);
}

/* ── the session ── */

static void on_session_changed(HopSession *s, gpointer data) {
  HopWin *w = data;
  HopUiState st = hop_session_get_state(s);
  /* once the picture is up, the view's own state decides between connected and reconnecting */
  if (!(hop_ui_state_is_live(w->state) && st == HOP_UI_CONNECTED)) w->state = st;
  if (hop_session_get_route(s) != NULL) { g_free(w->route); w->route = g_strdup(hop_session_get_route(s)); }
  if (hop_session_get_rtt_ms(s) > 0) w->rtt_ms = hop_session_get_rtt_ms(s);
  apply(w);
}

static void on_session_ended(HopSession *s, const char *reason, gpointer data) {
  HopWin *w = data;
  int view_end = w->remote != NULL && w->view_end >= 0 ? w->view_end : -1;
  w->state = hop_state_from_end(reason, hop_session_get_stopped_here(s), view_end);
  if (w->remote != NULL) luma_hop_remote_view_disconnect(LUMA_HOP_REMOTE_VIEW(w->remote));
  apply(w);
  finish(w);
}

static void bind_session(HopWin *w, HopSession *s) {
  if (w->session != NULL) g_signal_handlers_disconnect_by_data(w->session, w);
  g_clear_object(&w->session);
  w->session = s;
  g_signal_connect(s, "changed", G_CALLBACK(on_session_changed), w);
  g_signal_connect(s, "ended", G_CALLBACK(on_session_ended), w);
}

static void start_session(HopWin *w) {
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
  w->state = HOP_UI_CONNECTING;
  w->view_end = -1;
  apply(w);
  if (bus == NULL) { w->state = HOP_UI_LOST; apply(w); return; }
  bind_session(w, hop_session_new(bus));
  hop_session_connect(w->session, w->device);
}

const char *hop_window_get_session_id(GtkWindow *window) {
  HopWin *w = hw(window);
  return w != NULL && w->session != NULL ? hop_session_get_id(w->session) : NULL;
}

HopUiState hop_window_get_state(GtkWindow *window) { return hw(window)->state; }

/* ── what shows, per state ── */

static const struct { const char *icon, *title, *body, *action; } ENDED[] = {
  [HOP_UI_ENDED_HERE] = {"screen-share", "Hop ended", "You stopped it on %s.", "Hop in again"},
  [HOP_UI_ENDED_THERE] = {"screen-share", "Hop ended", "It was stopped on %s.", "Hop in again"},
  [HOP_UI_ENDED_DENIED] = {"user-minus", "Not let in", "Someone at %s said no.", "Try again"},
  [HOP_UI_ENDED_OFF] = {"power", "Hop is off", "Turn on Allow my devices to Hop in on %s.", NULL},
  [HOP_UI_ENDED_BUSY] = {"users", "Already in use", "Another of your devices is viewing %s.", "Try again"},
  [HOP_UI_ENDED_PAUSED] = {"circle-pause", "Hop is paused", "Too many wrong passwords. Sign in on %s to resume it.", NULL},
  [HOP_UI_ENDED_AUTH_FAILED] = {"lock", "Wrong password", "That was the third wrong try.", "Try again"},
  [HOP_UI_ENDED_UNREACHABLE] = {"wifi-off", "Can't connect", "%s didn't answer.", "Try again"},
  [HOP_UI_ENDED_NO_ROUTE] = {"wifi-off", "Can't connect", "Can't reach %s directly from this network.", "Try again"},
};

static void set_empty(HopWin *w, const char *icon, const char *title, const char *body, const char *action,
                      gboolean key) {
  AdwStatusPage *page = ADW_STATUS_PAGE(w->empty);
  g_autofree char *icon_name = icon != NULL ? luma_ui_icon_name(icon) : NULL;
  adw_status_page_set_paintable(page, NULL); /* connecting's spinner goes */
  adw_status_page_set_icon_name(page, icon_name);
  adw_status_page_set_title(page, title);
  adw_status_page_set_description(page, body);
  /* full screen, phone, tablet, TV: on the remote's black (.hp-full .hp-empty), the media inks in either theme */
  luma_empty_state_set_on_media(page, !w->windowed || w->phone || w->tablet || w->tv);
  gtk_widget_set_visible(w->empty_action, action != NULL);
  if (action != NULL) {
    gtk_button_set_label(GTK_BUTTON(w->empty_action), action);
    gtk_widget_remove_css_class(w->empty_action, key ? "fill" : "key");
    gtk_widget_add_css_class(w->empty_action, key ? "key" : "fill");
    gtk_actionable_set_action_name(GTK_ACTIONABLE(w->empty_action),
                                   g_str_equal(action, "Cancel") ? "win.disconnect" : "win.again");
  }
  gtk_widget_set_visible(w->empty, TRUE);
}

static void apply_auth(HopWin *w) {
  gboolean approve = w->state == HOP_UI_AUTH_APPROVE, out = w->state == HOP_UI_AUTH_OUT;
  gboolean wrong = w->state == HOP_UI_AUTH_WRONG, lock = w->state == HOP_UI_AUTH_LOCKOUT;
  gboolean busy = w->session != NULL && hop_session_get_busy(w->session);
  g_autofree char *title = approve ? g_strdup_printf("Waiting for %s", w->name)
                         : out ? g_strdup_printf("Sign in to %s", w->name) : g_strdup_printf("Hop into %s", w->name);
  gtk_label_set_label(GTK_LABEL(w->auth_title), title);
  g_autofree char *body = NULL;
  if (approve) body = g_strdup("Your password is right. Someone is using it, so they’re asked to let you in.");
  else if (lock) {
    int secs = w->session != NULL ? hop_session_get_retry_after(w->session) : 900;
    int mins = (secs + 59) / 60;
    body = mins <= 1 ? g_strdup("Too many tries. Try again in a minute.")
                     : g_strdup_printf("Too many tries. Try again in %d minutes.", mins);
  } else if (out) body = g_strdup("Nobody is signed in there. Your password starts your session.");
  else body = g_strdup_printf("Enter the password you use on %s.", w->name);
  gtk_label_set_label(GTK_LABEL(w->auth_body), body);
  gtk_widget_set_visible(w->auth_avatar, !approve);
  gtk_widget_set_visible(w->approve_spinner, approve);
  gtk_widget_set_visible(w->password, !approve);
  gtk_widget_set_sensitive(w->password, !lock && !busy);
  gtk_widget_set_visible(w->go, !approve && !lock);
  gtk_widget_set_sensitive(w->go, !busy);
  gtk_widget_set_tooltip_text(w->go, out ? "Sign in" : "Hop in");
  gtk_accessible_update_property(GTK_ACCESSIBLE(w->go), GTK_ACCESSIBLE_PROPERTY_LABEL, out ? "Sign in" : "Hop in", -1);
  g_autofree char *hint = NULL;
  if (wrong) {
    int left = w->session != NULL ? hop_session_get_attempts_left(w->session) : 2;
    hint = left == 1 ? g_strdup("Wrong password. 1 try left.") : g_strdup_printf("Wrong password. %d tries left.", left);
  }
  luma_text_field_set_error(LUMA_TEXT_FIELD(w->password), hint);
  gtk_widget_set_visible(w->auth, TRUE);
  gtk_widget_set_visible(w->lockbg, TRUE);
  if (!approve && !lock && !busy) gtk_widget_grab_focus(w->password);
}

/* the blurred screen reaches 40 past the view on every side (mockup .hp-lockbg inset -40), so the blur does not fade
 * to the edges; the view clips it */
static gboolean place_lockbg(GtkOverlay *view, GtkWidget *child, GdkRectangle *alloc, gpointer data) {
  HopWin *w = data;
  if (child != w->lockbg) return FALSE;
  *alloc = (GdkRectangle){-40, -40, gtk_widget_get_width(GTK_WIDGET(view)) + 80, gtk_widget_get_height(GTK_WIDGET(view)) + 80};
  return TRUE;
}

/* A fixture of actual size is a still of a scrolled picture: the mockup's place, 30% across and halfway down */
static void place_fixture_scroll(GtkAdjustment *a, double at) {
  double room = gtk_adjustment_get_upper(a) - gtk_adjustment_get_page_size(a);
  if (room > 0) gtk_adjustment_set_value(a, (double)(gint64)(room * at + 0.5));
}
/* the viewport configures its adjustments while it allocates, and a value set then moves the adjustment but not the
 * picture (the allocation it queues is dropped): place it after the pass, once per change */
static gboolean place_fixture_scroll_idle(gpointer data) {
  GtkAdjustment *a = data;
  g_object_set_data(G_OBJECT(a), "hop-place-pending", NULL);
  place_fixture_scroll(a, GPOINTER_TO_INT(g_object_get_data(G_OBJECT(a), "hop-place-at")) / 100.0);
  return G_SOURCE_REMOVE;
}
static void on_fixture_adj(GtkAdjustment *a, gpointer at) {
  g_object_set_data(G_OBJECT(a), "hop-place-at", at);
  if (g_object_get_data(G_OBJECT(a), "hop-place-pending") != NULL) return;
  g_object_set_data(G_OBJECT(a), "hop-place-pending", GINT_TO_POINTER(1));
  g_idle_add_full(G_PRIORITY_DEFAULT_IDLE, place_fixture_scroll_idle, g_object_ref(a), g_object_unref);
}

static void apply(HopWin *w) {
  HopUiState s = w->state;
  gboolean live = hop_ui_state_is_live(s), auth = s >= HOP_UI_AUTH_LOCKED && s <= HOP_UI_AUTH_APPROVE;
  gboolean actual = (w->flags & HOP_VIEW_ACTUAL) != 0;
  gtk_widget_set_visible(w->scroller, live);
  gtk_scrolled_window_set_policy(GTK_SCROLLED_WINDOW(w->scroller), actual ? GTK_POLICY_AUTOMATIC : GTK_POLICY_NEVER,
                                 actual ? GTK_POLICY_AUTOMATIC : GTK_POLICY_NEVER);
  if (live) gtk_widget_remove_css_class(w->view, "idle");
  else gtk_widget_add_css_class(w->view, "idle");
  if (s == HOP_UI_RECONNECTING) gtk_widget_add_css_class(w->scroller, "stalled");
  else gtk_widget_remove_css_class(w->scroller, "stalled");
  if (w->fixture && w->picture != NULL) {
    Screen *sc = w->screens->pdata[MIN((guint)w->monitor, w->screens->len - 1)];
    gtk_picture_set_filename(GTK_PICTURE(w->picture), sc->img);
    gtk_picture_set_filename(GTK_PICTURE(w->lockbg), sc->img);
    gtk_picture_set_can_shrink(GTK_PICTURE(w->picture), !actual);
    gtk_widget_set_size_request(w->picture, actual ? sc->w : -1, actual ? sc->h : -1);
  }
  gtk_widget_set_visible(w->auth, FALSE);
  gtk_widget_set_visible(w->lockbg, FALSE);
  gtk_widget_set_visible(w->empty, FALSE);
  if (auth) apply_auth(w);
  else if (s == HOP_UI_CONNECTING) {
    g_autofree char *t = g_strdup_printf("Connecting to %s", w->name);
    set_empty(w, NULL, t, "Your password comes next.", "Cancel", FALSE);
    /* the kit's spinner in the glyph's place (the mockup's .spin) */
    g_autoptr(AdwSpinnerPaintable) spin = adw_spinner_paintable_new(w->empty);
    adw_status_page_set_paintable(ADW_STATUS_PAGE(w->empty), GDK_PAINTABLE(spin));
    gtk_widget_add_css_class(w->empty, "busy");
  } else if (s == HOP_UI_LOST) {
    g_autofree char *b = g_strdup_printf("%s stopped answering.", w->name);
    set_empty(w, "wifi-off", "Connection lost", b, w->device != NULL || w->fixture ? "Reconnect" : NULL, TRUE);
  } else if (hop_ui_state_is_ended(s)) {
    const char *who = s == HOP_UI_ENDED_HERE ? w->me : w->name;
    g_autofree char *b = g_strdup_printf(ENDED[s].body, who);
    set_empty(w, ENDED[s].icon, ENDED[s].title, b, w->device != NULL || w->fixture ? ENDED[s].action : NULL, TRUE);
  }
  if (s != HOP_UI_CONNECTING) gtk_widget_remove_css_class(w->empty, "busy");

  /* the reconnecting toast */
  gboolean reconnecting_shown = w->toast != NULL && w->toast_busy;
  if (s == HOP_UI_RECONNECTING && !reconnecting_shown) {
    hop_toast(w, "Reconnecting", NULL, TRUE);
  } else if (w->toast != NULL && ((s != HOP_UI_RECONNECTING && w->toast_busy) || !hop_ui_state_is_live(s))) {
    /* the picture moves again (or the session is over): the busy toast goes; a session's end takes any toast */
    luma_toast_dismiss(w->toast);
  }

  /* the bar */
  gboolean full = (w->flags & HOP_VIEW_FULLSCREEN) != 0;
  gtk_widget_set_visible(w->bar_device, full);
  gtk_widget_set_visible(w->fs_button, w->windowed || full);
  {
    g_autofree char *fs_icon = luma_ui_icon_name(full ? "minimize-2" : "maximize-2");
    gtk_button_set_icon_name(GTK_BUTTON(w->fs_button), fs_icon);
  }
  gtk_widget_set_tooltip_text(w->fs_button, full ? "Leave full screen" : "Full screen");
  luma_icon_button_set_active(GTK_BUTTON(w->size_button), actual);
  gtk_widget_set_tooltip_text(w->size_button, actual ? "Fit to window" : "Actual size");
  gtk_widget_set_visible(w->display_button, (w->flags & (HOP_VIEW_MONITORS | HOP_VIEW_MONITOR_2)) != 0);
  if (!live) gtk_revealer_set_reveal_child(GTK_REVEALER(w->bar_revealer), FALSE);
  else if (bar_forced(w) && !w->phone) gtk_revealer_set_reveal_child(GTK_REVEALER(w->bar_revealer), TRUE);
  gtk_widget_set_visible(w->bar_revealer, !w->phone && !w->tv);
  tv_apply(w);
  gtk_widget_set_visible(w->drawer, w->phone && live && bar_forced(w));
  gtk_widget_set_visible(w->handle, (w->phone || w->tablet) && live && !bar_forced(w));
  update_route(w);
  update_inhibit(w);
  gtk_accessible_update_state(GTK_ACCESSIBLE(w->view), GTK_ACCESSIBLE_STATE_BUSY,
                              s == HOP_UI_CONNECTING || s == HOP_UI_RECONNECTING, -1);
}

/* ── building ── */

static GtkWidget *icon(const char *lucide) {
  GtkWidget *i = luma_ui_icon_new(lucide);
  return i;
}

static GtkWidget *bar_button(const char *name, const char *lucide, const char *label, const char *action,
                             gboolean drop) {
  GtkWidget *b;
  if (drop) {
    b = gtk_button_new();
    GtkWidget *box = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 4);
    gtk_box_append(GTK_BOX(box), icon(lucide));
    gtk_box_append(GTK_BOX(box), icon("chevron-down"));
    gtk_button_set_child(GTK_BUTTON(b), box);
    gtk_widget_add_css_class(b, "lumaui-bar-button");
    gtk_widget_add_css_class(b, "bar");
    gtk_widget_add_css_class(b, "drop");
    gtk_accessible_update_property(GTK_ACCESSIBLE(b), GTK_ACCESSIBLE_PROPERTY_LABEL, label,
                                   GTK_ACCESSIBLE_PROPERTY_HAS_POPUP, TRUE, -1);
    gtk_widget_set_tooltip_text(b, label);
  } else {
    b = luma_icon_button_new(lucide, label);
  }
  gtk_widget_set_name(b, name);
  if (action != NULL) gtk_actionable_set_action_name(GTK_ACTIONABLE(b), action);
  gtk_widget_set_valign(b, GTK_ALIGN_CENTER);
  return b;
}

static GtkWidget *gap(void) {
  GtkWidget *g = gtk_separator_new(GTK_ORIENTATION_VERTICAL);
  gtk_widget_add_css_class(g, "lumaui-bar-gap");
  return g;
}

/* the display chooser (2+ remote displays): rebuilt when it opens, so it lists the remote's displays as they are now
 * and checks the one shown (lumakit .mi.on + .ck) */
static void build_display_menu(HopWin *w) {
  if (w->display_menu != NULL) {
    if (luma_floating_menu_get_is_open(LUMA_FLOATING_MENU(w->display_menu))) return;
    g_object_unref(w->display_menu);
  }
  w->display_menu = g_object_ref_sink(luma_floating_menu_new("Display"));
  gtk_widget_set_name(w->display_menu, "hop-display-menu");
  gtk_widget_add_css_class(w->display_menu, "lumaui-media");
  gtk_widget_add_css_class(w->display_menu, "hop-menu");
  LumaFloatingMenu *dm = LUMA_FLOATING_MENU(w->display_menu);
  luma_floating_menu_set_align(dm, LUMA_FLOAT_ALIGN_START); /* drops from its button, left edges lined up */
  if (!w->phone) luma_floating_menu_add_heading(dm, "Show"); /* the phone's grown drawer has no heading (.hp-grow) */
  guint n = w->fixture ? w->screens->len
                       : (w->remote ? luma_hop_remote_view_get_n_monitors(LUMA_HOP_REMOTE_VIEW(w->remote)) : 0);
  for (guint i = 0; i < n; i++) {
    g_autofree char *act = g_strdup_printf("win.show-display(%u)", i);
    if (w->fixture) {
      Screen *sc = w->screens->pdata[i];
      luma_floating_menu_add_rich_item(dm, sc->name, "monitor", NULL, NULL, sc->size, act, (int)i == w->monitor);
    } else {
      GdkRectangle r;
      gboolean primary = FALSE;
      luma_hop_remote_view_get_monitor(LUMA_HOP_REMOTE_VIEW(w->remote), i, &r, &primary);
      g_autofree char *name = primary ? g_strdup("Main display") : g_strdup_printf("Display %u", i + 1);
      g_autofree char *size = g_strdup_printf("%d × %d", r.width, r.height);
      luma_floating_menu_add_rich_item(dm, name, "monitor", NULL, NULL, size, act, (int)i == w->monitor);
    }
  }
  luma_floating_menu_set_check_chosen(dm, TRUE);
}

static void build_menus(HopWin *w) {
  w->keys_menu = luma_floating_menu_new("Special keys");
  gtk_widget_set_name(w->keys_menu, "hop-keys-menu");
  gtk_widget_add_css_class(w->keys_menu, "lumaui-media"); /* the kit's smoke, as the bar it drops from */
  gtk_widget_add_css_class(w->keys_menu, "hop-menu");
  LumaFloatingMenu *km = LUMA_FLOATING_MENU(w->keys_menu);
  luma_floating_menu_set_align(km, LUMA_FLOAT_ALIGN_START); /* mockup: the menu's left edge on its button's */
  static const char *KEYS[] = {"Ctrl Alt Delete", "Super", "Print Screen", "Ctrl Alt F2"};
  for (int i = 0; i < 4; i++) {
    g_autofree char *act = g_strdup_printf("win.key(%d)", i);
    luma_floating_menu_add_item(km, KEYS[i], NULL, NULL, NULL, act, FALSE);
  }
  if (!w->phone && !w->tv) {
    luma_floating_menu_add_separator(km);
    g_autofree char *label = g_strdup_printf("Send shortcuts to %s", w->name);
    g_autofree char *desc = g_strdup_printf("Super+Esc gives shortcuts back to %s", w->me);
    GtkWidget *row = luma_floating_menu_add_switch_item(km, label, NULL, desc, "win.send-shortcuts",
                                                        (w->flags & HOP_VIEW_KEYS) != 0 || w->inhibit_wanted);
    gtk_widget_set_name(row, "hop-send-shortcuts");
  }
  build_display_menu(w);
}

static GtkWidget *build_route(HopWin *w, int i) {
  w->route_chip[i] = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 7);
  gtk_widget_set_name(w->route_chip[i], "hop-route");
  gtk_widget_add_css_class(w->route_chip[i], "lumaui-bar-chip");
  gtk_widget_add_css_class(w->route_chip[i], "hop-route");
  gtk_widget_set_valign(w->route_chip[i], GTK_ALIGN_CENTER);
  GtkWidget *dot = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(dot, "hop-dot");
  gtk_widget_set_valign(dot, GTK_ALIGN_CENTER);
  w->route_label[i] = gtk_label_new("Local");
  w->rtt_label[i] = gtk_label_new("");
  gtk_widget_add_css_class(w->rtt_label[i], "hop-rtt");
  gtk_box_append(GTK_BOX(w->route_chip[i]), dot);
  gtk_box_append(GTK_BOX(w->route_chip[i]), w->route_label[i]);
  gtk_box_append(GTK_BOX(w->route_chip[i]), w->rtt_label[i]);
  return w->route_chip[i];
}

static void build_bar(HopWin *w) {
  /* the kit's floating bar (LumaActionCenter's bar row), in the smoke every bar over a picture wears */
  w->bar = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 2);
  gtk_widget_set_name(w->bar, "hop-bar");
  gtk_widget_add_css_class(w->bar, "lumaui-ac-bar");
  gtk_widget_add_css_class(w->bar, "hop-bar");
  gtk_accessible_update_property(GTK_ACCESSIBLE(w->bar), GTK_ACCESSIBLE_PROPERTY_LABEL, "Hop", -1);
  /* full screen: the device leads, as the kit's context chip (lumakit .ctxc), then a gap */
  w->bar_device = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0); /* the chip's own 8 (border-spacing) */
  gtk_widget_set_name(w->bar_device, "hop-bar-device");
  gtk_widget_add_css_class(w->bar_device, "lumaui-bar-chip");
  gtk_widget_add_css_class(w->bar_device, "hop-bdev");
  gtk_widget_set_valign(w->bar_device, GTK_ALIGN_CENTER);
  gtk_box_append(GTK_BOX(w->bar_device), icon(w->icon));
  gtk_box_append(GTK_BOX(w->bar_device), gtk_label_new(w->name));
  gtk_box_append(GTK_BOX(w->bar), w->bar_device);
  GtkWidget *device_gap = gap();
  g_object_bind_property(w->bar_device, "visible", device_gap, "visible", G_BINDING_SYNC_CREATE);
  gtk_box_append(GTK_BOX(w->bar), device_gap);
  gtk_box_append(GTK_BOX(w->bar), build_route(w, 0));
  gtk_box_append(GTK_BOX(w->bar), gap());
  w->clip_button = bar_button("hop-clipboard", "clipboard", "Clipboard is shared", "win.clipboard", FALSE);
  luma_icon_button_set_active(GTK_BUTTON(w->clip_button), TRUE); /* win.clipboard starts on: shared, lit */
  gtk_box_append(GTK_BOX(w->bar), w->clip_button);
  gtk_box_append(GTK_BOX(w->bar), bar_button("hop-send-files", "paperclip", "Send files", "win.send-files", FALSE));
  gtk_box_append(GTK_BOX(w->bar), bar_button("hop-special-keys", "keyboard", "Special keys", "win.keys-menu", TRUE));
  w->display_button = bar_button("hop-display", "monitor", "Display", "win.display-menu", TRUE);
  gtk_box_append(GTK_BOX(w->bar), w->display_button);
  gtk_box_append(GTK_BOX(w->bar), gap());
  w->size_button = bar_button("hop-size", "scan", "Actual size", "win.actual", FALSE);
  gtk_box_append(GTK_BOX(w->bar), w->size_button);
  w->fs_button = bar_button("hop-fullscreen", "maximize-2", "Full screen", "win.fullscreen", FALSE);
  gtk_box_append(GTK_BOX(w->bar), w->fs_button);
  gtk_box_append(GTK_BOX(w->bar), gap());
  GtkWidget *end = luma_text_button_new("Disconnect", "x", NULL);
  gtk_widget_set_name(end, "hop-disconnect");
  gtk_widget_add_css_class(end, "hop-end");
  gtk_actionable_set_action_name(GTK_ACTIONABLE(end), "win.disconnect");
  gtk_box_append(GTK_BOX(w->bar), end);

  w->bar_revealer = gtk_revealer_new();
  gtk_revealer_set_transition_type(GTK_REVEALER(w->bar_revealer), luma_ui_reduced_motion()
                                                                    ? GTK_REVEALER_TRANSITION_TYPE_NONE
                                                                    : GTK_REVEALER_TRANSITION_TYPE_CROSSFADE);
  gtk_revealer_set_child(GTK_REVEALER(w->bar_revealer), w->bar);
  gtk_widget_set_halign(w->bar_revealer, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(w->bar_revealer, w->tablet ? GTK_ALIGN_END : GTK_ALIGN_START);
  gtk_widget_add_css_class(w->bar_revealer, w->tablet ? "hop-bar-foot" : "hop-bar-top");
  /* keyboard: focus into the bar shows it; leaving it lets it go */
  GtkEventController *fc = gtk_event_controller_focus_new();
  g_signal_connect_swapped(fc, "enter", G_CALLBACK(bar_show), w);
  gtk_widget_add_controller(w->bar, fc);
}

static void drawer_follow_dark(AdwStyleManager *style, GParamSpec *pspec, GtkWidget *drawer) {
  (void)pspec;
  if (adw_style_manager_get_dark(style)) gtk_widget_add_css_class(drawer, "dark");
  else gtk_widget_remove_css_class(drawer, "dark");
}

static void build_phone(HopWin *w) {
  /* phone: the bar is a drawer from the bottom-left corner; at rest a handle brings it */
  w->handle = gtk_button_new();
  gtk_widget_set_name(w->handle, "hop-handle");
  GtkWidget *handle_icon = icon(w->icon);
  gtk_image_set_pixel_size(GTK_IMAGE(handle_icon), 19); /* the handle's glyph is 19 (.hp-handle svg.i) */
  gtk_button_set_child(GTK_BUTTON(w->handle), handle_icon);
  gtk_widget_add_css_class(w->handle, "hop-handle");
  gtk_widget_add_css_class(w->handle, "lumaui-ac-bar");
  g_autofree char *label = g_strdup_printf("Hop: %s", w->name);
  gtk_accessible_update_property(GTK_ACCESSIBLE(w->handle), GTK_ACCESSIBLE_PROPERTY_LABEL, label, -1);
  gtk_widget_set_halign(w->handle, GTK_ALIGN_START);
  gtk_widget_set_valign(w->handle, GTK_ALIGN_END);
  gtk_actionable_set_action_name(GTK_ACTIONABLE(w->handle), "win.bar");

  w->drawer = gtk_box_new(GTK_ORIENTATION_VERTICAL, 0);
  gtk_widget_set_name(w->drawer, "hop-drawer");
  gtk_widget_add_css_class(w->drawer, "hop-drawer");
  /* the drawer restates its inks per theme (.hp-drawer): dark takes white alphas on the bar */
  AdwStyleManager *style = adw_style_manager_get_default();
  g_signal_connect_object(style, "notify::dark", G_CALLBACK(drawer_follow_dark), w->drawer, 0);
  drawer_follow_dark(style, NULL, w->drawer);
  gtk_widget_set_halign(w->drawer, GTK_ALIGN_START);
  gtk_widget_set_valign(w->drawer, GTK_ALIGN_END);
  GtkWidget *grab = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(grab, "hop-grab");
  gtk_widget_set_halign(grab, GTK_ALIGN_CENTER);
  gtk_box_append(GTK_BOX(w->drawer), grab);
  GtkWidget *head = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 10);
  gtk_widget_add_css_class(head, "hop-dh");
  GtkWidget *glyph = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 0);
  gtk_widget_add_css_class(glyph, "hop-dglyph");
  gtk_widget_set_valign(glyph, GTK_ALIGN_CENTER);
  gtk_widget_set_hexpand(glyph, FALSE); /* the chip stays 32: the icon's hexpand must not propagate */
  GtkWidget *glyph_icon = icon(w->icon);
  gtk_widget_set_hexpand(glyph_icon, TRUE); /* centred in the 32 chip (.hp-dglyph place-items: center) */
  gtk_widget_set_halign(glyph_icon, GTK_ALIGN_CENTER);
  gtk_box_append(GTK_BOX(glyph), glyph_icon);
  GtkWidget *nm = gtk_label_new(w->name);
  gtk_widget_set_hexpand(nm, TRUE);
  gtk_label_set_xalign(GTK_LABEL(nm), 0);
  gtk_box_append(GTK_BOX(head), glyph);
  gtk_box_append(GTK_BOX(head), nm);
  gtk_box_append(GTK_BOX(head), build_route(w, 1));
  gtk_box_append(GTK_BOX(w->drawer), head);
  /* the kit's segments (.seg.full): glyph and words in equal shares, the chip on the current one */
  w->input_mode = luma_mode_switch_new("Input");
  gtk_widget_set_name(w->input_mode, "hop-input-mode");
  gtk_widget_add_css_class(w->input_mode, "hop-input");
  luma_mode_switch_add(LUMA_MODE_SWITCH(w->input_mode), "touch", "Touch", "hand");
  luma_mode_switch_add(LUMA_MODE_SWITCH(w->input_mode), "pointer", "Pointer", "mouse-pointer-2");
  luma_mode_switch_set_fill(LUMA_MODE_SWITCH(w->input_mode), TRUE);
  g_signal_connect_swapped(w->input_mode, "changed", G_CALLBACK(on_input_mode_changed), w);
  luma_mode_switch_set_current(LUMA_MODE_SWITCH(w->input_mode), "pointer");
  if (w->tablet) {
    /* tablet: the phone's bar at the foot: route, the switch, then the controls (mockup tabBar) */
    GtkWidget *after = gtk_widget_get_next_sibling(gtk_widget_get_next_sibling(w->bar_device));
    gtk_box_insert_child_after(GTK_BOX(w->bar), w->input_mode, after);
    gtk_box_insert_child_after(GTK_BOX(w->bar), gap(), w->input_mode);
  } else {
    gtk_box_append(GTK_BOX(w->drawer), w->input_mode);
  }
  /* glass only: the view starts as the switch says (the view's own default is direct input) */
  if (w->phone || w->tablet) on_input_mode_changed(w);
  GtkWidget *row = gtk_box_new(GTK_ORIENTATION_HORIZONTAL, 6);
  gtk_widget_add_css_class(row, "hop-drow");
  /* the drawer reuses the bar's controls: the window's bar is not shown on a phone */
  for (GtkWidget *c = w->phone ? gtk_widget_get_first_child(w->bar) : NULL; c != NULL;) {
    GtkWidget *next = gtk_widget_get_next_sibling(c);
    const char *n = gtk_widget_get_name(c);
    if (g_str_equal(n, "hop-clipboard") || g_str_equal(n, "hop-send-files") || g_str_equal(n, "hop-special-keys") ||
        g_str_equal(n, "hop-display") || g_str_equal(n, "hop-size") || g_str_equal(n, "hop-disconnect")) {
      g_object_ref(c);
      gtk_box_remove(GTK_BOX(w->bar), c);
      if (g_str_equal(n, "hop-special-keys") || g_str_equal(n, "hop-display")) {
        /* the drawer's row is keys alone (mockup .hp-drow .ib): no chevron; what they open grows the drawer */
        gboolean keys = g_str_equal(n, "hop-special-keys"), shown = gtk_widget_get_visible(c);
        g_object_unref(c);
        c = keys ? bar_button("hop-special-keys", "keyboard", "Special keys", "win.keys-menu", FALSE)
                 : bar_button("hop-display", "monitor", "Display", "win.display-menu", FALSE);
        gtk_accessible_update_property(GTK_ACCESSIBLE(c), GTK_ACCESSIBLE_PROPERTY_HAS_POPUP, TRUE, -1);
        gtk_widget_set_visible(c, shown);
        if (!keys) w->display_button = c;
        gtk_box_append(GTK_BOX(row), c);
      } else if (g_str_equal(n, "hop-disconnect")) {
        g_object_unref(c);
        c = bar_button("hop-disconnect", "x", "Disconnect", "win.disconnect", FALSE);
        gtk_widget_add_css_class(c, "red");
        gtk_widget_set_hexpand(c, TRUE);
        gtk_widget_set_halign(c, GTK_ALIGN_END);
        gtk_box_append(GTK_BOX(row), c);
      } else {
        gtk_box_append(GTK_BOX(row), c);
        g_object_unref(c);
      }
    }
    c = next;
  }
  gtk_box_append(GTK_BOX(w->drawer), row);
}

/* ── TV (mockups/hop posture=tv): full screen; the remote drives the pointer; only Back belongs to Hop: it brings
 * the TV action bar's transport form (device, route · round trip; Resume · Type · Special keys · Display ·
 * Disconnect), Special keys and Display grow it a row. Type hands the remote's keys to the remote until Back. ── */

enum { TV_LEFT = 1, TV_RIGHT = 2, TV_UP = 4, TV_DOWN = 8 };
#define TV_NUDGE 12.0   /* TV units a press moves the pointer */
#define TV_HOLD_US 250000 /* held this long, the pointer glides */
#define TV_SPEED_MIN 360.0 /* TV units a second, rising over TV_RAMP_S to the max */
#define TV_SPEED_MAX 1440.0
#define TV_RAMP_S 0.8

static GtkWidget *tv_target(HopWin *w) { return w->remote != NULL ? w->remote : w->picture; }

/* the remote screen inside the target (it letterboxes at the remote's aspect), in the target's coordinates */
static void tv_rect(HopWin *w, graphene_rect_t *r) {
  GtkWidget *t = tv_target(w);
  double W = gtk_widget_get_width(t), H = gtk_widget_get_height(t);
  int sw, sh;
  shown_size(w, &sw, &sh);
  double f = sw > 0 && sh > 0 && w->remote != NULL ? MIN(W / sw, H / sh) : 0;
  double rw = f > 0 ? sw * f : W, rh = f > 0 ? sh * f : H;
  graphene_rect_init(r, (W - rw) / 2, (H - rh) / 2, rw, rh);
}

static void tv_point(HopWin *w, double dx, double dy) {
  graphene_rect_t r;
  tv_rect(w, &r);
  if (r.size.width <= 0 || r.size.height <= 0) return;
  if (w->tv_px < 0) { w->tv_px = r.origin.x + r.size.width / 2; w->tv_py = r.origin.y + r.size.height / 2; }
  w->tv_px = CLAMP(w->tv_px + dx, r.origin.x, r.origin.x + r.size.width - 1);
  w->tv_py = CLAMP(w->tv_py + dy, r.origin.y, r.origin.y + r.size.height - 1);
  if (w->remote != NULL) luma_hop_remote_view_move_pointer(LUMA_HOP_REMOTE_VIEW(w->remote), w->tv_px, w->tv_py);
}

static double tv_unit(HopWin *w) {
  double u = luma_ui_tv_unit(gtk_widget_get_width(GTK_WIDGET(w->win)), gtk_widget_get_height(GTK_WIDGET(w->win)));
  return u > 0 ? u : 1;
}

static void tv_dir(guint held, double *dx, double *dy) {
  *dx = ((held & TV_RIGHT) ? 1 : 0) - ((held & TV_LEFT) ? 1 : 0);
  *dy = ((held & TV_DOWN) ? 1 : 0) - ((held & TV_UP) ? 1 : 0);
}

static gboolean tv_glide(GtkWidget *widget, GdkFrameClock *clock, gpointer data) {
  (void)widget;
  HopWin *w = data;
  if (w->tv_held == 0) { w->tv_tick_id = 0; return G_SOURCE_REMOVE; }
  gint64 now = gdk_frame_clock_get_frame_time(clock);
  double held_s = (now - w->tv_held_us) / 1e6, dt = MIN((now - w->tv_last_us) / 1e6, 0.05);
  w->tv_last_us = now;
  if (now - w->tv_held_us < TV_HOLD_US) return G_SOURCE_CONTINUE;
  double ramp = CLAMP((held_s - TV_HOLD_US / 1e6) / TV_RAMP_S, 0, 1);
  double v = (TV_SPEED_MIN + (TV_SPEED_MAX - TV_SPEED_MIN) * ramp) * tv_unit(w) * dt, dx, dy;
  tv_dir(w->tv_held, &dx, &dy);
  tv_point(w, dx * v, dy * v);
  return G_SOURCE_CONTINUE;
}

static guint tv_arrow(guint key) {
  switch (key) {
  case GDK_KEY_Left: case GDK_KEY_KP_Left: return TV_LEFT;
  case GDK_KEY_Right: case GDK_KEY_KP_Right: return TV_RIGHT;
  case GDK_KEY_Up: case GDK_KEY_KP_Up: return TV_UP;
  case GDK_KEY_Down: case GDK_KEY_KP_Down: return TV_DOWN;
  default: return 0;
  }
}

static gboolean tv_ok(guint key) {
  return key == GDK_KEY_Return || key == GDK_KEY_KP_Enter || key == GDK_KEY_ISO_Enter || key == GDK_KEY_space;
}

static void tv_release(HopWin *w) {
  w->tv_held = 0;
  if (w->tv_click && w->remote != NULL) luma_hop_remote_view_press_button(LUMA_HOP_REMOTE_VIEW(w->remote), 1, FALSE);
  w->tv_click = FALSE;
}

static void tv_fold(HopWin *w) {
  luma_tv_action_bar_fold(LUMA_TV_ACTION_BAR(w->tv_bar));
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(w->tv_keys), FALSE);
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(w->tv_display), FALSE);
}

static void tv_bar_set(HopWin *w, gboolean up) {
  w->tv_bar_up = up;
  if (up) { tv_release(w); w->tv_typing = FALSE; }
  else tv_fold(w);
  apply(w);
  if (up) {
    gtk_window_set_focus_visible(w->win, TRUE); /* the remote is on an item: the key shows where */
    gtk_widget_grab_focus(w->tv_resume);
  }
  else if (w->remote != NULL && hop_ui_state_is_live(w->state)) gtk_widget_grab_focus(w->remote);
}

/* Capture phase, so the remote view (which takes every key while focused) never sees the remote's own keys. */
static gboolean tv_key(GtkEventControllerKey *c, guint key, guint code, GdkModifierType mods, gpointer data) {
  (void)c; (void)code;
  HopWin *w = data;
  if (!hop_ui_state_is_live(w->state)) return GDK_EVENT_PROPAGATE;
  gboolean back = key == GDK_KEY_Escape || key == GDK_KEY_Back || key == GDK_KEY_Menu;
  if (w->tv_bar_up) {
    /* the bar has the remote: Back folds a grown row (and its item's "on" with it), then puts the bar away */
    if (!(back || key == GDK_KEY_BackSpace)) return GDK_EVENT_PROPAGATE;
    if (luma_tv_action_bar_get_grown(LUMA_TV_ACTION_BAR(w->tv_bar)) != NULL) tv_fold(w);
    else luma_tv_action_bar_back(LUMA_TV_ACTION_BAR(w->tv_bar));
    return GDK_EVENT_STOP;
  }
  if (back && (mods & (GDK_CONTROL_MASK | GDK_ALT_MASK | GDK_SUPER_MASK)) == 0) {
    tv_bar_set(w, TRUE);
    return GDK_EVENT_STOP;
  }
  if (w->tv_typing) return GDK_EVENT_PROPAGATE;
  guint dir = tv_arrow(key);
  if (dir != 0) {
    if (w->tv_held & dir) return GDK_EVENT_STOP; /* a repeat: the glide moves it */
    double dx, dy, u = tv_unit(w) * TV_NUDGE;
    tv_dir(dir, &dx, &dy);
    tv_point(w, dx * u, dy * u);
    if (w->tv_held == 0) {
      w->tv_held_us = w->tv_last_us = g_get_monotonic_time();
      if (w->tv_tick_id == 0) w->tv_tick_id = gtk_widget_add_tick_callback(w->view, tv_glide, w, NULL);
    }
    w->tv_held |= dir;
    return GDK_EVENT_STOP;
  }
  if (tv_ok(key)) {
    /* OK is the button: down with it, up with it (held, it drags) */
    if (!w->tv_click) {
      w->tv_click = TRUE;
      tv_point(w, 0, 0);
      if (w->remote != NULL) luma_hop_remote_view_press_button(LUMA_HOP_REMOTE_VIEW(w->remote), 1, TRUE);
    }
    return GDK_EVENT_STOP;
  }
  return GDK_EVENT_PROPAGATE;
}

static void tv_key_up(GtkEventControllerKey *c, guint key, guint code, GdkModifierType mods, gpointer data) {
  (void)c; (void)code; (void)mods;
  HopWin *w = data;
  w->tv_held &= ~tv_arrow(key);
  if (tv_ok(key) && w->tv_click) {
    w->tv_click = FALSE;
    if (w->remote != NULL) luma_hop_remote_view_press_button(LUMA_HOP_REMOTE_VIEW(w->remote), 1, FALSE);
  }
}

static void on_tv_back(LumaTvActionBar *bar, gpointer data) {
  (void)bar;
  tv_bar_set(data, FALSE);
}

static void on_tv_resume(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  tv_bar_set(data, FALSE);
}

static void on_tv_type(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  tv_bar_set(w, FALSE);
  w->tv_typing = TRUE;
  g_autofree char *msg = g_strdup_printf("Keys now go to %s. Back brings Hop’s bar.", w->name);
  hop_toast(w, msg, "keys", FALSE);
}

static void tv_grow(HopWin *w, GtkWidget *item) {
  gboolean open = luma_tv_action_bar_item_get_on(LUMA_TV_ACTION_BAR_ITEM(item));
  tv_fold(w);
  if (open) { gtk_widget_grab_focus(item); return; }
  luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(item), TRUE);
  GtkWidget *row = luma_tv_action_bar_grow(LUMA_TV_ACTION_BAR(w->tv_bar));
  GtkWidget *first = NULL, *it;
  if (item == w->tv_keys) {
    static const char *KEYS[] = {"Ctrl Alt Delete", "Super", "Print Screen", "Ctrl Alt F2"};
    for (int i = 0; i < 4; i++) {
      it = luma_tv_action_bar_add_item(LUMA_TV_ACTION_BAR(w->tv_bar), KEYS[i], NULL, NULL, FALSE);
      gtk_actionable_set_action_target(GTK_ACTIONABLE(it), "i", i);
      gtk_actionable_set_action_name(GTK_ACTIONABLE(it), "win.key");
      if (first == NULL) first = it;
    }
  } else {
    guint n = w->fixture ? w->screens->len
                         : (w->remote ? luma_hop_remote_view_get_n_monitors(LUMA_HOP_REMOTE_VIEW(w->remote)) : 0);
    for (guint i = 0; i < n; i++) {
      g_autofree char *name = NULL;
      if (w->fixture) name = g_strdup(((Screen *)w->screens->pdata[i])->name);
      else {
        GdkRectangle r;
        gboolean primary = FALSE;
        luma_hop_remote_view_get_monitor(LUMA_HOP_REMOTE_VIEW(w->remote), i, &r, &primary);
        name = primary ? g_strdup("Main display") : g_strdup_printf("Display %u", i + 1);
      }
      it = luma_tv_action_bar_add_item(LUMA_TV_ACTION_BAR(w->tv_bar), name, "monitor", NULL, FALSE);
      gtk_actionable_set_action_target(GTK_ACTIONABLE(it), "i", (int)i);
      gtk_actionable_set_action_name(GTK_ACTIONABLE(it), "win.show-display");
      luma_tv_action_bar_item_set_on(LUMA_TV_ACTION_BAR_ITEM(it), (int)i == w->monitor);
      if (first == NULL || (int)i == w->monitor) first = it;
    }
  }
  gtk_widget_set_name(row, item == w->tv_keys ? "hop-tv-keys-row" : "hop-tv-display-row");
  if (first != NULL) gtk_widget_grab_focus(first);
}

static void on_tv_keys(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  tv_grow(w, w->tv_keys);
}

static void on_tv_display(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  tv_grow(w, w->tv_display);
}

static GtkWidget *tv_item(HopWin *w, const char *name, const char *label, const char *icon, const char *action) {
  GtkWidget *it = luma_tv_action_bar_add_item(LUMA_TV_ACTION_BAR(w->tv_bar), label, icon, NULL, FALSE);
  gtk_widget_set_name(it, name);
  gtk_actionable_set_action_name(GTK_ACTIONABLE(it), action);
  return it;
}

static void build_tv(HopWin *w) {
  w->tv_px = w->tv_py = -1;
  if (!w->tv) return;
  w->tv_bar = luma_tv_action_bar_new_transport("Hop");
  gtk_widget_set_name(w->tv_bar, "hop-tv-bar");
  gtk_widget_set_halign(w->tv_bar, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(w->tv_bar, GTK_ALIGN_END);
  w->tv_resume = tv_item(w, "hop-tv-resume", "Resume", "play", "win.tv-resume");
  tv_item(w, "hop-tv-type", "Type", "keyboard", "win.tv-type");
  w->tv_keys = tv_item(w, "hop-tv-special-keys", "Special keys", "keyboard", "win.tv-keys");
  w->tv_display = tv_item(w, "hop-tv-display", "Display", "monitor", "win.tv-display");
  tv_item(w, "hop-tv-disconnect", "Disconnect", "x", "win.disconnect");
  g_signal_connect(w->tv_bar, "back", G_CALLBACK(on_tv_back), w);
  gtk_widget_set_visible(w->tv_bar, FALSE);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->tv_bar);
  GtkEventController *keys = gtk_event_controller_key_new();
  gtk_event_controller_set_propagation_phase(keys, GTK_PHASE_CAPTURE);
  g_signal_connect(keys, "key-pressed", G_CALLBACK(tv_key), w);
  g_signal_connect(keys, "key-released", G_CALLBACK(tv_key_up), w);
  gtk_widget_add_controller(GTK_WIDGET(w->win), keys);
  /* the remote drives the pointer: the view draws the remote's cursor and touches are a touchpad */
  if (w->remote != NULL) luma_hop_remote_view_set_input_mode(LUMA_HOP_REMOTE_VIEW(w->remote), LUMA_HOP_INPUT_TOUCHPAD);
}

static void tv_apply(HopWin *w) {
  if (!w->tv) return;
  gboolean live = hop_ui_state_is_live(w->state);
  if (!live) { w->tv_bar_up = FALSE; w->tv_typing = FALSE; tv_release(w); }
  g_autofree char *rtt = hop_rtt_label(w->rtt_ms);
  g_autofree char *time = *rtt ? g_strdup_printf("%s · %s", hop_route_label(w->route ? w->route : "local"), rtt)
                               : g_strdup(hop_route_label(w->route ? w->route : "local"));
  luma_tv_action_bar_set_heading(LUMA_TV_ACTION_BAR(w->tv_bar), w->name, w->icon, time, NULL);
  gtk_widget_set_visible(w->tv_display, (w->flags & (HOP_VIEW_MONITORS | HOP_VIEW_MONITOR_2)) != 0);
  gtk_widget_set_visible(w->tv_bar, live && w->tv_bar_up);
}

/* the first time on a TV: how to reach the bar */
static void tv_hint(HopWin *w) {
  g_autofree char *dir = g_build_filename(g_get_user_state_dir(), "luma-hop-viewer", NULL);
  g_autofree char *mark = g_build_filename(dir, "tv-hint-shown", NULL);
  if (!w->fixture) {
    if (g_file_test(mark, G_FILE_TEST_EXISTS)) return;
    g_mkdir_with_parents(dir, 0700);
    g_file_set_contents(mark, "", 0, NULL);
  }
  hop_toast(w, "Back opens Hop’s bar", "remote", FALSE);
}

static void on_toggle_bar(GSimpleAction *a, GVariant *p, gpointer data) {
  (void)a; (void)p;
  HopWin *w = data;
  w->flags ^= HOP_VIEW_BAR;
  apply(w);
}

static void on_map(GtkWidget *widget, gpointer data) {
  (void)widget;
  HopWin *w = data;
  GdkSurface *surface = gtk_native_get_surface(GTK_NATIVE(w->win));
  if (surface != NULL && GDK_IS_TOPLEVEL(surface))
    g_signal_connect(surface, "notify::shortcuts-inhibited", G_CALLBACK(on_shortcuts_inhibited), w);
}

static gboolean open_fixture_menus(gpointer data) {
  HopWin *w = data;
  /* a menu drops from its button: wait until the bar has finished coming in (and been laid out) */
  gboolean menu = (w->flags & (HOP_VIEW_KEYS | HOP_VIEW_MONITORS)) != 0;
  if (menu && !w->phone && gtk_widget_get_visible(w->bar_revealer) &&
      (!gtk_revealer_get_child_revealed(GTK_REVEALER(w->bar_revealer)) || gtk_widget_get_width(w->bar) <= 0) &&
      w->fixture_waits++ < 50)
    return G_SOURCE_CONTINUE;
  /* phone: the drawer grows only once it is showing */
  if (menu && w->phone && !gtk_widget_get_mapped(w->drawer) && w->fixture_waits++ < 50)
    return G_SOURCE_CONTINUE;
  w->fixture_menus_id = 0;
  if (w->tv) {
    if (w->tv_bar_up) {
      gtk_window_set_focus_visible(w->win, TRUE);
      gtk_widget_grab_focus(w->tv_resume);
    }
    if (w->flags & HOP_VIEW_KEYS) tv_grow(w, w->tv_keys);
    else if ((w->flags & HOP_VIEW_MONITORS) && !(w->flags & HOP_VIEW_MONITOR_2)) tv_grow(w, w->tv_display);
    else if (!w->tv_bar_up) tv_hint(w);
    return G_SOURCE_REMOVE;
  }
  if (w->flags & HOP_VIEW_KEYS) open_menu(w, w->keys_menu, "hop-special-keys");
  else if ((w->flags & HOP_VIEW_MONITORS) && !(w->flags & HOP_VIEW_MONITOR_2))
    open_menu(w, w->display_menu, "hop-display");
  if (w->flags & HOP_VIEW_SHORTCUTS) {
    g_autofree char *msg = g_strdup_printf("Shortcuts now go to %s. Super+Esc gives them back.", w->name);
    hop_toast(w, msg, "keys", FALSE);
  }
  if (w->flags & HOP_VIEW_FILES) {
    g_autofree char *msg = g_strdup_printf("3 files ready to paste on %s", w->name);
    hop_toast(w, msg, "done", FALSE);
  }
  return G_SOURCE_REMOVE;
}

static const char *glyph_for_class(const char *klass) {
  if (g_strcmp0(klass, "handheld") == 0) return "smartphone";
  if (g_strcmp0(klass, "tv") == 0) return "tv";
  if (g_strcmp0(klass, "tablet") == 0) return "tablet";
  if (g_strcmp0(klass, "computer") == 0) return "monitor"; /* Connect Sync's word for a desktop and a laptop */
  return "laptop";
}

static HopWin *build(GtkApplication *app, const char *name, const char *glyph, gboolean fixture) {
  HopWin *w = g_new0(HopWin, 1);
  w->fixture = fixture;
  w->view_end = -1;
  w->cancel = g_cancellable_new();
  w->ctx = luma_context_new_from_environment();
  const char *exp = luma_context_get_experience(w->ctx);
  w->tv = luma_context_get_tv(w->ctx);
  gboolean mobile = luma_context_get_presentation(w->ctx) == LUMA_PRESENTATION_FULLSCREEN_MOBILE;
  w->tablet = mobile && g_strcmp0(exp, "tablet") == 0;
  w->phone = mobile && !w->tablet && !w->tv;
  w->windowed = !mobile && !w->tv;
  w->name = g_strdup(name);
  w->icon = g_strdup(glyph);
  w->me = g_strdup(g_get_host_name());
  w->user = g_strdup(g_get_real_name());

  w->win = GTK_WINDOW(luma_application_window_new(app, w->ctx));
  g_object_set_data_full(G_OBJECT(w->win), "hop-win", w, hop_win_free);
  luma_application_window_set_subject(LUMA_APPLICATION_WINDOW(w->win), w->icon, w->name);

  const GActionEntry entries[] = {
    {"send-shortcuts", NULL, NULL, "false", on_send_shortcuts, {0}},
    {"clipboard", NULL, NULL, "true", on_clipboard, {0}},
    {"actual", NULL, NULL, "false", on_actual, {0}},
    {"show-display", NULL, "i", "0", on_show_display, {0}},
    {"key", on_key, "i", NULL, NULL, {0}},
    {"keys-menu", on_keys_menu, NULL, NULL, NULL, {0}},
    {"display-menu", on_display_menu, NULL, NULL, NULL, {0}},
    {"send-files", on_send_files, NULL, NULL, NULL, {0}},
    {"fullscreen", on_fullscreen, NULL, NULL, NULL, {0}},
    {"disconnect", on_disconnect, NULL, NULL, NULL, {0}},
    {"again", on_again, NULL, NULL, NULL, {0}},
    {"bar", on_toggle_bar, NULL, NULL, NULL, {0}},
    {"tv-resume", on_tv_resume, NULL, NULL, NULL, {0}},
    {"tv-type", on_tv_type, NULL, NULL, NULL, {0}},
    {"tv-keys", on_tv_keys, NULL, NULL, NULL, {0}},
    {"tv-display", on_tv_display, NULL, NULL, NULL, {0}},
  };
  g_action_map_add_action_entries(G_ACTION_MAP(w->win), entries, G_N_ELEMENTS(entries), w);

  w->island = luma_island_new(GTK_ORIENTATION_VERTICAL);
  gtk_widget_set_name(w->island, "hop-island");
  gtk_widget_add_css_class(w->island, "hop-island");
  w->view = gtk_overlay_new();
  gtk_widget_set_name(w->view, "hop-view");
  gtk_widget_add_css_class(w->view, "hop-view");
  gtk_widget_set_hexpand(w->view, TRUE);
  gtk_widget_set_vexpand(w->view, TRUE);
  gtk_widget_set_overflow(w->view, GTK_OVERFLOW_HIDDEN);
  gtk_box_append(GTK_BOX(w->island), w->view);

  w->scroller = gtk_scrolled_window_new();
  gtk_scrolled_window_set_overlay_scrolling(GTK_SCROLLED_WINDOW(w->scroller), TRUE);
  gtk_widget_add_css_class(w->scroller, "hop-scroll");
  if (fixture) {
    w->picture = gtk_picture_new();
    gtk_widget_set_name(w->picture, "hop-remote");
    gtk_picture_set_content_fit(GTK_PICTURE(w->picture), GTK_CONTENT_FIT_FILL);
    w->frame = gtk_aspect_frame_new(0.5f, 0.5f, 1.5f, FALSE);
    gtk_aspect_frame_set_child(GTK_ASPECT_FRAME(w->frame), w->picture);
    gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(w->scroller), w->frame);
  } else {
    w->remote = GTK_WIDGET(luma_hop_remote_view_new());
    gtk_widget_set_name(w->remote, "hop-remote");
    gtk_accessible_update_property(GTK_ACCESSIBLE(w->remote), GTK_ACCESSIBLE_PROPERTY_LABEL, w->name, -1);
    gtk_scrolled_window_set_child(GTK_SCROLLED_WINDOW(w->scroller), w->remote);
    g_signal_connect(w->remote, "notify::state", G_CALLBACK(on_view_state), w);
    g_signal_connect(w->remote, "notify::shown-width", G_CALLBACK(on_view_shape), w);
    g_signal_connect(w->remote, "notify::shown-height", G_CALLBACK(on_view_shape), w);
    g_signal_connect(w->remote, "notify::n-monitors", G_CALLBACK(on_n_monitors), w);
    g_signal_connect(w->remote, "disconnected", G_CALLBACK(on_view_disconnected), w);
    g_signal_connect(w->remote, "files-offered", G_CALLBACK(on_files_offered), w);
    GtkEventController *fc = gtk_event_controller_focus_new();
    g_signal_connect_swapped(fc, "enter", G_CALLBACK(update_inhibit), w);
    g_signal_connect_swapped(fc, "leave", G_CALLBACK(update_inhibit), w);
    gtk_widget_add_controller(w->remote, fc);
  }
  gtk_overlay_set_child(GTK_OVERLAY(w->view), w->scroller);

  /* the auth sheet over the target's blurred screen */
  w->lockbg = gtk_picture_new();
  gtk_picture_set_content_fit(GTK_PICTURE(w->lockbg), GTK_CONTENT_FIT_COVER);
  gtk_widget_add_css_class(w->lockbg, "hop-lockbg");
  gtk_widget_set_can_target(w->lockbg, FALSE);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->lockbg);
  g_signal_connect(w->view, "get-child-position", G_CALLBACK(place_lockbg), w);
  /* the kit's sheet card (lumakit .sheet), 340 wide */
  w->auth = luma_card_new(NULL, TRUE);
  luma_card_set_shape(LUMA_CARD(w->auth), "sheet");
  gtk_orientable_set_orientation(GTK_ORIENTABLE(w->auth), GTK_ORIENTATION_VERTICAL);
  gtk_widget_set_size_request(w->auth, 340, -1);
  gtk_widget_set_name(w->auth, "hop-auth");
  gtk_widget_add_css_class(w->auth, "hop-auth");
  gtk_widget_set_halign(w->auth, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(w->auth, GTK_ALIGN_CENTER);
  w->auth_avatar = luma_person_avatar_new(w->user != NULL ? w->user : "", 56);
  gtk_widget_add_css_class(w->auth_avatar, "hop-av");
  luma_person_avatar_set_initials_size(LUMA_PERSON_AVATAR(w->auth_avatar), 22); /* mockup .hp-av: 22/650 */
  gtk_widget_set_halign(w->auth_avatar, GTK_ALIGN_CENTER);
  w->approve_spinner = adw_spinner_new();
  gtk_widget_add_css_class(w->approve_spinner, "hop-av");
  gtk_widget_add_css_class(w->approve_spinner, "wait");
  gtk_widget_set_halign(w->approve_spinner, GTK_ALIGN_CENTER);
  w->auth_title = gtk_label_new("");
  luma_ui_apply_type(w->auth_title, "sheet-title"); /* lumakit .sheet h2 */
  w->auth_body = gtk_label_new("");
  gtk_label_set_wrap(GTK_LABEL(w->auth_body), TRUE);
  gtk_label_set_justify(GTK_LABEL(w->auth_body), GTK_JUSTIFY_CENTER);
  /* the sheet's 340 decides the width (its 292 inside): a small natural width so the text never widens the sheet,
   * it wraps at what the sheet gives it */
  gtk_label_set_max_width_chars(GTK_LABEL(w->auth_body), 10);
  gtk_widget_add_css_class(w->auth_body, "hop-auth-body");
  luma_ui_apply_type(w->auth_body, "sheet-text"); /* lumakit .sheet p */
  /* the kit's .fld: no label over it (the sheet says what it asks), the lock and the go key inside */
  w->password = luma_text_field_new("Password", "password");
  luma_text_field_set_size(LUMA_TEXT_FIELD(w->password), "inline");
  luma_text_field_set_label_visible(LUMA_TEXT_FIELD(w->password), FALSE);
  luma_text_field_set_glyph(LUMA_TEXT_FIELD(w->password), "lock");
  w->go = luma_text_field_set_go_key(LUMA_TEXT_FIELD(w->password), "arrow-right", "Unlock");
  gtk_widget_add_css_class(w->password, "hop-pw");
  gtk_widget_set_name(luma_text_field_get_well(LUMA_TEXT_FIELD(w->password)), "hop-password");
  gtk_widget_set_name(luma_text_field_get_hint_label(LUMA_TEXT_FIELD(w->password)), "hop-password-help");
  g_signal_connect(w->password, "activate", G_CALLBACK(on_field_activate), w);
  GtkWidget *cancel = luma_text_button_new("Cancel", NULL, "fill");
  gtk_actionable_set_action_name(GTK_ACTIONABLE(cancel), "win.disconnect");
  g_object_bind_property(w->approve_spinner, "visible", cancel, "visible", G_BINDING_SYNC_CREATE);
  gtk_widget_set_halign(cancel, GTK_ALIGN_CENTER);
  gtk_box_append(GTK_BOX(w->auth), w->auth_avatar);
  gtk_box_append(GTK_BOX(w->auth), w->approve_spinner);
  gtk_box_append(GTK_BOX(w->auth), w->auth_title);
  gtk_box_append(GTK_BOX(w->auth), w->auth_body);
  gtk_box_append(GTK_BOX(w->auth), w->password);
  gtk_box_append(GTK_BOX(w->auth), cancel);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->auth);

  /* connecting, lost, ended: one kit empty state */
  w->empty = adw_status_page_new();
  gtk_widget_set_name(w->empty, "hop-empty");
  luma_empty_state_configure_inline(ADW_STATUS_PAGE(w->empty)); /* lumakit .empty, on the view */
  gtk_widget_add_css_class(w->empty, "hop-empty");
  gtk_widget_set_halign(w->empty, GTK_ALIGN_CENTER);
  gtk_widget_set_valign(w->empty, GTK_ALIGN_CENTER);
  w->empty_action = luma_text_button_new("", NULL, "key");
  luma_text_button_set_small(GTK_BUTTON(w->empty_action), TRUE);
  gtk_widget_set_halign(w->empty_action, GTK_ALIGN_CENTER);
  adw_status_page_set_child(ADW_STATUS_PAGE(w->empty), w->empty_action);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->empty);

  build_bar(w);
  build_phone(w);
  build_tv(w);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->bar_revealer);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->handle);
  gtk_overlay_add_overlay(GTK_OVERLAY(w->view), w->drawer);

  GtkEventController *motion = gtk_event_controller_motion_new();
  g_signal_connect(motion, "motion", G_CALLBACK(on_view_motion), w);
  gtk_widget_add_controller(w->view, motion);

  luma_application_window_set_frame(LUMA_APPLICATION_WINDOW(w->win), NULL, w->island);
  luma_window_set_aspect_content(w->win, w->island);
  /* full screen: the screen is the view, the remote centred on black (no title row, no gutter) */
  if (!w->phone && !w->tablet && !w->tv)
    luma_application_window_set_immersive_fullscreen(LUMA_APPLICATION_WINDOW(w->win), TRUE);
  /* phone: the screen is the view, sideways, with no status inset (mockup posture=phone .hp-full) */
  if (w->phone) luma_application_window_set_phone_bleed(LUMA_APPLICATION_WINDOW(w->win), TRUE);
  g_signal_connect(w->win, "notify::fullscreened", G_CALLBACK(on_fullscreened), w);
  g_signal_connect_swapped(w->win, "notify::is-active", G_CALLBACK(update_inhibit), w);
  g_signal_connect(w->win, "map", G_CALLBACK(on_map), w);
  if (!w->windowed) gtk_window_fullscreen(w->win);
  return w;
}

/* ── window first ── */

static void peers_done(GObject *source, GAsyncResult *res, gpointer data) {
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, NULL);
  GtkWindow *win = data;
  HopWin *w = hw(win);
  if (ret != NULL && w != NULL) {
    g_autoptr(GVariant) list = g_variant_get_child_value(ret, 0);
    for (gsize i = 0; i < g_variant_n_children(list); i++) {
      g_autoptr(GVariant) p = g_variant_get_child_value(list, i);
      const char *dev = NULL, *name = NULL, *klass = NULL;
      if (!g_variant_lookup(p, "device", "&s", &dev) || g_strcmp0(dev, w->device) != 0) continue;
      g_variant_lookup(p, "name", "&s", &name);
      g_variant_lookup(p, "class", "&s", &klass);
      if (name != NULL) { g_free(w->name); w->name = g_strdup(name); }
      g_free(w->icon);
      w->icon = g_strdup(glyph_for_class(klass));
      luma_application_window_set_subject(LUMA_APPLICATION_WINDOW(win), w->icon, w->name);
      apply(w);
    }
  }
  g_object_unref(win);
}

GtkWindow *hop_window_new_for_device(GtkApplication *app, const char *device) {
  HopWin *w = build(app, device, "laptop", FALSE);
  w->device = g_strdup(device);
  hop_pull_watch(LUMA_HOP_REMOTE_VIEW(w->remote), device);
  build_menus(w);
  update_shape(w, TRUE);
  if (w->windowed) gtk_window_set_default_size(w->win, 1048, 742);
  g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
  if (bus != NULL)
    g_dbus_connection_call(bus, HOP1_NAME, HOP1_PATH, HOP1_IFACE, "Peers", NULL, G_VARIANT_TYPE("(aa{sv})"),
                           G_DBUS_CALL_FLAGS_NONE, -1, NULL, peers_done, g_object_ref(w->win));
  start_session(w);
  gtk_window_present(w->win);
  return w->win;
}

/* ── client mode: the password line, then status lines, from luma-hop's pipe ── */

static void read_status(HopWin *w);

static void status_line(GObject *source, GAsyncResult *res, gpointer data) {
  g_autoptr(GError) error = NULL;
  gsize len = 0;
  g_autofree char *line = g_data_input_stream_read_line_finish_utf8(G_DATA_INPUT_STREAM(source), res, &len, &error);
  if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) return;
  HopWin *w = data;
  if (line == NULL) return; /* luma-hop closed the pipe: the session's end comes from the view or Hop1 */
  HopLine l;
  if (hop_line_parse(line, &l)) {
    if (l.kind == HOP_LINE_STATUS) {
      g_free(w->route);
      w->route = g_strdup(l.route);
      w->rtt_ms = l.rtt_ms;
      update_route(w);
    } else if (l.kind == HOP_LINE_END && !hop_ui_state_is_ended(w->state)) {
      w->state = hop_state_from_end(l.reason, w->session != NULL && hop_session_get_stopped_here(w->session),
                                    w->view_end);
      apply(w);
    }
  }
  read_status(w);
}

static void read_status(HopWin *w) {
  g_data_input_stream_read_line_async(w->input, G_PRIORITY_DEFAULT, w->cancel, status_line, w);
}

typedef struct {
  HopWin *w;
  HopArgs args;
} Pending;

static void password_line(GObject *source, GAsyncResult *res, gpointer data) {
  Pending *p = data;
  g_autoptr(GError) error = NULL;
  gsize len = 0;
  char *pw = g_data_input_stream_read_line_finish_utf8(G_DATA_INPUT_STREAM(source), res, &len, &error);
  if (!g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) {
    HopWin *w = p->w;
    g_autoptr(GError) cerr = NULL;
    if (pw == NULL ||
        !luma_hop_remote_view_connect(LUMA_HOP_REMOTE_VIEW(w->remote), p->args.address, p->args.user, pw,
                                      p->args.cert_sha256, &cerr)) {
      g_message("client: %s", cerr != NULL ? cerr->message : "no password line");
      w->state = HOP_UI_LOST;
      apply(w);
      finish(w);
    } else {
      read_status(w);
    }
  }
  if (pw != NULL) { memset(pw, 0, len); g_free(pw); }
  hop_args_clear(&p->args);
  g_free(p);
}

static char *dup0(const char *s) { return s != NULL ? g_strdup(s) : NULL; }

GtkWindow *hop_window_attach_client(GtkApplication *app, GtkWindow *window, const HopArgs *args, const char *session,
                                    GApplicationCommandLine *cmdline) {
  HopWin *w = window != NULL ? hw(window) : NULL;
  if (w == NULL || w->remote == NULL || luma_hop_remote_view_get_state(LUMA_HOP_REMOTE_VIEW(w->remote)) != LUMA_HOP_VIEW_IDLE) {
    /* no window of its own (a Shell entry point ran Connect): open one */
    const char *name = hop_args_device_name(args);
    w = build(app, name != NULL ? name : "Hop", glyph_for_class(args->device_class), FALSE);
    build_menus(w);
    if (w->windowed) gtk_window_set_default_size(w->win, 1048, 742);
    if (session != NULL && *session) {
      g_autoptr(GDBusConnection) bus = g_bus_get_sync(G_BUS_TYPE_SESSION, NULL, NULL);
      if (bus != NULL) {
        bind_session(w, hop_session_new(bus));
        hop_session_adopt(w->session, session);
      }
    }
  }
  if (args->device != NULL && *args->device) hop_pull_watch(LUMA_HOP_REMOTE_VIEW(w->remote), args->device);
  w->state = HOP_UI_CONNECTING;
  g_set_object(&w->cmdline, cmdline);
  /* through the action, so the bar's clipboard button shows it too */
  g_action_group_change_action_state(G_ACTION_GROUP(w->win), "clipboard", g_variant_new_boolean(args->clipboard));
  luma_hop_remote_view_set_clipboard_shared(LUMA_HOP_REMOTE_VIEW(w->remote), args->clipboard);
  GInputStream *in = g_application_command_line_get_stdin(cmdline);
  g_clear_object(&w->input);
  if (in == NULL) {
    w->state = HOP_UI_LOST;
    apply(w);
    finish(w);
    return w->win;
  }
  w->input = g_data_input_stream_new(in);
  g_object_unref(in);
  Pending *p = g_new0(Pending, 1);
  p->w = w;
  p->args.address = dup0(args->address);
  p->args.user = dup0(args->user);
  p->args.cert_sha256 = dup0(args->cert_sha256);
  g_data_input_stream_read_line_async(w->input, G_PRIORITY_DEFAULT, w->cancel, password_line, p);
  apply(w);
  if (args->fullscreen) gtk_window_fullscreen(w->win);
  gtk_window_present(w->win);
  return w->win;
}

gboolean hop_window_tv_key(GtkWindow *window, guint keyval, gboolean down) {
  HopWin *w = hw(window);
  g_return_val_if_fail(w != NULL && w->tv, FALSE);
  if (!down) { tv_key_up(NULL, keyval, 0, 0, w); return FALSE; }
  return tv_key(NULL, keyval, 0, 0, w) == GDK_EVENT_STOP;
}

gboolean hop_window_get_tv_pointer(GtkWindow *window, double *x, double *y) {
  HopWin *w = hw(window);
  g_return_val_if_fail(w != NULL, FALSE);
  *x = w->tv_px;
  *y = w->tv_py;
  return w->tv_px >= 0;
}

/* ── fixture ── */

GtkWindow *hop_window_new_fixture(GtkApplication *app, const char *path, const char *state_name, GError **error) {
  HopUiState state;
  HopViewFlags flags;
  if (!hop_fixture_state_parse(state_name != NULL ? state_name : "connected", &state, &flags)) {
    g_set_error(error, G_IO_ERROR, G_IO_ERROR_INVALID_ARGUMENT, "unknown fixture state %s", state_name);
    return NULL;
  }
  g_autoptr(JsonParser) parser = json_parser_new();
  if (!json_parser_load_from_file(parser, path, error)) return NULL;
  JsonObject *root = json_node_get_object(json_parser_get_root(parser));
  g_autoptr(LumaContext) ctx = luma_context_new_from_environment();
  gboolean mobile = luma_context_get_presentation(ctx) == LUMA_PRESENTATION_FULLSCREEN_MOBILE;
  /* the display chooser only exists for a remote with more than one display: those states view the desktop's */
  const char *posture = luma_context_get_tv(ctx) ? "tv"
                        : mobile && !(flags & (HOP_VIEW_MONITORS | HOP_VIEW_MONITOR_2))
                            ? (g_strcmp0(luma_context_get_experience(ctx), "tablet") == 0 ? "tablet" : "phone")
                            : "desktop";
  JsonObject *p = json_object_has_member(root, posture) ? json_object_get_object_member(root, posture)
                                                        : json_object_get_object_member(root, "desktop");
  HopWin *w = build(app, json_object_get_string_member(p, "device"), json_object_get_string_member(p, "icon"), TRUE);
  g_free(w->me);
  w->me = g_strdup(json_object_get_string_member(p, "me"));
  if (json_object_has_member(root, "user")) {
    g_free(w->user);
    w->user = g_strdup(json_object_get_string_member(root, "user"));
    luma_person_avatar_set_name(LUMA_PERSON_AVATAR(w->auth_avatar), w->user);
  }
  w->route = g_strdup(json_object_get_string_member_with_default(root, "route", "local"));
  w->rtt_ms = json_object_get_double_member_with_default(root, "rtt_ms", 3);
  g_autofree char *dir = g_path_get_dirname(path);
  w->screens = g_ptr_array_new_with_free_func(screen_free);
  JsonArray *screens = json_object_get_array_member(p, "screens");
  for (guint i = 0; i < json_array_get_length(screens); i++) {
    JsonObject *s = json_array_get_object_element(screens, i);
    Screen *sc = g_new0(Screen, 1);
    sc->name = g_strdup(json_object_get_string_member(s, "name"));
    sc->size = g_strdup(json_object_get_string_member_with_default(s, "size", ""));
    sc->img = g_build_filename(dir, json_object_get_string_member(s, "img"), NULL);
    sc->w = json_object_get_int_member(s, "w");
    sc->h = json_object_get_int_member(s, "h");
    g_ptr_array_add(w->screens, sc);
  }
  w->state = state;
  w->flags = flags;
  w->monitor = (flags & HOP_VIEW_MONITOR_2) ? 1 : 0;
  if (flags & HOP_VIEW_MONITOR_2) w->flags |= HOP_VIEW_MONITORS;
  if (w->tv) {
    /* as the mockup: a TV is full screen already (fullscreen = the bar), fits (no actual size) and has no shortcuts */
    if (w->flags & HOP_VIEW_FULLSCREEN) w->flags |= HOP_VIEW_BAR;
    w->flags &= ~(HOP_VIEW_FULLSCREEN | HOP_VIEW_ACTUAL | HOP_VIEW_SHORTCUTS | HOP_VIEW_FILES);
    w->tv_bar_up = (w->flags & (HOP_VIEW_BAR | HOP_VIEW_KEYS | HOP_VIEW_MONITORS)) != 0;
  }
  if (flags & HOP_VIEW_KEYS) w->inhibit_wanted = TRUE;
  if (flags & HOP_VIEW_FULLSCREEN) gtk_window_fullscreen(w->win);
  if (w->flags & HOP_VIEW_ACTUAL) {
    GtkScrolledWindow *sw = GTK_SCROLLED_WINDOW(w->scroller);
    /* the still's picture keeps its place when the window takes focus (a viewport scrolls to its focus child) */
    GtkWidget *port = gtk_scrolled_window_get_child(sw);
    if (GTK_IS_VIEWPORT(port)) gtk_viewport_set_scroll_to_focus(GTK_VIEWPORT(port), FALSE);
    g_signal_connect(gtk_scrolled_window_get_hadjustment(sw), "changed", G_CALLBACK(on_fixture_adj), GINT_TO_POINTER(30));
    g_signal_connect(gtk_scrolled_window_get_vadjustment(sw), "changed", G_CALLBACK(on_fixture_adj), GINT_TO_POINTER(50));
  }
  /* a fixture session: busy/attempts come from the defaults (2 tries left, 15 minutes) */
  build_menus(w);
  g_simple_action_set_state(G_SIMPLE_ACTION(g_action_map_lookup_action(G_ACTION_MAP(w->win), "show-display")),
                            g_variant_new_int32(w->monitor));
  update_shape(w, TRUE);
  apply(w);
  /* the password half typed (the mockup's eight dots), as a person would leave it */
  if (state == HOP_UI_AUTH_LOCKED || state == HOP_UI_AUTH_OUT)
    luma_text_field_set_text(LUMA_TEXT_FIELD(w->password), "hop-demo");
  gtk_window_present(w->win);
  if (w->tv ? hop_ui_state_is_live(state) : (flags & (HOP_VIEW_KEYS | HOP_VIEW_MONITORS | HOP_VIEW_SHORTCUTS | HOP_VIEW_FILES)) != 0)
    w->fixture_menus_id = g_timeout_add(100, open_fixture_menus, w);
  return w->win;
}
