/* SPDX-License-Identifier: Apache-2.0 */
#include "hop-model.h"
#include <stdlib.h>
#include <string.h>

G_DEFINE_QUARK(hop-args-error-quark, hop_args_error)

static const char *after(const char *arg, const char *prefix) {
  return g_str_has_prefix(arg, prefix) ? arg + strlen(prefix) : NULL;
}

static void take(char **field, const char *value) {
  g_free(*field);
  *field = g_strdup(value);
}

/* FreeRDP switches luma-hop passes (viewer.rs) that change nothing here: the view picks GFX/AVC itself, never plays
 * audio and has no wallpaper to drop. */
static const char *const ignored_prefixes[] = {"/network:", "/gfx:", "/audio-mode:", "/sound", "/rfx", NULL};
static const char *const ignored_flags[] = {"-wallpaper", "+wallpaper", "-themes", "+fonts", "-fonts", "/cert:ignore", NULL};

gboolean hop_args_parse(HopArgs *a, int argc, const char *const *argv, GError **error) {
  memset(a, 0, sizeof *a);
  a->clipboard = TRUE;
  for (int i = 1; i < argc; i++) {
    const char *arg = argv[i], *v;
    if (g_str_equal(arg, "--device")) {
      if (++i >= argc || !*argv[i]) {
        g_set_error(error, HOP_ARGS_ERROR, 1, "--device needs a device id");
        goto fail;
      }
      take(&a->device, argv[i]);
    } else if ((v = after(arg, "--device="))) take(&a->device, v);
    else if ((v = after(arg, "/v:"))) take(&a->address, v);
    else if ((v = after(arg, "/u:"))) take(&a->user, v);
    else if ((v = after(arg, "/d:"))) take(&a->domain, v);
    else if ((v = after(arg, "/title:"))) take(&a->title, v);
    else if ((v = after(arg, "/cert:fingerprint:sha256:"))) take(&a->cert_sha256, v);
    else if (g_str_equal(arg, "/from-stdin") || g_str_equal(arg, "/from-stdin:force")) a->password_from_stdin = TRUE;
    else if (g_str_equal(arg, "+clipboard") || g_str_equal(arg, "/clipboard")) a->clipboard = TRUE;
    else if (g_str_equal(arg, "-clipboard")) a->clipboard = FALSE;
    else if (g_str_equal(arg, "/dynamic-resolution") || g_str_equal(arg, "+dynamic-resolution")) a->dynamic_resolution = TRUE;
    else if (g_str_equal(arg, "/f")) a->fullscreen = TRUE;
    else if (g_strv_contains(ignored_flags, arg)) continue;
    else {
      gboolean known = FALSE;
      for (int k = 0; ignored_prefixes[k]; k++) known |= g_str_has_prefix(arg, ignored_prefixes[k]);
      if (!known) {
        g_set_error(error, HOP_ARGS_ERROR, 2, "unknown option %s", arg);
        goto fail;
      }
    }
  }
  if (a->address != NULL) {
    if (a->cert_sha256 == NULL || a->user == NULL) {
      g_set_error(error, HOP_ARGS_ERROR, 3, "/v: needs /u: and /cert:fingerprint:sha256:");
      goto fail;
    }
    a->mode = HOP_MODE_CLIENT;
  } else if (a->device != NULL) {
    a->mode = HOP_MODE_WINDOW;
  }
  return TRUE;
fail:
  hop_args_clear(a);
  return FALSE;
}

void hop_args_clear(HopArgs *a) {
  g_clear_pointer(&a->device, g_free);
  g_clear_pointer(&a->address, g_free);
  g_clear_pointer(&a->user, g_free);
  g_clear_pointer(&a->domain, g_free);
  g_clear_pointer(&a->cert_sha256, g_free);
  g_clear_pointer(&a->title, g_free);
  g_clear_pointer(&a->name, g_free);
  g_clear_pointer(&a->device_class, g_free);
  a->mode = HOP_MODE_NONE;
}

void hop_args_set_peer(HopArgs *a, const char *name, const char *device_class) {
  g_free(a->name);
  a->name = name != NULL && *name ? g_strdup(name) : NULL;
  g_free(a->device_class);
  a->device_class = device_class != NULL && *device_class ? g_strdup(device_class) : NULL;
}

