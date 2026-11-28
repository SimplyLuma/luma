/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#include "lc-info.h"

#include <string.h>
#include "lc-wfd-ie.h"

static const gchar * const display_sources[] = { "screen", "extend", "display", "app", NULL };

gchar *
lc_endpoint_id_p2p (const gchar *hw_address)
{
  g_autofree gchar *lower = g_ascii_strdown (hw_address ? hw_address : "", -1);

  return g_strdup_printf ("p2p:%s", lower);
}

static const gchar *
txt_lookup (const gchar * const *txt, const gchar *key)
{
  gsize key_len = strlen (key);

  for (; txt && *txt; txt++)
    if (g_ascii_strncasecmp (*txt, key, key_len) == 0 && (*txt)[key_len] == '=')
      return *txt + key_len + 1;

  return NULL;
}

/* Printable ASCII, at most 128 characters (contract section 2). */
static gchar *
sanitize_id (const gchar *id)
{
  GString *out = g_string_new (NULL);

  for (const guchar *p = (const guchar *) id; *p && out->len < 128; p++)
    g_string_append_c (out, (*p >= 0x21 && *p <= 0x7e) ? (gchar) *p : '_');

  return g_string_free (out, FALSE);
}

gchar *
lc_endpoint_id_mice (const LcMiceInfo *mice)
{
  const gchar *container = txt_lookup (mice->txt_records, "container_id");
  g_autofree gchar *raw = NULL;

  if (container && *container)
    raw = g_strdup_printf ("mice:%s", container);
  else
    raw = g_strdup_printf ("mice:%s", mice->name ? mice->name : "unknown");

  return sanitize_id (raw);
}

gint
lc_mac_strength_to_dbm (guint8 strength)
{
  /* The inverse of NetworkManager's quality = 2 * (dBm + 100), clamped. */
  return MIN (strength, 100) / 2 - 100;
}

static void
add_mac (GPtrArray *macs, const gchar *mac)
{
  g_autofree gchar *lower = NULL;

  if (!mac || strlen (mac) != 17)
    return;
  lower = g_ascii_strdown (mac, -1);
  for (guint i = 0; i < macs->len; i++)
    if (g_str_equal (g_ptr_array_index (macs, i), lower))
      return;
  g_ptr_array_add (macs, g_steal_pointer (&lower));
}

GVariant *
lc_endpoint_info_p2p (const LcP2PPeerInfo *peer)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  g_autoptr(GPtrArray) macs = g_ptr_array_new_with_free_func (g_free);
  LcWfdIe ie;

  if (!lc_wfd_ie_parse (peer->wfd_ies, peer->wfd_ies_length, &ie) ||
      !lc_wfd_ie_is_display_sink (&ie))
    return NULL;

  add_mac (macs, peer->hw_address);
  if (ie.has_alternative_mac)
    {
      g_autofree gchar *alt = lc_format_mac (ie.alternative_mac);
      add_mac (macs, alt);
    }
  g_ptr_array_add (macs, NULL);

  g_variant_builder_add (&b, "{sv}", "protocol", g_variant_new_string ("miracast"));
  g_variant_builder_add (&b, "{sv}", "name",
                         g_variant_new_string (peer->name && *peer->name ? peer->name : peer->hw_address));
  if (peer->hw_address)
    {
      g_autofree gchar *lower = g_ascii_strdown (peer->hw_address, -1);
      g_variant_builder_add (&b, "{sv}", "unique-id", g_variant_new_string (lower));
    }
  g_variant_builder_add (&b, "{sv}", "mac-addresses",
                         g_variant_new_strv ((const gchar * const *) macs->pdata, -1));
  g_variant_builder_add (&b, "{sv}", "addresses", g_variant_new_strv (NULL, 0));
  if (peer->interface)
    g_variant_builder_add (&b, "{sv}", "interface", g_variant_new_string (peer->interface));
  if (peer->manufacturer && *peer->manufacturer)
    g_variant_builder_add (&b, "{sv}", "manufacturer", g_variant_new_string (peer->manufacturer));
  if (peer->model && *peer->model)
    g_variant_builder_add (&b, "{sv}", "model", g_variant_new_string (peer->model));
  g_variant_builder_add (&b, "{sv}", "kind",
                         g_variant_new_string (ie.device_type == LC_WFD_DEVICE_DUAL_ROLE ? "computer" : "tv"));
  g_variant_builder_add (&b, "{sv}", "sources", g_variant_new_strv (display_sources, -1));
  g_variant_builder_add (&b, "{sv}", "audio", g_variant_new_boolean (!ie.audio_unsupported));
  g_variant_builder_add (&b, "{sv}", "busy", g_variant_new_boolean (!ie.session_available));
  g_variant_builder_add (&b, "{sv}", "wifi-direct", g_variant_new_boolean (TRUE));
  /* Push-button receivers may still ask the person to accept on the TV,
   * which is a "confirm" prompt; PIN receivers ask for a code. */
  g_variant_builder_add (&b, "{sv}", "may-ask-for-code", g_variant_new_boolean (TRUE));
  if (peer->strength > 0)
    g_variant_builder_add (&b, "{sv}", "signal", g_variant_new_int32 (lc_mac_strength_to_dbm (peer->strength)));

  return g_variant_ref_sink (g_variant_builder_end (&b));
}

