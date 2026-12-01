/* SPDX-License-Identifier: Apache-2.0 */
#include "hop-session.h"

struct _HopSession {
  GObject parent;
  GDBusConnection *bus;
  GCancellable *cancel;
  guint sub_changed, sub_ended;
  char *id, *state, *target, *error, *route, *end_reason;
  int attempts_left, retry_after;
  double rtt_ms;
  gboolean stopped_here;
  /* the open attempt: set by submit, closed by its verdict */
  gboolean attempt_open;
  int attempt_attempts; /* attempts_left when it was sent, -1 before any wrong password */
  guint authenticate_calls;
};

G_DEFINE_FINAL_TYPE(HopSession, hop_session, G_TYPE_OBJECT)

enum { SIG_CHANGED, SIG_ENDED, N_SIGNALS };
static guint signals[N_SIGNALS];

static void set_str(char **field, const char *value) {
  if (g_strcmp0(*field, value) == 0) return;
  g_free(*field);
  *field = g_strdup(value);
}

static void changed(HopSession *self) { g_signal_emit(self, signals[SIG_CHANGED], 0); }

static void end_with(HopSession *self, const char *reason) {
  if (self->end_reason != NULL) return;
  self->end_reason = g_strdup(reason != NULL ? reason : "");
  self->attempt_open = FALSE;
  g_signal_emit(self, signals[SIG_ENDED], 0, self->end_reason);
  changed(self);
}

static void on_session_changed(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
                               const char *signal, GVariant *params, gpointer data) {
  (void)bus; (void)sender; (void)path; (void)iface; (void)signal;
  HopSession *self = data;
  g_autoptr(GVariant) dict = g_variant_get_child_value(params, 0);
  const char *id = NULL, *s = NULL;
  if (!g_variant_lookup(dict, "id", "&s", &id) || self->id == NULL || g_strcmp0(id, self->id) != 0) return;
  if (self->end_reason != NULL) return;
  const char *target = "", *error = "", *route = NULL;
  int attempts = self->attempts_left, retry = 0;
  double rtt = self->rtt_ms;
  g_variant_lookup(dict, "state", "&s", &s);
  g_variant_lookup(dict, "target", "&s", &target);
  g_variant_lookup(dict, "error", "&s", &error);
  g_variant_lookup(dict, "route", "&s", &route);
  g_variant_lookup(dict, "attempts_left", "i", &attempts);
  g_variant_lookup(dict, "retry_after", "i", &retry);
  g_variant_lookup(dict, "rtt_ms", "d", &rtt);
  if (self->attempt_open) {
    /* the verdict: a new wrong-password count, a lockout or another state; an rtt or route update is not one */
    gboolean wrong = g_strcmp0(error, "wrong-password") == 0 && attempts != self->attempt_attempts;
    if (wrong || retry > 0 || g_strcmp0(s, "authenticating") != 0) self->attempt_open = FALSE;
  }
  set_str(&self->state, s);
  set_str(&self->target, target);
  set_str(&self->error, error);
  if (route != NULL && *route) set_str(&self->route, route);
  self->attempts_left = attempts;
  self->retry_after = retry;
  self->rtt_ms = rtt;
  changed(self);
}

static void on_session_ended(GDBusConnection *bus, const char *sender, const char *path, const char *iface,
                             const char *signal, GVariant *params, gpointer data) {
  (void)bus; (void)sender; (void)path; (void)iface; (void)signal;
  HopSession *self = data;
  const char *id = NULL, *reason = NULL;
  g_variant_get(params, "(&s&s)", &id, &reason);
  if (self->id != NULL && g_strcmp0(id, self->id) == 0) end_with(self, reason);
}

static void hop_session_init(HopSession *self) {
  self->cancel = g_cancellable_new();
  self->attempt_attempts = -1;
  self->state = g_strdup("authenticating");
}

static void hop_session_dispose(GObject *object) {
  HopSession *self = HOP_SESSION(object);
  g_cancellable_cancel(self->cancel);
  if (self->bus != NULL) {
    if (self->sub_changed) g_dbus_connection_signal_unsubscribe(self->bus, self->sub_changed);
    if (self->sub_ended) g_dbus_connection_signal_unsubscribe(self->bus, self->sub_ended);
    self->sub_changed = self->sub_ended = 0;
  }
  g_clear_object(&self->bus);
  g_clear_object(&self->cancel);
  G_OBJECT_CLASS(hop_session_parent_class)->dispose(object);
}

static void hop_session_finalize(GObject *object) {
  HopSession *self = HOP_SESSION(object);
  g_free(self->id); g_free(self->state); g_free(self->target); g_free(self->error); g_free(self->route);
  g_free(self->end_reason);
  G_OBJECT_CLASS(hop_session_parent_class)->finalize(object);
}

static void hop_session_class_init(HopSessionClass *klass) {
  GObjectClass *oc = G_OBJECT_CLASS(klass);
  oc->dispose = hop_session_dispose;
  oc->finalize = hop_session_finalize;
  signals[SIG_CHANGED] = g_signal_new("changed", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                                      G_TYPE_NONE, 0);
  signals[SIG_ENDED] = g_signal_new("ended", G_TYPE_FROM_CLASS(klass), G_SIGNAL_RUN_LAST, 0, NULL, NULL, NULL,
                                    G_TYPE_NONE, 1, G_TYPE_STRING);
}

