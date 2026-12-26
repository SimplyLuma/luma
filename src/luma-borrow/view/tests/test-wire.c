/* SPDX-License-Identifier: Apache-2.0
 *
 * test-wire HOST.HEX: the crate's golden messages through the view's reader, then the same with mistakes in them.
 */
#include "../wire.h"

#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define CHECK(x) do { if (!(x)) { fprintf (stderr, "%s:%d: %s\n", __FILE__, __LINE__, #x); abort (); } } while (0)

int
main (int argc, char **argv)
{
  static uint8_t bytes[65536], broken[65536];
  static WindowOpen open;
  static WindowState state;
  PixelStream pixels;
  VideoPart video;
  FILE *f = argc > 1 ? fopen (argv[1], "r") : NULL;
  size_t n = 0;
  int c, high = -1, opens = 0, states = 0;
  uint32_t seed = 1;

  CHECK (f);
  while ((c = fgetc (f)) != EOF)
    if (isxdigit (c))
      {
        int v = isdigit (c) ? c - '0' : tolower (c) - 'a' + 10;

        if (high < 0)
          high = v;
        else
          {
            CHECK (n < sizeof bytes);
            bytes[n++] = (uint8_t) (high << 4 | v);
            high = -1;
          }
      }
  fclose (f);
  for (size_t at = 0; at + 6 <= n;)
    {
      Reader head = { bytes + at, 6, false }, r;
      uint32_t length = read_u32 (&head);
      uint16_t type = read_u16 (&head);

      CHECK (length >= 2 && at + 4 + length <= n);
      r = (Reader) { bytes + at + 6, length - 2, false };
      if (type == MSG_WINDOW_OPEN)
        {
          CHECK (read_window_open (&r, &open));
          if (!opens++)
            CHECK (open.window == 1 && !strcmp (open.app_id, "org.projectluma.Notes") && !strcmp (open.title, "Groceries"));
        }
      if (type == MSG_WINDOW_STATE)
        {
          CHECK (read_window_state (&r, &state) && state.width == 1100 && state.geometry_x == 26 && state.n_surfaces == 1);
          CHECK (state.surfaces[0].width == 1152 && state.surfaces[0].lane == LANE_SCENE);
          states++;
        }
      for (int i = 0; i < 20000; i++)
        {
          size_t size = length - 2, cut;

          memcpy (broken, bytes + at + 6, size);
          for (int k = 0; size && k < 3; k++)
            {
              seed = seed * 1664525u + 1013904223u;
              broken[(seed >> 8) % size] = (uint8_t) (seed >> 24);
            }
          cut = seed % 4 || !size ? size : (seed >> 9) % size;
          r = (Reader) { broken, cut, false };
          read_window_open (&r, &open);
          CHECK (strlen (open.app_id) <= 255 && strlen (open.title) <= 512);
          r = (Reader) { broken, cut, false };
          read_window_state (&r, &state);
          r = (Reader) { broken, cut, false };
          read_pixel_stream (&r, &pixels);
          r = (Reader) { broken, cut, false };
          read_video_part (&r, &video);
        }
      at += 4 + length;
    }
  CHECK (opens && states);
  CHECK (valid_utf8 ((const uint8_t *) "Grüße が", strlen ("Grüße が")) && !valid_utf8 ((const uint8_t *) "\xc0\xaf", 2) &&
         !valid_utf8 ((const uint8_t *) "\xed\xa0\x80", 3) && !valid_utf8 ((const uint8_t *) "a\0b", 3));
  puts ("ok");
  return 0;
}
