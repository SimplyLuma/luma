/* SPDX-License-Identifier: Apache-2.0 */
/* The remote screen of a Hop session: an RDP client (libfreerdp3) drawn as a GTK widget.
 * The widget owns the protocol and input; the window (luma-hop-window.c) owns chrome, states and the hover bar.
 *
 * Threading: the RDP connection runs on its own worker thread; nothing here blocks the main thread.
 * Scrolling: the widget implements GtkScrollable. Put it in a GtkScrolledWindow; in LUMA_HOP_FIT_SCALE the content
 * equals the page (no scrollbars), in LUMA_HOP_FIT_ACTUAL the content is the shown area in device pixels.
 * Keyboard: while focused the view takes every key it can map (Tab, Escape, F-keys...), by scancode. Window or
 * application shortcuts that run in the capture phase still fire first: keep them off while sending shortcuts.
 * Enum-valued properties (state, fit, input-mode) are plain ints holding the enums below. */
#pragma once

#include <gtk/gtk.h>

G_BEGIN_DECLS

#define LUMA_HOP_TYPE_REMOTE_VIEW (luma_hop_remote_view_get_type())
G_DECLARE_FINAL_TYPE(LumaHopRemoteView, luma_hop_remote_view, LUMA_HOP, REMOTE_VIEW, GtkWidget)

typedef enum {
  LUMA_HOP_VIEW_IDLE,          /* not connected yet */
  LUMA_HOP_VIEW_CONNECTING,    /* RDP handshake running */
  LUMA_HOP_VIEW_CONNECTED,     /* frames flowing */
  LUMA_HOP_VIEW_STALLED,       /* connected, but nothing arrived from the host for 2 s (window shows Reconnecting) */
  LUMA_HOP_VIEW_DISCONNECTED,  /* ended; see the "disconnected" signal for why */
} LumaHopViewState;

typedef enum {
  LUMA_HOP_FIT_SCALE,          /* whole remote screen visible, scaled to the widget (default) */
  LUMA_HOP_FIT_ACTUAL,         /* one remote pixel per device pixel, scrollable */
} LumaHopFit;

typedef enum {
  LUMA_HOP_INPUT_DIRECT,       /* mouse is the remote pointer; touches are touches (RDPEI) */
  LUMA_HOP_INPUT_TOUCHPAD,     /* phone/TV: the whole view is a touchpad driving the remote pointer */
} LumaHopInputMode;

typedef enum {
  LUMA_HOP_KEYS_CTRL_ALT_DELETE,
  LUMA_HOP_KEYS_SUPER,
  LUMA_HOP_KEYS_PRINT_SCREEN,
  LUMA_HOP_KEYS_CTRL_ALT_F2,
} LumaHopSpecialKeys;

/* Why the session ended ("disconnected" signal). */
typedef enum {
  LUMA_HOP_END_CLOSED,         /* the host or the tunnel closed the RDP connection cleanly */
  LUMA_HOP_END_LOST,           /* transport error / timeout */
  LUMA_HOP_END_REFUSED,        /* RDP credentials or certificate refused (a provisioning bug, never a person's password) */
  LUMA_HOP_END_LOCAL,          /* luma_hop_remote_view_disconnect() */
} LumaHopEndReason;

LumaHopRemoteView *luma_hop_remote_view_new(void);

/* @address: an absolute unix socket path (Hop) or host:port (tests; [v6]:port works).
 * @cert_sha256: the host certificate's SHA-256 fingerprint (64 hex digits, colons optional, as luma-hop hands it);
 *   any other cert fails with REFUSED. Nothing is prompted and nothing is stored (no known_hosts).
 * @password: copied, and the copy is wiped once the connection is up or has failed (no auto-reconnect: a new
 *   connect needs it again). The caller wipes its own buffer.
 * Connects on a worker thread; progress arrives as notify::state. FALSE (with @error) only for bad arguments or a
 * view that is already connected; every later failure arrives as "disconnected". */
gboolean luma_hop_remote_view_connect(LumaHopRemoteView *self, const char *address, const char *user,
                                      const char *password, const char *cert_sha256, GError **error);
void luma_hop_remote_view_disconnect(LumaHopRemoteView *self);

LumaHopViewState luma_hop_remote_view_get_state(LumaHopRemoteView *self);

/* The remote desktop in remote pixels (notify::desktop-width/height; changes on DesktopResize / ResetGraphics). */
int luma_hop_remote_view_get_desktop_width(LumaHopRemoteView *self);
int luma_hop_remote_view_get_desktop_height(LumaHopRemoteView *self);

/* Remote monitors (GFX ResetGraphics / server monitor layout), in desktop coordinates; at least one when connected.
 * notify::n-monitors. focused-monitor -1 shows the whole desktop, else only that monitor. */
