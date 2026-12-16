/* SPDX-License-Identifier: Apache-2.0 */
/*
 * The languages and keyboard layouts native to where a person lives.
 *
 * A time zone names its country through the tz database (zone.tab, with
 * tzdata.zi's links for the older names). A country's languages are CLDR's,
 * ranked (luma-region-data.c). A locale is native to a country when it names
 * that country; a layout when xkeyboard-config lists the country for it.
 * Native entries move to the front, ranked by language; everything else
 * keeps the order it came in. No country, no change.
 */

#include "luma-region.h"
#include "luma-region-data.h"

#include <string.h>
#include <xkbcommon/xkbregistry.h>

#define UNRANKED G_MAXUINT

static int
compare_country (const void *key, const void *row)
{
  return strcmp (key, ((const LumaRegionCountry *) row)->country);
}

static int
compare_pair (const void *key, const void *row)
{
  return strcmp (key, ((const LumaRegionPair *) row)->key);
}

static const LumaRegionCountry *
find_country (const char *country)
{
  if (!country || strlen (country) != 2)
    return NULL;
  char code[3] = { g_ascii_toupper (country[0]), g_ascii_toupper (country[1]), 0 };
  return bsearch (code, luma_region_countries, luma_region_n_countries, sizeof (LumaRegionCountry), compare_country);
}

static const char *
pair_value (const LumaRegionPair *pairs, guint n, const char *key)
{
  const LumaRegionPair *found = key ? bsearch (key, pairs, n, sizeof (LumaRegionPair), compare_pair) : NULL;
  return found ? found->value : NULL;
}

/* Time zones ------------------------------------------------------------------------- */

typedef struct {
  GHashTable *countries;  /* zone -> country */
  GHashTable *links;      /* old name -> zone */
} Zones;

static const char *
zoneinfo_dir (void)
{
  const char *dir = g_getenv ("TZDIR");
  return dir && *dir ? dir : "/usr/share/zoneinfo";
}

static gpointer
load_zones (G_GNUC_UNUSED gpointer data)
{
  Zones *zones = g_new0 (Zones, 1);
  zones->countries = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, g_free);
  zones->links = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, g_free);
  g_autofree char *tab_path = g_build_filename (zoneinfo_dir (), "zone.tab", NULL);
  g_autofree char *zi_path = g_build_filename (zoneinfo_dir (), "tzdata.zi", NULL);
  g_autofree char *tab = NULL, *zi = NULL;

  if (g_file_get_contents (tab_path, &tab, NULL, NULL))
    {
      g_auto (GStrv) lines = g_strsplit (tab, "\n", -1);
      for (guint i = 0; lines[i]; i++)
        {
          if (lines[i][0] == '#' || lines[i][0] == 0)
            continue;
          g_auto (GStrv) fields = g_strsplit (lines[i], "\t", 4);
          if (g_strv_length (fields) >= 3 && strlen (fields[0]) == 2)
            g_hash_table_insert (zones->countries, g_strdup (fields[2]), g_strdup (fields[0]));
        }
    }
  /* "L America/Toronto America/Montreal": the second is the old name. */
  if (g_file_get_contents (zi_path, &zi, NULL, NULL))
    {
      g_auto (GStrv) lines = g_strsplit (zi, "\n", -1);
      for (guint i = 0; lines[i]; i++)
        {
          if (lines[i][0] != 'L' || lines[i][1] != ' ')
            continue;
          g_auto (GStrv) fields = g_strsplit (lines[i] + 2, " ", 3);
          if (g_strv_length (fields) == 2)
            g_hash_table_insert (zones->links, g_strdup (fields[1]), g_strdup (fields[0]));
        }
    }
  return zones;
}

static Zones *
zones_get (void)
{
  static GOnce once = G_ONCE_INIT;
  return g_once (&once, load_zones, NULL);
}

