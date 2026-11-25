/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-ui.h"

#ifdef GDK_WINDOWING_X11
#include <gdk/x11/gdkx.h>
#include <X11/Xatom.h>

/* The _LUMA_WINDOW_INSETS_ITSELF value on @window's X11 window, or -1. */
G_GNUC_BEGIN_IGNORE_DEPRECATIONS
static long
x11_insets_itself (GtkWidget *window)
{
  GdkSurface *surface = gtk_native_get_surface (GTK_NATIVE (window));
  GdkDisplay *display = gdk_surface_get_display (surface);
  Atom type = None;
  int format = 0;
  unsigned long items = 0, after = 0;
  unsigned char *data = NULL;
  long value = -1;

  XGetWindowProperty (gdk_x11_display_get_xdisplay (display),
                      gdk_x11_surface_get_xid (surface),
                      gdk_x11_get_xatom_by_name_for_display (display, "_LUMA_WINDOW_INSETS_ITSELF"),
                      0, 1, False, XA_CARDINAL, &type, &format, &items, &after, &data);
  if (type == XA_CARDINAL && format == 32 && items == 1)
    value = *(long *) data;
  if (data != NULL)
    XFree (data);
  return value;
}
G_GNUC_END_IGNORE_DEPRECATIONS
#endif

/* Without Luma's window-shape protocol (X11 here, or another Wayland
 * compositor) every call is a silent no-op that says the compositor does not
 * keep the ratio, so the app's own fallback stays in charge. The compositor
 * side is tested under headless Mutter by tests/mutter/window-shape. */
static void
test_no_op_without_protocol (void)
{
  GtkWidget *window = gtk_window_new ();
  GtkWidget *content = gtk_drawing_area_new ();

  gtk_window_set_child (GTK_WINDOW (window), content);
  g_assert_false (luma_window_get_aspect_ratio_enforced (GTK_WINDOW (window)));
  g_assert_false (luma_window_set_aspect_ratio (GTK_WINDOW (window), 4, 3));
  luma_window_set_aspect_content (GTK_WINDOW (window), content);
  gtk_window_set_default_size (GTK_WINDOW (window), 300, 200);
  gtk_window_present (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;

  /* Nothing constrains the window: it keeps the size the app asked for. */
  g_assert_cmpint (gtk_widget_get_width (window), ==, 300);
  g_assert_false (luma_window_set_aspect_ratio (GTK_WINDOW (window), 16, 9));
  g_assert_false (luma_window_set_aspect_ratio (GTK_WINDOW (window), 0, 0));
  luma_window_set_aspect_content (GTK_WINDOW (window), NULL);

  gtk_window_destroy (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;
}

/* The ratio and content may be set before the window exists on screen, and
 * survive the content widget going away first. */
static void
test_set_before_realize_and_content_gone (void)
{
  GtkWidget *window = gtk_window_new ();
  GtkWidget *content = gtk_drawing_area_new ();

  luma_window_set_aspect_ratio (GTK_WINDOW (window), 640, 480);
  gtk_window_set_child (GTK_WINDOW (window), content);
  luma_window_set_aspect_content (GTK_WINDOW (window), content);
  gtk_window_set_child (GTK_WINDOW (window), NULL);
  gtk_window_present (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;
  gtk_widget_unrealize (window);
  gtk_widget_realize (window);
  gtk_window_destroy (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;
}

static void
test_invalid_ratio_is_refused (void)
{
  if (g_test_subprocess ())
    {
      GtkWidget *window = gtk_window_new ();
      luma_window_set_aspect_ratio (GTK_WINDOW (window), 4, 0);
      return;
    }
  g_test_trap_subprocess (NULL, 0, G_TEST_SUBPROCESS_DEFAULT);
  g_test_trap_assert_failed ();
  g_test_trap_assert_stderr ("*CRITICAL*luma_window_set_aspect_ratio*");
}

/* The insets-itself marker is kept from before the window exists and
 * across unrealize; on X11 it is the _LUMA_WINDOW_INSETS_ITSELF property.
 * The compositor side is tested by
 * tests/gnome-shell/presentation/window-insets.js. */
static void
test_insets_itself (void)
{
  GtkWidget *window = gtk_window_new ();
  gboolean told;

  g_assert_false (luma_window_get_insets_itself (GTK_WINDOW (window)));
  told = luma_window_set_insets_itself (GTK_WINDOW (window), TRUE);
  g_assert_true (luma_window_get_insets_itself (GTK_WINDOW (window)));
  gtk_window_present (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;
#ifdef GDK_WINDOWING_X11
  G_GNUC_BEGIN_IGNORE_DEPRECATIONS
  gboolean x11 = GDK_IS_X11_DISPLAY (gtk_widget_get_display (window));
  G_GNUC_END_IGNORE_DEPRECATIONS
  if (x11)
    {
      g_assert_true (told);
      g_assert_cmpint (x11_insets_itself (window), ==, 1);
      g_assert_true (luma_window_set_insets_itself (GTK_WINDOW (window), FALSE));
      g_assert_cmpint (x11_insets_itself (window), ==, -1);
      luma_window_set_insets_itself (GTK_WINDOW (window), TRUE);
      gtk_widget_unrealize (window);
      gtk_widget_realize (window);
      g_assert_cmpint (x11_insets_itself (window), ==, 1);
    }
#endif
  (void) told;
  luma_window_set_insets_itself (GTK_WINDOW (window), FALSE);
  g_assert_false (luma_window_get_insets_itself (GTK_WINDOW (window)));
  gtk_window_destroy (GTK_WINDOW (window));
  while (g_main_context_iteration (NULL, FALSE))
    ;
}

int
main (int argc, char **argv)
{
  gtk_test_init (&argc, &argv, NULL);
  g_test_add_func ("/window-shape/no-op-without-protocol",
                   test_no_op_without_protocol);
  g_test_add_func ("/window-shape/before-realize",
                   test_set_before_realize_and_content_gone);
  g_test_add_func ("/window-shape/invalid-ratio",
                   test_invalid_ratio_is_refused);
  g_test_add_func ("/window-shape/insets-itself", test_insets_itself);
  return g_test_run ();
}
