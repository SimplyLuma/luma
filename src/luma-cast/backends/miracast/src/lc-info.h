/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 *
 * Endpoint info and receiver capability dictionaries (contract sections 2
 * and 3), built from plain data so they can be unit-tested.
 */
#pragma once

#include <glib.h>
#include "wfd/wfd-params.h"

G_BEGIN_DECLS

typedef struct
{
  const gchar  *name;
  const gchar  *hw_address;      /* P2P device address */
  const gchar  *manufacturer;
  const gchar  *model;
  const gchar  *interface;       /* P2P device interface */
  const guint8 *wfd_ies;
  gsize         wfd_ies_length;
  guint8        strength;        /* NetworkManager's 0-100 */
  gboolean      pin_supported;   /* NetworkManager can do WPS PIN pairing */
} LcP2PPeerInfo;

typedef struct
{
  const gchar         *name;
  const gchar         *address;
  const gchar         *hostname;
  const gchar         *interface;
  const gchar         *p2p_mac;
  const gchar * const *txt_records; /* "key=value" */
} LcMiceInfo;

gchar    *lc_endpoint_id_p2p (const gchar *hw_address);
gchar    *lc_endpoint_id_mice (const LcMiceInfo *mice);

/* Returns NULL when the peer is not a display sink (a phone or laptop acting
 * as a Miracast source, or an audio-only secondary sink). */
GVariant *lc_endpoint_info_p2p (const LcP2PPeerInfo *peer);
GVariant *lc_endpoint_info_mice (const LcMiceInfo *mice);

typedef struct
{
  gboolean have_aac_encoder;  /* PCM from the core can be sent as AAC */
} LcReceiverOptions;

GVariant *lc_receiver_from_params (WfdParams               *params,
                                   const LcReceiverOptions *options);

const gchar *lc_wfd_level_to_string (guint8 level_bits);
gint      lc_mac_strength_to_dbm (guint8 strength);

G_END_DECLS
