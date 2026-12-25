/* SPDX-License-Identifier: Apache-2.0
 *
 * Pixel codec 0 (docs/borrow/pixels.md): what changed in a picture, for the pixel lane.
 *
 * Pictures are 4 bytes a pixel, B G R A, premultiplied (DRM AR24). No GLib, no global state.
 * An encoder belongs to one surface, a decoder may serve any number. Neither is thread safe;
 * both start their own worker threads.
 *
 * Host, for each frame:
 *     lbp_encoder_encode (e, &picture, &out);      -> send out.data on a new 'p' stream, reset older ones
 *     lbp_encoder_shown (e, frame);                <- FrameShown
 *     when nothing changed for 150 ms and lbp_encoder_inexact (e): lbp_encoder_encode with picture.pixels NULL
 * Viewer:
 *     lbp_decode (d, data, length, &base, &picture, &changed)
 *
 * `out.base` never goes back. The viewer keeps the frame named by the newest `base` it has seen and
 * everything after it, and may drop the rest.
 */
#pragma once

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define LBP_MAX_SIDE 16384
#define LBP_MAX_PIXELS (64u * 1024 * 1024)
/* Largest coded frame (MAX_PIXELS of the wire crate). */
#define LBP_MAX_CODED (64u * 1024 * 1024)

typedef enum {
  LBP_OK = 0,
  LBP_ERROR_MEMORY = -1,
  /* A size, stride or number that makes no sense; a bug of the caller. */
  LBP_ERROR_ARGUMENT = -2,
  /* The bytes break the format. The other side is broken or hostile: end the connection. */
  LBP_ERROR_DATA = -3,
  /* The frame needs a base that was not given. */
  LBP_ERROR_BASE = -4,
} LbpResult;

typedef struct { int32_t x, y, width, height; } LbpRect;

/* Encoder */

typedef struct LbpEncoder LbpEncoder;

typedef struct {
  /* Worker threads; 0: half of the CPUs, at most 4. */
  int threads;
  /* Sent frames that may wait for lbp_encoder_shown(); 0: 8. Each costs one picture of memory. */
  int max_waiting;
} LbpEncoderOptions;

typedef struct {
  /* Number of the frame, larger than the one before, never 0. */
  uint32_t frame;
  /* NULL: the same picture again, to make lossy parts exact. The size must be the last one. */
  const void *pixels;
  int width, height, stride;
  /* The alpha byte means nothing (DRM XR24). */
  bool opaque;
  /* What differs from the frame before, in pixels. NULL: everything may. It may be too large, never too small. */
  const LbpRect *damage;
  unsigned n_damage;
  /* 0: exact. Else photos are sent lossy while the frame would otherwise need more bytes than this.
   * With pixels NULL: at most about this many bytes are made exact in one go. */
  size_t budget;
  /* JPEG quality of photos, 1 to 100; 0: 80. */
  int quality;
} LbpPicture;

typedef struct {
  /* Belongs to the encoder, until the next call. length 0: nothing changed. Send nothing; the surface keeps
   * the picture it has, whose number is in `frame`. */
  const uint8_t *data;
  size_t length;
  uint32_t frame, base;
  /* Parts of this frame are not exact on the viewer. */
  bool inexact;
  /* 16 x 16 blocks, for deciding about the video lane. */
  uint32_t photo_blocks, moved_blocks, new_blocks;
} LbpCoded;

LbpEncoder *lbp_encoder_new (const LbpEncoderOptions *options);
void lbp_encoder_free (LbpEncoder *encoder);
int lbp_encoder_encode (LbpEncoder *encoder, const LbpPicture *picture, LbpCoded *out);
/* The viewer has this frame on its screen: later frames may build on it. */
void lbp_encoder_shown (LbpEncoder *encoder, uint32_t frame);
/* The frame was not sent, or its stream was reset. It is no base anymore. Optional. */
void lbp_encoder_dropped (LbpEncoder *encoder, uint32_t frame);
/* Refresh, or a new viewer: the next frame stands alone. */
void lbp_encoder_restart (LbpEncoder *encoder);
/* The viewer has lossy parts, going by the newest frame. */
bool lbp_encoder_inexact (const LbpEncoder *encoder);

/* Decoder: everything it reads is hostile. It never writes outside `picture`, never reads outside
 * `data` and `base`, and its work and memory follow the size of the picture, not the data. */

typedef struct LbpDecoder LbpDecoder;

typedef struct {
  void *pixels;
  int width, height, stride;
} LbpTarget;

LbpDecoder *lbp_decoder_new (int threads);
void lbp_decoder_free (LbpDecoder *decoder);
/* Writes the whole picture. `base` NULL when the frame stands alone; it may have another size and
 * must not overlap `picture`. After an error `picture` holds rubbish. `changed` (may be NULL) gets a box
 * around everything that differs from `base`. */
int lbp_decode (LbpDecoder *decoder, const uint8_t *data, size_t length, const LbpTarget *base,
                const LbpTarget *picture, LbpRect *changed);

#ifdef __cplusplus
}
#endif