GVariant *
lc_endpoint_info_mice (const LcMiceInfo *mice)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  g_autoptr(GPtrArray) macs = g_ptr_array_new_with_free_func (g_free);
  const gchar *container = txt_lookup (mice->txt_records, "container_id");
  const gchar *p2p_mac = mice->p2p_mac ? mice->p2p_mac : txt_lookup (mice->txt_records, "p2pMAC");
  const gchar *addresses[2] = { mice->address, NULL };

  add_mac (macs, p2p_mac);
  g_ptr_array_add (macs, NULL);

  g_variant_builder_add (&b, "{sv}", "protocol", g_variant_new_string ("ms-mice"));
  g_variant_builder_add (&b, "{sv}", "name", g_variant_new_string (mice->name ? mice->name : ""));
  if (container && *container)
    {
      g_autofree gchar *lower = g_ascii_strdown (container, -1);
      g_variant_builder_add (&b, "{sv}", "unique-id", g_variant_new_string (lower));
    }
  g_variant_builder_add (&b, "{sv}", "mac-addresses",
                         g_variant_new_strv ((const gchar * const *) macs->pdata, -1));
  g_variant_builder_add (&b, "{sv}", "addresses",
                         g_variant_new_strv (mice->address ? addresses : NULL, mice->address ? 1 : 0));
  if (mice->hostname && *mice->hostname)
    g_variant_builder_add (&b, "{sv}", "hostname", g_variant_new_string (mice->hostname));
  if (mice->interface && *mice->interface)
    g_variant_builder_add (&b, "{sv}", "interface", g_variant_new_string (mice->interface));
  g_variant_builder_add (&b, "{sv}", "kind", g_variant_new_string ("unknown"));
  g_variant_builder_add (&b, "{sv}", "sources", g_variant_new_strv (display_sources, -1));
  g_variant_builder_add (&b, "{sv}", "audio", g_variant_new_boolean (TRUE));
  g_variant_builder_add (&b, "{sv}", "busy", g_variant_new_boolean (FALSE));
  g_variant_builder_add (&b, "{sv}", "wifi-direct", g_variant_new_boolean (FALSE));
  g_variant_builder_add (&b, "{sv}", "may-ask-for-code", g_variant_new_boolean (FALSE));

  return g_variant_ref_sink (g_variant_builder_end (&b));
}

const gchar *
lc_wfd_level_to_string (guint8 level_bits)
{
  if (level_bits & 0x10) return "4.2";
  if (level_bits & 0x08) return "4.1";
  if (level_bits & 0x04) return "4";
  if (level_bits & 0x02) return "3.2";
  if (level_bits & 0x01) return "3.1";
  return NULL;
}

static gint
compare_modes (gconstpointer a, gconstpointer b)
{
  const WfdResolution *ra = *(WfdResolution **) a;
  const WfdResolution *rb = *(WfdResolution **) b;
  gint64 pa = (gint64) ra->width * ra->height;
  gint64 pb = (gint64) rb->width * rb->height;

  if (pa != pb)
    return pa < pb ? 1 : -1;
  return rb->refresh_rate - ra->refresh_rate;
}

