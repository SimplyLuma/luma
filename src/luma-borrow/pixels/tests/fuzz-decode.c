/* SPDX-License-Identifier: Apache-2.0
 *
 * libFuzzer target for lbp_decode(). Bit 0 of the first byte: the rest is a coded frame as it is, or it is
 * the commands of one slice, which are packed here so that the fuzzer gets behind zstd.
 *     clang -g -O1 -fsanitize=fuzzer,address,undefined tests/fuzz-decode.c decode.c pool.c encode.c -lzstd -lturbojpeg
 */
#include "../common.h"

#include <turbojpeg.h>
#include <zstd.h>

int LLVMFuzzerTestOneInput (const uint8_t *data, size_t length);

int
LLVMFuzzerTestOneInput (const uint8_t *data, size_t length)
{
  static LbpDecoder *d;
  static uint32_t base_pixels[90 * 80];
  int width, height;
  uint32_t *pixels;
  LbpTarget base = { base_pixels, 90, 80, 360 }, to;
  LbpRect changed;

  if (!d)
    {
      d = lbp_decoder_new (1);
      for (int i = 0; i < 90 * 80; i++)
        base_pixels[i] = (uint32_t) i * 2654435761u;
    }
  if (length < 3)
    return 0;
  width = data[1] % 100 + 1;
  height = data[2] % 100 + 1;
  /* Exactly as large as needed, so that one byte more is seen. */
  pixels = malloc ((size_t) width * (size_t) height * 4);
  to = (LbpTarget) { pixels, width, height, width * 4 };
  if (data[0] & 1)
    lbp_decode (d, data + 3, length - 3, data[0] & 2 ? &base : NULL, &to, &changed);
  else
    {
      size_t bound = ZSTD_compressBound (length - 3), n, jpeg_length = 0;
      unsigned char *jpeg = NULL;
      uint8_t *packed;

      if (data[0] & 4)
        {
          int rows = data[0] / 8 * 16;
          uint8_t *grey = calloc (1, (size_t) max_int (rows, 1) * COLUMN * 4);
          tjhandle t = tj3Init (TJINIT_COMPRESS);

          tj3Set (t, TJPARAM_QUALITY, 50);
          tj3Set (t, TJPARAM_SUBSAMP, TJSAMP_420);
          if (rows)
            tj3Compress8 (t, grey, COLUMN, 0, rows, TJPF_BGRX, &jpeg, &jpeg_length);
          tj3Destroy (t);
          free (grey);
        }
      packed = malloc (9 + bound + jpeg_length);
      n = ZSTD_compress (packed + 9, bound, data + 3, length - 3, 1);
      packed[0] = 1;
      put32 (packed + 1, (uint32_t) n);
      put32 (packed + 5, (uint32_t) jpeg_length);
      if (jpeg_length)
        memcpy (packed + 9 + n, jpeg, jpeg_length);
      tj3Free (jpeg);
      lbp_decode (d, packed, 9 + n + jpeg_length, data[0] & 2 ? &base : NULL, &to, &changed);
      free (packed);
    }
  free (pixels);
  return 0;
}
