/* SPDX-License-Identifier: Apache-2.0 */
/* One outgoing Hop session as the window sees it: org.projectluma.Hop1 (docs/hop/api.md) on the session bus.
 * Window first: hop_session_connect() calls Connect and follows SessionChanged / SessionEnded for the id it returns.
 * Client mode: hop_session_adopt() follows a session luma-hop already runs (LUMA_HOP_SESSION).
 *
 * The password: hop_session_submit() makes exactly one Authenticate call per attempt and refuses while an attempt is
 * open. Authenticate returns as soon as luma-hop queued the password; the verdict arrives later as a SessionChanged
 * (error wrong-password with a new attempts_left, retry_after, another state) or SessionEnded, and only that closes the
 * attempt. Nothing is retried or resent by this object. */
#pragma once
#include <gio/gio.h>
#include "hop-model.h"

G_BEGIN_DECLS

#define HOP_TYPE_SESSION (hop_session_get_type())
G_DECLARE_FINAL_TYPE(HopSession, hop_session, HOP, SESSION, GObject)

#define HOP1_NAME "org.projectluma.Hop1"
#define HOP1_PATH "/org/projectluma/Hop1"
#define HOP1_IFACE "org.projectluma.Hop1"

/* @bus: the session bus (tests pass a private one). */
HopSession *hop_session_new(GDBusConnection *bus);
void hop_session_connect(HopSession *self, const char *device);
void hop_session_adopt(HopSession *self, const char *id);
/* FALSE (nothing sent) when the password is empty, no password is being asked for, or an attempt is open. */
gboolean hop_session_submit(HopSession *self, const char *password);
/* Stop(id); the window shows ended-here when SessionEnded arrives. */
void hop_session_stop(HopSession *self);

const char *hop_session_get_id(HopSession *self);
HopUiState hop_session_get_state(HopSession *self);
/* An Authenticate attempt is open: the field's submit is off. */
gboolean hop_session_get_busy(HopSession *self);
gboolean hop_session_get_stopped_here(HopSession *self);
int hop_session_get_attempts_left(HopSession *self);
int hop_session_get_retry_after(HopSession *self);
const char *hop_session_get_route(HopSession *self);
double hop_session_get_rtt_ms(HopSession *self);
/* The SessionEnded reason, NULL while running. */
const char *hop_session_get_end_reason(HopSession *self);
/* How many Authenticate calls this object made (tests and logs). */
guint hop_session_get_authenticate_calls(HopSession *self);

/* Signals: "changed" () after any field above changed; "ended" (const char *reason). */

G_END_DECLS