GVariant *
lc_receiver_from_params (WfdParams *params, const LcReceiverOptions *options)
{
  g_auto(GVariantBuilder) b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE_VARDICT);
  g_auto(GVariantBuilder) modes_b = G_VARIANT_BUILDER_INIT (G_VARIANT_TYPE ("a(uud)"));
  g_autoptr(GPtrArray) modes = g_ptr_array_new ();
  g_autoptr(GPtrArray) profiles = g_ptr_array_new ();
  WfdResolution *preferred = NULL;
  guint8 max_level = 0;
  guint32 max_bitrate_kbit = 0;
  gint max_refresh = 0;
  guint render_latency = 0;
  gboolean cbp = FALSE, chp = FALSE, aac = FALSE, lpcm = FALSE;
  const gchar *level;

  for (guint i = 0; i < params->video_codecs->len; i++)
    {
      WfdVideoCodec *codec = g_ptr_array_index (params->video_codecs, i);
      g_autoptr(GList) resolutions = wfd_video_codec_get_resolutions (codec);

      cbp |= (codec->profile & WFD_H264_PROFILE_BASE) != 0;
      chp |= (codec->profile & WFD_H264_PROFILE_HIGH) != 0;
      max_level = MAX (max_level, codec->level);
      max_bitrate_kbit = MAX (max_bitrate_kbit, wfd_video_codec_get_max_bitrate_kbit (codec));
      render_latency = MAX (render_latency, codec->latency * 5u);
      if (!preferred && codec->native && !codec->native->interlaced)
        preferred = codec->native;

      for (GList *l = resolutions; l; l = l->next)
        {
          WfdResolution *r = l->data;
          gboolean dup = FALSE;

          if (r->interlaced)
            continue;
          for (guint j = 0; j < modes->len && !dup; j++)
            {
              WfdResolution *m = g_ptr_array_index (modes, j);
              dup = m->width == r->width && m->height == r->height && m->refresh_rate == r->refresh_rate;
            }
          if (!dup)
            g_ptr_array_add (modes, r);
        }
    }

  g_ptr_array_sort (modes, compare_modes);

  /* The native mode only counts when the sink also lists it. */
  if (preferred)
    {
      gboolean listed = FALSE;

      for (guint j = 0; j < modes->len && !listed; j++)
        {
          WfdResolution *m = g_ptr_array_index (modes, j);
          listed = m->width == preferred->width && m->height == preferred->height &&
                   m->refresh_rate == preferred->refresh_rate;
        }
      if (!listed)
        preferred = NULL;
    }
  if (!preferred && modes->len > 0)
    preferred = g_ptr_array_index (modes, 0);

  for (guint j = 0; j < modes->len; j++)
    {
      WfdResolution *m = g_ptr_array_index (modes, j);
      g_variant_builder_add (&modes_b, "(uud)", (guint32) m->width, (guint32) m->height, (gdouble) m->refresh_rate);
      max_refresh = MAX (max_refresh, m->refresh_rate);
    }

  if (chp)
    g_ptr_array_add (profiles, (gpointer) "high");
  if (cbp)
    g_ptr_array_add (profiles, (gpointer) "constrained-baseline");
  g_ptr_array_add (profiles, NULL);

  for (guint i = 0; i < params->audio_codecs->len; i++)
    {
      WfdAudioCodec *codec = g_ptr_array_index (params->audio_codecs, i);

      if (codec->type == WFD_AUDIO_AAC && (codec->modes & 0x1))
        aac = TRUE;
      if (codec->type == WFD_AUDIO_LPCM && (codec->modes & 0x2))
        lpcm = TRUE;
    }

  {
    const gchar *video_codecs[] = { "h264", NULL };
    g_variant_builder_add (&b, "{sv}", "video-codecs",
                           g_variant_new_strv (params->video_codecs->len ? video_codecs : NULL,
                                               params->video_codecs->len ? 1 : 0));
  }
  g_variant_builder_add (&b, "{sv}", "h264-profiles",
                         g_variant_new_strv ((const gchar * const *) profiles->pdata, -1));
  level = lc_wfd_level_to_string (max_level);
  if (level)
    g_variant_builder_add (&b, "{sv}", "h264-max-level", g_variant_new_string (level));
  g_variant_builder_add (&b, "{sv}", "modes", g_variant_builder_end (&modes_b));
  if (preferred)
    g_variant_builder_add (&b, "{sv}", "preferred-mode",
                           g_variant_new ("(uud)", (guint32) preferred->width, (guint32) preferred->height,
                                          (gdouble) preferred->refresh_rate));
  if (max_refresh > 0)
    g_variant_builder_add (&b, "{sv}", "max-framerate", g_variant_new_double (max_refresh));
  if (max_bitrate_kbit > 0)
    g_variant_builder_add (&b, "{sv}", "max-bitrate", g_variant_new_uint32 (max_bitrate_kbit * 1000));

  {
    /* PCM from the core is re-encoded to AAC here; LPCM muxing is not
     * implemented, so an LPCM-only receiver gets no sound. */
    const gchar *audio_codecs[3] = { NULL, NULL, NULL };
    guint n = 0;

    if (aac)
      {
        audio_codecs[n++] = "aac";
        if (options && options->have_aac_encoder)
          audio_codecs[n++] = "pcm";
      }
    g_variant_builder_add (&b, "{sv}", "audio-codecs", g_variant_new_strv (audio_codecs, n));
    if (n > 0)
      {
        const guint32 rates[] = { 48000 };
        g_variant_builder_add (&b, "{sv}", "audio-rates",
                               g_variant_new_fixed_array (G_VARIANT_TYPE_UINT32, rates, 1, sizeof (guint32)));
        g_variant_builder_add (&b, "{sv}", "audio-channels", g_variant_new_uint32 (2));
      }
    (void) lpcm;
  }

  if (render_latency > 0)
    g_variant_builder_add (&b, "{sv}", "render-latency-ms", g_variant_new_uint32 (render_latency));

  return g_variant_ref_sink (g_variant_builder_end (&b));
}
