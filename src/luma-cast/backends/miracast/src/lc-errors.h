/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * Mapping of NetworkManager, MS-MICE and RTSP failures to the session error
 * codes of the backend contract (docs/architecture/luma-cast-backends.md).
 */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

#define LC_ENDED_CLEAN                ""
#define LC_ENDED_NO_ANSWER            "no-answer"
#define LC_ENDED_CODE_REJECTED        "code-rejected"
#define LC_ENDED_DECLINED             "declined"
#define LC_ENDED_RECEIVER_BUSY        "receiver-busy"
#define LC_ENDED_WIFI_DIRECT_BUSY     "wifi-direct-busy"
#define LC_ENDED_WIFI_DIRECT_DISABLED "wifi-direct-disabled"
#define LC_ENDED_LOST_CONNECTION      "lost-connection"
#define LC_ENDED_UNSUPPORTED_SOURCE   "unsupported-source"
#define LC_ENDED_BACKEND_FAILED       "backend-failed"

typedef enum {
  LC_PHASE_CONNECTING,  /* before Connected */
  LC_PHASE_CONNECTED,   /* after Connected, before the receiver plays */
  LC_PHASE_STREAMING,
} LcPhase;

typedef struct
{
  LcPhase  phase;
  gboolean wifi_enabled;     /* NetworkManager's WirelessEnabled */
  gboolean wifi_ap_mode;     /* the Wi-Fi device runs a hotspot */
  gboolean pin_method;       /* activation used a WPS PIN method */
  guint    codes_submitted;  /* PINs the person entered */
} LcP2PContext;

const gchar *lc_nm_reason_to_string (guint reason);

const gchar *lc_error_from_device_reason (guint               reason,
                                          const LcP2PContext *ctx,
                                          gchar             **message);

const gchar *lc_error_from_activation (const GError       *error,
                                       const LcP2PContext *ctx,
                                       gchar             **message);

const gchar *lc_error_from_mice (const GError *error,
                                 LcPhase       phase,
                                 gchar       **message);

const gchar *lc_error_from_rtsp_closed (gboolean teardown,
                                        LcPhase  phase,
                                        gchar  **message);

G_END_DECLS