guint luma_hop_remote_view_get_n_monitors(LumaHopRemoteView *self);
gboolean luma_hop_remote_view_get_monitor(LumaHopRemoteView *self, guint index, GdkRectangle *rect, gboolean *primary);
void luma_hop_remote_view_set_focused_monitor(LumaHopRemoteView *self, int index);
int luma_hop_remote_view_get_focused_monitor(LumaHopRemoteView *self);
/* The shown area's size in remote pixels (desktop or focused monitor): the window locks its aspect to this.
 * notify::shown-width/height. */
int luma_hop_remote_view_get_shown_width(LumaHopRemoteView *self);
int luma_hop_remote_view_get_shown_height(LumaHopRemoteView *self);

void luma_hop_remote_view_set_fit(LumaHopRemoteView *self, LumaHopFit fit);
LumaHopFit luma_hop_remote_view_get_fit(LumaHopRemoteView *self);

/* The host accepted the display-control channel (MS-RDPEDISP): the remote follows the widget's size and scale.
 * Off for grd's mirror-primary host (the remote is the target's real screen). notify::dynamic-resolution. */
gboolean luma_hop_remote_view_get_dynamic_resolution(LumaHopRemoteView *self);

void luma_hop_remote_view_set_input_mode(LumaHopRemoteView *self, LumaHopInputMode mode);
LumaHopInputMode luma_hop_remote_view_get_input_mode(LumaHopRemoteView *self);

/* The remote pointer driven by the app rather than a seat (a TV remote's arrows and OK, a switch device): @x, @y in
 * widget coordinates, exactly as a mouse over the view (mapped through fit / 1:1 / letterbox / focused monitor and
 * clamped to the shown area); the view draws the remote cursor there in touchpad mode. Buttons are GDK numbers:
 * 1 left, 2 middle, 3 right, 8 back, 9 forward; a held button is released with the rest of the view's input when
 * focus leaves or the session ends. Both do nothing unless connected. */
void luma_hop_remote_view_move_pointer(LumaHopRemoteView *self, double x, double y);
void luma_hop_remote_view_press_button(LumaHopRemoteView *self, guint button, gboolean pressed);

/* Clipboard sync both ways (cliprdr): text, HTML, images; files copied here paste on the host as files. Host data
 * is fetched only when something here pastes it. Off: nothing is offered either way and the host's data leaves our
 * clipboard. (Files copied on the host are not offered here.) notify::clipboard-shared. */
void luma_hop_remote_view_set_clipboard_shared(LumaHopRemoteView *self, gboolean shared);
gboolean luma_hop_remote_view_get_clipboard_shared(LumaHopRemoteView *self);

/* Offers @files (GFile; folders recurse) on the remote clipboard (FileGroupDescriptorW + FileContents served from
 * here), ready to paste on the host. Also what a drop onto the view does. An explicit action, so it works with
 * clipboard sharing off. Emits "files-offered" (guint n_files = the number of items given). */
void luma_hop_remote_view_send_files(LumaHopRemoteView *self, GListModel *files);

/* A drag that leaves the picture ("pulled-out", docs/borrow/shell.md). Whoever answers the signal asks elsewhere
 * whether a window is being moved and says here how it ended. Until then the held button stays down on the host,
 * whatever happens to the pointer and the keyboard here. */
typedef enum {
  LUMA_HOP_PULL_NOTHING,       /* nothing to pull: the drag goes on as it was */
  LUMA_HOP_PULL_GONE,          /* over: the button comes up on the host */
  LUMA_HOP_PULL_BACK,          /* the pointer is over the picture again with the button down */
} LumaHopPullEnd;
void luma_hop_remote_view_pull_ended(LumaHopRemoteView *self, LumaHopPullEnd end);
/* What is drawn where: @drawn in widget coordinates, @shown the part of the desktop it shows, in remote pixels. */
void luma_hop_remote_view_get_picture(LumaHopRemoteView *self, graphene_rect_t *drawn, GdkRectangle *shown);

void luma_hop_remote_view_send_keys(LumaHopRemoteView *self, LumaHopSpecialKeys keys);

/* STALLED: the transport received nothing for 2 s. gnome-remote-desktop sends network auto-detect RTT requests
 * every 700 ms (70 ms while frames are in flight) whenever the graphics pipeline is active, so a static screen is
 * never mistaken for a stall.
 *
 * Signals:
 *   "disconnected" (int reason = LumaHopEndReason, const char *detail = FreeRDP's error name and text)
 *   "files-offered" (guint n_files)
 *   "pulled-out" (gboolean touch, gboolean push): the left button or one finger went down in the picture and is now
 *     PULL_OUT px outside it; push: full screen, and the pointer is at the lower edge. Answered with luma_hop_remote_view_pull_ended(); without a handler the drag goes on at the picture's rim.
 * Properties: state, desktop-width, desktop-height, shown-width, shown-height, n-monitors, focused-monitor, fit,
 *   dynamic-resolution, input-mode, clipboard-shared. */

G_END_DECLS