HopSession *hop_session_new(GDBusConnection *bus) {
  HopSession *self = g_object_new(HOP_TYPE_SESSION, NULL);
  self->bus = g_object_ref(bus);
  self->sub_changed = g_dbus_connection_signal_subscribe(bus, NULL, HOP1_IFACE, "SessionChanged", HOP1_PATH, NULL,
                                                         G_DBUS_SIGNAL_FLAGS_NONE, on_session_changed, self, NULL);
  self->sub_ended = g_dbus_connection_signal_subscribe(bus, NULL, HOP1_IFACE, "SessionEnded", HOP1_PATH, NULL,
                                                       G_DBUS_SIGNAL_FLAGS_NONE, on_session_ended, self, NULL);
  return self;
}

static void connect_done(GObject *source, GAsyncResult *res, gpointer data) {
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, &error);
  if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) return;
  HopSession *self = data;
  if (ret == NULL) {
    g_message("Hop1.Connect: %s", error->message);
    /* InvalidArgs: the device has no current Hop offer. That ends as "off" (no Reconnect button: calling Connect
     * again cannot work until the device offers Hop again); anything else is a lost connection. */
    end_with(self, g_error_matches(error, G_DBUS_ERROR, G_DBUS_ERROR_INVALID_ARGS) ? "off" : "error");
    return;
  }
  g_variant_get(ret, "(s)", &self->id);
  changed(self);
}

void hop_session_connect(HopSession *self, const char *device) {
  g_return_if_fail(HOP_IS_SESSION(self) && device != NULL);
  g_dbus_connection_call(self->bus, HOP1_NAME, HOP1_PATH, HOP1_IFACE, "Connect", g_variant_new("(s)", device),
                         G_VARIANT_TYPE("(s)"), G_DBUS_CALL_FLAGS_NONE, -1, self->cancel, connect_done, self);
}

void hop_session_adopt(HopSession *self, const char *id) {
  g_return_if_fail(HOP_IS_SESSION(self));
  set_str(&self->id, id);
  set_str(&self->state, "active");
  changed(self);
}

static void authenticate_done(GObject *source, GAsyncResult *res, gpointer data) {
  g_autoptr(GError) error = NULL;
  g_autoptr(GVariant) ret = g_dbus_connection_call_finish(G_DBUS_CONNECTION(source), res, &error);
  if (g_error_matches(error, G_IO_ERROR, G_IO_ERROR_CANCELLED)) return;
  HopSession *self = data;
  if (ret == NULL) {
    /* not queued (no password asked any more, unknown id): nothing is pending, the field opens again */
    g_message("Hop1.Authenticate: %s", error->message);
    self->attempt_open = FALSE;
    changed(self);
  }
}

gboolean hop_session_submit(HopSession *self, const char *password) {
  g_return_val_if_fail(HOP_IS_SESSION(self), FALSE);
  if (password == NULL || !*password || self->id == NULL || self->attempt_open || self->end_reason != NULL)
    return FALSE;
  HopUiState st = hop_session_get_state(self);
  if (st != HOP_UI_AUTH_LOCKED && st != HOP_UI_AUTH_OUT && st != HOP_UI_AUTH_WRONG) return FALSE;
  self->attempt_open = TRUE;
  self->attempt_attempts = g_strcmp0(self->error, "wrong-password") == 0 ? self->attempts_left : -1;
  self->authenticate_calls++;
  g_dbus_connection_call(self->bus, HOP1_NAME, HOP1_PATH, HOP1_IFACE, "Authenticate",
                         g_variant_new("(ss)", self->id, password), NULL, G_DBUS_CALL_FLAGS_NONE, -1, self->cancel,
                         authenticate_done, self);
  changed(self);
  return TRUE;
}

void hop_session_stop(HopSession *self) {
  g_return_if_fail(HOP_IS_SESSION(self));
  self->stopped_here = TRUE;
  if (self->id != NULL)
    g_dbus_connection_call(self->bus, HOP1_NAME, HOP1_PATH, HOP1_IFACE, "Stop", g_variant_new("(s)", self->id), NULL,
                           G_DBUS_CALL_FLAGS_NONE, -1, NULL, NULL, NULL);
  changed(self);
}

const char *hop_session_get_id(HopSession *self) { return self->id; }
HopUiState hop_session_get_state(HopSession *self) {
  if (self->end_reason != NULL) return hop_state_from_end(self->end_reason, self->stopped_here, -1);
  return hop_state_from_session(self->state, self->target, self->error, self->retry_after);
}
gboolean hop_session_get_busy(HopSession *self) { return self->attempt_open; }
gboolean hop_session_get_stopped_here(HopSession *self) { return self->stopped_here; }
int hop_session_get_attempts_left(HopSession *self) { return self->attempts_left; }
int hop_session_get_retry_after(HopSession *self) { return self->retry_after; }
const char *hop_session_get_route(HopSession *self) { return self->route; }
double hop_session_get_rtt_ms(HopSession *self) { return self->rtt_ms; }
const char *hop_session_get_end_reason(HopSession *self) { return self->end_reason; }
guint hop_session_get_authenticate_calls(HopSession *self) { return self->authenticate_calls; }