/**
 * luma_region_country_for_timezone:
 * @timezone: (nullable): a tz database name, such as "Europe/Zurich"
 *
 * Returns: (nullable) (transfer full): the ISO 3166 country the time zone is
 *   in, or %NULL when it names none (UTC, an Etc zone, an unknown name)
 */
char *
luma_region_country_for_timezone (const char *timezone)
{
  if (!timezone)
    return NULL;
  if (timezone[0] == ':')
    timezone++;
  Zones *zones = zones_get ();
  for (guint hop = 0; timezone && hop < 8; hop++)
    {
      const char *country = g_hash_table_lookup (zones->countries, timezone);
      if (country)
        return g_strdup (country);
      timezone = g_hash_table_lookup (zones->links, timezone);
    }
  return NULL;
}

/* Languages ------------------------------------------------------------------------- */

/**
 * luma_region_languages:
 * @country: (nullable): an ISO 3166 alpha-2 code
 *
 * Returns: (array zero-terminated=1) (transfer full): the country's languages
 *   (ISO 639), most used official one first; empty when the country is unknown
 */
char **
luma_region_languages (const char *country)
{
  const LumaRegionCountry *info = find_country (country);
  return info ? g_strsplit (info->languages, " ", -1) : g_new0 (char *, 1);
}

static guint
language_rank (char **languages, const char *language)
{
  for (guint i = 0; language && languages[i]; i++)
    if (g_ascii_strcasecmp (languages[i], language) == 0)
      return i;
  return UNRANKED;
}

typedef struct {
  const char *entry;
  guint index;
  guint rank;       /* the language's place in the country, or UNRANKED */
  gboolean variant;
  gboolean borrowed;  /* a variant of another country's layout */
  gboolean native;
} Ranked;

static int
compare_ranked (gconstpointer a, gconstpointer b)
{
  const Ranked *x = a, *y = b;
  if (x->native != y->native)
    return x->native ? -1 : 1;
  if (x->native)
    {
      if (x->borrowed != y->borrowed)
        return x->borrowed ? 1 : -1;
      if (x->rank != y->rank)
        return x->rank < y->rank ? -1 : 1;
      if (x->variant != y->variant)
        return x->variant ? 1 : -1;
    }
  return x->index < y->index ? -1 : x->index > y->index;
}

static char **
finish (GArray *rows, guint *n_native)
{
  g_array_sort (rows, compare_ranked);
  char **out = g_new0 (char *, rows->len + 1);
  guint native = 0;
  for (guint i = 0; i < rows->len; i++)
    {
      Ranked *row = &g_array_index (rows, Ranked, i);
      out[i] = g_strdup (row->entry);
      native += row->native;
    }
  if (n_native)
    *n_native = native;
  return out;
}

/* en_US.UTF-8, sr_RS@latin, de: the language and the country, upper case. */
static void
split_locale (const char *locale, char **language, char **country)
{
  gsize end = strcspn (locale, ".@");
  g_autofree char *base = g_strndup (locale, end);
  char *underscore = strchr (base, '_');
  if (!underscore)
    underscore = strchr (base, '-');
  *country = underscore ? g_ascii_strup (underscore + 1, -1) : NULL;
  if (underscore)
    *underscore = 0;
  *language = g_ascii_strdown (base, -1);
}

/* The official languages; at least the most used one. */
static gboolean
is_official (const LumaRegionCountry *info, guint rank)
{
  return rank != UNRANKED && rank < MAX (info->n_official, 1);
}

/**
 * luma_region_rank_locales:
 * @country: (nullable): an ISO 3166 alpha-2 code, from
 *   luma_region_country_for_timezone() or a chosen city
 * @locales: (array zero-terminated=1): locales in the order they are shown
 * @n_native: (out) (optional): how many of the returned locales are native
 *   to @country; a divider goes after them
 *
 * The locales for @country first, its most used language first, then all the
 * others in their own order. When no locale names the country, the locales
 * of its official languages' home countries stand in (Liechtenstein: de_DE).
 *
 * Returns: (array zero-terminated=1) (transfer full): the locales, reordered
 */
