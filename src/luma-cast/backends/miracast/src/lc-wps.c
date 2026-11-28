/* SPDX-License-Identifier: GPL-3.0-or-later
 * SPDX-FileCopyrightText: 2026 Project Luma contributors
 */
#include "lc-wps.h"

#include <string.h>
#include <sys/random.h>

/* The Wi-Fi Simple Configuration checksum digit: weights 3,1,3,1,3,1,3 over
 * the first seven digits, then the digit that makes the sum a multiple of 10. */
guint
lc_wps_pin_checksum (guint32 first_seven_digits)
{
  guint32 pin = first_seven_digits * 10;
  guint accum = 0;

  accum += 3 * ((pin / 10000000) % 10);
  accum += 1 * ((pin / 1000000) % 10);
  accum += 3 * ((pin / 100000) % 10);
  accum += 1 * ((pin / 10000) % 10);
  accum += 3 * ((pin / 1000) % 10);
  accum += 1 * ((pin / 100) % 10);
  accum += 3 * ((pin / 10) % 10);

  return (10 - accum % 10) % 10;
}

/* An eight-digit PIN must carry a valid checksum. Some receivers show a
 * four-digit PIN, which has no checksum. */
gboolean
lc_wps_pin_is_valid (const gchar *pin)
{
  gsize len;
  guint32 value = 0;

  if (!pin)
    return FALSE;

  len = strlen (pin);
  if (len != 4 && len != 8)
    return FALSE;

  for (gsize i = 0; i < len; i++)
    {
      if (!g_ascii_isdigit (pin[i]))
        return FALSE;
      value = value * 10 + (pin[i] - '0');
    }

  if (len == 4)
    return TRUE;

  return lc_wps_pin_checksum (value / 10) == value % 10;
}

/* Keep only the digits a person typed ("1234 5670" -> "12345670"). */
gchar *
lc_wps_pin_normalize (const gchar *typed)
{
  GString *out = g_string_new (NULL);

  for (const gchar *p = typed ? typed : ""; *p; p++)
    if (g_ascii_isdigit (*p))
      g_string_append_c (out, *p);

  return g_string_free (out, FALSE);
}

/* A random eight-digit PIN from the kernel's CSPRNG. The first digit is never
 * zero, because some receivers drop a leading zero from what they display. */
gboolean
lc_wps_pin_generate (gchar out[LC_WPS_PIN_LENGTH + 1])
{
  guint32 random_value;
  guint32 first_seven;

  if (getrandom (&random_value, sizeof random_value, 0) != sizeof random_value)
    return FALSE;

  first_seven = 1000000 + random_value % 9000000;
  g_snprintf (out, LC_WPS_PIN_LENGTH + 1, "%07u%u", first_seven, lc_wps_pin_checksum (first_seven));

  return TRUE;
}

GVariant *
lc_wps_build_nm_secrets (const gchar *code)
{
  GVariantBuilder settings;
  GVariantBuilder p2p;

  g_variant_builder_init (&p2p, G_VARIANT_TYPE ("a{sv}"));
  g_variant_builder_add (&p2p, "{sv}", "wps-pin", g_variant_new_string (code));
  g_variant_builder_init (&settings, G_VARIANT_TYPE ("a{sa{sv}}"));
  g_variant_builder_add (&settings, "{sa{sv}}", "wifi-p2p", &p2p);
  return g_variant_builder_end (&settings);
}
