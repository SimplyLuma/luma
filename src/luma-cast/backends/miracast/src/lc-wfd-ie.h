/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * Wi-Fi Display information elements, as NetworkManager exposes them on a
 * Wi-Fi P2P peer (WfdIEs): a sequence of WFD subelements, optionally still
 * wrapped in vendor-specific IEs (0xdd, OUI 50:6f:9a, type 0x0a).
 */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

typedef enum {
  LC_WFD_DEVICE_SOURCE = 0,
  LC_WFD_DEVICE_PRIMARY_SINK = 1,
  LC_WFD_DEVICE_SECONDARY_SINK = 2,
  LC_WFD_DEVICE_DUAL_ROLE = 3,
} LcWfdDeviceType;

typedef struct
{
  gboolean        has_device_info;
  guint16         device_info;
  LcWfdDeviceType device_type;
  gboolean        session_available;
  gboolean        audio_unsupported;
  gboolean        content_protection;
  guint16         rtsp_port;
  guint16         max_throughput_mbps;

  gboolean        has_alternative_mac;
  guint8          alternative_mac[6];

  gboolean        has_associated_bssid;
  guint8          associated_bssid[6];
} LcWfdIe;

gboolean lc_wfd_ie_parse (const guint8 *data,
                          gsize         length,
                          LcWfdIe      *out);

/* Whether the device can show a mirrored screen (primary sink or dual role). */
gboolean lc_wfd_ie_is_display_sink (const LcWfdIe *ie);

gchar   *lc_format_mac (const guint8 mac[6]);

G_END_DECLS
