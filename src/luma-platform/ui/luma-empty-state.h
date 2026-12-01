/* SPDX-License-Identifier: Apache-2.0 */
#pragma once
#include <adwaita.h>
G_BEGIN_DECLS
/**
 * luma_empty_state_configure:
 * @page: the application's native status page
 * @compact: whether this is a compact inspector or picker state
 *
 * Applies the shared empty-state presentation without replacing the page's
 * title, description, accessibility, child action, or state ownership.
 */
void luma_empty_state_configure(AdwStatusPage *page, gboolean compact);

/**
 * luma_empty_state_configure_inline:
 * @page: the application's native status page
 *
 * The empty state inside a part (a view, a card; lumakit `.empty`): no disc,
 * the glyph faint at 28, a 14/600 title and a 12.5 muted line at most 260
 * wide, padding 28 20. Like luma_empty_state_configure(), the page keeps its
 * own title, description, child and accessibility.
 */
void luma_empty_state_configure_inline(AdwStatusPage *page);
G_END_DECLS
