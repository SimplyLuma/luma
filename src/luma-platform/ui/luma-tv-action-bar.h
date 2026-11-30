/* SPDX-License-Identifier: Apache-2.0 */
/* Twin of tv_parts.TvActionBar (Python). */
#pragma once

#include <gtk/gtk.h>

G_BEGIN_DECLS

/**
 * LUMA_TV_ACTION_BAR_BOTTOM:
 *
 * Where every TV screen pins its action bar: this many TV units above the
 * bottom edge, centred (Python `TvActionBar.PIN`). The bar keeps itself there.
 */
#define LUMA_TV_ACTION_BAR_BOTTOM 56
/**
 * LUMA_TV_ACTION_BAR_HEIGHT:
 *
 * The single-row bar's height in TV units.
 */
#define LUMA_TV_ACTION_BAR_HEIGHT 96

#define LUMA_TYPE_TV_ACTION_BAR_ITEM (luma_tv_action_bar_item_get_type())
G_DECLARE_FINAL_TYPE(LumaTvActionBarItem, luma_tv_action_bar_item, LUMA, TV_ACTION_BAR_ITEM, GtkBox)

/**
 * LumaTvActionBar:
 *
 * The TV action bar (`tv.action_bar`): the desktop's floating action bar,
 * grown for the couch (Design Center mockups/tv/lumaui-tv.css `.tv-ab`).
 * A bar-material panel of items on the bottom safe line; items are quiet at
 * rest and the key while the remote is on one (they take the GTK focus, so
 * the TV frame's arrows move through them, mirrored right to left);
 * luma_tv_action_bar_add_divider() separates groups. An item is a
 * #GtkActionable: OK on it, or a click, activates its action (the one stable
 * command ID) and emits #LumaTvActionBarItem::activate.
 *
 * luma_tv_action_bar_new_transport() is a full-screen activity's bar (the
 * mockups' `.tv-ab.transport`: a remote screen, a photograph): a heading row
 * (luma_tv_action_bar_set_heading()) over the row of items, at least 960
 * units wide. luma_tv_action_bar_grow() adds a row under the items that
 * luma_tv_action_bar_add_item() fills until luma_tv_action_bar_fold().
 *
 * Back in the bar (luma_tv_action_bar_back(), which the TV frame calls while
 * the focus is in the bar) folds a grown row first, then emits
 * #LumaTvActionBar::back for the app to put the bar away. While the bar is
 * shown a LumaUI toast on a TV rises above it. Nothing moves (reduced motion
 * has nothing to stop); Reduce Transparency and High Contrast make it opaque.
 *
 * Since API level 17.
 */
#define LUMA_TYPE_TV_ACTION_BAR (luma_tv_action_bar_get_type())
G_DECLARE_FINAL_TYPE(LumaTvActionBar, luma_tv_action_bar, LUMA, TV_ACTION_BAR, GtkBox)

/**
 * luma_tv_action_bar_new:
 * @label: (nullable): the bar's accessible name ("Terminal")
 *
 * Returns: (transfer floating): a single-row bar
 */
GtkWidget *luma_tv_action_bar_new(const char *label);

/**
 * luma_tv_action_bar_new_transport:
 * @label: (nullable): the bar's accessible name
 *
 * Returns: (transfer floating): a transport bar: a heading row over the items
 */
GtkWidget *luma_tv_action_bar_new_transport(const char *label);

/**
 * luma_tv_action_bar_get_transport:
 * @self: a bar
 *
 * Returns: whether @self is a transport bar
 */
gboolean luma_tv_action_bar_get_transport(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_set_heading:
 * @self: a transport bar
 * @title: (nullable): what the activity is ("Surface Pro 11")
 * @icon: (nullable): its Lucide glyph
 * @time: (nullable): a figure beside it, tabular ("Wi-Fi · 4 ms", "3 of 44")
 * @note: (nullable): a quiet note after it
 *
 * The heading row; it shows while any of them is set.
 */
void luma_tv_action_bar_set_heading(LumaTvActionBar *self, const char *title, const char *icon,
                                    const char *time, const char *note);

/**
 * luma_tv_action_bar_add_item:
 * @self: a bar
 * @label: (nullable): the item's words; %NULL or "" for an icon-only item
 * @icon: (nullable): its Lucide glyph
 * @label_for: (nullable): the accessible name of an icon-only item
 * @mono: set the label in the monospace face (esc, tab, ⌃C)
 *
 * An item at the end of the newest row (a grown row, else the items' row).
 *
 * Returns: (transfer none): the item
 */
GtkWidget *luma_tv_action_bar_add_item(LumaTvActionBar *self, const char *label, const char *icon,
                                       const char *label_for, gboolean mono);

/**
 * luma_tv_action_bar_add_divider:
 * @self: a bar
 *
 * A divider between groups, at the end of the newest row.
 *
 * Returns: (transfer none): the divider
 */
GtkWidget *luma_tv_action_bar_add_divider(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_get_items:
 * @self: a bar
 *
 * Returns: (transfer container) (element-type LumaTvActionBarItem): every item, row by row
 */
GList *luma_tv_action_bar_get_items(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_grow:
 * @self: a transport bar
 *
 * A row under the items (special keys, a choice of display); items added
 * after this go into it.
 *
 * Returns: (transfer none): the row
 */
GtkWidget *luma_tv_action_bar_grow(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_get_grown:
 * @self: a bar
 *
 * Returns: (transfer none) (nullable): the newest grown row
 */
GtkWidget *luma_tv_action_bar_get_grown(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_fold:
 * @self: a bar
 *
 * Take every grown row away. A focus that was in one returns to the item
 * marked on (the one that grew it), else to the first item.
 */
void luma_tv_action_bar_fold(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_back:
 * @self: a bar
 *
 * Back in the bar: a grown row folds; otherwise #LumaTvActionBar::back is
 * emitted.
 *
 * Returns: %TRUE when something took Back
 */
gboolean luma_tv_action_bar_back(LumaTvActionBar *self);

/**
 * luma_tv_action_bar_item_set_on:
 * @self: an item
 * @on: whether the item's row is open, or its mode is on
 *
 * The chip at rest (`.on`), and the pressed state for accessibility.
 */
void luma_tv_action_bar_item_set_on(LumaTvActionBarItem *self, gboolean on);

/**
 * luma_tv_action_bar_item_get_on:
 * @self: an item
 *
 * Returns: whether @self is on
 */
gboolean luma_tv_action_bar_item_get_on(LumaTvActionBarItem *self);

/**
 * luma_tv_action_bar_item_set_tv_focus:
 * @self: an item
 * @on: whether the remote is on it
 *
 * Draw the item as the key (`.tv-key`) for a focus the app moves itself
 * (Python `TvFocus`); the GTK focus draws it so without this.
 */
void luma_tv_action_bar_item_set_tv_focus(LumaTvActionBarItem *self, gboolean on);

/**
 * luma_tv_action_bar_item_get_label:
 * @self: an item
 *
 * Returns: (transfer none): the item's words ("" for an icon-only item)
 */
const char *luma_tv_action_bar_item_get_label(LumaTvActionBarItem *self);

G_END_DECLS
