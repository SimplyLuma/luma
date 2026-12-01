/* SPDX-License-Identifier: Apache-2.0 */
/* Keyboard by position: GDK hardware keycode (XKB = evdev + 8 on Wayland and X11) -> RDP scancode. */
#pragma once

#include <glib.h>

G_BEGIN_DECLS

#define LHRV_SC_EXTENDED 0x100u /* RDP_SCANCODE_EXTENDED / KBDEXT */
#define LHRV_SC_PAUSE    0xFFFFu /* Pause/Break: sent as its own Ctrl+NumLock sequence */

/* RDP scancode (low byte = code, LHRV_SC_EXTENDED for E0 keys), LHRV_SC_PAUSE, or 0 when the key has none. */
guint32 lhrv_scancode_from_keycode(guint hardware_keycode);

/* The press order of a special-key chord (index of LumaHopSpecialKeys); release is the reverse. */
const guint32 *lhrv_special_keys(int which, gsize *n);

G_END_DECLS
