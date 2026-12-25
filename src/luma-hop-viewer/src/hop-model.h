/* SPDX-License-Identifier: Apache-2.0 */
/* The Hop viewer's pure parts: command line (window first or FreeRDP-style client), the stdin status protocol,
 * session states (docs/hop/api.md + the remote view) to window states, and which window owns a session. */
#pragma once
#include <glib.h>

G_BEGIN_DECLS

typedef enum {
  HOP_MODE_NONE,    /* nothing to do: present the existing windows */
  HOP_MODE_WINDOW,  /* --device <id>: the window opens at once and runs Hop1.Connect */
  HOP_MODE_CLIENT,  /* /v:<socket> ...: luma-hop started us with an RDP session for a window */
} HopMode;

typedef struct {
  HopMode mode;
  char *device;       /* --device; in client mode LUMA_HOP_DEVICE */
  char *address;      /* /v: */
  char *user;         /* /u: */
  char *domain;       /* /d: */
  char *cert_sha256;  /* /cert:fingerprint:sha256:<hex> */
  char *title;        /* /title: */
  char *name;         /* LUMA_HOP_DEVICE_NAME: the device's name, as luma-hop knows it */
  char *device_class; /* LUMA_HOP_DEVICE_CLASS: laptop, handheld, tablet, tv ... */
  gboolean password_from_stdin; /* /from-stdin[:force] */
  gboolean clipboard;           /* +clipboard / -clipboard */
  gboolean dynamic_resolution;  /* /dynamic-resolution */
  gboolean fullscreen;          /* /f */
} HopArgs;

#define HOP_ARGS_ERROR (hop_args_error_quark())
GQuark hop_args_error_quark(void);

/* argv[0] is skipped. FreeRDP options this viewer has no use for (/network:, /gfx:, /audio-mode:, -wallpaper ...)
 * are accepted and ignored; anything else unknown is an error. */
gboolean hop_args_parse(HopArgs *args, int argc, const char *const *argv, GError **error);
void hop_args_clear(HopArgs *args);
/* luma-hop passes the device's name and class in LUMA_HOP_DEVICE_NAME / LUMA_HOP_DEVICE_CLASS and keeps its FreeRDP
 * arguments (a FreeRDP client gets /title:Hop into <name>). Empty values count as unset. */
void hop_args_set_peer(HopArgs *args, const char *name, const char *device_class);
/* The device's name: the peer name, else /title: without luma-hop's "Hop into " prefix, else NULL. */
const char *hop_args_device_name(const HopArgs *args);

typedef enum { HOP_LINE_NONE, HOP_LINE_STATUS, HOP_LINE_END } HopLineKind;
typedef struct {
  HopLineKind kind;
  char route[16];   /* local | direct | relayed */
  double rtt_ms;
  char reason[32];  /* SessionEnded reason */
} HopLine;

/* "route=<r> rtt_ms=<f>" or "end reason=<r>"; anything else is HOP_LINE_NONE (FALSE). */
gboolean hop_line_parse(const char *line, HopLine *out);

/* Window states; the names are the fixture states (LUMA_HOP_VIEWER_FIXTURE_STATE, mockups/hop viewer.js). */
typedef enum {
  HOP_UI_CONNECTING,
  HOP_UI_AUTH_LOCKED,
  HOP_UI_AUTH_OUT,
  HOP_UI_AUTH_WRONG,
  HOP_UI_AUTH_LOCKOUT,
  HOP_UI_AUTH_APPROVE,
  HOP_UI_CONNECTED,
  HOP_UI_RECONNECTING,
  HOP_UI_LOST,
  HOP_UI_ENDED_HERE,
  HOP_UI_ENDED_THERE,
  HOP_UI_ENDED_DENIED,
  HOP_UI_ENDED_OFF,
  HOP_UI_ENDED_BUSY,
  HOP_UI_ENDED_PAUSED,
  HOP_UI_ENDED_AUTH_FAILED,
  HOP_UI_ENDED_UNREACHABLE,  /* never connected: the device didn't answer */
  HOP_UI_ENDED_NO_ROUTE,     /* never connected: it answered, but no direct path between the two networks */
  HOP_UI_N_STATES
} HopUiState;

const char *hop_ui_state_name(HopUiState state);
gboolean hop_ui_state_is_live(HopUiState state);   /* a remote picture is up (connected, reconnecting) */
gboolean hop_ui_state_is_ended(HopUiState state);  /* lost or ended-*: the session is over */

/* Fixture state names: the window states above plus the connected views (bar, keys, shortcuts, fullscreen, actual,
 * monitors, monitor-2, files). */
typedef enum {
  HOP_VIEW_BAR = 1 << 0,
  HOP_VIEW_KEYS = 1 << 1,
  HOP_VIEW_SHORTCUTS = 1 << 2,
  HOP_VIEW_FULLSCREEN = 1 << 3,
  HOP_VIEW_ACTUAL = 1 << 4,
  HOP_VIEW_MONITORS = 1 << 5,
  HOP_VIEW_MONITOR_2 = 1 << 6,
  HOP_VIEW_FILES = 1 << 7,
} HopViewFlags;
gboolean hop_fixture_state_parse(const char *name, HopUiState *state, HopViewFlags *flags);

/* Hop1 SessionChanged (state, target, error, retry_after) to the window state. */
HopUiState hop_state_from_session(const char *state, const char *target, const char *error, int retry_after);

/* The remote view's end (LumaHopEndReason, or -1 when the view never ran) and a SessionEnded / "end reason=" reason
 * (NULL when none arrived) to the ended state. @stopped_here: this window asked for the stop. */
HopUiState hop_state_from_end(const char *reason, gboolean stopped_here, int view_end);

/* The route chip: amber when relayed or over 50 ms. */
gboolean hop_route_slow(const char *route, double rtt_ms);
/* "Local", "Direct", "Relayed" */
const char *hop_route_label(const char *route);
/* "3 ms"; "" when unknown (0) */
char *hop_rtt_label(double rtt_ms);

/* Which window owns a session: each window registers the Hop1 session id it runs (window first) or was given. */
typedef struct _HopRegistry HopRegistry;
HopRegistry *hop_registry_new(void);
void hop_registry_free(HopRegistry *self);
void hop_registry_set(HopRegistry *self, const char *session, gpointer window);
void hop_registry_remove_window(HopRegistry *self, gpointer window);
/* NULL for a NULL, empty or unknown session id. */
gpointer hop_registry_lookup(HopRegistry *self, const char *session);

G_END_DECLS
