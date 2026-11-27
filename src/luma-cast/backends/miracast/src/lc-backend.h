/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * Discovery, availability and sessions for Miracast (Wi-Fi Direct through
 * NetworkManager) and MS-MICE (_display._tcp through Avahi).
 */
#pragma once

#include <gio/gio.h>
#include "lc-session.h"

G_BEGIN_DECLS

#define LC_TYPE_BACKEND (lc_backend_get_type ())
G_DECLARE_FINAL_TYPE (LcBackend, lc_backend, LC, BACKEND, GObject)

LcBackend   *lc_backend_new (void);

void         lc_backend_start_discovery (LcBackend *self,
                                         gboolean   wifi_direct,
                                         gboolean   active);
void         lc_backend_stop_discovery (LcBackend *self);
gboolean     lc_backend_get_discovering (LcBackend *self);

/* a{sa{sv}} */
GVariant    *lc_backend_get_endpoints (LcBackend *self);

LcSession   *lc_backend_connect (LcBackend              *self,
                                 const gchar            *endpoint_id,
                                 const LcConnectOptions *options,
                                 GError                **error);

gboolean     lc_backend_get_available (LcBackend    *self,
                                       const gchar **reason);
GVariant    *lc_backend_get_capabilities (LcBackend *self);
gboolean     lc_backend_is_idle (LcBackend *self);

G_END_DECLS
