/* SPDX-License-Identifier: Apache-2.0 */
/* Live test against a real RDP host (run by run-grd.sh): certificate pinning, frames over TCP and a unix socket,
 * display control, keys, pointer, buttons, scroll, clipboard both ways, stall detection, local disconnect.
 * Prints one "measure:" line per number. */
#include <math.h>
#include <string.h>
#include <stdlib.h>
#include "luma-hop-remote-view.h"
#include "luma-hop-remote-view-private.h"

#include <glib/gstdio.h>
#include <string.h>

static GtkWidget *win, *box;
static LumaHopRemoteView *view;
static int ended_reason = -1;
static char *host_dir;
static gint64 max_gap_us, last_tick_us;
static gboolean measuring_gaps;
static int failures;

#define CHECK(cond, ...) G_STMT_START { if (!(cond)) { g_printerr ("FAIL: " __VA_ARGS__); g_printerr ("\n"); \
  failures++; } else { g_print ("ok: " __VA_ARGS__); g_print ("\n"); } } G_STMT_END

static gboolean
wait_until (gboolean (*cond) (gpointer), gpointer data, int timeout_ms)
{
  gint64 end = g_get_monotonic_time () + (gint64) timeout_ms * 1000;
  while (!cond (data))
    {
      if (g_get_monotonic_time () > end)
        return FALSE;
      g_main_context_iteration (NULL, FALSE);
      g_usleep (1000);
    }
  return TRUE;
}

static void
spin (int ms)
{
  gint64 end = g_get_monotonic_time () + (gint64) ms * 1000;
  while (g_get_monotonic_time () < end)
    {
      g_main_context_iteration (NULL, FALSE);
      g_usleep (1000);
    }
}

static gboolean state_is (gpointer s) { return (int) luma_hop_remote_view_get_state (view) == GPOINTER_TO_INT (s); }
static gboolean has_ended (gpointer d) { (void) d; return ended_reason >= 0; }
static gboolean frames_over (gpointer n) { return lhrv_view_get_frame_count (view) > GPOINTER_TO_UINT (n); }
static gboolean desktop_is (gpointer wh)
{
  guint v = GPOINTER_TO_UINT (wh);
  return (guint) luma_hop_remote_view_get_desktop_width (view) == (v >> 16) &&
         (guint) luma_hop_remote_view_get_desktop_height (view) == (v & 0xFFFF);
}

static char *
host_file (const char *name)
{
  char *p = g_build_filename (host_dir, name, NULL), *t = NULL;
  g_file_get_contents (p, &t, NULL, NULL);
  g_free (p);
  return t;
}

static void
host_put (const char *name, const char *text)
{
  char *p = g_build_filename (host_dir, name, NULL);
  if (text)
    g_file_set_contents (p, text, -1, NULL);
  else
    g_unlink (p);
  g_free (p);
}

static gboolean
host_file_is (gpointer pair)
{
  const char **kv = pair;
  char *t = host_file (kv[0]);
  gboolean eq = t && g_str_equal (t, kv[1]);
  g_free (t);
  return eq;
}

static void
on_disconnected (LumaHopRemoteView *v, int reason, const char *detail, gpointer d)
{
  (void) v; (void) d;
  ended_reason = reason;
  g_print ("disconnected: reason=%d detail=%s\n", reason, detail);
}

static gboolean
gap_tick (gpointer d)
{
  (void) d;
  gint64 now = g_get_monotonic_time ();
  if (measuring_gaps && last_tick_us && now - last_tick_us > max_gap_us)
    max_gap_us = now - last_tick_us;
  last_tick_us = now;
  return G_SOURCE_CONTINUE;
}

static gboolean
connect_to (const char *addr, const char *cert)
{
  GError *error = NULL;
  ended_reason = -1;
  gboolean ok = luma_hop_remote_view_connect (view, addr, g_getenv ("LHRV_USER"), g_getenv ("LHRV_PASS"), cert, &error);
  if (!ok)
    g_printerr ("connect: %s\n", error->message);
  g_clear_error (&error);
  return ok;
}

static void
disconnect_and_wait (void)
{
  luma_hop_remote_view_disconnect (view);
  CHECK (wait_until (has_ended, NULL, 10000) && ended_reason == LUMA_HOP_END_LOCAL, "local disconnect -> LOCAL (%d)",
         ended_reason);
}

