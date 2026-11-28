/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * One cast to one receiver: the org.projectluma.Cast1.BackendSession state
 * machine on top of the vendored GNOME Network Displays sinks.
 */
#pragma once

#include <gio/gio.h>
#include <gio/gunixfdlist.h>
#include <NetworkManager.h>
#include "nd-sink.h"

G_BEGIN_DECLS

#define LC_ERROR (lc_error_quark ())
GQuark lc_error_quark (void);

typedef enum {
  LC_ERROR_NOT_FOUND,     /* org.projectluma.Cast1.Error.NotFound */
  LC_ERROR_UNAVAILABLE,   /* org.projectluma.Cast1.Error.Unavailable */
  LC_ERROR_BUSY,          /* org.projectluma.Cast1.Error.Busy */
  LC_ERROR_INVALID_ARGS,  /* org.freedesktop.DBus.Error.InvalidArgs */
  LC_ERROR_ACCESS_DENIED, /* org.freedesktop.DBus.Error.AccessDenied */
  LC_ERROR_FAILED,        /* org.freedesktop.DBus.Error.Failed */
} LcError;

typedef enum {
  LC_ENDPOINT_P2P,
  LC_ENDPOINT_MICE,
  LC_ENDPOINT_DIRECT,
} LcEndpointKind;

typedef enum {
  LC_PIN_MODE_AUTO,
  LC_PIN_MODE_PBC,
  LC_PIN_MODE_ENTER,
  LC_PIN_MODE_SHOW,
} LcPinMode;

gboolean lc_pin_mode_from_string (const gchar *text,
                                  LcPinMode   *out);

typedef struct
{
  gchar     *purpose;
  gchar     *session_id;
  gchar     *device_name;
  gchar     *sender_name;
  gboolean   want_audio;
  LcPinMode  pin_mode;
  gboolean   wifi_direct_denied; /* allow-wifi-direct is off (core option or discovery option) */
} LcConnectOptions;

void lc_connect_options_clear (LcConnectOptions *options);
void lc_connect_options_from_variant (LcConnectOptions *options,
                                      GVariant         *dict);

/* Whether this libnm can express WPS PIN pairing for Wi-Fi P2P (1.60+). */
gboolean lc_nm_supports_wps_pin (void);

typedef void (*LcPinReplyFunc) (const gchar *code,  /* NULL when cancelled */
                                gpointer     user_data);

#define LC_TYPE_SESSION (lc_session_get_type ())
G_DECLARE_FINAL_TYPE (LcSession, lc_session, LC, SESSION, GObject)

LcSession   *lc_session_new (const gchar            *endpoint_id,
                             LcEndpointKind          kind,
                             NdSink                 *sink,
                             NMClient               *nm_client,
                             const LcConnectOptions *options);

void         lc_session_connect (LcSession *self);
gboolean     lc_session_start_stream (LcSession   *self,
                                      GVariant    *stream,
                                      GUnixFDList *fd_list,
                                      GError     **error);
gboolean     lc_session_update_stream (LcSession *self,
                                       GVariant  *stream,
                                       GError   **error);
gboolean     lc_session_submit_auth (LcSession   *self,
                                     const gchar *prompt_id,
                                     GVariant    *response,
                                     GError     **error);
void         lc_session_stop (LcSession *self);

const gchar *lc_session_get_endpoint (LcSession *self);
const gchar *lc_session_get_state (LcSession *self);
GVariant    *lc_session_get_receiver (LcSession *self);
gboolean     lc_session_is_ended (LcSession *self);
NdSink      *lc_session_get_sink (LcSession *self);

/* For the NetworkManager secret agent (WPS PIN "enter" direction). */
gboolean     lc_session_wants_pin (LcSession   *self,
                                   const gchar *peer_address);
void         lc_session_request_pin (LcSession     *self,
                                     gboolean       retry,
                                     LcPinReplyFunc reply,
                                     gpointer       user_data);
void         lc_session_cancel_pin_request (LcSession *self);

G_END_DECLS