/* viewer.rs: format!("/title:Hop into {}", peer.name) */
#define HOP_TITLE_PREFIX "Hop into "

const char *hop_args_device_name(const HopArgs *a) {
  if (a->name != NULL) return a->name;
  if (a->title == NULL || !*a->title) return NULL;
  if (g_str_has_prefix(a->title, HOP_TITLE_PREFIX) && a->title[strlen(HOP_TITLE_PREFIX)] != '\0')
    return a->title + strlen(HOP_TITLE_PREFIX);
  return a->title;
}

gboolean hop_line_parse(const char *line, HopLine *out) {
  memset(out, 0, sizeof *out);
  g_autofree char *copy = g_strstrip(g_strdup(line ? line : ""));
  g_auto(GStrv) words = g_strsplit(copy, " ", -1);
  gboolean status, end = FALSE, have_route = FALSE, have_rtt = FALSE;
  for (int i = 0; words[i]; i++) {
    const char *v;
    if (!*words[i]) continue;
    if ((v = after(words[i], "route=")) && *v && strlen(v) < sizeof out->route) {
      g_strlcpy(out->route, v, sizeof out->route);
      have_route = TRUE;
    } else if ((v = after(words[i], "rtt_ms="))) {
      char *endp = NULL;
      double d = g_ascii_strtod(v, &endp);
      if (endp == v || *endp || d < 0) return FALSE;
      out->rtt_ms = d;
      have_rtt = TRUE;
    } else if (i == 0 && g_str_equal(words[i], "end")) {
      end = TRUE;
    } else if (end && (v = after(words[i], "reason=")) && *v && strlen(v) < sizeof out->reason) {
      g_strlcpy(out->reason, v, sizeof out->reason);
    } else {
      return FALSE;
    }
  }
  status = have_route && have_rtt && !end;
  if (end && out->reason[0]) out->kind = HOP_LINE_END;
  else if (status) out->kind = HOP_LINE_STATUS;
  return out->kind != HOP_LINE_NONE;
}

static const char *const state_names[HOP_UI_N_STATES] = {
  "connecting", "auth-locked", "auth-out", "auth-wrong", "auth-lockout", "auth-approve", "connected",
  "reconnecting", "lost", "ended-here", "ended-there", "ended-denied", "ended-off", "ended-busy", "ended-paused",
  "ended-auth-failed", "ended-unreachable", "ended-no-route",
};

const char *hop_ui_state_name(HopUiState state) {
  return state < HOP_UI_N_STATES ? state_names[state] : "connecting";
}

gboolean hop_ui_state_is_live(HopUiState s) { return s == HOP_UI_CONNECTED || s == HOP_UI_RECONNECTING; }
gboolean hop_ui_state_is_ended(HopUiState s) { return s == HOP_UI_LOST || (s >= HOP_UI_ENDED_HERE && s < HOP_UI_N_STATES); }

gboolean hop_fixture_state_parse(const char *name, HopUiState *state, HopViewFlags *flags) {
  static const struct { const char *name; HopViewFlags flags; } views[] = {
    {"bar", HOP_VIEW_BAR}, {"keys", HOP_VIEW_BAR | HOP_VIEW_KEYS}, {"shortcuts", HOP_VIEW_SHORTCUTS},
    {"fullscreen", HOP_VIEW_BAR | HOP_VIEW_FULLSCREEN}, {"actual", HOP_VIEW_BAR | HOP_VIEW_ACTUAL},
    {"monitors", HOP_VIEW_BAR | HOP_VIEW_MONITORS}, {"monitor-2", HOP_VIEW_BAR | HOP_VIEW_MONITOR_2},
    {"files", HOP_VIEW_FILES},
  };
  *flags = 0;
  if (name == NULL) return FALSE;
  for (guint i = 0; i < G_N_ELEMENTS(views); i++)
    if (g_str_equal(name, views[i].name)) {
      *state = HOP_UI_CONNECTED;
      *flags = views[i].flags;
      return TRUE;
    }
  for (int i = 0; i < HOP_UI_N_STATES; i++)
    if (g_str_equal(name, state_names[i])) {
      *state = i;
      return TRUE;
    }
  return FALSE;
}

