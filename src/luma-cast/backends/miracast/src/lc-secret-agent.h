/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * A NetworkManager secret agent that answers only the wifi-p2p wps-pin secret
 * of Luma Cast's own Wi-Fi Direct connections, by asking the person through
 * the session's AuthRequested("enter") prompt. NetworkManager 1.60 and later.
 */
#pragma once

#include <NetworkManager.h>
#include <nm-secret-agent-old.h>
#include "lc-session.h"

G_BEGIN_DECLS

typedef LcSession * (*LcFindPinSessionFunc) (const gchar *peer_address,
                                             gpointer     user_data);

/* Declared by hand: NMSecretAgentOld has no g_autoptr cleanup for G_DECLARE_FINAL_TYPE. */
#define LC_TYPE_SECRET_AGENT (lc_secret_agent_get_type ())
#define LC_SECRET_AGENT(obj) (G_TYPE_CHECK_INSTANCE_CAST ((obj), LC_TYPE_SECRET_AGENT, LcSecretAgent))
typedef struct _LcSecretAgent LcSecretAgent;
typedef struct { NMSecretAgentOldClass parent_class; } LcSecretAgentClass;
GType lc_secret_agent_get_type (void);

LcSecretAgent *lc_secret_agent_new (LcFindPinSessionFunc find_session,
                                    gpointer             user_data,
                                    GError             **error);

G_END_DECLS