static gboolean got_text_done;
static char *got_text;

static void
read_text_cb (GObject *src, GAsyncResult *res, gpointer d)
{
  GError *e = NULL;
  (void) d;
  g_free (got_text);
  got_text = gdk_clipboard_read_text_finish (GDK_CLIPBOARD (src), res, &e);
  if (e)
    g_printerr ("local clipboard read: %s\n", e->message);
  g_clear_error (&e);
  got_text_done = TRUE;
}

static gboolean bool_set (gpointer p) { return *(gboolean *) p; }

static void
send_text_keys (void)
{
  /* XKB keycodes: h e l l o */
  static const guint keys[] = { 43, 26, 46, 46, 32 };
  for (guint i = 0; i < G_N_ELEMENTS (keys); i++)
    {
      lhrv_view_key (view, keys[i], TRUE);
      lhrv_view_key (view, keys[i], FALSE);
    }
  /* Shift held + 1 = "!" proves modifiers travel */
  lhrv_view_key (view, 50, TRUE);
  lhrv_view_key (view, 10, TRUE);
  lhrv_view_key (view, 10, FALSE);
  lhrv_view_key (view, 50, FALSE);
}

/* an n x n block of @t at (x, y) as RGBA bytes; FALSE when it does not fit */
static gboolean
texture_block (GdkTexture *t, int x, int y, int n, guint8 *out)
{
  if (t == NULL || x < 0 || y < 0 || x + n > gdk_texture_get_width (t) || y + n > gdk_texture_get_height (t))
    return FALSE;
  GdkTextureDownloader *d = gdk_texture_downloader_new (t);
  gdk_texture_downloader_set_format (d, GDK_MEMORY_R8G8B8A8);
  gsize stride;
  GBytes *bytes = gdk_texture_downloader_download_bytes (d, &stride);
  const guint8 *p = g_bytes_get_data (bytes, NULL);
  for (int r = 0; r < n; r++)
    memcpy (out + (gsize) r * n * 4, p + (gsize) (y + r) * stride + (gsize) x * 4, (gsize) n * 4);
  g_bytes_unref (bytes);
  gdk_texture_downloader_free (d);
  return TRUE;
}

/* mean absolute RGB difference of two blocks, 0..255 */
static double
block_diff (const guint8 *a, const guint8 *b, int n)
{
  double sum = 0;
  for (int i = 0; i < n * n * 4; i++)
    if (i % 4 != 3)
      sum += abs ((int) a[i] - (int) b[i]);
  return sum / (n * n * 3);
}

/* what the view draws now, as a texture at logical size */
static GdkTexture *
render_view (void)
{
  int w = gtk_widget_get_width (GTK_WIDGET (view)), h = gtk_widget_get_height (GTK_WIDGET (view));
  GdkPaintable *paintable = gtk_widget_paintable_new (GTK_WIDGET (view));
  GtkSnapshot *snap = gtk_snapshot_new ();
  gdk_paintable_snapshot (paintable, snap, w, h);
  GskRenderNode *node = gtk_snapshot_free_to_node (snap);
  GdkTexture *shot = node ? gsk_renderer_render_texture (gtk_native_get_renderer (GTK_NATIVE (win)), node,
                                                         &GRAPHENE_RECT_INIT (0, 0, w, h))
                          : NULL;
  g_clear_pointer (&node, gsk_render_node_unref);
  g_object_unref (paintable);
  return shot;
}

