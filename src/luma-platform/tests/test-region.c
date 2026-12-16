/* SPDX-License-Identifier: Apache-2.0 */
#include "luma-region.h"

static const char *const locales[] = {
  "de_BE.UTF-8", "de_CH.UTF-8", "de_DE.UTF-8", "en_CA.UTF-8", "en_GB.UTF-8", "en_US.UTF-8", "es_ES.UTF-8",
  "es_US.UTF-8", "fr_BE.UTF-8", "fr_CA.UTF-8", "fr_CH.UTF-8", "fr_FR.UTF-8", "it_CH.UTF-8", "it_IT.UTF-8",
  "ja_JP.UTF-8", "nl_BE.UTF-8", "nl_NL.UTF-8", "pt_BR.UTF-8", "pt_PT.UTF-8", NULL,
};

static const char *const layouts[] = {
  "be", "br", "ca", "ca+eng", "ch", "ch+fr", "de", "fr", "gb", "gb+gla", "it", "jp", "nl", "us", "us+dvorak", "us+intl", NULL,
};

typedef struct {
  const char *zone;
  const char *country;
  const char *const locales[4];
  const char *const layouts[4];
} City;

static const City cities[] = {
  { "America/Detroit", "US", { "en_US.UTF-8", "es_US.UTF-8" }, { "us", "us+dvorak", "us+intl" } },
  { "Europe/Zurich", "CH", { "de_CH.UTF-8", "fr_CH.UTF-8", "it_CH.UTF-8" }, { "ch", "ch+fr" } },
  { "Europe/Brussels", "BE", { "nl_BE.UTF-8", "fr_BE.UTF-8", "de_BE.UTF-8" }, { "be" } },
  { "America/Toronto", "CA", { "en_CA.UTF-8", "fr_CA.UTF-8" }, { "ca+eng", "ca", "gb+gla" } },
  { "America/Montreal", "CA", { "en_CA.UTF-8", "fr_CA.UTF-8" }, { "ca+eng", "ca", "gb+gla" } },
  { "America/Sao_Paulo", "BR", { "pt_BR.UTF-8" }, { "br" } },
  { "Asia/Tokyo", "JP", { "ja_JP.UTF-8" }, { "jp" } },
  /* No locale or layout of its own: its official languages' homes stand in (de: DE, gsw: CH). */
  { "Europe/Vaduz", "LI", { "de_DE.UTF-8" }, { "ch", "de", "ch+fr" } },
};

/* The native entries first, as expected; the rest in the order given. */
static void
check_order (const char *const *given, char **ranked, guint n_native, const char *const *native)
{
  guint expected = g_strv_length ((char **) native);
  g_assert_cmpuint (n_native, ==, expected);
  g_assert_cmpuint (g_strv_length (ranked), ==, g_strv_length ((char **) given));
  for (guint i = 0; i < expected; i++)
    g_assert_cmpstr (ranked[i], ==, native[i]);
  guint at = expected;
  for (guint i = 0; given[i]; i++)
    if (!g_strv_contains (native, given[i]))
      g_assert_cmpstr (ranked[at++], ==, given[i]);
}

static void
test_cities (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (cities); i++)
    {
      const City *city = &cities[i];
      g_test_message ("%s", city->zone);
      g_autofree char *country = luma_region_country_for_timezone (city->zone);
      g_assert_cmpstr (country, ==, city->country);
      guint n = 0;
      g_auto (GStrv) ranked_locales = luma_region_rank_locales (country, locales, &n);
      check_order (locales, ranked_locales, n, city->locales);
      g_auto (GStrv) ranked_layouts = luma_region_rank_layouts (country, layouts, &n);
      check_order (layouts, ranked_layouts, n, city->layouts);
    }
}

static void
test_no_country (void)
{
  const char *zones[] = { "Etc/UTC", "UTC", "Etc/GMT+5", "Nowhere/Special", "", NULL };
  for (guint i = 0; i < G_N_ELEMENTS (zones); i++)
    {
      g_autofree char *country = luma_region_country_for_timezone (zones[i]);
      g_assert_null (country);
      guint n = 1;
      g_auto (GStrv) ranked_locales = luma_region_rank_locales (country, locales, &n);
      g_assert_cmpuint (n, ==, 0);
      g_assert_true (g_strv_equal ((const char *const *) ranked_locales, locales));
      n = 1;
      g_auto (GStrv) ranked_layouts = luma_region_rank_layouts (country, layouts, &n);
      g_assert_cmpuint (n, ==, 0);
      g_assert_true (g_strv_equal ((const char *const *) ranked_layouts, layouts));
    }
  g_auto (GStrv) none = luma_region_languages ("ZZ");
  g_assert_cmpuint (g_strv_length (none), ==, 0);
}

static void
test_forms (void)
{
  /* Lower-case countries, bare languages, anaconda's "layout (variant)". */
  const char *const mixed[] = { "fr", "de", "it", "en", NULL };
  guint n = 0;
  g_auto (GStrv) ranked = luma_region_rank_locales ("ch", mixed, &n);
  g_assert_cmpuint (n, ==, 3);
  g_assert_cmpstr (ranked[0], ==, "de");
  g_assert_cmpstr (ranked[1], ==, "fr");
  g_assert_cmpstr (ranked[2], ==, "it");
  const char *const anaconda[] = { "gb", "ch (fr)", "us", "ch", NULL };
  g_auto (GStrv) keyboards = luma_region_rank_layouts ("CH", anaconda, &n);
  g_assert_cmpuint (n, ==, 2);
  g_assert_cmpstr (keyboards[0], ==, "ch");
  g_assert_cmpstr (keyboards[1], ==, "ch (fr)");
  g_auto (GStrv) swiss = luma_region_languages ("CH");
  g_assert_cmpstr (swiss[0], ==, "de");
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/region/cities", test_cities);
  g_test_add_func ("/region/no-country", test_no_country);
  g_test_add_func ("/region/forms", test_forms);
  return g_test_run ();
}
