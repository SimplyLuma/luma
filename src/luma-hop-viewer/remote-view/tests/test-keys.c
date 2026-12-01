/* SPDX-License-Identifier: Apache-2.0 */
#include "lhrv-keys.h"

#define E LHRV_SC_EXTENDED

/* GDK hardware keycodes (XKB = evdev + 8) and the RDP scancodes of the same physical keys (Set 1). */
static const struct { guint keycode; guint32 sc; const char *name; } cases[] = {
  { 9, 0x01, "Escape" },      { 10, 0x02, "1" },          { 22, 0x0E, "BackSpace" }, { 23, 0x0F, "Tab" },
  { 24, 0x10, "Q" },          { 36, 0x1C, "Return" },     { 37, 0x1D, "Control_L" }, { 38, 0x1E, "A" },
  { 49, 0x29, "grave" },      { 50, 0x2A, "Shift_L" },    { 62, 0x36, "Shift_R" },   { 64, 0x38, "Alt_L" },
  { 65, 0x39, "space" },      { 66, 0x3A, "Caps_Lock" },  { 67, 0x3B, "F1" },        { 95, 0x57, "F11" },
  { 96, 0x58, "F12" },        { 77, 0x45, "Num_Lock" },   { 78, 0x46, "Scroll_Lock" }, { 79, 0x47, "KP_7" },
  { 91, 0x53, "KP_Decimal" }, { 94, 0x56, "less (ISO)" }, { 104, 0x1C | E, "KP_Enter" },
  { 105, 0x1D | E, "Control_R" }, { 106, 0x35 | E, "KP_Divide" }, { 107, 0x37 | E, "Print" },
  { 108, 0x38 | E, "Alt_R/AltGr" }, { 110, 0x47 | E, "Home" }, { 111, 0x48 | E, "Up" }, { 112, 0x49 | E, "Prior" },
  { 113, 0x4B | E, "Left" },  { 114, 0x4D | E, "Right" }, { 115, 0x4F | E, "End" },  { 116, 0x50 | E, "Down" },
  { 117, 0x51 | E, "Next" },  { 118, 0x52 | E, "Insert" }, { 119, 0x53 | E, "Delete" },
  { 133, 0x5B | E, "Super_L" }, { 134, 0x5C | E, "Super_R" }, { 135, 0x5D | E, "Menu" },
  { 82, 0x4A, "KP_Subtract" }, { 86, 0x4E, "KP_Add" },     { 63, 0x37, "KP_Multiply" },
};

static void
test_map (void)
{
  for (guint i = 0; i < G_N_ELEMENTS (cases); i++)
    {
      guint32 sc = lhrv_scancode_from_keycode (cases[i].keycode);
      if (sc != cases[i].sc)
        g_error ("%s (keycode %u): got 0x%03x, want 0x%03x", cases[i].name, cases[i].keycode, sc, cases[i].sc);
    }
}

static void
test_pause_and_unknown (void)
{
  g_assert_cmpuint (lhrv_scancode_from_keycode (127), ==, LHRV_SC_PAUSE); /* KEY_PAUSE 119 + 8 */
  g_assert_cmpuint (lhrv_scancode_from_keycode (0), ==, 0);
  g_assert_cmpuint (lhrv_scancode_from_keycode (7), ==, 0);
  g_assert_cmpuint (lhrv_scancode_from_keycode (300), ==, 0);
  /* every keycode is safe to look up (winpr's forward lookup would assert on unmapped codes) */
  for (guint k = 0; k < 300; k++)
    (void) lhrv_scancode_from_keycode (k);
}

static void
test_special (void)
{
  gsize n;
  const guint32 *s = lhrv_special_keys (0, &n);
  g_assert_cmpuint (n, ==, 3);
  g_assert_cmpuint (s[0], ==, 0x1D);
  g_assert_cmpuint (s[1], ==, 0x38);
  g_assert_cmpuint (s[2], ==, 0x53 | E);
  s = lhrv_special_keys (1, &n);
  g_assert_cmpuint (n, ==, 1);
  g_assert_cmpuint (s[0], ==, 0x5B | E);
  s = lhrv_special_keys (2, &n);
  g_assert_cmpuint (s[0], ==, 0x37 | E);
  s = lhrv_special_keys (3, &n);
  g_assert_cmpuint (n, ==, 3);
  g_assert_cmpuint (s[2], ==, 0x3C);
  g_assert_null (lhrv_special_keys (9, &n));
}

int
main (int argc, char **argv)
{
  g_test_init (&argc, &argv, NULL);
  g_test_add_func ("/keys/map", test_map);
  g_test_add_func ("/keys/pause-unknown", test_pause_and_unknown);
  g_test_add_func ("/keys/special", test_special);
  return g_test_run ();
}
