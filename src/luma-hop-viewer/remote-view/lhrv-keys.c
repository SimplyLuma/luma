/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-keys.h"

#include <winpr/input.h>

/* winpr maps XKB keycodes (the evdev ruleset: evdev + 8, which is what GDK reports as the hardware keycode on Wayland
 * and X11) to virtual keys, and virtual keys to scancodes. Its forward lookup asserts on keycodes without a virtual
 * key, so the table is built once from the reverse lookup (every keycode of every virtual key). The XKB table rather
 * than the evdev one: winpr's evdev table has gaps (KEY_COMPOSE, the Menu key, maps to nothing). */
static guint32 xkb_to_sc[256];

static gpointer
build_table (gpointer unused)
{
  (void) unused;
  /* Extended keys (KP_Enter, Control_R, the arrow block...) are VK | KBDEXT in winpr's tables. */
  for (DWORD i = 1; i < 512; i++)
    {
      DWORD vk = i < 256 ? i : ((i - 256) | KBDEXT);
      DWORD codes[8] = { 0 };
      DWORD n = GetKeycodesFromVirtualKeyCode (vk, WINPR_KEYCODE_TYPE_XKB, codes, G_N_ELEMENTS (codes));
      if (n == 0)
        continue;
      DWORD sc = GetVirtualScanCodeFromVirtualKeyCode (vk, WINPR_KBD_TYPE_IBM_ENHANCED);
      if ((sc & 0xFF) == 0)
        continue;
      for (DWORD j = 0; j < n && j < G_N_ELEMENTS (codes); j++)
        if (codes[j] > 0 && codes[j] < 256 && xkb_to_sc[codes[j]] == 0)
          xkb_to_sc[codes[j]] = (sc & 0xFF) | ((sc & KBDEXT) ? LHRV_SC_EXTENDED : 0);
    }
  return NULL;
}

guint32
lhrv_scancode_from_keycode (guint hardware_keycode)
{
  static GOnce once = G_ONCE_INIT;

  g_once (&once, build_table, NULL);
  if (hardware_keycode < 8 || hardware_keycode >= 256)
    return 0;
  if (hardware_keycode == 127 /* <PAUS>, KEY_PAUSE */)
    return LHRV_SC_PAUSE;
  return xkb_to_sc[hardware_keycode];
}

static const guint32 ctrl_alt_delete[] = { 0x1D, 0x38, 0x53 | LHRV_SC_EXTENDED };
static const guint32 super[] = { 0x5B | LHRV_SC_EXTENDED };
static const guint32 print_screen[] = { 0x37 | LHRV_SC_EXTENDED };
static const guint32 ctrl_alt_f2[] = { 0x1D, 0x38, 0x3C };

const guint32 *
lhrv_special_keys (int which, gsize *n)
{
  switch (which)
    {
    case 0: *n = G_N_ELEMENTS (ctrl_alt_delete); return ctrl_alt_delete;
    case 1: *n = G_N_ELEMENTS (super); return super;
    case 2: *n = G_N_ELEMENTS (print_screen); return print_screen;
    case 3: *n = G_N_ELEMENTS (ctrl_alt_f2); return ctrl_alt_f2;
    default: *n = 0; return NULL;
    }
}
