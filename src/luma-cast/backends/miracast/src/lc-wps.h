/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * WPS PIN helpers for Wi-Fi Direct pairing.
 */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

#define LC_WPS_PIN_LENGTH 8

guint    lc_wps_pin_checksum (guint32 first_seven_digits);
gboolean lc_wps_pin_is_valid (const gchar *pin);
gboolean lc_wps_pin_generate (gchar out[LC_WPS_PIN_LENGTH + 1]);
gchar   *lc_wps_pin_normalize (const gchar *typed);

/* NetworkManager secrets for a WPS PIN: {"wifi-p2p": {"wps-pin": <code>}} */
GVariant *lc_wps_build_nm_secrets (const gchar *code);

G_END_DECLS
