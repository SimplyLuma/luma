/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <gio/gio.h>

G_BEGIN_DECLS

/* gnome-shell keys the permission by the desktop-file id, not the bare app id. */
#define HOP_DESKTOP_ID "org.projectluma.Hop.desktop"

/* Make sure PermissionStore gnome/shortcuts-inhibitor holds GRANTED for Hop (async, best effort). */
void hop_inhibit_grant(void);
/* Pure: does a PermissionStore a{sas} grant @app? */
gboolean hop_inhibit_permissions_granted(GVariant *permissions, const char *app);

G_END_DECLS