static void
session_checks (const char *label, gboolean full)
{
  gboolean headless = g_str_equal (g_getenv ("LHRV_MODE"), "headless");
  gint64 t0 = g_get_monotonic_time ();

  CHECK (wait_until (state_is, GINT_TO_POINTER (LUMA_HOP_VIEW_CONNECTED), 20000), "%s: connected", label);
  CHECK (wait_until (frames_over, GUINT_TO_POINTER (0), 10000), "%s: first frame", label);
  g_print ("measure: %s first_frame_ms=%.0f desktop=%dx%d monitors=%u dynres=%d\n", label,
           (g_get_monotonic_time () - t0) / 1000.0, luma_hop_remote_view_get_desktop_width (view),
           luma_hop_remote_view_get_desktop_height (view), luma_hop_remote_view_get_n_monitors (view),
           luma_hop_remote_view_get_dynamic_resolution (view));
  if (!full)
    return;

  /* headless (extend): the host monitor exists only now; open the helper window on it */
  const char *helper = g_getenv ("LHRV_HELPER");
  if (helper && *helper)
    {
      char *cmd = g_strdup_printf ("%s >%s 2>&1", helper, g_getenv ("LHRV_HELPER_LOG"));
      char *argv[] = { "sh", "-c", cmd, NULL };
      g_spawn_async (NULL, argv, NULL, G_SPAWN_SEARCH_PATH, NULL, NULL, NULL, NULL);
      g_free (cmd);
      const char *ready[] = { "ready", "1" };
      CHECK (wait_until (host_file_is, ready, 15000), "%s: host helper window up", label);
      spin (1000);
    }

  /* display control: on for extend (headless), off for mirror-primary */
  spin (1500);
  CHECK (luma_hop_remote_view_get_dynamic_resolution (view) == headless, "%s: dynamic resolution %s", label,
         headless ? "on" : "off");
  if (headless)
    {
      double s = gdk_surface_get_scale (gtk_native_get_surface (GTK_NATIVE (win)));
      gint64 r0 = g_get_monotonic_time ();
      gtk_widget_set_size_request (GTK_WIDGET (view), 900, 600);
      guint want_w = ((guint) (900 * s)) & ~1u, want_h = (guint) (600 * s);
      CHECK (wait_until (desktop_is, GUINT_TO_POINTER (want_w << 16 | want_h), 8000), "%s: desktop follows view %ux%u",
             label, want_w, want_h);
      g_print ("measure: %s disp_resize_ms=%.0f (debounce 300) scale=%.2f desktop=%dx%d\n", label,
               (g_get_monotonic_time () - r0) / 1000.0, s, luma_hop_remote_view_get_desktop_width (view),
               luma_hop_remote_view_get_desktop_height (view));
      CHECK (luma_hop_remote_view_get_shown_width (view) == (int) want_w, "%s: shown-width follows", label);
      spin (500);
    }

  /* frames under a 60 Hz animation, and how long the main loop ever went without running */
  guint64 f0 = lhrv_view_get_frame_count (view);
  host_put ("animate", "1");
  spin (500);
  f0 = lhrv_view_get_frame_count (view);
  max_gap_us = 0;
  last_tick_us = 0;
  measuring_gaps = TRUE;
  gint64 a0 = g_get_monotonic_time ();
  spin (3000);
  measuring_gaps = FALSE;
  double secs = (g_get_monotonic_time () - a0) / 1e6;
  host_put ("animate", NULL);
  double fps = (lhrv_view_get_frame_count (view) - f0) / secs;
  g_print ("measure: %s frames_per_s=%.1f main_loop_max_gap_ms=%.1f\n", label, fps, max_gap_us / 1000.0);
  /* The host here renders and encodes in software on a shared machine: this proves frames flow, the pipeline's own
   * throughput is measured by test-pipeline. */
  CHECK (fps > 5, "%s: frames flow under animation (%.1f/s)", label, fps);

  /* keys by scancode, with a modifier */
  host_put ("typed", "");
  gtk_widget_grab_focus (GTK_WIDGET (view));
  send_text_keys ();
  const char *typed[] = { "typed", "hello!" };
  CHECK (wait_until (host_file_is, typed, 5000), "%s: keys arrive as typed text", label);
  CHECK (lhrv_view_get_held_key_count (view) == 0, "%s: no key left held", label);

  /* pointer (the public API the app's TV remote uses): a widget point maps to the exact remote pixel */
  int rx, ry, ww = gtk_widget_get_width (GTK_WIDGET (view));
  double wx = ww * 0.25 + 0.3, wy = gtk_widget_get_height (GTK_WIDGET (view)) * 0.5 + 0.3;
  luma_hop_remote_view_move_pointer (view, wx + 7, wy + 5); /* arrive first, then move: the host sees a motion to the target */
  spin (200);
  lhrv_view_to_remote (view, wx, wy, &rx, &ry);
  luma_hop_remote_view_move_pointer (view, wx, wy);
  char *want = g_strdup_printf ("%d.00 %d.00", rx, ry);
  const char *pointer[] = { "pointer", want };
  gboolean landed = wait_until (host_file_is, pointer, 5000);
  char *got_ptr = host_file ("pointer");
  CHECK (landed, "%s: pointer lands on remote pixel %s (host saw %s)", label, want, got_ptr);
  g_free (got_ptr);
  g_free (want);

  /* 1:1 (actual size) scrolls: the picture pans with the adjustments and input follows it. Mirror only: in extend
   * the desktop follows the view, so there is nothing to scroll. */
  if (!headless)
    {
      GtkAdjustment *hadj = gtk_scrollable_get_hadjustment (GTK_SCROLLABLE (view));
      GtkAdjustment *vadj = gtk_scrollable_get_vadjustment (GTK_SCROLLABLE (view));
      /* the view takes the window's size here (not its natural size, which is the desktop at 1:1), and the window
       * shrinks below the desktop so there is something to scroll */
      int win_w = 0, win_h = 0;
      gtk_window_get_default_size (GTK_WINDOW (win), &win_w, &win_h);
      gtk_widget_set_size_request (GTK_WIDGET (view), 320, 200);
      gtk_widget_set_halign (GTK_WIDGET (view), GTK_ALIGN_FILL);
      gtk_widget_set_valign (GTK_WIDGET (view), GTK_ALIGN_FILL);
      gtk_window_set_default_size (GTK_WINDOW (win), 320, 200);
      luma_hop_remote_view_set_fit (view, LUMA_HOP_FIT_ACTUAL);
      spin (800);
      g_print ("measure: %s actual_view=%dx%d desktop=%dx%d\n", label, gtk_widget_get_width (GTK_WIDGET (view)),
               gtk_widget_get_height (GTK_WIDGET (view)), luma_hop_remote_view_get_desktop_width (view),
               luma_hop_remote_view_get_desktop_height (view));
      double hroom = gtk_adjustment_get_upper (hadj) - gtk_adjustment_get_page_size (hadj);
      double vroom = gtk_adjustment_get_upper (vadj) - gtk_adjustment_get_page_size (vadj);
      CHECK (hroom > 0 && vroom > 0, "%s: actual size scrolls (room %.0f x %.0f)", label, hroom, vroom);
      double s1 = gdk_surface_get_scale (gtk_native_get_surface (GTK_NATIVE (win)));
      int sx = (int) floor (hroom * 0.5), sy = (int) floor (vroom * 0.5);
      gtk_adjustment_set_value (hadj, sx);
      gtk_adjustment_set_value (vadj, sy);
      spin (300);
      int ax, ay;
      lhrv_view_to_remote (view, 10.5, 10.5, &ax, &ay);
      int ex = (int) floor ((sx + 10.5) * s1), ey = (int) floor ((sy + 10.5) * s1);
      CHECK (ax == ex && ay == ey, "%s: actual size scrolled to %d,%d maps (10.5,10.5) to %d,%d (want %d,%d)", label,
             sx, sy, ax, ay, ex, ey);
      if (s1 == 1)
        {
          /* drawn: the view's top-left block is the frame's block at the scroll, not at the origin */
          enum { N = 48 };
          guint8 drawn[N * N * 4], there[N * N * 4], origin[N * N * 4];
          GdkTexture *shot = render_view ();
          GdkTexture *frame = lhrv_view_get_texture (view);
          gboolean got = texture_block (shot, 0, 0, N, drawn) && texture_block (frame, sx, sy, N, there) &&
                         texture_block (frame, 0, 0, N, origin);
          CHECK (got, "%s: actual size: blocks read", label);
          if (got)
            {
              double d_there = block_diff (drawn, there, N), d_origin = block_diff (drawn, origin, N);
              g_print ("measure: %s actual_scroll=%d,%d diff_at_scroll=%.2f diff_at_origin=%.2f\n", label, sx, sy,
                       d_there, d_origin);
              CHECK (d_there < 1.0, "%s: actual size draws the scrolled place (diff %.2f)", label, d_there);
              if (block_diff (there, origin, N) < 1.0)
                g_print ("note: %s: frame uniform at both places, the drawn check does not tell them apart\n", label);
            }
          g_clear_object (&shot);
        }
      luma_hop_remote_view_set_fit (view, LUMA_HOP_FIT_SCALE);
      gtk_adjustment_set_value (hadj, 0);
      gtk_adjustment_set_value (vadj, 0);
      gtk_widget_set_size_request (GTK_WIDGET (view), 640, 400);
      gtk_widget_set_halign (GTK_WIDGET (view), GTK_ALIGN_START);
      gtk_widget_set_valign (GTK_WIDGET (view), GTK_ALIGN_START);
      gtk_window_set_default_size (GTK_WINDOW (win), win_w > 0 ? win_w : 1400, win_h > 0 ? win_h : 1000);
      spin (800);
    }

  /* buttons: right click arrives as button 3, middle as 2 */
  luma_hop_remote_view_press_button (view, 3, TRUE);
  luma_hop_remote_view_press_button (view, 3, FALSE);
  const char *b3[] = { "button", "3" };
  CHECK (wait_until (host_file_is, b3, 5000), "%s: right button", label);
  luma_hop_remote_view_press_button (view, 2, TRUE);
  luma_hop_remote_view_press_button (view, 2, FALSE);
  const char *b2[] = { "button", "2" };
  CHECK (wait_until (host_file_is, b2, 5000), "%s: middle button", label);

  /* scroll: one notch down then one right, discrete; then 0.5 notch smooth twice = one more notch down */
  lhrv_view_scroll (view, 0, 1, FALSE);
  const char *s1[] = { "scroll", "0.000 1.000 wheel" };
  CHECK (wait_until (host_file_is, s1, 5000), "%s: wheel down", label);
  lhrv_view_scroll (view, 1, 0, FALSE);
  const char *s2[] = { "scroll", "1.000 1.000 wheel" };
  CHECK (wait_until (host_file_is, s2, 5000), "%s: wheel right", label);
  lhrv_view_scroll (view, 0, 5, TRUE); /* 5 surface px = half a notch */
  lhrv_view_scroll (view, 0, 5, TRUE);
  const char *s3[] = { "scroll", "1.000 2.000 wheel" };
  CHECK (wait_until (host_file_is, s3, 5000), "%s: high-res scroll accumulates", label);

  /* clipboard host -> here (lazy: fetched when read) */
  GdkClipboard *clip = gtk_widget_get_clipboard (GTK_WIDGET (view));
  char *from_host = g_strdup_printf ("from host %u\nsecond line ü", g_random_int ());
  gint64 c0 = g_get_monotonic_time ();
  host_put ("clip-in", from_host);
  spin (1500);
  got_text_done = FALSE;
  gdk_clipboard_read_text_async (clip, NULL, read_text_cb, NULL);
  wait_until (bool_set, &got_text_done, 5000);
  CHECK (g_strcmp0 (got_text, from_host) == 0, "%s: clipboard host -> here (%s)", label, got_text);
  g_print ("measure: %s clip_in_ms=%.0f (includes 1500 settle)\n", label, (g_get_monotonic_time () - c0) / 1000.0);

  /* clipboard here -> host */
  char *from_here = g_strdup_printf ("from viewer %u", g_random_int ());
  host_put ("clip-out", "");
  gdk_clipboard_set_text (clip, from_here);
  const char *co[] = { "clip-out", from_here };
  CHECK (wait_until (host_file_is, co, 8000), "%s: clipboard here -> host", label);

  /* clipboard off: neither way */
  luma_hop_remote_view_set_clipboard_shared (view, FALSE);
  host_put ("clip-out", "");
  gdk_clipboard_set_text (clip, "must not arrive");
  spin (2000);
  char *co2 = host_file ("clip-out");
  CHECK (g_strcmp0 (co2, "") == 0, "%s: clipboard off stops here -> host (%s)", label, co2);
  host_put ("clip-in", "must not arrive either");
  spin (1500);
  got_text_done = FALSE;
  gdk_clipboard_read_text_async (clip, NULL, read_text_cb, NULL);
  wait_until (bool_set, &got_text_done, 5000);
  CHECK (g_strcmp0 (got_text, "must not arrive") == 0, "%s: clipboard off stops host -> here (%s)", label, got_text);
  luma_hop_remote_view_set_clipboard_shared (view, TRUE);
  g_free (co2);
  g_free (from_host);
  g_free (from_here);
}