char **
luma_region_rank_locales (const char *country, const char * const *locales, guint *n_native)
{
  const LumaRegionCountry *info = find_country (country);
  g_auto (GStrv) languages = luma_region_languages (country);
  g_autoptr (GArray) rows = g_array_new (FALSE, TRUE, sizeof (Ranked));
  gboolean any = FALSE;

  for (guint i = 0; locales && locales[i]; i++)
    {
      g_autofree char *language = NULL, *territory = NULL;
      split_locale (locales[i], &language, &territory);
      Ranked row = { locales[i], i, language_rank (languages, language), FALSE, FALSE, FALSE };
      if (info)
        row.native = territory ? g_str_equal (territory, info->country) : is_official (info, row.rank);
      any |= row.native;
      g_array_append_val (rows, row);
    }
  if (info && !any)
    for (guint i = 0; i < rows->len; i++)
      {
        Ranked *row = &g_array_index (rows, Ranked, i);
        g_autofree char *language = NULL, *territory = NULL;
        split_locale (row->entry, &language, &territory);
        row->native = territory && is_official (info, row->rank) &&
                      g_strcmp0 (territory, pair_value (luma_region_likely, luma_region_n_likely, language)) == 0;
      }
  return finish (rows, n_native);
}

/* Keyboard layouts -------------------------------------------------------------------- */

typedef struct {
  char **countries;  /* upper case */
  char **languages;  /* ISO 639-1 where there is one */
  char **base_countries;  /* a variant's layout's own; NULL in the table */
} Layout;

static void
layout_free (gpointer data)
{
  Layout *layout = data;
  g_strfreev (layout->countries);
  g_strfreev (layout->languages);
  g_free (layout);
}

static gpointer
load_layouts (G_GNUC_UNUSED gpointer data)
{
  GHashTable *layouts = g_hash_table_new_full (g_str_hash, g_str_equal, g_free, layout_free);
  struct rxkb_context *context = rxkb_context_new (RXKB_CONTEXT_LOAD_EXOTIC_RULES | RXKB_CONTEXT_NO_SECURE_GETENV);
  if (!context)
    return layouts;
  if (!rxkb_context_parse_default_ruleset (context))
    {
      rxkb_context_unref (context);
      return layouts;
    }
  for (struct rxkb_layout *l = rxkb_layout_first (context); l; l = rxkb_layout_next (l))
    {
      const char *variant = rxkb_layout_get_variant (l);
      Layout *layout = g_new0 (Layout, 1);
      GStrvBuilder *countries = g_strv_builder_new (), *languages = g_strv_builder_new ();
      for (struct rxkb_iso3166_code *c = rxkb_layout_get_iso3166_first (l); c; c = rxkb_iso3166_code_next (c))
        g_strv_builder_take (countries, g_ascii_strup (rxkb_iso3166_code_get_code (c), -1));
      for (struct rxkb_iso639_code *c = rxkb_layout_get_iso639_first (l); c; c = rxkb_iso639_code_next (c))
        {
          const char *code = rxkb_iso639_code_get_code (c);
          const char *short_code = pair_value (luma_region_alpha3, luma_region_n_alpha3, code);
          g_strv_builder_add (languages, short_code ? short_code : code);
        }
      layout->countries = g_strv_builder_unref_to_strv (countries);
      layout->languages = g_strv_builder_unref_to_strv (languages);
      char *id = variant && *variant ? g_strconcat (rxkb_layout_get_name (l), "+", variant, NULL)
                                     : g_strdup (rxkb_layout_get_name (l));
      if (g_hash_table_contains (layouts, id))
        {
          layout_free (layout);
          g_free (id);
        }
      else
        g_hash_table_insert (layouts, id, layout);
    }
  rxkb_context_unref (context);
  return layouts;
}

