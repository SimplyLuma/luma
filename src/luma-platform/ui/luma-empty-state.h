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

/**
 * luma_empty_state_set_on_media:
 * @page: the application's native status page, configured by the calls above
 * @on_media: whether the state sits on media: a picture, a video, a remote
 *   screen's black
 *
 * On media the state reads in the media's inks in either theme (lumakit
 * `.empty` inside a full-bleed view): the title and a plain action in the
 * media ink, the line and the glyph in its white alphas; a key action keeps
 * its own. The configure calls leave it as it is. Since API level 20.
 */
void luma_empty_state_set_on_media(AdwStatusPage *page, gboolean on_media);
G_END_DECLS
