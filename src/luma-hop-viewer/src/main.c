/* SPDX-License-Identifier: Apache-2.0 */
/* luma-hop-viewer (org.projectluma.Hop): one GApplication, two launch modes (hop-model.h HopMode). A second process
 * (luma-hop's client spawn, or `luma-hop view`) forwards its command line, environment and stdin to the primary,
 * which runs the window; the second process lives until that session ends. */
#include "hop-model.h"
#include "hop-window.h"
#include <adwaita.h>
#include <luma-ui.h>

static GtkWindow *window_for_session(GtkApplication *app, const char *session) {
  if (session == NULL || !*session) return NULL;
  for (GList *l = gtk_application_get_windows(app); l != NULL; l = l->next)
    if (g_strcmp0(hop_window_get_session_id(l->data), session) == 0) return l->data;
  return NULL;
}

static int on_command_line(GApplication *gapp, GApplicationCommandLine *cmdline) {
  GtkApplication *app = GTK_APPLICATION(gapp);
  int argc = 0;
  g_auto(GStrv) argv = g_application_command_line_get_arguments(cmdline, &argc);
  HopArgs args = {0};
  g_autoptr(GError) error = NULL;
  if (!hop_args_parse(&args, argc, (const char *const *)argv, &error)) {
    g_application_command_line_printerr(cmdline, "luma-hop-viewer: %s\n", error->message);
    return 2;
  }
  const char *fixture = g_application_command_line_getenv(cmdline, "LUMA_HOP_VIEWER_FIXTURE");
  int status = 0;
  if (fixture != NULL && *fixture) {
    const char *state = g_application_command_line_getenv(cmdline, "LUMA_HOP_VIEWER_FIXTURE_STATE");
    if (hop_window_new_fixture(app, fixture, state, &error) == NULL) {
      g_application_command_line_printerr(cmdline, "luma-hop-viewer: fixture: %s\n", error->message);
      status = 2;
    }
  } else if (args.mode == HOP_MODE_WINDOW) {
    hop_window_new_for_device(app, args.device);
  } else if (args.mode == HOP_MODE_CLIENT) {
    if (!args.password_from_stdin) {
      g_application_command_line_printerr(cmdline, "luma-hop-viewer: the password comes on stdin (/from-stdin)\n");
      status = 2;
    } else {
      const char *session = g_application_command_line_getenv(cmdline, "LUMA_HOP_SESSION");
      hop_args_set_peer(&args, g_application_command_line_getenv(cmdline, "LUMA_HOP_DEVICE_NAME"),
                        g_application_command_line_getenv(cmdline, "LUMA_HOP_DEVICE_CLASS"));
      if (args.device == NULL) args.device = g_strdup(g_application_command_line_getenv(cmdline, "LUMA_HOP_DEVICE"));
      /* the window keeps @cmdline (and with it the calling process) until the session ends */
      hop_window_attach_client(app, window_for_session(app, session), &args, session, cmdline);
    }
  } else {
    g_application_activate(gapp);
  }
  hop_args_clear(&args);
  return status;
}

/* D-Bus activation (the desktop file is DBusActivatable; `--gapplication-service` starts the primary with no
 * command line): there is no device to open, so bring the newest Hop window forward when one exists. A session is
 * only ever started with --device or by luma-hop's client spawn. */
static void on_activate(GApplication *gapp, gpointer data) {
  (void)data;
  GtkWindow *win = gtk_application_get_active_window(GTK_APPLICATION(gapp));
  if (win != NULL) gtk_window_present(win);
}

static void on_startup(GApplication *app, gpointer data) {
  (void)app; (void)data;
  adw_init();
  luma_ui_install();
  g_autoptr(GtkCssProvider) css = gtk_css_provider_new();
  gtk_css_provider_load_from_resource(css, "/org/projectluma/Hop/hop-viewer.css");
  gtk_style_context_add_provider_for_display(gdk_display_get_default(), GTK_STYLE_PROVIDER(css),
                                             GTK_STYLE_PROVIDER_PRIORITY_APPLICATION);
}

int main(int argc, char **argv) {
  /* X11 WM_CLASS (and the Wayland app id) match the desktop file's StartupWMClass */
  g_set_prgname("org.projectluma.Hop");
  g_set_application_name("Hop");
  g_autoptr(GtkApplication) app = gtk_application_new("org.projectluma.Hop", G_APPLICATION_HANDLES_COMMAND_LINE |
                                                                                 G_APPLICATION_SEND_ENVIRONMENT);
  g_signal_connect(app, "startup", G_CALLBACK(on_startup), NULL);
  g_signal_connect(app, "command-line", G_CALLBACK(on_command_line), NULL);
  g_signal_connect(app, "activate", G_CALLBACK(on_activate), NULL);
  return g_application_run(G_APPLICATION(app), argc, argv);
}