static GHashTable *
layouts_get (void)
{
  static GOnce once = G_ONCE_INIT;
  return g_once (&once, load_layouts, NULL);
}

/* "us+dvorak", "us(dvorak)" or "us (dvorak)": the layout, and its variant if any. */
static char *
split_layout (const char *entry, char **variant)
{
  gsize end = strcspn (entry, "+( ");
  char *name = g_strndup (entry, end);
  const char *rest = entry + end;
  while (*rest == '+' || *rest == '(' || *rest == ' ')
    rest++;
  *variant = *rest ? g_strndup (rest, strcspn (rest, ")")) : NULL;
  return name;
}

/* A variant without codes of its own has its layout's. */
static gboolean
find_layout (GHashTable *layouts, const char *entry, Layout *found, gboolean *is_variant)
{
  g_autofree char *variant = NULL;
  g_autofree char *name = split_layout (entry, &variant);
  const Layout *base = g_hash_table_lookup (layouts, name), *own = NULL;
  if (variant)
    {
      g_autofree char *id = g_strconcat (name, "+", variant, NULL);
      own = g_hash_table_lookup (layouts, id);
    }
  *is_variant = variant != NULL;
  if (!base && !own)
    return FALSE;
  found->countries = own && own->countries[0] ? own->countries : base ? base->countries : own->countries;
  found->base_countries = base ? base->countries : found->countries;
  found->languages = own && own->languages[0] ? own->languages : base ? base->languages : own->languages;
  return TRUE;
}

static gboolean
lists (char **list, const char *code)
{
  for (guint i = 0; list && list[i]; i++)
    if (g_ascii_strcasecmp (list[i], code) == 0)
      return TRUE;
  return FALSE;
}

/**
 * luma_region_rank_layouts:
 * @country: (nullable): an ISO 3166 alpha-2 code, from
 *   luma_region_country_for_timezone() or a chosen city
 * @layouts: (array zero-terminated=1): XKB layouts ("us", "us+dvorak") in
 *   the order they are shown
 * @n_native: (out) (optional): how many of the returned layouts are native
 *   to @country; a divider goes after them
 *
 * The layouts made for @country first: its own layouts before variants of
 * other countries' ones, then those for its most used language first, each
 * layout before its variants; then all the others in their own order. When no layout is made for the country, those of its official
 * languages' home countries stand in.
 *
 * Returns: (array zero-terminated=1) (transfer full): the layouts, reordered
 */
char **
luma_region_rank_layouts (const char *country, const char * const *layouts, guint *n_native)
{
  const LumaRegionCountry *info = find_country (country);
  g_auto (GStrv) languages = luma_region_languages (country);
  g_autoptr (GArray) rows = g_array_new (FALSE, TRUE, sizeof (Ranked));
  GHashTable *table = info ? layouts_get () : NULL;
  gboolean any = FALSE;

  for (guint i = 0; layouts && layouts[i]; i++)
    {
      Ranked row = { layouts[i], i, UNRANKED, FALSE, FALSE, FALSE };
      Layout layout;
      if (table && find_layout (table, layouts[i], &layout, &row.variant))
        {
          for (guint j = 0; layout.languages[j]; j++)
            row.rank = MIN (row.rank, language_rank (languages, layout.languages[j]));
          row.native = lists (layout.countries, info->country);
          row.borrowed = !lists (layout.base_countries, info->country);
        }
      any |= row.native;
      g_array_append_val (rows, row);
    }
  if (info && !any)
    for (guint i = 0; i < rows->len; i++)
      {
        Ranked *row = &g_array_index (rows, Ranked, i);
        Layout layout;
        gboolean variant;
        if (!find_layout (table, row->entry, &layout, &variant))
          continue;
        for (guint j = 0; languages[j] && is_official (info, j); j++)
          {
            const char *home = pair_value (luma_region_likely, luma_region_n_likely, languages[j]);
            row->native |= home && lists (layout.countries, home);
          }
      }
  return finish (rows, n_native);
}
