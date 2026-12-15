/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <glib.h>

/* A country's languages, ranked; the first n_official are official there. */
typedef struct {
  const char *country;    /* ISO 3166 alpha-2 */
  guint n_official;
  const char *languages;  /* space-separated ISO 639 codes */
} LumaRegionCountry;

typedef struct {
  const char *key;
  const char *value;
} LumaRegionPair;

/* All sorted by their first member. */
extern const LumaRegionCountry luma_region_countries[];
extern const guint luma_region_n_countries;
extern const LumaRegionPair luma_region_likely[];   /* language -> its likely country */
extern const guint luma_region_n_likely;
extern const LumaRegionPair luma_region_alpha3[];   /* ISO 639-2 -> ISO 639-1 */
extern const guint luma_region_n_alpha3;
