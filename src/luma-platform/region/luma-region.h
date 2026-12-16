/* SPDX-License-Identifier: Apache-2.0 */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

char  *luma_region_country_for_timezone (const char *timezone);
char **luma_region_languages            (const char *country);
char **luma_region_rank_locales         (const char         *country,
                                         const char * const *locales,
                                         guint              *n_native);
char **luma_region_rank_layouts         (const char         *country,
                                         const char * const *layouts,
                                         guint              *n_native);

G_END_DECLS