int
main (int argc, char **argv)
{
  (void) argc; (void) argv;
  gtk_init ();
  host_dir = g_strdup (g_getenv ("LHRV_HOST"));
  win = gtk_window_new ();
  gtk_window_set_default_size (GTK_WINDOW (win), 1400, 1000);
  box = gtk_box_new (GTK_ORIENTATION_VERTICAL, 0);
  view = luma_hop_remote_view_new ();
  gtk_widget_set_size_request (GTK_WIDGET (view), 640, 400);
  gtk_widget_set_halign (GTK_WIDGET (view), GTK_ALIGN_START);
  gtk_widget_set_valign (GTK_WIDGET (view), GTK_ALIGN_START);
  gtk_box_append (GTK_BOX (box), GTK_WIDGET (view));
  gtk_window_set_child (GTK_WINDOW (win), box);
  g_signal_connect (view, "disconnected", G_CALLBACK (on_disconnected), NULL);
  gtk_window_present (GTK_WINDOW (win));
  g_timeout_add_full (G_PRIORITY_HIGH, 2, gap_tick, NULL, NULL);
  spin (500);

  /* 1. a certificate that is not the pinned one is refused, without a prompt */
  gint64 t = g_get_monotonic_time ();
  connect_to (g_getenv ("LHRV_TCP"), g_getenv ("LHRV_WRONG_CERT"));
  CHECK (wait_until (has_ended, NULL, 15000) && ended_reason == LUMA_HOP_END_REFUSED, "wrong cert -> REFUSED (%d)",
         ended_reason);
  g_print ("measure: refused_ms=%.0f\n", (g_get_monotonic_time () - t) / 1000.0);
  CHECK (luma_hop_remote_view_get_state (view) == LUMA_HOP_VIEW_DISCONNECTED, "state DISCONNECTED after refuse");

  /* 2. wrong password -> REFUSED */
  {
    GError *e = NULL;
    ended_reason = -1;
    luma_hop_remote_view_connect (view, g_getenv ("LHRV_TCP"), g_getenv ("LHRV_USER"), "wrong", g_getenv ("LHRV_CERT"),
                                  &e);
    CHECK (wait_until (has_ended, NULL, 15000) && ended_reason == LUMA_HOP_END_REFUSED, "wrong password -> REFUSED (%d)",
           ended_reason);
  }

  /* 3. TCP: the full set */
  connect_to (g_getenv ("LHRV_TCP"), g_getenv ("LHRV_CERT"));
  session_checks ("tcp", TRUE);
  disconnect_and_wait ();
  spin (1000);

  /* 4. unix socket (the Hop path), then stall detection by freezing the relay */
  gtk_widget_set_size_request (GTK_WIDGET (view), 640, 400);
  connect_to (g_getenv ("LHRV_SOCK"), g_getenv ("LHRV_CERT"));
  session_checks ("unix", FALSE);
  spin (1000);
  char *stop = g_strdup_printf ("pkill -STOP -P %s", g_getenv ("LHRV_SOCAT"));
  char *cont = g_strdup_printf ("pkill -CONT -P %s", g_getenv ("LHRV_SOCAT"));
  /* grd keeps sending RTT requests while idle: the link must not look stalled when the screen is static */
  gboolean stalled_idle = wait_until (state_is, GINT_TO_POINTER (LUMA_HOP_VIEW_STALLED), 4000);
  CHECK (!stalled_idle, "unix: a static screen is not a stall");
  gint64 s0 = g_get_monotonic_time ();
  g_spawn_command_line_sync (stop, NULL, NULL, NULL, NULL);
  CHECK (wait_until (state_is, GINT_TO_POINTER (LUMA_HOP_VIEW_STALLED), 6000), "unix: frozen link -> STALLED");
  g_print ("measure: stall_detect_ms=%.0f\n", (g_get_monotonic_time () - s0) / 1000.0);
  s0 = g_get_monotonic_time ();
  g_spawn_command_line_sync (cont, NULL, NULL, NULL, NULL);
  CHECK (wait_until (state_is, GINT_TO_POINTER (LUMA_HOP_VIEW_CONNECTED), 6000), "unix: link back -> CONNECTED");
  g_print ("measure: stall_recover_ms=%.0f\n", (g_get_monotonic_time () - s0) / 1000.0);
  disconnect_and_wait ();
  g_free (stop);
  g_free (cont);

  g_print ("%s: %d failure(s)\n", failures ? "FAIL" : "PASS", failures);
  return failures ? 1 : 0;
}