HopUiState hop_state_from_session(const char *state, const char *target, const char *error, int retry_after) {
  if (g_strcmp0(state, "active") == 0) return HOP_UI_CONNECTED;
  if (g_strcmp0(state, "awaiting-approval") == 0) return HOP_UI_AUTH_APPROVE;
  if (g_strcmp0(state, "authenticating") != 0) return HOP_UI_CONNECTING;
  if (retry_after > 0) return HOP_UI_AUTH_LOCKOUT;
  if (g_strcmp0(error, "wrong-password") == 0) return HOP_UI_AUTH_WRONG;
  /* luma-hop is "authenticating" from the start; the target's state arrives with the password question. */
  if (target == NULL || !*target) return HOP_UI_CONNECTING;
  return g_str_equal(target, "login") ? HOP_UI_AUTH_OUT : HOP_UI_AUTH_LOCKED;
}

/* LumaHopEndReason values (remote-view/luma-hop-remote-view.h) */
enum { VIEW_END_CLOSED, VIEW_END_LOST, VIEW_END_REFUSED, VIEW_END_LOCAL };

HopUiState hop_state_from_end(const char *reason, gboolean stopped_here, int view_end) {
  if (stopped_here || view_end == VIEW_END_LOCAL) return HOP_UI_ENDED_HERE;
  if (reason != NULL) {
    if (g_str_equal(reason, "stopped")) return HOP_UI_ENDED_THERE;
    if (g_str_equal(reason, "auth-failed")) return HOP_UI_ENDED_AUTH_FAILED;
    if (g_str_equal(reason, "denied")) return HOP_UI_ENDED_DENIED;
    if (g_str_equal(reason, "locked-out")) return HOP_UI_AUTH_LOCKOUT;
    if (g_str_equal(reason, "paused")) return HOP_UI_ENDED_PAUSED;
    if (g_str_equal(reason, "off")) return HOP_UI_ENDED_OFF;
    if (g_str_equal(reason, "busy")) return HOP_UI_ENDED_BUSY;
    /* Hop never connected: nothing was lost. */
    if (g_str_equal(reason, "unreachable")) return HOP_UI_ENDED_UNREACHABLE;
    if (g_str_equal(reason, "no-direct-route")) return HOP_UI_ENDED_NO_ROUTE;
    /* "closed": the tunnel closed. A clean RDP close from the host means it was stopped there. */
    if (g_str_equal(reason, "closed") && view_end == VIEW_END_CLOSED) return HOP_UI_ENDED_THERE;
    return HOP_UI_LOST;
  }
  return view_end == VIEW_END_CLOSED ? HOP_UI_ENDED_THERE : HOP_UI_LOST;
}

gboolean hop_route_slow(const char *route, double rtt_ms) {
  return g_strcmp0(route, "relayed") == 0 || rtt_ms > 50.0;
}

const char *hop_route_label(const char *route) {
  if (g_strcmp0(route, "relayed") == 0) return "Relayed";
  if (g_strcmp0(route, "direct") == 0) return "Direct";
  return "Local";
}

char *hop_rtt_label(double rtt_ms) {
  if (rtt_ms <= 0) return g_strdup("");
  return g_strdup_printf("%.0f ms", rtt_ms < 1 ? 1 : rtt_ms);
}

struct _HopRegistry { GHashTable *by_session; };

HopRegistry *hop_registry_new(void) {
  HopRegistry *r = g_new0(HopRegistry, 1);
  r->by_session = g_hash_table_new_full(g_str_hash, g_str_equal, g_free, NULL);
  return r;
}

void hop_registry_free(HopRegistry *r) {
  if (!r) return;
  g_hash_table_destroy(r->by_session);
  g_free(r);
}

void hop_registry_remove_window(HopRegistry *r, gpointer window) {
  GHashTableIter it;
  gpointer k, v;
  g_hash_table_iter_init(&it, r->by_session);
  while (g_hash_table_iter_next(&it, &k, &v))
    if (v == window) g_hash_table_iter_remove(&it);
}

void hop_registry_set(HopRegistry *r, const char *session, gpointer window) {
  g_return_if_fail(session != NULL && *session);
  g_hash_table_replace(r->by_session, g_strdup(session), window);
}

gpointer hop_registry_lookup(HopRegistry *r, const char *session) {
  if (session == NULL || !*session) return NULL;
  return g_hash_table_lookup(r->by_session, session);
}
