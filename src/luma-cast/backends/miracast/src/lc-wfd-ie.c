/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#include "lc-wfd-ie.h"

#include <string.h>

#define WFD_SUBELEMENT_DEVICE_INFO      0
#define WFD_SUBELEMENT_ASSOCIATED_BSSID 1
#define WFD_SUBELEMENT_ALTERNATIVE_MAC  10

static void
parse_subelements (const guint8 *data, gsize length, LcWfdIe *out)
{
  gsize offset = 0;

  while (offset + 3 <= length)
    {
      guint8 id = data[offset];
      guint16 sub_len = (data[offset + 1] << 8) | data[offset + 2];
      const guint8 *body = data + offset + 3;

      if (offset + 3 + sub_len > length)
        break;

      switch (id)
        {
        case WFD_SUBELEMENT_DEVICE_INFO:
          if (sub_len >= 6)
            {
              out->has_device_info = TRUE;
              out->device_info = (body[0] << 8) | body[1];
              out->rtsp_port = (body[2] << 8) | body[3];
              out->max_throughput_mbps = (body[4] << 8) | body[5];
              out->device_type = out->device_info & 0x3;
              out->session_available = ((out->device_info >> 4) & 0x3) == 0x1;
              out->content_protection = (out->device_info >> 8) & 0x1;
              out->audio_unsupported = (out->device_info >> 10) & 0x1;
            }
          break;

        case WFD_SUBELEMENT_ASSOCIATED_BSSID:
          if (sub_len >= 6)
            {
              out->has_associated_bssid = TRUE;
              memcpy (out->associated_bssid, body, 6);
            }
          break;

        case WFD_SUBELEMENT_ALTERNATIVE_MAC:
          if (sub_len >= 6)
            {
              out->has_alternative_mac = TRUE;
              memcpy (out->alternative_mac, body, 6);
            }
          break;

        default:
          break;
        }

      offset += 3 + sub_len;
    }
}

gboolean
lc_wfd_ie_parse (const guint8 *data, gsize length, LcWfdIe *out)
{
  memset (out, 0, sizeof *out);

  if (!data || length < 3)
    return FALSE;

  /* Vendor-specific IE wrappers: dd <len> 50 6f 9a 0a <subelements> */
  if (data[0] == 0xdd)
    {
      gsize offset = 0;

      while (offset + 2 <= length && data[offset] == 0xdd)
        {
          guint8 ie_len = data[offset + 1];
          const guint8 *ie = data + offset + 2;

          if (offset + 2 + ie_len > length)
            break;
          if (ie_len >= 4 && ie[0] == 0x50 && ie[1] == 0x6f && ie[2] == 0x9a && ie[3] == 0x0a)
            parse_subelements (ie + 4, ie_len - 4, out);
          offset += 2 + ie_len;
        }
    }
  else
    {
      parse_subelements (data, length, out);
    }

  return out->has_device_info;
}

gboolean
lc_wfd_ie_is_display_sink (const LcWfdIe *ie)
{
  return ie->has_device_info &&
         (ie->device_type == LC_WFD_DEVICE_PRIMARY_SINK ||
          ie->device_type == LC_WFD_DEVICE_DUAL_ROLE);
}

gchar *
lc_format_mac (const guint8 mac[6])
{
  return g_strdup_printf ("%02x:%02x:%02x:%02x:%02x:%02x",
                          mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
}
