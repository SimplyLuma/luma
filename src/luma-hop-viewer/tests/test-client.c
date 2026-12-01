/* SPDX-License-Identifier: Apache-2.0 */
/* Client mode (luma-hop started the viewer with an RDP session): the window names the device the way luma-hop knows
 * it, and on glass the input switch drives the remote view from the start. Run on a desktop and as a phone
 * (LUMA_DEVICE_CLASS=handheld). Needs a display (xvfb-run). */
#include "hop-window.h"
#include "luma-hop-remote-view.h"
#include <adwaita.h>
#include <luma-ui.h>

static GtkApplication *app;
static gboolean phone;

static GtkWidget *find(GtkWidget *root, const char *name) {
  if (g_strcmp0(gtk_widget_get_name(root), name) == 0) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c != NULL; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *f = find(c, name);
    if (f != NULL) return f;
  }
  return NULL;
}

static GtkWidget *find_type(GtkWidget *root, GType type) {
  if (G_TYPE_CHECK_INSTANCE_TYPE(root, type)) return root;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c != NULL; c = gtk_widget_get_next_sibling(c)) {
    GtkWidget *f = find_type(c, type);
    if (f != NULL) return f;
  }
  return NULL;
}

static void settle(int ms) {
  gint64 end = g_get_monotonic_time() + ms * 1000;
  while (g_get_monotonic_time() < end) {
    while (g_main_context_iteration(NULL, FALSE)) {}
    g_usleep(2000);
  }
}

/* What main.c builds from luma-hop's arguments and environment (viewer.rs client_command). No stdin here: the
 * window opens and goes straight to "lost", which is enough to see how it is built. */
static GtkWindow *open_client(const char *env_name, const char *env_class) {
  const char *argv[] = {"luma-hop-viewer", "/v:/run/user/1000/hop/view-7.sock", "/u:hop-3f", "/d:", "/from-stdin:force",
                        "/cert:fingerprint:sha256:ab", "/title:Hop into Test host", "+clipboard", NULL};
  HopArgs args;
  g_autoptr(GError) error = NULL;
  g_assert_true(hop_args_parse(&args, G_N_ELEMENTS(argv) - 1, argv, &error));
  g_assert_no_error(error);
  hop_args_set_peer(&args, env_name, env_class);
  g_autoptr(GApplicationCommandLine) cmdline = g_object_new(G_TYPE_APPLICATION_COMMAND_LINE, NULL);
  GtkWindow *win = hop_window_attach_client(app, NULL, &args, NULL, cmdline);
  hop_args_clear(&args);
  settle(300);
  return win;
}

static const char *label_of(GtkWidget *w) {
  return GTK_IS_LABEL(w) ? gtk_label_get_label(GTK_LABEL(w)) : NULL;
}

static gboolean has_label(GtkWidget *root, const char *text) {
  if (g_strcmp0(label_of(root), text) == 0) return TRUE;
  for (GtkWidget *c = gtk_widget_get_first_child(root); c != NULL; c = gtk_widget_get_next_sibling(c))
    if (has_label(c, text)) return TRUE;
  return FALSE;
}

/* luma-hop's own name for the device (LUMA_HOP_DEVICE_NAME), never "Hop into <name>" */
static void test_name(void) {
  GtkWindow *win = open_client("Nick’s Surface", "tablet");
  g_assert_cmpstr(gtk_window_get_title(win), ==, "Nick’s Surface — Hop");
  g_assert_true(has_label(GTK_WIDGET(win), "Nick’s Surface"));
  g_assert_false(has_label(GTK_WIDGET(win), "Hop into Test host"));
  gtk_window_destroy(win);
  settle(50);
  /* an older luma-hop (title only): the prefix goes */
  win = open_client(NULL, NULL);
  g_assert_cmpstr(gtk_window_get_title(win), ==, "Test host — Hop");
  g_assert_false(has_label(GTK_WIDGET(win), "Hop into Test host"));
  g_assert_cmpstr(hop_ui_state_name(hop_window_get_state(win)), ==, "lost");
  /* "Test host stopped answering." — the device's name in the text, not the title */
  g_assert_true(has_label(GTK_WIDGET(win), "Test host stopped answering."));
  gtk_window_destroy(win);
  settle(50);
}

/* the input switch: on a phone the view starts as the switch shows (Pointer = touchpad), and follows it; a desktop
 * keeps direct input (the mouse is the remote pointer) */
static void test_input(void) {
  GtkWindow *win = open_client("Test host", "laptop");
  LumaHopRemoteView *view = LUMA_HOP_REMOTE_VIEW(find(GTK_WIDGET(win), "hop-remote"));
  g_assert_nonnull(view);
  if (!phone) {
    g_assert_cmpint(luma_hop_remote_view_get_input_mode(view), ==, LUMA_HOP_INPUT_DIRECT);
    gtk_window_destroy(win);
    settle(50);
    return;
  }
  GtkWidget *sw = find(GTK_WIDGET(win), "hop-input-mode");
  g_assert_nonnull(sw);
  g_assert_cmpstr(luma_mode_switch_get_current(LUMA_MODE_SWITCH(sw)), ==, "pointer");
  g_assert_cmpint(luma_hop_remote_view_get_input_mode(view), ==, LUMA_HOP_INPUT_TOUCHPAD);
  /* the person picks Touch (the first segment), then Pointer again */
  GtkWidget *touch = find_type(sw, GTK_TYPE_TOGGLE_BUTTON);
  g_assert_nonnull(touch);
  gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(touch), TRUE);
  settle(50);
  g_assert_cmpstr(luma_mode_switch_get_current(LUMA_MODE_SWITCH(sw)), ==, "touch");
  g_assert_cmpint(luma_hop_remote_view_get_input_mode(view), ==, LUMA_HOP_INPUT_DIRECT);
  GtkWidget *pointer = gtk_widget_get_next_sibling(touch);
  while (pointer != NULL && !GTK_IS_TOGGLE_BUTTON(pointer)) pointer = gtk_widget_get_next_sibling(pointer);
  g_assert_nonnull(pointer);
  gtk_toggle_button_set_active(GTK_TOGGLE_BUTTON(pointer), TRUE);
  settle(50);
  g_assert_cmpint(luma_hop_remote_view_get_input_mode(view), ==, LUMA_HOP_INPUT_TOUCHPAD);
  gtk_window_destroy(win);
  settle(50);
}

int main(int argc, char **argv) {
  g_test_init(&argc, &argv, NULL);
  g_set_application_name("Hop");
  if (!gtk_init_check()) return 77;
  adw_init();
  luma_ui_install();
  if (gdk_display_get_default() == NULL) return 77;
  g_autoptr(LumaContext) ctx = luma_context_new_from_environment();
  phone = luma_context_get_presentation(ctx) == LUMA_PRESENTATION_FULLSCREEN_MOBILE && !luma_context_get_tv(ctx) &&
          g_strcmp0(luma_context_get_experience(ctx), "tablet") != 0;
  g_test_message("posture: %s", phone ? "phone" : "desktop");
  app = gtk_application_new("org.projectluma.Hop.TestClient", G_APPLICATION_NON_UNIQUE);
  g_application_register(G_APPLICATION(app), NULL, NULL);
  g_test_add_func("/hop/client/name", test_name);
  g_test_add_func("/hop/client/input", test_input);
  return g_test_run();
}
